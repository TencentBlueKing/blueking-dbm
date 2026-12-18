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
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from backend.db_meta.models import Cluster
from backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz import (
    build_transfer_plan,
    validate_transfer_dba_permission,
)
from backend.flow.engine.controller.mysql import MySQLController
from backend.flow.engine.controller.spider import SpiderController
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.tendbcluster.base import BaseTendbTicketFlowBuilder
from backend.ticket.constants import FlowRetryType, TicketType


class QuerySpiderPkgListByCompareVersionSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField()
    higher_major_version = serializers.BooleanField(default=False)
    higher_sub_version = serializers.BooleanField(default=False)

    class Meta:
        swagger_schema_fields = {"cluster_id": 123, "higher_major_version": False, "higher_sub_version": False}


class QueryPkgListByCompareVersionSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField()
    higher_major_version = serializers.BooleanField(default=False)
    higher_all_version = serializers.BooleanField(default=False)

    class Meta:
        swagger_schema_fields = {"cluster_id": 123, "higher_major_version": False, "higher_all_version": False}


class TransferGroupItemSerializer(serializers.Serializer):
    """自定义迁移分组项：指定一组集群迁移到目标已有模块（target_module_id）或新建模块（target_module_name）。"""

    cluster_domain_list = serializers.ListField(
        child=serializers.CharField(), allow_empty=False, help_text=_("该分组待迁移的集群域名列表")
    )
    target_module_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, help_text=_("目标业务已有模块ID")
    )
    target_module_name = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, default=None, help_text=_("目标业务新建模块名称")
    )
    target_alias_name = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, default=None, help_text=_("新建模块别名，默认沿用源模块或 game")
    )


class TendbhaTransferToOtherBizSerializer(serializers.Serializer):
    """
    MySQL（TenDBHA / TenDBSingle / TenDBCluster）集群跨业务迁移入参校验器。

    支持 3 种传参模式：
    1. 自动按模块分组：仅传 cluster_domain_list（不传 db_module_id 和 transfer_groups）；
    2. 单一手动模块（兼容老调用）：cluster_domain_list + db_module_id；
    3. 自定义分组：传 transfer_groups 指定每个集群子集的目标模块。
    """

    bk_biz_id = serializers.IntegerField(help_text=_("源业务ID"))
    target_biz_id = serializers.IntegerField(help_text=_("目标业务ID"))
    cluster_domain_list = serializers.ListField(
        child=serializers.CharField(), required=False, allow_null=True, default=None, help_text=_("待迁移集群域名列表")
    )
    db_module_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, help_text=_("目标业务单一模块ID（可选，不传则按源模块自动分组克隆）")
    )
    transfer_groups = serializers.ListField(
        child=TransferGroupItemSerializer(),
        required=False,
        allow_null=True,
        default=None,
        help_text=_("自定义分组映射（与 cluster_domain_list 二选一）"),
    )
    need_clone_priv_rules = serializers.BooleanField(default=False, help_text=_("是否克隆权限规则"))
    clone_priv_users = serializers.JSONField(
        required=False,
        allow_null=True,
        default=None,
        help_text=_("指定克隆的权限账号（list[str] 或按 mysql/tendbcluster 分组的 dict[str, list[str]]，传入后跳过单据扫描）"),
    )
    output_format = serializers.ChoiceField(
        choices=["json", "text"], required=False, default="json", help_text=_("输出格式（仅 plan 接口生效）")
    )

    class Meta:
        swagger_schema_fields = {
            "bk_biz_id": 11,
            "target_biz_id": 123,
            "cluster_domain_list": [],
            "db_module_id": None,
            "transfer_groups": None,
            "need_clone_priv_rules": False,
            "clone_priv_users": None,
        }

    def validate_clone_priv_users(self, value):
        """校验 clone_priv_users 格式：允许 None、字符串列表或按引擎分组的字典。"""
        if value is None:
            return None
        allowed_keys = {"mysql", "tendbha", "tendbsingle", "tendbcluster"}
        if isinstance(value, list):
            if not all(isinstance(u, str) for u in value):
                raise serializers.ValidationError(_("clone_priv_users 列表元素必须为字符串"))
            return value
        if isinstance(value, dict):
            for k, users in value.items():
                if k not in allowed_keys:
                    raise serializers.ValidationError(
                        _("clone_priv_users 的键仅支持: {}").format(", ".join(sorted(allowed_keys)))
                    )
                if not isinstance(users, list) or not all(isinstance(u, str) for u in users):
                    raise serializers.ValidationError(_("clone_priv_users[{}] 必须为字符串列表").format(k))
            return value
        raise serializers.ValidationError(_("clone_priv_users 必须为字符串列表或按引擎分组的字典"))

    def validate(self, attrs):
        """先校验源/目标双业务 DBA 权限，再调用 build_transfer_plan 校验迁移参数（is_plan=True 时保留 blockers 供展示）。"""
        is_plan = bool(self.context.get("is_plan", False))
        request = self.context.get("request")

        # 先做 DBA 鉴权，防止非 DBA 在被 403 拦截前探测集群信息或触发下游重查询
        if request is not None:
            raw_domains = list(attrs.get("cluster_domain_list") or [])
            for grp in attrs.get("transfer_groups") or []:
                raw_domains.extend(grp.get("cluster_domain_list") or [])
            cluster_types = (
                list(
                    Cluster.objects.filter(bk_biz_id=attrs["bk_biz_id"], immute_domain__in=raw_domains).values_list(
                        "cluster_type", flat=True
                    )
                )
                if raw_domains
                else []
            )
            try:
                validate_transfer_dba_permission(
                    user=request.user,
                    bk_biz_id=attrs["bk_biz_id"],
                    target_biz_id=attrs["target_biz_id"],
                    cluster_types=cluster_types,
                )
            except PermissionError as e:
                raise PermissionDenied(str(e))

        try:
            plan = build_transfer_plan(
                bk_biz_id=attrs["bk_biz_id"],
                target_biz_id=attrs["target_biz_id"],
                cluster_domain_list=attrs.get("cluster_domain_list"),
                db_module_id=attrs.get("db_module_id"),
                transfer_groups=attrs.get("transfer_groups"),
                need_clone_priv_rules=attrs.get("need_clone_priv_rules", False),
                clone_priv_users=attrs.get("clone_priv_users"),
                strict=not is_plan,
            )
        except ValueError as e:
            raise serializers.ValidationError(str(e))

        if not is_plan:
            attrs.pop("output_format", None)

        self._transfer_plan = plan
        return attrs


class TendbhaTransferToOtherBizFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.tranfer_biz_scene


@builders.BuilderFactory.register(TicketType.MYSQL_HA_TRANSFER_TO_OTHER_BIZ)
class TendbhaTransferToOtherBizFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TendbhaTransferToOtherBizSerializer
    inner_flow_builder = TendbhaTransferToOtherBizFlowParamBuilder
    inner_flow_name = _("MySQL集群迁移到其他业务")
    retry_type = FlowRetryType.MANUAL_RETRY


class TendbhaAddSlaveDomainSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("集群id"))
    slave_ip = serializers.CharField(help_text=_("slave ip"))
    slave_port = serializers.IntegerField(help_text=_("slave port"))
    domain_name = serializers.CharField(help_text=_("slave domain"))

    class Meta:
        swagger_schema_fields = {
            "bk_biz_id": 11,
            "slave_ip": "1.1.1.1",
            "slave_port": 3306,
            "domain_name": "",
        }


class ChangeClusterSpecSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("集群ID"))
    cluster_type = serializers.ChoiceField(
        choices=["tendbha", "tendbcluster"], help_text=_("集群类型: tendbha 或 tendbcluster")
    )
    spec_id = serializers.IntegerField(help_text=_("规格ID"))
    machine_type = serializers.CharField(help_text=_("机器类型"))


class GetSpiderVersionModulesSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("集群ID"))
    higher_major_version = serializers.BooleanField(default=False, help_text=_("是否查找更高主版本的模块"))
    higher_sub_version = serializers.BooleanField(default=False, help_text=_("是否查找同大版本但子版本更高的模块"))

    class Meta:
        swagger_schema_fields = {
            "cluster_id": 123,
            "cluster_type": "tendbha",
            "spec_id": 456,
            "machine_type": "storage",
            "higher_major_version": False,
            "higher_sub_version": False,
        }


class GetStorageVersionModulesSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("集群ID"))
    higher_major_version = serializers.BooleanField(default=False, help_text=_("是否查找更高主版本的模块"))
    higher_sub_version = serializers.BooleanField(default=False, help_text=_("是否查找同大版本但子版本更高的模块"))

    class Meta:
        swagger_schema_fields = {
            "cluster_id": 96,
            "higher_major_version": True,
            "higher_sub_version": False,
        }


class MysqlDiskSpace(serializers.Serializer):
    """
    mysql 磁盘空间估算
    """

    class DataMigrateInfoSerializer(serializers.Serializer):
        source_cluster = serializers.IntegerField(help_text=_("源集群ID"))
        target_clusters = serializers.ListField(help_text=_("目标集群列表"), child=serializers.IntegerField())
        db_list = serializers.ListField(help_text=_("最终库列表"), child=serializers.CharField())
        data_schema_grant = serializers.CharField(help_text=_("克隆类型"), required=False, default="data,schema")
        clone_db_list = serializers.ListField(help_text=_("克隆库列表"), child=serializers.CharField(), required=False)
        ignore_db_list = serializers.ListField(
            help_text=_("忽略db列表"), child=serializers.CharField(allow_blank=True), required=False
        )

    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"))
    factor = serializers.IntegerField(help_text=_("标识"))
    migrations = serializers.ListSerializer(help_text=_("集群信息"), child=DataMigrateInfoSerializer())


