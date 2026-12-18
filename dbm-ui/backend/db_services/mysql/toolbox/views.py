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

import logging
import traceback

from django.http import HttpResponse
from django.utils.translation import gettext_lazy as _
from rest_framework.decorators import action
from rest_framework.renderers import BaseRenderer
from rest_framework.response import Response

from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.db_meta.enums import ClusterEntryRole, ClusterEntryType, InstanceInnerRole
from backend.db_meta.models import Cluster, ClusterEntry
from backend.db_services.mysql.toolbox.handlers import ToolboxHandler
from backend.db_services.mysql.toolbox.serializers import GetSpiderVersionModulesSerializer  # 新增
from backend.db_services.mysql.toolbox.serializers import (
    ChangeClusterSpecSerializer,
    GetStorageVersionModulesSerializer,
    MysqlDiskSpace,
    QueryPkgListByCompareVersionSerializer,
    QuerySpiderPkgListByCompareVersionSerializer,
    TdbctlUpgradeProgressSerializer,
    TdbctlUpgradeRecordsSerializer,
    TdbctlUpgradeSerializer,
    TendbhaAddSlaveDomainSerializer,
    TendbhaTransferToOtherBizSerializer,
)
from backend.db_services.mysql.toolbox.storage_upgrade_tool import get_storage_version_modules_api
from backend.db_services.mysql.toolbox.tdbctl_upgrade_handler import TdbctlUpgradeHandler
from backend.db_services.mysql.toolbox.tdbctl_upgrade_scheduler import TdbctlUpgradeScheduler
from backend.db_services.mysql.toolbox.upgrade_tool import get_spider_version_modules_api
from backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz import format_transfer_plan_text
from backend.flow.engine.bamboo.scene.mysql.mysql_data_merge_disk_space import mysql_data_merge_disk_space
from backend.flow.utils.dns_manage import DnsManage
from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, ResourceActionPermission
from backend.iam_app.handlers.drf_perm.cluster import ClusterDetailPermission, ClusterEditPermission
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket

logger = logging.getLogger("root")


SWAGGER_TAG = "db_services/mysql/toolbox"


