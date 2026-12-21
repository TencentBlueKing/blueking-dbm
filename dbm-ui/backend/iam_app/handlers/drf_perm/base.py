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
import itertools
import logging
from collections.abc import Mapping
from typing import Callable, List, Tuple

from bk_audit.constants.log import DEFAULT_EMPTY_VALUE, DEFAULT_SENSITIVITY
from bk_audit.contrib.bk_audit.client import bk_audit_client
from bk_audit.log.exporters import BaseExporter
from bk_audit.log.models import AuditContext, AuditInstance
from django.utils.datastructures import MultiValueDict
from django.utils.translation import gettext as _
from iam import Resource
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied

from backend import env
from backend.iam_app.dataclass.actions import ActionEnum, ActionMeta
from backend.iam_app.dataclass.resources import ResourceEnum, ResourceMeta
from backend.iam_app.handlers.permission import Permission
from backend.utils.string import str2bool

logger = logging.getLogger("root")


def _check_key_id_match(request, key, url_kwargs, params):
    """路由与请求参数中的同名资源 ID 必须一致。"""
    url_value = url_kwargs.get(key)
    if url_value is None or key not in params:
        return

    # Query 和表单允许同名参数重复出现，所有值都必须与路由一致。
    values = params.getlist(key) if isinstance(params, MultiValueDict) else [params[key]]
    for param_value in values:
        if str(param_value) == str(url_value):
            continue
        logger.warning(
            "[key_id_mismatch] user=%s method=%s path=%s key=%s url_value=%s param_value=%s",
            getattr(request.user, "username", ""),
            request.method,
            request.path,
            key,
            url_value,
            param_value,
        )
        raise PermissionDenied(_("请求参数 {key} 与路由参数不一致").format(key=key))


def get_request_key_id(request, key, default=None):
    url_kwargs = request.parser_context["kwargs"]
    params = request.query_params if request.method == "GET" else request.data
    # 请求体可能是 JSON 数组，此时只能从路由参数取值
    if not isinstance(params, Mapping):
        params = {}
    _check_key_id_match(request, key, url_kwargs, params)
    return params.get(key, url_kwargs.get(key, default))


def get_alarm_shield_request_key_id(request, key, default=None):
    """获取告警事件鉴权当前业务id"""
    dimension_config = get_request_key_id(request, "dimension_config", {})
    dimension_conditions = dimension_config.get("dimension_conditions", [])
    appid_value = next(
        (
            int(cond["value"][0])
            for cond in dimension_conditions
            if (cond["key"] == "appid" or cond["key"] == "tags.appid")
            and isinstance(cond["value"], list)
            and len(cond["value"]) > 0
        ),
        None,
    )
    return appid_value or request.parser_context["kwargs"].get(key, default)


class CommonInstance(object):
    def __init__(self, data):
        self.instance_id = data.get("id", DEFAULT_EMPTY_VALUE)
        self.instance_name = data.get("name", DEFAULT_EMPTY_VALUE)
        self.instance_sensitivity = data.get("sensitivity", DEFAULT_SENSITIVITY)
        self.instance_origin_data = data.get("origin_data", DEFAULT_EMPTY_VALUE)
        self.instance_data = data

    @property
    def instance(self):
        return AuditInstance(self)


class ConsoleExporter(BaseExporter):
    is_delay = False

    def export(self, events):
        for event in events:
            print(event.to_json_str())


bk_audit_client.add_exporter(ConsoleExporter())


class RejectPermission(permissions.BasePermission):
    """
    永假的权限，用于屏蔽那些拒绝访问的接口
    """

    def has_permission(self, request, view):
        return request.user.is_superuser

    def has_object_permission(self, request, view, obj):
        return request.user.is_superuser