# ============== TdbCtl 升级相关序列化器 ==============


class TdbctlUpgradeScheduleSerializer(serializers.Serializer):
    """TdbCtl 升级调度序列化器"""

    pkg_id = serializers.IntegerField(help_text=_("tdbctl 升级包ID"), required=True)
    bk_biz_ids = serializers.ListField(
        child=serializers.IntegerField(),
        help_text=_("业务ID列表，为空则升级全部业务"),
        required=False,
        default=None,
        allow_null=True,
    )
    batch_size = serializers.IntegerField(
        help_text=_("每批集群数量"),
        required=False,
        default=20,
        min_value=1,
        max_value=100,
    )
    schedule_interval_seconds = serializers.IntegerField(
        help_text=_("每个业务之间的调度间隔（秒）"),
        required=False,
        default=180,
        min_value=0,
        max_value=3600,
    )

    class Meta:
        swagger_schema_fields = {
            "pkg_id": 123,
            "bk_biz_ids": [1, 2, 3],
            "batch_size": 20,
            "schedule_interval_seconds": 180,
        }


class TdbctlUpgradeProgressSerializer(serializers.Serializer):
    """TdbCtl 升级进度查询序列化器"""

    pkg_id = serializers.IntegerField(help_text=_("tdbctl 升级包ID"), required=True)
    bk_biz_ids = serializers.ListField(
        child=serializers.IntegerField(),
        help_text=_("业务ID列表，为空则查询全部业务"),
        required=False,
        default=None,
        allow_null=True,
    )

    class Meta:
        swagger_schema_fields = {
            "pkg_id": 123,
            "bk_biz_ids": [1, 2, 3],
        }


class TdbctlUpgradeRecordsSerializer(serializers.Serializer):
    """TdbCtl 升级记录查询序列化器"""

    pkg_id = serializers.IntegerField(help_text=_("tdbctl 升级包ID"), required=True)
    bk_biz_ids = serializers.ListField(
        child=serializers.IntegerField(),
        help_text=_("业务ID列表，为空则查询全部业务"),
        required=False,
        default=None,
        allow_null=True,
    )
    status = serializers.CharField(help_text=_("状态过滤"), required=False, allow_blank=True, allow_null=True)
    cluster_id = serializers.IntegerField(help_text=_("集群ID过滤"), required=False, allow_null=True)
    limit = serializers.IntegerField(help_text=_("返回记录数"), required=False, default=100, min_value=1, max_value=500)
    offset = serializers.IntegerField(help_text=_("偏移量"), required=False, default=0, min_value=0)

    class Meta:
        swagger_schema_fields = {
            "pkg_id": 123,
            "bk_biz_ids": [1, 2, 3],
            "status": "success",
            "cluster_id": 456,
            "limit": 100,
            "offset": 0,
        }