class ToolboxViewSet(viewsets.SystemViewSet):
    """工具箱视图集

    Args:
        viewsets (_type_): _description_

    Returns:
        _type_: _description_
    """

    def get_action_permission_map(self):
        return {
            ("change_cluster_spec",): [ClusterEditPermission()],
            (
                "query_higher_version_pkg_list",
                "query_spider_higher_version_pkg_list",
                "get_spider_version_modules",
                "get_storage_version_modules",
            ): [ClusterDetailPermission()],
        }

    def get_default_permission_class(self):
        return [DBManagePermission()]

    # This method is deprecated, use `query_higher_version_pkg_list` instead
    @common_swagger_auto_schema(
        operation_summary=_("查询 MySQL 可以用的升级包"),
        request_body=QueryPkgListByCompareVersionSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=QueryPkgListByCompareVersionSerializer)
    def query_higher_version_pkg_list(self, request, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        cluster_id, higher_major_version, higher_all_version = (
            data["cluster_id"],
            data["higher_major_version"],
            data["higher_all_version"],
        )
        return Response(
            ToolboxHandler().query_higher_version_pkg_list(cluster_id, higher_major_version, higher_all_version)
        )

    # This method is deprecated, use `query_spider_higher_version_pkg_list` instead
    @common_swagger_auto_schema(
        operation_summary=_("查询 Spider 可以用的升级包"),
        request_body=QuerySpiderPkgListByCompareVersionSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=QuerySpiderPkgListByCompareVersionSerializer)
    def query_spider_higher_version_pkg_list(self, request, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        cluster_id, higher_major_version, higher_sub_version = (
            data["cluster_id"],
            data["higher_major_version"],
            data["higher_sub_version"],
        )
        return Response(
            ToolboxHandler().query_higher_spider_ver_pkgs(cluster_id, higher_major_version, higher_sub_version)
        )

    @common_swagger_auto_schema(
        operation_summary=_("更改集群规格"),
        request_body=ChangeClusterSpecSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=ChangeClusterSpecSerializer)
    def change_cluster_spec(self, request, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        cluster_id = data["cluster_id"]
        cluster_type = data["cluster_type"]
        spec_id = data["spec_id"]
        machine_type = data["machine_type"]

        result = ToolboxHandler().change_cluster_spec(cluster_id, cluster_type, spec_id, machine_type)
        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("获取spider版本模块列表"),
        request_body=GetSpiderVersionModulesSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=GetSpiderVersionModulesSerializer)
    def get_spider_version_modules(self, request, **kwargs):
        """
        统一的API接口：获取spider版本模块列表
        通过 higher_major_version 和 higher_sub_version 参数来控制查找策略
        """
        data = self.params_validate(self.get_serializer_class())
        cluster_id = data["cluster_id"]
        higher_major_version = data["higher_major_version"]
        higher_sub_version = data["higher_sub_version"]

        # 从请求中获取业务ID，如果没有则从URL参数中获取
        bk_biz_id = getattr(request, "bk_biz_id", None)
        if not bk_biz_id:
            # 如果从请求中无法获取，可以从集群信息中获取
            from backend.db_meta.models import Cluster

            try:
                cluster = Cluster.objects.get(id=cluster_id)
                bk_biz_id = cluster.bk_biz_id
            except Cluster.DoesNotExist:
                return Response(
                    {
                        "code": 1,
                        "result": False,
                        "message": _("集群 %(cluster_id)s 不存在") % {"cluster_id": cluster_id},
                        "data": [],
                    }
                )

        result = get_spider_version_modules_api(
            cluster_id=cluster_id,
            bk_biz_id=bk_biz_id,
            higher_major_version=higher_major_version,
            higher_sub_version=higher_sub_version,
        )

        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("获取存储层版本模块列表"),
        request_body=GetStorageVersionModulesSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=GetStorageVersionModulesSerializer)
    def get_storage_version_modules(self, request, **kwargs):
        """
        统一的API接口：获取存储层版本模块列表
        通过 higher_major_version 和 higher_sub_version 参数来控制查找策略
        """
        data = self.params_validate(self.get_serializer_class())
        cluster_id = data["cluster_id"]
        higher_major_version = data["higher_major_version"]
        higher_sub_version = data["higher_sub_version"]

        logger.info(
            _("API请求获取存储层版本模块 - cluster_id: {}, higher_major_version: {}, higher_sub_version: {}").format(
                cluster_id, higher_major_version, higher_sub_version
            )
        )

        # 根据集群ID获取业务ID
        try:
            cluster = Cluster.objects.get(id=cluster_id)
            bk_biz_id = cluster.bk_biz_id
            logger.info(_("获取到集群 {} 的业务ID: {}").format(cluster_id, bk_biz_id))
        except Cluster.DoesNotExist:
            logger.error(_("集群 {} 不存在").format(cluster_id))
            return Response(
                {
                    "code": 1,
                    "result": False,
                    "message": _("集群 %(cluster_id)s 不存在") % {"cluster_id": cluster_id},
                    "data": [],
                }
            )

        result = get_storage_version_modules_api(
            cluster_id=cluster_id,
            bk_biz_id=bk_biz_id,
            higher_major_version=higher_major_version,
            higher_sub_version=higher_sub_version,
        )

        logger.info(
            _("API响应结果 - code: {}, result: {}, data数量: {}").format(
                result.get("code"), result.get("result"), len(result.get("data", []))
            )
        )

        return Response(result)

    @common_swagger_auto_schema(
        operation_summary=_("待办处理"),
        request_body=MysqlDiskSpace(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=MysqlDiskSpace)
    def mysql_disk_space(self, request, *args, **kwargs):
        """
        评估 MySQL数据融合磁盘空间大小
        """
        validated_data = self.params_validate(self.get_serializer_class())
        check_data = mysql_data_merge_disk_space(
            validated_data["bk_biz_id"], validated_data["migrations"], validated_data["factor"]
        )
        return Response(data=check_data)


class TendbHaSlaveInstanceAddDomainSet(viewsets.SystemViewSet):
    """
    给从库添加域名
    """

    action_permission_map = {
        # 请求体无 bk_biz_id，DBManagePermission 会 fail-open；写接口按集群资源鉴权
        ("slave_ins_add_domain",): [ClusterEditPermission()],
    }
    default_permission_class = [ClusterEditPermission()]

    @common_swagger_auto_schema(
        operation_summary=_("给从库添加域名"),
        request_body=TendbhaAddSlaveDomainSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TendbhaAddSlaveDomainSerializer)
    def slave_ins_add_domain(self, request, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        cluster_id = data["cluster_id"]
        domain = data["domain_name"]
        slave_ip = data["slave_ip"]
        slave_port = data["slave_port"]
        cluster_obj = Cluster.objects.get(id=cluster_id)
        if ClusterEntry.objects.filter(cluster_entry_type=ClusterEntryType.DNS.value, entry=domain).exists():
            cluster_entry = ClusterEntry.objects.get(cluster_id=cluster_id, entry=domain)
        else:
            cluster_entry = ClusterEntry.objects.create(
                cluster=cluster_obj,
                cluster_entry_type=ClusterEntryType.DNS.value,
                entry=domain,
                role=ClusterEntryRole.SLAVE_ENTRY.value,
            )
        dns_manage = DnsManage(bk_biz_id=cluster_obj.bk_biz_id, bk_cloud_id=cluster_obj.bk_cloud_id)
        slave_ins = cluster_obj.storageinstance_set.filter(
            instance_inner_role=InstanceInnerRole.SLAVE.value, machine__ip=slave_ip, port=slave_port
        )
        cluster_entry.storageinstance_set.add(*slave_ins)
        try:
            dns_manage.create_domain(instance_list=["{}#{}".format(slave_ip, str(slave_port))], add_domain_name=domain)
        except Exception as e:
            logger.error(traceback.format_exc())
            return Response({"result": False, "message": _("添加dns记录失败{}".format(e))})
        return Response({"result": True, "message": _("success")})


class PlainTextRenderer(BaseRenderer):
    """纯文本响应渲染器，允许 ?format=text 通过 DRF 内容协商而不触发 404。"""

    media_type = "text/plain"
    format = "text"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data if isinstance(data, (bytes, str)) else str(data)


class TendbhaTransferToOtherBizViewSet(viewsets.SystemViewSet):
    """
    转移 MySQL（TenDBHA / TenDBSingle / TenDBCluster）集群到其他业务
    """

    action_permission_map = {}
    default_permission_class = [DBManagePermission()]
    # 在 ViewSet 类级注册 PlainTextRenderer，确保无论经 Router 还是直接 as_view() 调用，?format=text 都能通过内容协商
    renderer_classes = [*viewsets.SystemViewSet.renderer_classes, PlainTextRenderer]

    @common_swagger_auto_schema(
        operation_summary=_("MySQL 集群跨业务迁移预检计划（只读）"),
        request_body=TendbhaTransferToOtherBizSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TendbhaTransferToOtherBizSerializer)
    def transfer_tendbha_to_other_biz_plan(self, request, **kwargs):
        """只读预检接口：返回分组方案、权限/分区计划、阻断项及可直接提单的 submit_payload（支持 ?format=text / ?output_format=text 纯文本输出）。"""
        serializer = TendbhaTransferToOtherBizSerializer(
            data=request.data, context={"request": request, "is_plan": True}
        )
        serializer.is_valid(raise_exception=True)
        plan = serializer._transfer_plan
        fmt = (
            request.query_params.get("format")
            or request.query_params.get("output_format")
            or serializer.validated_data.get("output_format", "json")
        )
        if fmt == "text":
            return HttpResponse(format_transfer_plan_text(plan), content_type="text/plain; charset=utf-8")
        return Response(plan)

    @common_swagger_auto_schema(
        operation_summary=_("MySQL 集群转移到其他业务"),
        request_body=TendbhaTransferToOtherBizSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TendbhaTransferToOtherBizSerializer)
    def transfer_tendbha_to_other_biz(self, request, **kwargs):
        """校验双业务 DBA 权限与迁移计划后创建 MYSQL_HA_TRANSFER_TO_OTHER_BIZ 单据，返回 ticket_id 及迁移计划摘要。"""
        serializer = TendbhaTransferToOtherBizSerializer(
            data=request.data, context={"request": request, "is_plan": False}
        )
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        plan = serializer._transfer_plan
        logger.info(_("请求数据: {}").format(data))

        ticket = Ticket.create_ticket(
            ticket_type=TicketType.MYSQL_HA_TRANSFER_TO_OTHER_BIZ,
            creator=request.user.username,
            bk_biz_id=data["bk_biz_id"],
            remark=self.transfer_tendbha_to_other_biz.__name__,
            details=data,
        )
        return Response(
            {
                **data,
                "ticket_id": ticket.id,
                "summary": plan["summary"],
                "groups": plan["groups"],
                "priv_clone_plan": plan["priv_clone_plan"],
            }
        )


class TdbctlUpgradeViewSet(viewsets.SystemViewSet):
    """
    TdbCtl 全局升级调度视图集

    提供以下接口：
    - progress: 查询升级进度
    - records: 查询升级记录
    """

    action_permission_map = {}
    default_permission_class = [ResourceActionPermission([ActionEnum.GLOBAL_MANAGE])]

    @common_swagger_auto_schema(
        operation_summary=_("查询 tdbctl 升级进度"),
        request_body=TdbctlUpgradeProgressSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TdbctlUpgradeProgressSerializer)
    def progress(self, request, **kwargs):
        """
        查询 tdbctl 升级进度

        返回：
        - 总集群数
        - 各状态集群数量（待升级、升级中、成功、失败、跳过）
        """
        data = self.params_validate(self.get_serializer_class())
        logger.info(_("查询 tdbctl 升级进度: {}").format(data))

        try:
            scheduler = TdbctlUpgradeScheduler(
                pkg_id=data["pkg_id"],
                bk_biz_ids=data.get("bk_biz_ids"),
            )
            result = scheduler.get_upgrade_progress()
            return Response({"result": True, "data": result})
        except ValueError as e:
            logger.error(_("查询升级进度参数错误: {}").format(str(e)))
            return Response({"result": False, "message": str(e)}, status=400)
        except Exception as e:
            logger.exception(_("查询升级进度异常: {}").format(str(e)))
            return Response(
                {"result": False, "message": _("查询异常: {}").format(str(e))},
                status=500,
            )

    @common_swagger_auto_schema(
        operation_summary=_("查询 tdbctl 升级记录"),
        request_body=TdbctlUpgradeRecordsSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TdbctlUpgradeRecordsSerializer)
    def records(self, request, **kwargs):
        """
        查询 tdbctl 升级记录

        支持按状态、集群ID过滤，支持分页
        """
        data = self.params_validate(self.get_serializer_class())
        logger.info(_("查询 tdbctl 升级记录: {}").format(data))

        try:
            scheduler = TdbctlUpgradeScheduler(
                pkg_id=data["pkg_id"],
                bk_biz_ids=data.get("bk_biz_ids"),
            )
            result = scheduler.get_upgrade_records(
                status=data.get("status"),
                cluster_id=data.get("cluster_id"),
                limit=data.get("limit", 100),
                offset=data.get("offset", 0),
            )
            return Response({"result": True, "data": result})
        except ValueError as e:
            logger.error(_("查询升级记录参数错误: {}").format(str(e)))
            return Response({"result": False, "message": str(e)}, status=400)
        except Exception as e:
            logger.exception(_("查询升级记录异常: {}").format(str(e)))
            return Response(
                {"result": False, "message": _("查询异常: {}").format(str(e))},
                status=500,
            )

    @common_swagger_auto_schema(
        operation_summary=_("同步执行 tdbctl 升级"),
        request_body=TdbctlUpgradeSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TdbctlUpgradeSerializer)
    def upgrade(self, request, **kwargs):
        """
        同步执行 tdbctl 升级

        功能说明：
        1. 验证升级包是否存在
        2. 根据 upgrade_all 确定要升级的集群
        3. 校验并过滤已升级的集群（版本已是最新的跳过）
        4. 同步调用 UpgradeTdbctlFlow
        """
        data = self.params_validate(self.get_serializer_class())

        try:
            handler = TdbctlUpgradeHandler(
                bk_biz_id=data["bk_biz_id"],
                pkg_id=data["pkg_id"],
                operator=request.user.username,
            )
            result = handler.upgrade(
                cluster_ids=data.get("cluster_ids", []),
                upgrade_all=data.get("upgrade_all", False),
            )
            return Response(result)
        except ValueError as e:
            logger.error(_("tdbctl 升级参数错误: {}").format(str(e)))
            return Response({"result": False, "message": str(e)}, status=400)
        except Exception as e:
            logger.exception(_("tdbctl 升级异常: {}").format(str(e)))
            return Response(
                {"result": False, "message": _("升级异常: {}").format(str(e))},
                status=500,
            )

    @common_swagger_auto_schema(
        operation_summary=_("创建 tdbctl 升级单据"),
        request_body=TdbctlUpgradeSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=TdbctlUpgradeSerializer)
    def create_upgrade_ticket(self, request, **kwargs):
        """
        创建 tdbctl 升级单据

        功能说明：
        1. 验证请求参数的有效性
        2. 创建升级单据，待审批后执行
        3. 支持指定集群ID列表或升级业务下所有集群

        返回：
        - 单据ID
        - 单据详情
        """
        data = self.params_validate(self.get_serializer_class())
        logger.info(_("创建 tdbctl 升级单据: {}").format(data))

        try:
            # 验证参数
            TdbctlUpgradeSerializer(data=data).is_valid(raise_exception=True)

            ticket = Ticket.create_ticket(
                ticket_type=TicketType.TENDBCLUSTER_TDBCTL_UPGRADE.value,
                creator=request.user.username,
                bk_biz_id=data["bk_biz_id"],
                remark=str(_("TdbCtl 升级")),
                details=data,
            )

            logger.info(
                _("TdbCtl 升级单据创建成功: ticket_id={}, bk_biz_id={}, pkg_id={}").format(
                    ticket.id, data["bk_biz_id"], data["pkg_id"]
                )
            )

            return Response(
                {
                    "result": True,
                    "message": _("升级单据创建成功"),
                    "data": {
                        "ticket_id": ticket.id,
                        "bk_biz_id": data["bk_biz_id"],
                        "pkg_id": data["pkg_id"],
                        "cluster_ids": data.get("cluster_ids", []),
                        "upgrade_all": data.get("upgrade_all", False),
                    },
                }
            )
        except ValueError as e:
            logger.error(_("创建升级单据参数错误: {}").format(str(e)))
            return Response({"result": False, "message": str(e)}, status=400)
        except Exception as e:
            logger.exception(_("创建升级单据异常: {}").format(str(e)))
            return Response(
                {"result": False, "message": _("创建单据异常: {}").format(str(e))},
                status=500,
            )
