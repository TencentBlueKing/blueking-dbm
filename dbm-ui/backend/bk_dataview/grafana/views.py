# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import json
import logging
from collections import defaultdict
from typing import Dict, List, Optional
from urllib import parse

import requests
from django.conf import settings
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.utils.decorators import method_decorator
from django.utils.encoding import smart_str
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import View

from backend.configuration.constants import DBType, SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache, Cluster
from backend.db_monitor.models import Dashboard as MonitorDash
from backend.iam_app.dataclass import ResourceEnum
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.handlers.drf_perm.base import IAMPermission

from ...db_monitor.constants import DashboardType
from . import client
from .constants import (
    DEFAULT_ORG_ID,
    DEFAULT_ORG_NAME,
    K8S_AUTH_KEYS,
    K8S_CLUSTER_KEY,
    K8S_INSTANCE_KEY,
    K8S_MONITOR_NAME_KEY,
    K8S_NAMESPACE_KEY,
    K8S_NS_KEY,
    PLATFORM_CLUSTER_MONITOR_NAME_SUFFIX,
)
from .promsql import QueryConditions, extract_conditions_from_promql
from .provisioning import Dashboard, Datasource
from .settings import grafana_settings
from .utils import requests_curl_log

rpool = requests.Session()

logger = logging.getLogger(__name__)

CACHE_HEADERS = ["Cache-Control", "Expires", "Pragma", "Last-Modified"]
# 缓存配置
_USER_CACHE = {}
_ORG_CACHE = {}
_ORG_CACHE_REVERSE = {}
_ORG_DASHBOARDS_CACHE = {}
_ORG_USERS = {}


class ForbiddenError(Exception):
    pass


class UnauthorizedError(Exception):
    pass


def _resolve_platform_biz_ids(namespaces, conditions: QueryConditions, cluster_map: dict):
    """
    平台集群映射解析：仅当查询同时携带集群名与 namespace、且两者都命中映射配置时，
    返回 (biz_ids, mapped_namespaces, mapped_instances)——映射的业务 ID 为第一优先级，
    覆盖原数字后缀解析；mapped_instances 为已由映射接管归属的 app_kubernetes_io_instance
    值（调用方需将其从 DBM Cluster 表定位中剔除）。
    未命中返回 None，完全沿用原有鉴权逻辑。
    集群名候选来源：字面 cluster 标签、bk_monitor_name（去 -servicemonitor 后缀）、
    app_kubernetes_io_instance（与映射同名时会被 namespace 一致性校验挡住）。
    """
    if not isinstance(cluster_map, dict) or not cluster_map or not namespaces:
        return None

    instance_candidates = set(conditions.get(K8S_INSTANCE_KEY, []))
    cluster_candidates = set(conditions.get(K8S_CLUSTER_KEY, []))
    for monitor_name in conditions.get(K8S_MONITOR_NAME_KEY, []):
        if monitor_name.endswith(PLATFORM_CLUSTER_MONITOR_NAME_SUFFIX):
            cluster_candidates.add(monitor_name[: -len(PLATFORM_CLUSTER_MONITOR_NAME_SUFFIX)])
    cluster_candidates |= instance_candidates
    if not cluster_candidates:
        return None

    biz_ids, mapped_namespaces = set(), set()
    for cluster_name in cluster_candidates:
        cluster_conf = cluster_map.get(cluster_name)
        if (
            not isinstance(cluster_conf, dict)
            or not cluster_conf.get("namespace")
            or not isinstance(cluster_conf.get("bk_biz_id"), int)
        ):
            if cluster_name in cluster_map:
                logger.warning("invalid grafana k8s cluster biz map for cluster: %s", cluster_name)
            return None
        # 集群名与 namespace 必须同时命中：查询 namespace 需与映射 namespace 一致
        if any(namespace != cluster_conf["namespace"] for namespace in namespaces):
            return None
        biz_ids.add(cluster_conf["bk_biz_id"])
        mapped_namespaces.add(cluster_conf["namespace"])
    return biz_ids, mapped_namespaces, instance_candidates