class TdbctlUpgradeSerializer(serializers.Serializer):
    """TdbCtl 同步升级序列化器"""

    bk_biz_id = serializers.IntegerField(help_text=_("业务ID"), required=True)
    cluster_ids = serializers.ListField(
        child=serializers.IntegerField(),
        help_text=_("集群ID列表"),
        required=False,
        default=list,
        allow_empty=True,
    )
    pkg_id = serializers.IntegerField(help_text=_("tdbctl 升级包ID"), required=True)
    upgrade_all = serializers.BooleanField(
        help_text=_("是否升级业务下所有 spider 集群"),
        required=False,
        default=False,
    )

    class Meta:
        swagger_schema_fields = {
            "bk_biz_id": 100,
            "cluster_ids": [1, 2, 3],
            "pkg_id": 123,
            "upgrade_all": False,
        }

    def validate(self, attrs):
        """
        校验是否存在需要升级的集群

        校验逻辑：
        1. 校验参数：cluster_ids 和 upgrade_all 至少提供一个
        2. 查询待升级的集群
        3. 过滤出真正需要升级的集群（排除版本已是最新的）
        4. 如果没有需要升级的集群，抛出 ValidationError
        """
        from backend.db_services.mysql.toolbox.tdbctl_upgrade_handler import TdbctlUpgradeHandler

        bk_biz_id = attrs.get("bk_biz_id")
        cluster_ids = attrs.get("cluster_ids", [])
        pkg_id = attrs.get("pkg_id")
        upgrade_all = attrs.get("upgrade_all", False)

        # 1. 校验参数：cluster_ids 和 upgrade_all 至少提供一个
        if not upgrade_all and not cluster_ids:
            raise serializers.ValidationError(_("cluster_ids 和 upgrade_all 至少提供一个"))

        # 2. 使用 TdbctlUpgradeHandler 校验集群
        try:
            handler = TdbctlUpgradeHandler(
                bk_biz_id=bk_biz_id,
                pkg_id=pkg_id,
                operator="validator",  # 校验阶段使用占位符
            )

            # 3. 获取待升级的集群列表
            clusters = handler.get_clusters_to_upgrade(cluster_ids=cluster_ids, upgrade_all=upgrade_all)

            if not clusters:
                raise serializers.ValidationError(_("没有找到需要升级的 spider 集群"))

            # 4. 过滤出真正需要升级的集群
            filter_result = handler.filter_clusters_need_upgrade(clusters)
            upgraded_clusters = filter_result["upgraded_clusters"]
            skipped_clusters = filter_result["skipped_clusters"]

            if not upgraded_clusters:
                # 构建详细的错误消息
                skipped_info = ", ".join(
                    [
                        "{}({})".format(item["cluster_domain"], item["reason"])
                        for item in skipped_clusters[:5]  # 最多显示5个
                    ]
                )
                if len(skipped_clusters) > 5:
                    skipped_info += _("等 {} 个集群").format(len(skipped_clusters))

                raise serializers.ValidationError(_("所有集群版本已是最新或无法升级，无需升级。跳过的集群: {}").format(skipped_info))

        except ValueError as e:
            # TdbctlUpgradeHandler 抛出的参数错误
            raise serializers.ValidationError(str(e))
        except Exception as e:
            # 其他异常
            raise serializers.ValidationError(_("校验集群时发生错误: {}").format(str(e)))

        return attrs


class TdbctlUpgradeFlowParamBuilder(builders.FlowParamBuilder):
    controller = SpiderController.tendbcluster_tdbctl_upgrade

    def format_ticket_data(self):
        """
        格式化单据数据，将单据参数转换为 Flow 期望的格式

        单据参数格式：
        {
            "bk_biz_id": 100,
            "cluster_ids": [1, 2, 3],
            "pkg_id": 123,
            "upgrade_all": False
        }

        Flow 期望格式：
        {
            "bk_biz_id": 100,
            "bk_cloud_id": 0,
            "uid": "admin",
            "update_all": False,
            "infos": [
                {"cluster_id": 1, "pkg_id": 123},
                {"cluster_id": 2, "pkg_id": 123},
                {"cluster_id": 3, "pkg_id": 123}
            ]
        }

        upgrade_all=True 时 update_all=True，infos 只有 [{"pkg_id": 123}]，集群由流程查询。
        """
        from backend.db_meta.models import Cluster

        # upgrade_all 只在单据边界翻译一次，流程内只认 update_all
        cluster_ids = self.ticket_data.pop("cluster_ids", [])
        pkg_id = self.ticket_data.get("pkg_id")
        update_all = bool(self.ticket_data.pop("upgrade_all", False))
        self.ticket_data["update_all"] = update_all

        if update_all:
            # 全量升级只传统一 pkg_id，集群列表由流程内查询
            self.ticket_data["infos"] = [{"pkg_id": pkg_id}]
            self.ticket_data["bk_cloud_id"] = 0
            return

        # 指定集群升级，构建 infos 列表
        self.ticket_data["infos"] = [{"cluster_id": cluster_id, "pkg_id": pkg_id} for cluster_id in cluster_ids]

        # 从第一个集群获取 bk_cloud_id（同一业务下的 spider 集群通常在同一云区域）
        if cluster_ids:
            first_cluster = Cluster.objects.filter(id=cluster_ids[0]).first()
            if first_cluster:
                self.ticket_data["bk_cloud_id"] = first_cluster.bk_cloud_id
            else:
                self.ticket_data["bk_cloud_id"] = 0
        else:
            self.ticket_data["bk_cloud_id"] = 0


@builders.BuilderFactory.register(TicketType.TENDBCLUSTER_TDBCTL_UPGRADE, iam=ActionEnum.TENDBCLUSTER_MANAGE)
class TdbctlUpgradeFlowBuilder(BaseTendbTicketFlowBuilder):
    serializer = TdbctlUpgradeSerializer
    inner_flow_builder = TdbctlUpgradeFlowParamBuilder
    inner_flow_name = _("TdbCtl 升级")
    retry_type = FlowRetryType.MANUAL_RETRY