class IAMPermission(permissions.BasePermission):
    """
    作为drf-iam鉴权的基类
    """

    resource_type = None

    def __init__(self, actions: List[ActionMeta], resources: List[List[Resource]] = None) -> None:
        self.actions = actions
        self.resources = resources or []

    def add_audit_event(self, request):
        """对于操作请求进行审计"""
        context = AuditContext(request=request)

        # 查询类请求（简单定义为所有 GET 请求）不审计
        if request.method == "GET":
            return

        # 审计操作类请求
        if hasattr(request, "data"):
            extend_data = request.data
        else:
            extend_data = {}
        for action in self.actions:
            if not self.resources:
                bk_audit_client.add_event(action=action, audit_context=context, extend_data=extend_data)
                continue
            # 打散资源，平铺成资源列表
            resources_list = list(itertools.chain(*self.resources))
            for resource in resources_list:
                try:
                    bk_audit_client.add_event(
                        action=action,
                        resource_type=self.resource_type() if self.resource_type else resource,
                        audit_context=context,
                        instance=CommonInstance(resource.attribute),
                        extend_data=extend_data,
                    )
                except TypeError as e:
                    logger.error("bk audit add event error...%s", e)

    def has_permission(self, request, view):
        iam = Permission(request=request)

        # 如果没有动作请求，则跳过鉴权
        if not self.actions:
            return True

        # 如果是超级用户或忽略鉴权，则跳过鉴权
        if request.user.is_superuser or env.BK_IAM_SKIP:
            self.add_audit_event(request)
            return True

        for action in self.actions:
            # 单个资源/无资源走is_allowed校验，否则走batch_is_allowed
            if len(self.resources) <= 1:
                resources = self.resources[0] if self.resources else []
                iam.is_allowed(action=action, resources=resources, is_raise_exception=True)
            else:
                iam.batch_is_allowed(actions=[action], resources_list=self.resources, is_raise_exception=True)

        self.add_audit_event(request)
        return True

    def has_object_permission(self, request, view, obj):
        """
        这个方法由子类各自去实现, 通常是子类构造出resource
        """

        return self.has_permission(request, view)


class ResourceActionPermission(IAMPermission):
    """
    关联单个类型资源(兼容无资源)动作的权限检查
    """

    def __init__(
        self, actions: List[ActionMeta], resource_meta: ResourceMeta = None, instance_ids_getter: Callable = None
    ):
        self.resource_meta = resource_meta
        self.instance_ids_getter = instance_ids_getter
        super(ResourceActionPermission, self).__init__(actions)

    def get_key_id(self, request, view, key, many=False):
        if getattr(self, key, None):
            key_id = getattr(self, key)
        else:
            request_key_id = get_request_key_id(request, key)
            key_id = view.kwargs.get(key) or request_key_id

        if many:
            key_id = [key_id] if key_id else []

        return key_id

    def get_instance_ids(self, request, view):
        lookup_url_kwarg = view.lookup_url_kwarg or view.lookup_field or self.resource_meta.lookup_field

        if self.instance_ids_getter is None:
            # Perform the lookup filtering.
            assert lookup_url_kwarg in view.kwargs, (
                "Expected view %s to be called with a URL keyword argument "
                'named "%s". Fix your URL conf, or set the `.lookup_field` '
                "attribute on the view correctly." % (self.__class__.__name__, lookup_url_kwarg)
            )
            instance_ids = [view.kwargs[lookup_url_kwarg]]
        else:
            instance_ids = self.instance_ids_getter(request, view)

        return instance_ids

    def has_permission(self, request, view):
        # 如果提前定义好资源类型/资源获取方式，才进行资源id创建
        # instance_ids_getter可能会决定action和resource meta
        if self.resource_meta or self.instance_ids_getter:
            instance_ids = self.get_instance_ids(request, view)
            # 如果无动作，则无需鉴权
            if not self.actions:
                return True
            # 关联了资源却取不到资源实例，理论上不应该发生，但是先记录日志
            if self.resource_meta and not instance_ids:
                if not request.user.is_superuser:
                    logger.warning(
                        "[empty_resource_instance] user=%s method=%s path=%s view=%s action=%s "
                        "iam_actions=%s resource=%s",
                        getattr(request.user, "username", ""),
                        request.method,
                        request.path,
                        view.__class__.__name__,
                        getattr(view, "action", ""),
                        [action.id for action in self.actions],
                        self.resource_meta.id,
                    )
                return True
            # 如果有资源定义，才进行资源创建
            if self.resource_meta:
                resources = [[resource] for resource in self.resource_meta.batch_create_instances(instance_ids)]
                self.resources = resources

        return super(ResourceActionPermission, self).has_permission(request, view)

    def has_object_permission(self, request, view, obj):
        """has_permission在实现上已经包含了对象鉴权"""
        return True