class ProxyBaseView(View):
    authentication_classes = grafana_settings.AUTHENTICATION_CLASSES
    permission_classes = grafana_settings.PERMISSION_CLASSES
    provisioning_classes = ()

    def initial(self, request, *args, **kwargs):
        """
        Runs anything that needs to occur prior to calling the method handler.
        """
        self.handler = grafana_settings.BACKEND_CLASS()
        # Ensure that the incoming request is permitted
        self.perform_authentication(request)
        self.check_permissions(request)
        self.perform_provisioning(request)

    def perform_authentication(self, request):
        if len(self.authentication_classes) == 0:
            return

        for authentication_cls in self.authentication_classes:
            authentication = authentication_cls()
            user_auth_tuple = authentication.authenticate(request)
            if user_auth_tuple is None:
                continue

            # 中间件缺少LoginRequired，这里直接注入user
            request.user, _ = user_auth_tuple

            # 只要有一个满足, 创建用户
            self.provision_user(request, request.user.username)
            break
        else:
            raise UnauthorizedError()

    def check_permissions(self, request):
        """权限校验"""
        if len(self.permission_classes) == 0:
            return

        if not request.org_name:
            raise ForbiddenError()

        for permission_cls in self.permission_classes:
            permission = permission_cls()
            ok = permission.has_permission(request, self, request.org_name)
            if not ok:
                raise ForbiddenError(permission)

        # 全部通过, 创建org
        # logger.info("org_name: %s, user.username: %s", request.org_name, request.user.username)
        org_id = self.provision_org(request.org_name, request.user.username)

        return org_id

    def perform_provisioning(self, request):
        """默认的数据源, 面板注入"""
        if len(self.provisioning_classes) == 0:
            logger.warning("perform_provisioning: provisioning_classes len is  %s", len(self.provisioning_classes))
            return

        logger.warning("perform_provisioning: %s", self.provisioning_classes)
        org_name = request.org_name
        # 默认-1, 和 grafana保持一致
        org_id = _ORG_CACHE.get(org_name, -1)

        for provisioning_cls in self.provisioning_classes:
            provisioning = provisioning_cls()

            # 仅当db中配置了监控的token，才进行数据源初始化
            if SystemSettings.objects.filter(key=SystemSettingsEnum.BKM_DBM_TOKEN.value).exists():
                # 注入数据源
                for ds in provisioning.datasources(request, org_name, org_id):
                    if not isinstance(ds, Datasource):
                        raise ValueError("%s is not instance %s" % (type(ds), Datasource))
                    logger.info(f"create datasource monitor for grafana. {ds}")
                    self.handler.handle_datasources(request, org_name, org_id, [ds])
            else:
                logger.error("skip datasource init for grafana, please set BKM_DBM_TOKEN in database")

            # 注入面板
            for db in provisioning.dashboards(request, org_name, org_id):
                if not isinstance(db, Dashboard):
                    raise ValueError("%s is not instance %s" % (type(db), Dashboard))

                self.provision_dashboard(request, org_name, org_id, db)

    def provision_user(self, request, username: str):
        """注入用户"""
        if username in _USER_CACHE:
            return _USER_CACHE[username]

        resp = client.get_user_by_login_or_email(username)
        if resp.status_code == 200:
            _user = resp.json()
            _USER_CACHE[username] = _user
            return _user

        if resp.status_code == 404:
            resp = client.create_user(username)
            _user = resp.json()
            _USER_CACHE[username] = _user
            return _user

    def provision_org(self, org_name: str, username: str):
        """注入org"""
        if org_name in _ORG_CACHE:
            org_id = _ORG_CACHE[org_name]
        else:
            org_id = self._get_org_id(org_name)

        if username in _ORG_USERS.get(org_id, []):
            return org_id

        resp = client.get_org_users(org_id)
        _ORG_USERS[org_id] = set()
        for i in resp.json():
            _ORG_USERS[org_id].add(i["login"])
            if i["login"] == username:
                break
        else:
            resp = client.add_user_to_org(org_id, username)
            if resp.status_code != 200:
                logger.error("add_user_to_org(%s, %s)", org_id, username, resp.content)
                raise ForbiddenError()

        _ORG_USERS[org_id].add(username)
        _ORG_CACHE[org_name] = org_id
        _ORG_CACHE_REVERSE[org_id] = org_name
        return org_id

    def provision_dashboard(self, request, org_name: str, org_id: int, db: Dashboard):
        """注入面板"""
        _ORG_DASHBOARDS_CACHE.setdefault(org_name, {})

        if db.title in _ORG_DASHBOARDS_CACHE[org_name]:
            return

        resp = client.update_dashboard(org_id, 0, db.dashboard)
        if resp.status_code == 200:
            dash = resp.json()

            tags = db.dashboard["tags"]
            if not tags:
                logger.error("provision dashboard skipped for empty tags: %s", tags)
                return

            # 集群仪表盘支持多个集群维度，组件仪表盘只支持一个组件
            db_type, dash_type = None, None
            cluster_types = []
            view = _("集群监控视图")
            for tag in tags:
                # 标签代表的集群/组件类型
                if tag in ClusterType.get_values() or tag in DBType.get_values():
                    cluster_types.append(tag)
                    db_type = tag
                # 标签代表的仪表盘类型
                elif tag in DashboardType.get_values():
                    dash_type, view = tag, DashboardType.get_choice_label(tag)
                # 其他标签默认作为仪表盘名字
                else:
                    view = tag

            update_dashes = []

            # 创建或更新组件监控仪表盘
            if db_type and dash_type == DashboardType.BUSINESS:
                cluster_types = []
                view = f"{db_type}-{view}"
                update_dashes.append({"db_type": db_type, "type": DashboardType.BUSINESS, "view": view})
            elif dash_type == DashboardType.OVERVIEW:
                view = _("业务概览仪表盘")
                update_dashes.append({"db_type": "", "type": DashboardType.OVERVIEW, "view": view})

            # 创建或更新集群监控仪表盘
            for cluster_type in cluster_types:
                update_dashes.append({"cluster_type": cluster_type, "type": DashboardType.CLUSTER, "view": view})

            for info in update_dashes:
                MonitorDash.objects.update_or_create(
                    defaults={
                        "name": db.title,
                        "uid": dash["uid"],
                        "url": dash["url"],
                        "details": db.dashboard,
                    },
                    org_id=DEFAULT_ORG_ID,
                    org_name=DEFAULT_ORG_NAME,
                    **info,
                )

            _ORG_DASHBOARDS_CACHE[org_name][db.title] = resp.json()
            # logger.info("provision dashboard success, %s", resp)
        else:
            logger.info("provision dashboard error, %s", resp.content)

    def _get_org_id(self, org_name):
        resp = client.get_organization_by_name(org_name)
        if resp.status_code == 200:
            _org = resp.json()
            return _org["id"]

        if resp.status_code == 404:
            # 暂时不用org做业务隔离，统一在默认org（id=1）的命名空间下
            # resp = client.create_organization(org_name)
            # _org = resp.json()
            # return _org["orgId"]
            client.update_organization(org_name, DEFAULT_ORG_ID)
            return DEFAULT_ORG_ID

    def _get_org_name_by_org_id(self, org_id: int) -> str:
        """
        根据org_id获取org_name
        """
        if org_id in _ORG_CACHE_REVERSE:
            return _ORG_CACHE_REVERSE[org_id]

        resp = client.get_organization_by_id(org_id)
        if resp.status_code != 200:
            logger.error(
                f"_get_org_name_by_org_id error, "
                f"org_id: {org_id} status_code: {resp.status_code}, content: {resp.content}"
            )
            raise Http404

        _org = resp.json()
        _ORG_CACHE_REVERSE[org_id] = _org["name"]
        return _org["name"]

    def get_request_headers(self, request):
        headers = {
            "Content-Type": request.META.get("CONTENT_TYPE", "text/html"),
            "X-WEBAUTH-USER": request.user.username,
        }

        org_id = _ORG_CACHE.get(request.org_name)
        if org_id:
            headers["X-Grafana-Org-Id"] = str(org_id)
        return headers

    def get_request_url(self, request):
        """获取后端的grafana url"""
        return grafana_settings.HOST + request.path

    def get_org_name(self, request, *args, **kwargs) -> str:
        """
        获取org_name，取值优先级如下:
        1. GET请求参数中的orgName
        2. 请求头中的x-grafana-org-id
        3. GET请求参数中的org_id
        """
        org_name = request.GET.get("orgName")
        if org_name:
            return org_name

        org_id = request.META.get("HTTP_X_GRAFANA_ORG_ID") or request.GET.get("orgId")
        if not org_id:
            logger.error("get_org_name fail, org_id not exists")
            raise Http404
        elif not str(org_id).isdigit():
            logger.error(f"get_org_name fail, org_id({org_id}) must be digit")
            raise Http404

        org_name = self._get_org_name_by_org_id(int(org_id))
        return org_name

    def _created_proxy_response(self, request):
        url = self.get_request_url(request)
        headers = self.get_request_headers(request)

        query_dict = request.GET.copy()
        query_dict.pop("orgId", None)
        query_dict.pop("orgName", None)

        # 需主动转换 QueryDict 为 dict, 否则对多个值的query只会获取一个值
        params = dict(query_dict)

        # 鉴权
        self._auth(request)

        try:
            proxy_response = rpool.request(
                request.method,
                url,
                params=params,
                headers=headers,
                data=request.body,
                stream=True,
                hooks={"response": requests_curl_log},
            )
        except Exception as error:
            logger.exception(error)
            raise

        return proxy_response

    def get_django_response(self, proxy_response):
        """"""
        content_type = proxy_response.headers.get("Content-Type", "")

        content = self.update_response(proxy_response, proxy_response.content)

        response = HttpResponse(content, status=proxy_response.status_code, content_type=content_type)
        for header in CACHE_HEADERS:
            value = proxy_response.headers.get(header)
            if value:
                response[header] = value

        return response

    def update_response(self, response, content):
        # 管理员跳过代码注入
        skip_code_injection = self.request.user.is_superuser and "develop" in self.request.GET

        # 注入控制代码
        if "text/html" in response.headers.get("Content-Type", "") and not skip_code_injection:
            content = smart_str(content)
            for tag, code in grafana_settings.CODE_INJECTIONS.items():
                content = content.replace(tag, code)

        return content

    @method_decorator(csrf_exempt)
    def dispatch(self, request, *args, **kwargs):
        org_name = self.get_org_name(request, *args, **kwargs)
        request.org_name = org_name

        try:
            self.initial(request, *args, **kwargs)
        except UnauthorizedError:
            _next = request.build_absolute_uri()
            _next_quoted = parse.quote(_next)
            return HttpResponseRedirect(settings.LOGIN_URL + "?c_url=" + _next_quoted)
        except Exception as err:
            logger.exception("initial request error, %s", err)
            raise Http404

        try:
            proxy_response = self._created_proxy_response(request)
        except PermissionError as err:
            logger.warning("proxy request forbidden, %s", err)
            return HttpResponse(status=403)
        except Exception as err:
            logger.exception("proxy request error, %s", err)
            raise Http404

        response = self.get_django_response(proxy_response)
        return response

    @staticmethod
    def __check_iam_permission(request, actions, resources, resource_meta):
        resources = [[resource] for resource in resource_meta.batch_create_instances(resources)]
        result = IAMPermission(actions, resources).has_permission(request, "")
        return result

    def __check_cluster_permission(self, request, cluster_domain):
        cluster = Cluster.objects.get(immute_domain=cluster_domain)
        actions = [ActionEnum.cluster_type_to_action(cluster.cluster_type, action_key="VIEW")]
        resource_meta = ResourceEnum.cluster_type_to_resource_meta(cluster.cluster_type)
        return self.__check_iam_permission(request, actions, [cluster.id], resource_meta)

    def __check_biz_permission(self, request, bk_biz_id):
        actions, resource_meta = [ActionEnum.DB_MANAGE], ResourceEnum.BUSINESS
        return self.__check_iam_permission(request, actions, [bk_biz_id], resource_meta)

    def __check_app_permission(self, request, app):
        app = AppCache.objects.get(db_app_abbr=app)
        return self.__check_biz_permission(request, app.bk_biz_id)

    def __get_k8s_cluster_biz_map(self) -> dict:
        """按请求读取平台集群映射配置，同一请求内多选择器复用同一份配置（每个请求新建视图实例）"""
        cluster_map = getattr(self, "_k8s_cluster_biz_map", None)
        if cluster_map is None:
            cluster_map = (
                SystemSettings.get_setting_value(SystemSettingsEnum.GRAFANA_K8S_CLUSTER_BIZ_MAP.value, default={})
                or {}
            )
            self._k8s_cluster_biz_map = cluster_map
        return cluster_map

    def __check_k8s_cluster_permission(self, request, conditions: QueryConditions) -> bool:
        """
        k8s 集群鉴权：k8s 指标没有 cluster_domain 维度，
        通过 namespace（优先 bk_monitor_namespace，缺失时回退 namespace）末段解析业务，
        再结合 app_kubernetes_io_instance（集群名）定位 DBM 集群。
        平台集群（bkbase 等）由映射配置解析归属业务后走原有业务鉴权。
        """
        # 同时存在时优先取 bk_monitor_namespace，否则取 namespace，两者处理方式一致
        namespaces = conditions.get(K8S_NAMESPACE_KEY) or conditions.get(K8S_NS_KEY, [])

        # 平台集群映射：集群名 + namespace 同时命中映射时，以映射 bk_biz_id 为第一优先级
        # （覆盖数字后缀解析），鉴权仍走下方原有逻辑；未命中则完全沿用原逻辑
        resolved = _resolve_platform_biz_ids(namespaces, conditions, self.__get_k8s_cluster_biz_map())
        if resolved is None:
            bk_biz_ids, mapped_namespaces, mapped_instances = set(), set(), set()
        else:
            bk_biz_ids, mapped_namespaces, mapped_instances = resolved

        for namespace in namespaces:
            # 命中映射的 namespace 以映射 biz 为准，跳过数字后缀解析（无论末段是否数字）
            if namespace in mapped_namespaces:
                continue
            bk_biz_id = namespace.rsplit("-", 1)[-1]
            if not bk_biz_id.isdigit():
                return False
            bk_biz_ids.add(int(bk_biz_id))

        # 已由映射接管归属的实例名不再参与 DBM Cluster 表定位
        cluster_names = set(conditions.get(K8S_INSTANCE_KEY, [])) - mapped_instances
        # 没有集群名时退化为业务鉴权；仅带 bcs_cluster_id 的查询无法确定归属业务，直接拒绝
        if not cluster_names:
            return bool(bk_biz_ids) and all(
                self.__check_biz_permission(request, bk_biz_id) for bk_biz_id in bk_biz_ids
            )

        clusters = Cluster.objects.filter(
            name__in=cluster_names, cluster_type__in=ClusterType.k8s_container_cluster_type_values()
        )
        if bk_biz_ids:
            clusters = clusters.filter(bk_biz_id__in=bk_biz_ids)
        clusters = list(clusters)
        # 每个集群名都必须能定位到集群；同名集群需全部有权限
        if {cluster.name for cluster in clusters} != cluster_names:
            return False

        cluster_type__ids: Dict[str, List[int]] = defaultdict(list)
        for cluster in clusters:
            cluster_type__ids[cluster.cluster_type].append(cluster.id)
        for cluster_type, cluster_ids in cluster_type__ids.items():
            actions = [ActionEnum.cluster_type_to_action(cluster_type, action_key="VIEW")]
            resource_meta = ResourceEnum.cluster_type_to_resource_meta(cluster_type)
            if not self.__check_iam_permission(request, actions, cluster_ids, resource_meta):
                return False
        return True

    def _check_conditions_permission(self, request, conditions: QueryConditions) -> bool:
        # 鉴权优先级：集群 > k8s 集群 > 业务
        if "cluster_domain" in conditions:
            return all(
                self.__check_cluster_permission(request, cluster_domain)
                for cluster_domain in conditions["cluster_domain"]
            )
        if any(key in conditions for key in K8S_AUTH_KEYS):
            return self.__check_k8s_cluster_permission(request, conditions)
        if "app" in conditions:
            return all(self.__check_app_permission(request, app) for app in conditions["app"])
        return True

    @staticmethod
    def _parse_where_conditions(where: List[Dict], field_map: Dict[str, str] = None) -> QueryConditions:
        field_map = field_map or {}
        conditions: QueryConditions = {}
        for match in where:
            if not match.get("value"):
                continue
            values = match["value"] if isinstance(match["value"], list) else [match["value"]]
            key = field_map.get(match["key"], match["key"])
            # 同一维度出现多次时合并取值，避免只校验最后一个
            conditions.setdefault(key, []).extend(str(value) for value in values)
        return conditions

    def _extract_query_conditions(self, request) -> Optional[List[QueryConditions]]:
        """提取查询请求的过滤条件，每个元素对应一个子查询；非查询请求返回 None"""
        url = self.get_request_url(request)
        if url.endswith("/timeseries/time_series/unify_query/"):
            return [
                self._parse_where_conditions(query_config.get("where", []))
                for query_config in json.loads(request.body.decode())["query_configs"]
            ]
        if url.endswith("/timeseries/graph_promql_query/"):
            return extract_conditions_from_promql(json.loads(request.body.decode())["promql"])
        if url.endswith("/timeseries/grafana/query/") or url.endswith("/timeseries/grafana/query_log/"):
            log_field_map = {"cluster_domain": ["domain", "__ext.cluster_domain"], "app": ["__ext.app"]}
            log_field_map = {value: key for key, values in log_field_map.items() for value in values}
            return [self._parse_where_conditions(json.loads(request.body.decode())["where"], log_field_map)]
        return None

    def _auth(self, request):
        conditions_list = self._extract_query_conditions(request)
        if conditions_list is None:
            return True

        # 每个子查询（promql 的每个向量选择器）都需要通过鉴权
        for conditions in conditions_list:
            if not self._check_conditions_permission(request, conditions):
                raise PermissionError


class StaticView(ProxyBaseView):
    """静态资源代理, 不做校验和资源注入"""

    authentication_classes = ()
    permission_classes = ()
    provisioning_classes = ()

    def get_org_name(self, request, *args, **kwargs) -> str:
        return ""


class ProxyView(ProxyBaseView):
    """代理访问"""

    authentication_classes = grafana_settings.AUTHENTICATION_CLASSES
    permission_classes = grafana_settings.PERMISSION_CLASSES
    provisioning_classes = ()


class SwitchOrgView(ProxyBaseView):
    """项目/业务切换"""

    authentication_classes = grafana_settings.AUTHENTICATION_CLASSES
    permission_classes = grafana_settings.PERMISSION_CLASSES
    provisioning_classes = grafana_settings.PROVISIONING_CLASSES

    def get_org_name(self, request, *args, **kwargs):
        org_name = request.GET.get("orgName")
        if not org_name:
            logger.error("get_org_name fail, org_name not exists")
            raise Http404
        return org_name

    def get_request_url(self, request):
        return grafana_settings.HOST + grafana_settings.PREFIX