class MoreResourceActionPermission(IAMPermission):
    """
    关联多个其他资源动作的权限检查
    """

    def __init__(
        self,
        actions: List[ActionMeta],
        resource_metes: List[ResourceMeta],
        instance_ids_getters: Callable = None,
    ):
        self.resource_metes = resource_metes
        self.instance_ids_getters = instance_ids_getters
        super().__init__(actions)

    def has_permission(self, request, view):
        # 先获取资源实例ID，结构为[(a1, b1, c1), (a2, b2, c2), ....]
        # 注：这里资源元组中个体顺序和动作定义的关联资源顺序一致
        resources_map_list = self.instance_ids_getters(request, view)
        # 根据类型和resource id创建资源实例
        more_resource_list = [
            [
                resource_meta.create_instance(resources[index])
                for index, resource_meta in enumerate(self.resource_metes)
            ]
            for resources in resources_map_list
        ]
        self.resources = more_resource_list

        # 如果无动作，则无需鉴权
        if not self.actions:
            return True
        # 关联了资源却取不到资源实例，理论上不应该发生，但是先记录日志
        if not self.resources:
            if self.resource_metes and not request.user.is_superuser:
                logger.warning(
                    "[empty_resource_instance] user=%s method=%s path=%s view=%s action=%s "
                    "iam_actions=%s resource=%s",
                    getattr(request.user, "username", ""),
                    request.method,
                    request.path,
                    view.__class__.__name__,
                    getattr(view, "action", ""),
                    [action.id for action in self.actions],
                    [resource_meta.id for resource_meta in self.resource_metes],
                )
            return True

        return super().has_permission(request, view)

    def has_object_permission(self, request, view, obj):
        """has_permission在实现上已经包含了对象鉴权"""
        return True


class DBManagePermission(ResourceActionPermission):
    """
    业务相关动作的鉴权
    """

    def __init__(
        self, actions: List[ActionMeta] = None, resource_meta: ResourceMeta = None, bk_biz_id: int = None
    ) -> None:
        self.bk_biz_id = bk_biz_id
        self.actions = actions or [ActionEnum.DB_MANAGE]
        self.resource_meta = resource_meta or ResourceEnum.BUSINESS
        super().__init__(self.actions, self.resource_meta, instance_ids_getter=self.instance_biz_id_getter)

    def instance_biz_id_getter(self, request, view):
        return self.get_key_id(request, view, self.resource_meta.lookup_field, many=True)

    def has_permission(self, request, view):
        return super().has_permission(request, view)


class BizOrGlobalResourceActionPermission(ResourceActionPermission):
    global_action = biz_action = None

    def __init__(self, actions: List[ActionMeta] = None, resource_meta: ResourceMeta = None):
        super().__init__(actions, resource_meta, self.instance_ids_getter)

    def instance_ids_getter(self, request, view):
        platform = str2bool(get_request_key_id(request, key="platform", default=False))
        bk_biz_id = int(get_request_key_id(request, key="bk_biz_id", default=0))

        # 非平台查询，有业务ID过滤巡检，则用业务鉴权
        if not platform and bk_biz_id:
            self.actions = [self.biz_action]
            self.resource_meta = ResourceEnum.BUSINESS
            return [bk_biz_id]

        # 其他情况则是查看全局，则用平台管理鉴权
        self.actions = [self.global_action]
        self.resource_meta = None
        return []


def build_biz_dbtype_pair(biz_ids: List, db_types: List) -> List[Tuple]:
    """
    构造(业务, DB类型)鉴权资源对

    一条(业务, DB类型)在 IAM 中是一个整体资源（V4 会合成为单个 biz_dbtype 实例），因此一次只校验一组：
    - 去重后只剩一个业务且一个DB类型：正常构造
    - 出现多个业务或多个DB类型：说明请求跨业务/跨组件，直接拒绝。
      前端固定在「单个业务 + 单个组件」下操作，跨业务只可能来自伪造参数；
      若只取其中一组校验，就会出现「校验了A业务却删除了B业务策略」的越权
    """
    biz_ids = list(dict.fromkeys([biz_id for biz_id in (biz_ids or []) if biz_id not in (None, "")]))
    db_types = list(dict.fromkeys([db_type for db_type in (db_types or []) if db_type not in (None, "")]))
    if not biz_ids or not db_types:
        return []

    if len(biz_ids) > 1 or len(db_types) > 1:
        raise PermissionDenied(_("不支持跨业务或跨DB类型的批量操作"))

    return [(biz_ids[0], db_types[0])]


class BizDBTypeResourceActionPermission(MoreResourceActionPermission):
    """
    关联业务-集群类型资源动作的鉴权
    """

    def __init__(self, actions: List[ActionMeta], instance_biz_getter: Callable, instance_dbtype_getter: Callable):

        resource_metes = [ResourceEnum.BUSINESS, ResourceEnum.DBTYPE]
        instance_ids_getters = lambda request, view: build_biz_dbtype_pair(  # noqa
            instance_biz_getter(request, view), instance_dbtype_getter(request, view)
        )
        super().__init__(actions, resource_metes, instance_ids_getters)


class IsAuthenticatedPermission(permissions.BasePermission):
    """
    用户认证
    """

    def has_authenticated_permission(self, request, view):
        return permissions.IsAuthenticated().has_permission(request, view)

    def has_permission(self, request, view):
        return permissions.IsAuthenticated().has_permission(request, view)
