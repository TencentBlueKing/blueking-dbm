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

from django.utils.translation import gettext as gettext_runtime
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend import env
from backend.db_meta.enums import ClusterType, TenDBClusterSpiderRole
from backend.db_meta.enums.spec import SpecClusterType, SpecMachineType
from backend.db_meta.models import Cluster, Machine, MysqlDtsCluster, Spec
from backend.db_meta.models.mysql_dts import MysqlDtsInfo
from backend.db_services.dbbase.constants import IP_PORT_DIVIDER
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.db_services.mysql.remote_service.handlers import RemoteServiceHandler
from backend.db_services.mysql.remote_service.serializers import DBTablePatternField
from backend.flow.engine.controller.mysql import MySQLController
from backend.flow.utils.mysql.dts.constants import (
    DTS_DEFAULT_META_SCHEMA,
    CollationCompatible,
    DtsLifecycleMode,
    FullLoadEngine,
    MigrateTopology,
    get_default_deploy_path,
    validate_dts_cluster_name,
    validate_dts_deploy_path,
)
from backend.flow.utils.mysql.dts.migrate_credentials import parse_dts_migrate_major_version
from backend.flow.utils.mysql.dts.migrate_helper import resolve_destroy_cluster_ids, resolve_source_endpoint
from backend.flow.utils.mysql.dts.migrate_plan import (
    TICKET_LIFECYCLE_FIELDS,
    build_migrate_plan,
    build_migrate_plans,
    infer_dts_resource_intent,
    infer_rename_migrate_type_from_plan,
    is_real_rename_route,
    patch_deploy_cluster_names_into_details,
    resolve_ticket_destroy_policy,
    resolve_ticket_lifecycle,
)
from backend.flow.utils.mysql.dts.schema_file import is_dts_schema_file_path
from backend.flow.utils.mysql.dts.sync_scope_exist import scope_to_exist_query
from backend.flow.utils.mysql.dts.sync_scope_overlap import landing_object_set, objects_overlap, source_object_set
from backend.flow.utils.mysql.dts.task_name import patch_migrate_task_names_into_details
from backend.iam_app.dataclass.actions import ActionEnum
from backend.ticket import builders
from backend.ticket.builders.common.base import ParamValidateSerializerMixin
from backend.ticket.builders.mysql.base import BaseMySQLTicketFlowBuilder, DBTableField
from backend.ticket.constants import FlowType, TicketType
from backend.ticket.exceptions import TicketResourceApplyException
from backend.ticket.flow_config import FlowNodeDescription
from backend.ticket.models import Flow, Ticket

logger = logging.getLogger("root")


class DtsHostSpecSerializer(serializers.Serializer):
    ip = serializers.CharField(help_text=_("主机IP"))
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    name = serializers.CharField(required=False, allow_blank=True, help_text=_("节点名称"))


class TableRouteSerializer(serializers.Serializer):
    """库表路由（对应 DTS routes / table_migrate_rule）。"""

    source_name = serializers.CharField(required=False, allow_blank=True, help_text=_("源名称（可选）"))
    source_db = DBTablePatternField(required=False, allow_blank=True, help_text=_("源库名"))
    source_db_pattern = DBTablePatternField(required=False, allow_blank=True, help_text=_("源库通配（优先于 source_db）"))
    source_table = DBTablePatternField(required=False, allow_blank=True, help_text=_("源表名"))
    source_table_pattern = DBTablePatternField(required=False, allow_blank=True, help_text=_("源表通配（优先于 source_table）"))
    target_db = serializers.CharField(required=False, allow_blank=True, help_text=_("目标库名（可选）"))
    target_table = serializers.CharField(required=False, allow_blank=True, help_text=_("目标表名（可选）"))


class SyncScopeSerializer(serializers.Serializer):
    db_patterns = serializers.ListField(child=DBTableField(db_field=True), required=False)
    ignore_dbs = serializers.ListField(child=DBTableField(db_field=True), required=False)
    table_patterns = serializers.ListField(child=DBTableField(), required=False)
    ignore_tables = serializers.ListField(child=DBTableField(), required=False)
    table_routes = serializers.ListField(child=TableRouteSerializer(), required=False)
    binlog_filters = serializers.ListField(child=serializers.DictField(), required=False)


class MyloaderSpecSerializer(serializers.Serializer):
    """myloader 全量导入参数（full_load.engine=myloader 时使用）。"""

    backup_id = serializers.CharField(required=False, allow_blank=True, help_text=_("指定备份 ID（可选，默认取最新逻辑全备）"))
    backup_source = serializers.CharField(
        required=False, allow_blank=True, default="remote", help_text=_("备份源: remote | local")
    )
    myloader_path = serializers.CharField(required=False, allow_blank=True, help_text=_("myloader 可执行文件路径（可选）"))
    myloader_dir = serializers.CharField(required=False, allow_blank=True, help_text=_("全备落盘目录（可选，默认由 Flow 下发）"))
    threads = serializers.IntegerField(required=False, default=16, min_value=1, help_text=_("并发线程数"))
    regex = serializers.CharField(required=False, allow_blank=True, help_text=_("库表过滤 regex（可选）"))
    sourcedb = serializers.CharField(required=False, allow_blank=True, help_text=_("--source-db（可选）"))
    tablelist = serializers.CharField(required=False, allow_blank=True, help_text=_("--tables-list（可选）"))
    setnames = serializers.CharField(required=False, allow_blank=True, help_text=_("--set-names（可选）"))
    defaultsfile = serializers.CharField(required=False, allow_blank=True, help_text=_("defaults-file 路径（可选）"))
    extraargs = serializers.CharField(required=False, allow_blank=True, help_text=_("额外参数（可选）"))
    dest_worker_ip = serializers.CharField(required=False, allow_blank=True, help_text=_("全备下发目标 DTS Worker IP（可选）"))
    shard_id = serializers.IntegerField(required=False, allow_null=True, help_text=_("TenDBCluster 分片 ID（可选）"))


def _clean_ticket_backup_locale(value):
    text = "" if value is None else str(value).strip()
    if not text:
        return ""
    if text not in ("master", "slave"):
        raise serializers.ValidationError(gettext_runtime("backup_locale 只能是 master 或 slave"))
    return text


class MigrateSourceSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("源集群ID"))
    sync_scope = SyncScopeSerializer(required=False, help_text=_("库表同步范围"))
    source_instance_id = serializers.IntegerField(required=False, help_text=_("指定源实例 ID（可选）"))
    source_instance_role = serializers.CharField(required=False, allow_blank=True, help_text=_("指定源实例角色（可选）"))
    source_host = serializers.CharField(required=False, allow_blank=True, help_text=_("指定源地址 ip:port（可选）"))
    myloader = MyloaderSpecSerializer(required=False, help_text=_("该源的 myloader 参数（可选）"))


class MigrateTargetSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("目标集群ID"))
    target_spider = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text=_("指定目标 Spider Master 或运维节点地址 ip:port（可选，仅 TenDBCluster 目标有效）"),
    )

    def validate(self, attrs):
        target_spider = (attrs.get("target_spider") or "").strip()
        if not target_spider:
            attrs["target_spider"] = None
            return attrs

        cluster_id = attrs.get("cluster_id")
        cluster = Cluster.objects.filter(id=cluster_id).first()
        if cluster is None:
            raise serializers.ValidationError({"cluster_id": gettext_runtime("集群 {} 不存在").format(cluster_id)})

        if cluster.cluster_type != ClusterType.TenDBCluster.value:
            raise serializers.ValidationError(
                {"target_spider": gettext_runtime("target_spider 仅适用于 TenDBCluster 目标集群")}
            )

        if IP_PORT_DIVIDER not in target_spider:
            raise serializers.ValidationError({"target_spider": gettext_runtime("target_spider 格式必须为 ip:port")})
        ip, port_str = target_spider.split(IP_PORT_DIVIDER, 1)
        ip, port_str = ip.strip(), port_str.strip()
        try:
            port = int(port_str)
        except ValueError as exc:
            raise serializers.ValidationError(
                {"target_spider": gettext_runtime("target_spider 格式必须为 ip:port")}
            ) from exc

        # 允许指定 SPIDER_MASTER 或运维节点（SPIDER_MNT）作为 DTS 数据面入口
        allowed_roles = [TenDBClusterSpiderRole.SPIDER_MASTER, TenDBClusterSpiderRole.SPIDER_MNT]
        is_allowed_spider = cluster.proxyinstance_set.filter(
            machine__ip=ip,
            port=port,
            tendbclusterspiderext__spider_role__in=allowed_roles,
        ).exists()
        if not is_allowed_spider:
            raise serializers.ValidationError(
                {
                    "target_spider": gettext_runtime("{}:{} 不是目标集群 {} 的 SPIDER_MASTER 或运维节点").format(
                        ip, port, cluster.id
                    )
                }
            )

        attrs["target_spider"] = "{}{}{}".format(ip, IP_PORT_DIVIDER, port)
        return attrs


class MigrateOneToOneSerializer(serializers.Serializer):
    source = MigrateSourceSerializer(help_text=_("源集群"))
    target = MigrateTargetSerializer(help_text=_("目标集群"))
    task_name = serializers.CharField(required=False, allow_blank=True, help_text=_("自动生成的迁移任务名"))


class MigrateManyToOneSerializer(serializers.Serializer):
    sources = serializers.ListSerializer(child=MigrateSourceSerializer(), help_text=_("多个源集群"))
    target = MigrateTargetSerializer(help_text=_("目标集群"))


class MigrateOneToManySerializer(serializers.Serializer):
    source = MigrateSourceSerializer(help_text=_("源集群"))
    targets = serializers.ListSerializer(child=MigrateTargetSerializer(), help_text=_("多个目标集群"))


class MigrateSpecSerializer(serializers.Serializer):
    """迁什么：拓扑 + 源/目标。"""

    topology = serializers.ChoiceField(choices=MigrateTopology.get_choices(), help_text=_("迁移拓扑"))
    one_to_one = MigrateOneToOneSerializer(required=False)
    many_to_one = MigrateManyToOneSerializer(required=False)
    one_to_many = MigrateOneToManySerializer(required=False)

    def validate(self, attrs):
        topology = attrs["topology"]
        field_map = {
            MigrateTopology.ONE_TO_ONE.value: "one_to_one",
            MigrateTopology.MANY_TO_ONE.value: "many_to_one",
            MigrateTopology.ONE_TO_MANY.value: "one_to_many",
        }
        field_name = field_map[topology]
        if not attrs.get(field_name):
            raise serializers.ValidationError(gettext_runtime("拓扑 {} 必须填写 migrate.{}").format(topology, field_name))
        return attrs


class DtsPathFieldsMixin:
    """单据 CharField 的 cluster_name / deploy_path 进 Job shell 前先白名单。"""

    def validate_cluster_name(self, value):
        try:
            return validate_dts_cluster_name(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate_deploy_path(self, value):
        try:
            return validate_dts_deploy_path(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))


class DtsDeploySerializer(DtsPathFieldsMixin, serializers.Serializer):
    cluster_name = serializers.CharField(required=False, allow_blank=True, help_text=_("DTS 集群名"))
    bk_cloud_id = serializers.IntegerField(required=False, help_text=_("云区域ID"))
    # 资源池模式(master/worker 由资源申请回填)下可不传，手动录入模式需传
    master_hosts = serializers.ListSerializer(
        child=DtsHostSpecSerializer(), required=False, help_text=_("Master 主机列表（资源池模式无需传入）")
    )
    worker_hosts = serializers.ListSerializer(
        child=DtsHostSpecSerializer(), required=False, help_text=_("Worker 主机列表（资源池模式无需传入）")
    )
    deploy_path = serializers.CharField(required=False, allow_blank=True, help_text=_("部署路径（可选）"))
    master_ha = serializers.BooleanField(default=False, help_text=_("是否 Master HA"))


class DtsResourceBaseSerializer(serializers.Serializer):
    """DTS 集群从哪来（不含整单生命周期）。"""

    mode = serializers.ChoiceField(
        choices=DtsLifecycleMode.get_choices(),
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text=_("可选，默认不传；按 dts_cluster_id / deploy 推断 use_existing | deploy"),
    )
    dts_cluster_id = serializers.IntegerField(required=False, help_text=_("已有 DTS 集群 ID（复用时必填，MysqlDtsCluster.id）"))
    deploy = DtsDeploySerializer(required=False, help_text=_("本单现场部署参数（与 dts_cluster_id 二选一）"))

    def validate(self, attrs):
        try:
            infer_dts_resource_intent(attrs)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))
        return attrs


class DtsResourceSerializer(DtsResourceBaseSerializer):
    """单行 dts_resource：集群来源 + 生命周期。"""

    cleanup_after_migrate = serializers.BooleanField(
        required=False, help_text=_("迁移结束后是否清理 DTS（deploy 默认 true，复用默认 false）")
    )
    recycle_hosts = serializers.BooleanField(required=False, default=True, help_text=_("清理时是否回收主机"))
    destroy_after_migrate = serializers.BooleanField(
        required=False, default=True, help_text=_("迁移成功后是否串联销毁单据（默认 true；复用或本单部署均可）")
    )


class MysqlMigrateRowResourceSerializer(DtsResourceBaseSerializer):
    """多行 infos[].dts_resource：只允许集群来源，生命周期写在单据顶层。"""


class FullLoadSerializer(serializers.Serializer):
    engine = serializers.ChoiceField(
        choices=FullLoadEngine.get_choices(),
        default=FullLoadEngine.BUILTIN.value,
        help_text=_("全量导入引擎: builtin | myloader"),
    )
    myloader = MyloaderSpecSerializer(required=False, help_text=_("engine=myloader 时的参数"))


class TaskSpecSerializer(serializers.Serializer):
    """任务怎么跑。"""

    task_mode = serializers.CharField(required=False, default="all", help_text=_("任务模式: all | full | incremental"))
    full_load = FullLoadSerializer(required=False, help_text=_("全量导入配置"))
    enable_validator = serializers.BooleanField(required=False, default=False, help_text=_("是否开启数据校验"))
    shard_mode = serializers.CharField(required=False, allow_blank=True, default="", help_text=_("分片模式（可选）"))
    on_duplicate = serializers.CharField(required=False, default="error", help_text=_("冲突策略"))
    meta_schema = serializers.CharField(required=False, default=DTS_DEFAULT_META_SCHEMA, help_text=_("DTS 任务元数据库名"))
    collation_compatible = serializers.ChoiceField(
        choices=CollationCompatible.get_choices(),
        required=False,
        default=CollationCompatible.STRICT.value,
        help_text=_("排序集兼容策略: strict(严格，强制指定字符集/排序集) | loose(宽松，不额外指定字符集/排序集)"),
    )
    ignore_checking_items = serializers.ListField(
        child=serializers.CharField(), required=False, default=list, help_text=_("忽略的检查项")
    )
    engine_options = serializers.DictField(
        required=False,
        default=dict,
        help_text=_("引擎透传选项，如 {full_migrate: {}, incr_migrate: {}}"),
    )
    schema_file_path = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        help_text=_("前端编辑后的表结构文件 bkrepo 路径（可选；传入后迁移前在目标端预建表）"),
    )

    def validate_schema_file_path(self, value):
        """schema_file_path 必须指向 mysql/dts_schema/{biz}/ 下的合法 .sql 文件。"""
        if not value:
            return value
        # 建单时子序列化器没有 root.initial_data。业务 ID 以 TicketDetailsSerializer 注入的 context 为准。
        bk_biz_id = self.context.get("bk_biz_id") if self.context else None
        if not bk_biz_id:
            root = getattr(self, "root", None)
            initial_data = getattr(root, "initial_data", None) or {}
            if isinstance(initial_data, dict):
                bk_biz_id = initial_data.get("bk_biz_id") or 0
        bk_biz_id = int(bk_biz_id or 0)
        if not is_dts_schema_file_path(value, bk_biz_id):
            raise serializers.ValidationError(
                _("schema_file_path {} 非法：需指向 mysql/dts_schema/{}/ 目录下的 .sql 文件").format(value, bk_biz_id)
            )
        return value


class DtsResourceSpecRoleSerializer(serializers.Serializer):
    """资源池申请规格（按角色 worker）：spec_id + 数量 + 标签，不依赖城市匹配。

    申请参数透传给资源池（flow_manager.resource.ResourceApplyFlow.fetch_apply_params），
    标签用于从资源池精确匹配目标机器；位置匹配 location_spec 可选，联调按标签匹配时无需填城市。

    master 为管控节点，规格固定 2c4G(后端按 cpu/mem 范围申请)
    """

    spec_id = serializers.IntegerField(help_text=_("规格ID（资源池机型规格，必填）"))
    count = serializers.IntegerField(min_value=1, help_text=_("申请数量（必填）"))
    labels = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        default=list,
        help_text=_("资源标签：从资源池精确匹配目标机器，如 ['dts-pool']（联调按标签匹配时无需传城市）"),
    )
    label_names = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        default=list,
        help_text=_("资源标签名称"),
    )
    location_spec = serializers.DictField(
        required=False,
        default=dict,
        help_text=_("位置匹配参数（可选；联调按标签匹配机器时无需传城市，留空即可）"),
    )


class MysqlMigrateRowSerializer(serializers.Serializer):
    """多行 infos 中的一行：资源来源 + 拓扑；生命周期写在单据顶层。"""

    backup_locale = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        help_text=_("该行从哪台导出，取 master 或 slave。留空沿用整单，都空则默认 slave"),
    )
    dts_resource = MysqlMigrateRowResourceSerializer(help_text=_("DTS 资源（集群来源）"))
    migrate = MigrateSpecSerializer(help_text=_("迁移拓扑与源/目标"))
    task = TaskSpecSerializer(required=False, help_text=_("任务运行参数"))
    resource_spec = serializers.DictField(
        child=DtsResourceSpecRoleSerializer(),
        required=False,
        default=dict,
        help_text=_("行内资源规格（deploy 部署时按角色 master/worker 申请；多行共用一套 deploy 时需一致）"),
    )

    def validate_backup_locale(self, value):
        return _clean_ticket_backup_locale(value)


class MysqlMigrateBaseDetailSerializer(serializers.Serializer):
    """迁移单据分层入参：dts_resource + migrate + task，或多行 infos。"""

    dts_resource = DtsResourceSerializer(required=False, help_text=_("DTS 资源（集群来源与生命周期）"))
    migrate = MigrateSpecSerializer(required=False, help_text=_("迁移拓扑与源/目标"))
    task = TaskSpecSerializer(required=False, help_text=_("任务运行参数"))
    backup_locale = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        help_text=_("整单从哪台导出，取 master 或 slave。复制仍走主库，留空默认 slave"),
    )
    infos = MysqlMigrateRowSerializer(many=True, required=False, help_text=_("多行独立 one_to_one"))
    destroy_after_migrate = serializers.BooleanField(
        required=False,
        help_text=_("迁移成功后是否串联销毁单据（多行 infos 时整单生效，默认 true；单行请写在 dts_resource）"),
    )
    check_non_table_object = serializers.BooleanField(
        required=False,
        default=True,
        help_text=_("是否检查视图、存储过程、函数、触发器和事件是否存在（整单生效，默认 true）。这些对象 DTS 不会迁移，设为 false 则不检查"),
    )
    recycle_hosts = serializers.BooleanField(
        required=False,
        help_text=_("销毁时是否回收主机（多行 infos 时整单生效，默认 true；单行请写在 dts_resource）"),
    )
    cleanup_after_migrate = serializers.BooleanField(
        required=False,
        help_text=_("迁移结束后是否在本流程清理 DTS（多行 infos 时整单生效，默认 false；单行请写在 dts_resource）"),
    )
    nodes = serializers.DictField(
        required=False,
        help_text=_("资源申请主机明细（按角色 master/worker 分组，由资源申请回写；占位结构 {master: [], worker: []}）"),
    )
    specs = serializers.DictField(
        required=False,
        help_text=_("资源申请规格（按角色 master/worker 分组，由资源申请回写；占位结构 {master: [], worker: []}）"),
    )
    clusters = serializers.DictField(
        required=False,
        help_text=_("集群信息"),
    )

    def validate_backup_locale(self, value):
        return _clean_ticket_backup_locale(value)

    def validate(self, attrs):
        # 仅做结构校验：此时尚无 ticket.id，不要求最终 task_name（创单后由 patch 回写）
        # 勿写入 attrs：DtsMigratePlan 不可 JSON 序列化，会污染 Ticket.details
        infos = attrs.get("infos") or []
        try:
            raw_details = _raw_ticket_details(self, attrs)
            _reject_source_level_backup_locale(raw_details)
            if infos:
                if attrs.get("dts_resource") or attrs.get("migrate"):
                    raise serializers.ValidationError(gettext_runtime("有 infos 时不要再传顶层 migrate / dts_resource"))
                _validate_infos_one_to_one(infos)
                _validate_infos_row_lifecycle_forbidden(raw_details)
                _validate_infos_deploy_hosts_unique(infos)
                _trim_infos_row_task_defaults(infos, raw_details, has_top_task=bool(attrs.get("task")))
                attrs.update(resolve_ticket_lifecycle(attrs))
                plans = build_migrate_plans(
                    {**attrs, "bk_biz_id": self.context.get("bk_biz_id", 0)},
                    require_task_name=False,
                )
            else:
                if not attrs.get("migrate"):
                    raise serializers.ValidationError(gettext_runtime("必须提供migrate，或多行 infos"))
                _validate_single_row_top_lifecycle_forbidden(_raw_ticket_details(self, attrs))
                plans = [
                    build_migrate_plan(
                        {**attrs, "bk_biz_id": self.context.get("bk_biz_id", 0)},
                        require_task_name=False,
                    )
                ]
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        self.context["migrate_plans"] = plans
        self.context["migrate_plan"] = plans[0]
        _validate_resolved_source_endpoints(plans)
        for plan in plans:
            _validate_migrate_grant_cluster_versions(plan)
        has_infos = bool(infos)
        _validate_sync_scope_nonempty(plans, has_infos=has_infos)
        _validate_src_ne_dst(plans, has_infos=has_infos)
        if has_infos:
            _validate_infos_object_overlap(plans)
        _validate_source_objects_exist(
            plans,
            bk_biz_id=self.context.get("bk_biz_id", plans[0].bk_biz_id),
            has_infos=has_infos,
        )
        if self.context.get("ticket_type"):
            return ParamValidateSerializerMixin.validated_params(self, attrs)
        return attrs


_DTS_DEPLOY_ROLES = ("master", "worker")

# DTS master 仅作管控节点，规格固定 2c4G，与 worker（数据同步执行节点）解耦，无需前端选择规格
DTS_MASTER_SPEC_NAME = _("DTS_master_2核_4G")
DTS_MASTER_DEFAULT_CPU = {"min": 2, "max": 2}
DTS_MASTER_DEFAULT_MEM = {"min": 4, "max": 4}  # 单位 GB，规格库按 GB 存储
DTS_MASTER_DEFAULT_COUNT = 1
# master 沿用 worker 的匹配参数，保证两者落在同一资源池/地域
_DTS_MASTER_INHERIT_FIELDS = ("labels", "label_names")


def _get_dts_master_spec_id() -> int:
    """获取 DTS master 管控节点规格（2c4G），规格库不存在时自动创建。

    master 只需向资源池表达 cpu/mem 诉求，故按固定规格承载：
    该规格不启用（enable=False），不出现在前端规格列表中，也不影响任何按规格ID申请的单据。
    """
    if env.TEST_DTS_MASTER_SPEC_ID:
        return env.TEST_DTS_MASTER_SPEC_ID

    spec, created = Spec.objects.get_or_create(
        spec_name=DTS_MASTER_SPEC_NAME,
        spec_cluster_type=SpecClusterType.MySQL.value,
        spec_machine_type=SpecMachineType.BACKEND.value,
        defaults={
            "cpu": dict(DTS_MASTER_DEFAULT_CPU),
            "mem": dict(DTS_MASTER_DEFAULT_MEM),
            "device_class": [],
            "storage_spec": [],
            "enable": False,
            "desc": _("DTS 迁移 master 管控节点固定规格（2核4G），由单据自动创建，不参与前端规格选择"),
        },
    )
    if created:
        logger.info(_("已自动创建 DTS master 默认规格: %s(spec_id=%s)") % (DTS_MASTER_SPEC_NAME, spec.spec_id))
    return spec.spec_id


def _ensure_master_resource_spec(details: dict) -> None:
    """补齐行内 master 申请规格：固定 2c4G，规格详情展示即为 2c4G。

    - 申请：spec_id 指向 DTS master 固定规格（2核4G），规格库不存在时自动创建
    - 匹配：labels/label_names 沿用 worker，location_spec 由 _patch_resource_location_spec 统一填充

    master 规格固定，无条件覆盖：提单页的规格列是 dts-worker 规格，前端会将其同时填入
    master/worker，若沿用前端传入值则 master 会按 worker 的规格申请。
    """
    for row in details.get("infos") or []:
        if not ((row or {}).get("dts_resource") or {}).get("deploy"):
            continue
        row.setdefault("resource_spec", {})
        row_resource_spec = row["resource_spec"]
        worker_spec = row_resource_spec.get("worker") or {}
        master_spec = row_resource_spec.get("master")
        if not isinstance(master_spec, dict):
            master_spec = {}
            row_resource_spec["master"] = master_spec
        if not master_spec.get("count"):
            master_spec["count"] = DTS_MASTER_DEFAULT_COUNT
        # 申请与展示统一：spec_id 指向 DTS master 固定规格（2c4G）
        master_spec["spec_id"] = _get_dts_master_spec_id()
        for field in _DTS_MASTER_INHERIT_FIELDS:
            if worker_spec.get(field):
                master_spec[field] = worker_spec[field]


def _patch_resource_location_spec(details: dict) -> None:
    """资源申请地域默认取源集群地域：前端未显式传 city 时，按行以各自源集群地域填充。

    infos 行仅支持 one_to_one 拓扑（_validate_infos_one_to_one 强制），
    资源池部署模式的 resource_spec 也仅存在于 infos 行内，故只解析该结构。
    region 为空或 default（随机）的行不填充，保持按标签匹配的既有行为；
    填充后的 location_spec 随行内 resource_spec 按行透传给资源池
    （flow_manager.resource.fetch_apply_params → Spec.get_group_apply_params）。
    """
    infos = details.get("infos") or []
    if not infos:
        return
    row_cluster_ids = []
    for row in infos:
        source = (((row or {}).get("migrate") or {}).get("one_to_one") or {}).get("source") or {}
        cluster_id = source.get("cluster_id")
        row_cluster_ids.append(int(cluster_id) if cluster_id else 0)
    valid_ids = [cluster_id for cluster_id in row_cluster_ids if cluster_id and cluster_id != "0"]
    region_map: dict = {}
    if valid_ids:
        region_map = dict(Cluster.objects.filter(id__in=valid_ids).values_list("id", "region"))
    for row, cluster_id in zip(infos, row_cluster_ids):
        region = region_map.get(cluster_id) or ""
        if not region or region == "default":
            continue
        for role_spec in ((row or {}).get("resource_spec") or {}).values():
            if not isinstance(role_spec, dict):
                continue
            location_spec = role_spec.get("location_spec")
            if location_spec is None:
                role_spec["location_spec"] = {"city": region}
            elif isinstance(location_spec, dict) and not location_spec.get("city"):
                location_spec["city"] = region


def _validate_resource_pool_deploy(attrs: dict) -> None:
    """校验 deploy 本单部署：master/worker 主机由资源申请回填，不可手动传入。

    生效：存在 deploy（顶层 dts_resource.deploy 或 infos[].dts_resource.deploy）。
    规格/标签按行独立：有 deploy 的行必须提供本行 resource_spec.worker（含 spec_id）；
    master 规格固定 2c4G，由 _ensure_master_resource_spec 补齐，可缺省。
    反向校验：无 deploy 的行（复用已有 DTS 集群）禁止携带 resource_spec，
    否则按行申请的机器无人回填使用，造成资源泄漏。
    """
    infos = attrs.get("infos") or []
    if not infos:
        # 顶层单行结构没有 resource_spec 落点（仅存在于 infos 行内），资源池模式不支持
        if (attrs.get("dts_resource") or {}).get("deploy"):
            raise serializers.ValidationError(gettext_runtime("资源池模式下 deploy 部署必须通过多行 infos 提供行内 resource_spec"))
        return
    for idx, row in enumerate(infos):
        deploy = ((row or {}).get("dts_resource") or {}).get("deploy")
        row_resource_spec = row.get("resource_spec") or {}
        if not deploy:
            # 无 deploy（复用 dts_cluster_id）的行误传 resource_spec：申请的机器会静默占用资源池且无人使用
            if row_resource_spec:
                raise serializers.ValidationError(
                    gettext_runtime("infos[{}] 未提供 dts_resource.deploy，请勿传 resource_spec（申请的机器将无人使用）").format(idx)
                )
            continue
        for role in _DTS_DEPLOY_ROLES:
            if deploy.get(f"{role}_hosts"):
                raise serializers.ValidationError(
                    gettext_runtime("资源池模式下 {} 主机由资源申请回填，请勿在 deploy.{}_hosts 中传入").format(role, role)
                )
            if role == "master":
                # master 规格固定 2c4G，由后端按 cpu/mem 范围申请，可缺省
                continue
            if not row_resource_spec.get(role):
                raise serializers.ValidationError(
                    gettext_runtime("资源池模式下 deploy 部署必须提供 resource_spec.{} 申请规格").format(role)
                )
            # worker 规格同时用于 master 的规格回填展示，必须显式提供
            if not (row_resource_spec[role] or {}).get("spec_id"):
                raise serializers.ValidationError(
                    gettext_runtime("资源池模式下 deploy 部署必须提供 resource_spec.worker.spec_id 申请规格")
                )


_MYSQL_TO_MYSQL_ALLOWED_TYPES = {ClusterType.TenDBHA.value, ClusterType.TenDBSingle.value}


def _source_backup_locale_filled(source) -> bool:
    if not isinstance(source, dict) or "backup_locale" not in source:
        return False
    text = "" if source.get("backup_locale") is None else str(source.get("backup_locale")).strip()
    return bool(text)


def _reject_source_level_backup_locale(details) -> None:
    """backup_locale 只写在单据 details 或 infos 行上。source 上的非空值直接失败。"""
    if not isinstance(details, dict):
        return
    migrates = []
    if isinstance(details.get("migrate"), dict):
        migrates.append(details["migrate"])
    for row in details.get("infos") or []:
        if isinstance(row, dict) and isinstance(row.get("migrate"), dict):
            migrates.append(row["migrate"])
    sources = []
    for migrate in migrates:
        for key in ("one_to_one", "one_to_many"):
            block = migrate.get(key)
            if isinstance(block, dict) and isinstance(block.get("source"), dict):
                sources.append(block["source"])
        many = migrate.get("many_to_one")
        if isinstance(many, dict):
            for source in many.get("sources") or []:
                if isinstance(source, dict):
                    sources.append(source)
    if any(_source_backup_locale_filled(source) for source in sources):
        raise serializers.ValidationError(gettext_runtime("backup_locale 请写在单据 details 或 infos 上，不要写在 source 上"))


def _raw_ticket_details(serializer, attrs) -> dict:
    """取原始 details，用于检查 DRF 会丢弃的行内生命周期字段。

    建单走 TicketDetailsSerializer 时只调 exact.validate(attrs)，实例没有 initial_data，
    需回退 request.data.details；直连 Serializer(data=) 时仍用 initial_data。
    """
    raw = getattr(serializer, "initial_data", None)
    if isinstance(raw, dict):
        return raw
    request = (serializer.context or {}).get("request")
    if request is not None:
        details = (getattr(request, "data", None) or {}).get("details")
        if isinstance(details, dict):
            return details
    return attrs if isinstance(attrs, dict) else {}


def _validate_infos_row_lifecycle_forbidden(initial_data) -> None:
    """拦 infos 行内 / 行内 dts_resource 再写生命周期字段。
    生效：仅 infos[]。合法反例：destroy_after_migrate 等写在单据顶层。
    """
    if not isinstance(initial_data, dict):
        return
    for idx, row in enumerate(initial_data.get("infos") or []):
        if not isinstance(row, dict):
            continue
        leaked = [field for field in TICKET_LIFECYCLE_FIELDS if field in row]
        resource = row.get("dts_resource") or {}
        if isinstance(resource, dict):
            leaked.extend(field for field in TICKET_LIFECYCLE_FIELDS if field in resource)
        if leaked:
            raise serializers.ValidationError(
                gettext_runtime("infos[{}] 的 {} 请写在单据顶层，不要放在行内 dts_resource").format(
                    idx, " / ".join(dict.fromkeys(leaked))
                )
            )


def _validate_single_row_top_lifecycle_forbidden(initial_data) -> None:
    """拦无 infos 时把生命周期写在单据顶层。
    生效：仅单行 migrate。合法反例：字段写在 dts_resource。
    """
    if not isinstance(initial_data, dict):
        return
    if initial_data.get("infos"):
        return
    leaked = [field for field in TICKET_LIFECYCLE_FIELDS if field in initial_data]
    if leaked:
        raise serializers.ValidationError(
            gettext_runtime("无 infos 时 {} 请写在 dts_resource，不要写在单据顶层").format(" / ".join(dict.fromkeys(leaked)))
        )


def _trim_infos_row_task_defaults(infos: list, raw_details: dict, *, has_top_task: bool) -> None:
    """顶层 task 存在时，去掉行内 task 由 DRF 补出的未传默认值，避免反向覆盖顶层配置。"""
    if not has_top_task or not isinstance(raw_details, dict):
        return
    raw_infos = raw_details.get("infos") or []
    for row, raw_row in zip(infos, raw_infos):
        if not isinstance(row, dict) or not isinstance(row.get("task"), dict):
            continue
        raw_task = raw_row.get("task") if isinstance(raw_row, dict) else None
        if isinstance(raw_task, dict):
            row["task"] = {k: v for k, v in row["task"].items() if k in raw_task}


def _validate_infos_one_to_one(infos: list) -> None:
    """拦 infos 行拓扑不是 one_to_one。生效：仅 infos[]。合法反例：每行 topology=one_to_one。"""
    for idx, row in enumerate(infos):
        topology = (row.get("migrate") or {}).get("topology")
        if topology != MigrateTopology.ONE_TO_ONE.value:
            raise serializers.ValidationError(
                gettext_runtime("infos[{}] 仅支持 one_to_one 拓扑，实际为 {}").format(idx, topology)
            )


def _collect_deploy_host_keys(deploy: dict | None) -> list[tuple]:
    if not deploy:
        return []
    keys = []
    for host in list(deploy.get("master_hosts") or []) + list(deploy.get("worker_hosts") or []):
        ip = host.get("ip")
        if not ip:
            continue
        keys.append((ip, int(host.get("bk_cloud_id") or 0)))
    return keys


def _validate_infos_deploy_hosts_unique(infos: list) -> None:
    """拦跨行 deploy 机器交叉。生效：仅 infos[]。合法反例：同行 master/worker 同机；不同行用不同 IP。"""
    seen: dict[tuple, int] = {}
    for idx, row in enumerate(infos):
        deploy = (row.get("dts_resource") or {}).get("deploy")
        for key in set(_collect_deploy_host_keys(deploy)):
            if key in seen and seen[key] != idx:
                raise serializers.ValidationError(
                    gettext_runtime("多行 deploy 机器交叉：{} 同时出现在 infos[{}] 与 infos[{}]").format(key[0], seen[key], idx)
                )
            seen[key] = idx


def _collect_migrate_plan_cluster_ids(migrate_plan) -> set[int]:
    cluster_ids: set[int] = set()
    for task_spec in migrate_plan.task_specs:
        for source in task_spec.sources:
            cluster_ids.add(source.cluster_id)
        cluster_ids.add(task_spec.target_cluster_id)
    return cluster_ids


def _row_label(idx: int, has_infos: bool) -> str:
    return "infos[{}]".format(idx) if has_infos else "migrate"


def _iter_plan_sources(plans):
    for idx, plan in enumerate(plans):
        for spec in plan.task_specs:
            for source in spec.sources:
                yield idx, spec, source


def _validate_resolved_source_endpoints(plans) -> None:
    """提单时解析每个源的导出地址。角色选不到实例就失败，不等到 Flow。"""
    cluster_ids = {source.cluster_id for unused_idx, unused_spec, source in _iter_plan_sources(plans)}
    clusters = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=cluster_ids)}
    for unused_idx, spec, source in _iter_plan_sources(plans):
        cluster = clusters.get(source.cluster_id)
        if cluster is None:
            raise serializers.ValidationError(gettext_runtime("集群 {} 不存在").format(source.cluster_id))
        engine = getattr(getattr(spec, "dts_task_config", None), "full_load_engine", "") or ""
        try:
            resolve_source_endpoint(source, cluster, engine)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc


def _validate_sync_scope_nonempty(plans, *, has_infos: bool) -> None:
    """拦空同步范围（空规则在引擎侧等于全库，产品不允许靠空范围表达全量）。
    生效：每行，三种迁移单。合法反例：同名填写四列，或 table_routes；整实例 db_patterns=['*'] 且 table_patterns=['*']。
    """
    for idx, _spec, source in _iter_plan_sources(plans):
        if source_object_set(source.sync_scope):
            continue
        raise serializers.ValidationError(
            gettext_runtime("{} 同步范围为空，请填写 db_patterns / table_patterns 或 table_routes（整实例全量请传 ['*'] / ['*']）").format(
                _row_label(idx, has_infos)
            )
        )


def _validate_src_ne_dst(plans, *, has_infos: bool) -> None:
    """拦源集群等于目标集群（自己迁自己）。生效：每行，普通迁移与重命名。合法反例：源 ID 与目标 ID 不同。"""
    for idx, spec, source in _iter_plan_sources(plans):
        if source.cluster_id != spec.target_cluster_id:
            continue
        raise serializers.ValidationError(
            gettext_runtime("{} 源集群与目标集群不能相同（当前均为 {}）").format(_row_label(idx, has_infos), source.cluster_id)
        )


def _validate_source_objects_exist(plans, *, bk_biz_id: int, has_infos: bool) -> None:
    """通过 DRS 展开源端同步范围；库为空，或指定表后表为空，均拒单。"""
    remote_handler = RemoteServiceHandler(bk_biz_id)
    for idx, spec, source in _iter_plan_sources(plans):
        label = _row_label(idx, has_infos)
        meta_schema = (spec.dts_task_config.meta_schema or "").strip() if spec.dts_task_config else ""
        query = scope_to_exist_query(source.sync_scope, meta_schema=meta_schema)
        try:
            databases = remote_handler.show_database_with_pattern(
                source.cluster_id,
                query.dbs,
                query.ignore_dbs,
                keep_system_dbs=["test"] if "test" in query.dbs else [],
            )
            tables = (
                remote_handler.show_table_with_pattern(source.cluster_id, databases, query.tables, query.ignore_tables)
                if databases and query.need_check_tables
                else None
            )
        except Exception as exc:
            logger.exception(gettext_runtime("{} 查询源集群 {} 的迁移对象失败").format(label, source.cluster_id))
            raise serializers.ValidationError(
                gettext_runtime("{} 查询源集群 {} 的迁移对象失败: {}").format(label, source.cluster_id, str(exc))
            ) from exc
        if not databases:
            raise serializers.ValidationError(
                gettext_runtime("{} 在源集群 {} 上按同步范围匹配不到任何业务库").format(label, source.cluster_id)
            )
        if query.need_check_tables and not tables:
            raise serializers.ValidationError(
                gettext_runtime("{} 在源集群 {} 上按同步范围匹配不到任何业务表").format(label, source.cluster_id)
            )


def _validate_infos_object_overlap(plans) -> None:
    """拦 infos 中同一源+同一目标的库表对象重叠。
    生效：仅 infos[] 跨行。合法反例：同源同目标但库不同；同源不同目标同库。
    """
    buckets: dict[tuple[int, int], list[tuple[int, set]]] = {}
    for idx, spec, source in _iter_plan_sources(plans):
        key = (source.cluster_id, spec.target_cluster_id)
        buckets.setdefault(key, []).append((idx, source_object_set(source.sync_scope)))
    for (src_id, dst_id), items in buckets.items():
        for left_i, left_objs in items:
            for right_i, right_objs in items:
                if right_i <= left_i:
                    continue
                if objects_overlap(left_objs, right_objs):
                    raise serializers.ValidationError(
                        gettext_runtime("infos[{}] 与 infos[{}] 在源集群 {} 到目标集群 {} 上迁移对象重叠").format(
                            left_i, right_i, src_id, dst_id
                        )
                    )


def _validate_infos_rename_dest_landing(plans) -> None:
    """拦重命名 infos 不同行落到同一目标库表。
    生效：仅 MYSQL_RENAME_MIGRATE 的 infos[]。合法反例：目标集群不同，或落地库表不同。
    """
    by_dst: dict[int, list[tuple[int, set]]] = {}
    for idx, spec, source in _iter_plan_sources(plans):
        by_dst.setdefault(spec.target_cluster_id, []).append((idx, landing_object_set(source.sync_scope)))
    for dst_id, items in by_dst.items():
        for left_i, left_objs in items:
            for right_i, right_objs in items:
                if right_i <= left_i:
                    continue
                if objects_overlap(left_objs, right_objs):
                    raise serializers.ValidationError(
                        gettext_runtime("infos[{}] 与 infos[{}] 重命名后落到目标集群 {} 的同一库表").format(left_i, right_i, dst_id)
                    )


def _validate_migrate_grant_cluster_versions(migrate_plan) -> None:
    """拦业务集群 major_version 无法解析。生效：每行。合法反例：集群存在且版本含数字。"""
    cluster_ids = _collect_migrate_plan_cluster_ids(migrate_plan)
    if not cluster_ids:
        return
    clusters = {c.id: c for c in Cluster.objects.filter(id__in=cluster_ids)}
    for cluster_id in sorted(cluster_ids):
        cluster = clusters.get(cluster_id)
        if cluster is None:
            raise serializers.ValidationError(gettext_runtime("集群 {} 不存在").format(cluster_id))
        major_version = cluster.major_version or ""
        if parse_dts_migrate_major_version(major_version) <= 0:
            raise serializers.ValidationError(
                gettext_runtime("集群 {} 的 major_version 无效或为空（当前={!r}），无法创建 DTS 迁移单据").format(cluster_id, major_version)
            )


def _validate_mysql_to_mysql_cluster_types(migrate_plan) -> None:
    """校验 MYSQL_TO_MYSQL_MIGRATE：源/目标仅允许 TenDBHA / TenDBSingle。"""
    cluster_ids = _collect_migrate_plan_cluster_ids(migrate_plan)
    clusters = {c.id: c for c in Cluster.objects.filter(id__in=cluster_ids)}
    for cluster_id in cluster_ids:
        cluster = clusters.get(cluster_id)
        if cluster is None:
            raise serializers.ValidationError(gettext_runtime("集群 {} 不存在").format(cluster_id))
        if cluster.cluster_type not in _MYSQL_TO_MYSQL_ALLOWED_TYPES:
            raise serializers.ValidationError(
                gettext_runtime("MYSQL_TO_MYSQL_MIGRATE 仅支持 TenDBHA/TenDBSingle，集群 {} 类型为 {}").format(
                    cluster_id, cluster.cluster_type
                )
            )


def _walk_raw_sync_scopes(obj):
    if isinstance(obj, dict):
        scope = obj.get("sync_scope")
        if isinstance(scope, dict):
            yield scope
        for value in obj.values():
            yield from _walk_raw_sync_scopes(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk_raw_sync_scopes(item)


def _validate_same_name_sync_scope_contract(raw_details: dict) -> None:
    """同名迁移：拒绝旧键 do_dbs/do_tables；db_patterns 与 table_patterns 均不能空。"""
    for scope in _walk_raw_sync_scopes(raw_details):
        if "do_dbs" in scope or "do_tables" in scope:
            raise serializers.ValidationError(
                gettext_runtime("同名迁移 sync_scope 请使用 db_patterns / table_patterns，不再支持 do_dbs / do_tables")
            )
        if not (scope.get("db_patterns") or []) or not (scope.get("table_patterns") or []):
            raise serializers.ValidationError(gettext_runtime("同名迁移必须提供非空的 db_patterns 与 table_patterns（整实例请传 ['*']）"))


class MysqlToMysqlMigrateDetailSerializer(MysqlMigrateBaseDetailSerializer):
    """MySQL 数据迁移（HA/Single 互迁）入参校验。"""

    def validate(self, attrs):
        attrs = super().validate(attrs)
        _validate_same_name_sync_scope_contract(_raw_ticket_details(self, attrs))
        for plan in self.context.get("migrate_plans") or [self.context["migrate_plan"]]:
            _validate_mysql_to_mysql_cluster_types(plan)
        return attrs


def _validate_rename_one_to_one(attrs: dict) -> None:
    """拦重命名单据拓扑不是 one_to_one。生效：重命名单行与 infos[]。合法反例：topology=one_to_one。"""
    infos = attrs.get("infos") or []
    if infos:
        _validate_infos_one_to_one(infos)
        return
    topology = (attrs.get("migrate") or {}).get("topology")
    if topology != MigrateTopology.ONE_TO_ONE.value:
        raise serializers.ValidationError(gettext_runtime("重命名迁移仅支持 one_to_one 拓扑，实际为 {}").format(topology))


def _validate_rename_routes(plan) -> None:
    """拦重命名缺少真实改名路由。生效：重命名每行。合法反例：table_routes 的 target 与源不同。"""
    for spec in plan.task_specs:
        for source in spec.sources:
            routes = source.sync_scope.table_routes or []
            if not routes:
                raise serializers.ValidationError(gettext_runtime("重命名迁移必须提供 source.sync_scope.table_routes，不能只传库表四列"))
            for route in routes:
                if not is_real_rename_route(route):
                    raise serializers.ValidationError(
                        gettext_runtime("重命名迁移的 table_routes 必须填写与源不同的 target_db / target_table")
                    )


def _collect_plans_clusters(plans) -> dict:
    cluster_ids: set[int] = set()
    for plan in plans:
        cluster_ids.update(_collect_migrate_plan_cluster_ids(plan))
    if not cluster_ids:
        return {}
    return {c.id: c for c in Cluster.objects.filter(id__in=cluster_ids)}


def _write_back_rename_migrate_types(attrs: dict, plans, clusters: dict) -> None:
    infos = attrs.get("infos") or []
    if infos:
        for idx, plan in enumerate(plans):
            try:
                infos[idx]["migrate_type"] = infer_rename_migrate_type_from_plan(plan, clusters)
            except ValueError as exc:
                raise serializers.ValidationError(str(exc))
        return
    try:
        attrs["migrate_type"] = infer_rename_migrate_type_from_plan(plans[0], clusters)
    except ValueError as exc:
        raise serializers.ValidationError(str(exc))


class MysqlRenameMigrateDetailSerializer(MysqlMigrateBaseDetailSerializer):
    """MySQL 重命名迁移：one_to_one + 强制改名路由，按行推断 migrate_type。"""

    def validate(self, attrs):
        attrs = super().validate(attrs)
        _validate_rename_one_to_one(attrs)
        plans = self.context.get("migrate_plans") or [self.context["migrate_plan"]]
        for plan in plans:
            _validate_rename_routes(plan)
        if attrs.get("infos"):
            _validate_infos_rename_dest_landing(plans)
        clusters = _collect_plans_clusters(plans)
        _write_back_rename_migrate_types(attrs, plans, clusters)
        return attrs


class MysqlDtsClusterApplyDetailSerializer(DtsPathFieldsMixin, serializers.Serializer):
    cluster_name = serializers.CharField(help_text=_("DTS集群名称"))
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    master_hosts = serializers.ListSerializer(child=DtsHostSpecSerializer())
    worker_hosts = serializers.ListSerializer(child=DtsHostSpecSerializer())
    deploy_path = serializers.CharField(required=False, allow_blank=True)
    master_ha = serializers.BooleanField(default=False)


class RecycleHostsFlagOrListField(serializers.Field):
    """
    DESTROY 单据 recycle_hosts 双形态字段。

    - 建单入参：bool（是否回收主机）
    - patch_ticket_detail 后：覆盖为标准化 host list，供 create_recycle_ticket 消费
    - 详情 to_representation 必须兼容 list，否则 DRF BooleanField 会对 list 做
      ``value in TRUE_VALUES``（set 成员检测）抛出 TypeError: unhashable type: 'list'
    """

    default_error_messages = {"invalid": _("recycle_hosts 必须为布尔值")}

    def __init__(self, **kwargs):
        kwargs.setdefault("default", True)
        kwargs.setdefault("required", False)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if isinstance(data, bool):
            return data
        self.fail("invalid")

    def to_representation(self, value):
        return value


class MysqlDtsClusterDestroyDetailSerializer(serializers.Serializer):
    dts_cluster_id = serializers.IntegerField(required=False, help_text=_("DTS集群ID（单集群销毁）"))
    dts_cluster_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        help_text=_("多个 DTS 集群 ID（一张销毁单清多集群，与 dts_cluster_id 二选一）"),
    )
    force_destroy = serializers.BooleanField(default=False)
    recycle_hosts = RecycleHostsFlagOrListField(help_text=_("清理时是否回收主机；补齐后为回收主机列表"))
    clean_data_dir = serializers.BooleanField(default=True)

    def validate(self, attrs):
        ids = resolve_destroy_cluster_ids(attrs)
        if not ids:
            raise serializers.ValidationError(gettext_runtime("必须提供 dts_cluster_id 或 dts_cluster_ids"))
        if attrs.get("dts_cluster_id") and attrs.get("dts_cluster_ids"):
            raise serializers.ValidationError(gettext_runtime("dts_cluster_id 与 dts_cluster_ids 不能同时传入"))
        return attrs


class MysqlDtsClusterApplyFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.mysql_dts_cluster_apply_scene

    def format_ticket_data(self):
        if not self.ticket_data.get("deploy_path"):
            self.ticket_data["deploy_path"] = get_default_deploy_path(self.ticket_data["cluster_name"])


@builders.BuilderFactory.register(TicketType.MYSQL_DTS_CLUSTER_APPLY, is_apply=True, cluster_type=ClusterType.MySQLDTS)
class MysqlDtsClusterApplyFlowBuilder(BaseMySQLTicketFlowBuilder):
    serializer = MysqlDtsClusterApplyDetailSerializer
    inner_flow_builder = MysqlDtsClusterApplyFlowParamBuilder
    inner_flow_name = _("MySQL DTS 集群部署")


class MysqlDtsClusterDestroyFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.mysql_dts_cluster_destroy_scene


class MysqlDtsClusterReinstallDetailSerializer(serializers.Serializer):
    dts_cluster_id = serializers.IntegerField(help_text=_("DTS集群ID"))
    dts_pkg_id = serializers.IntegerField(required=False, allow_null=True, help_text=_("指定介质包ID"))
    force_reinstall = serializers.BooleanField(default=False, help_text=_("有运行中任务时是否强制重装"))


class MysqlDtsClusterReinstallFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.mysql_dts_cluster_reinstall_scene


@builders.BuilderFactory.register(TicketType.MYSQL_DTS_CLUSTER_REINSTALL)
class MysqlDtsClusterReinstallFlowBuilder(BaseMySQLTicketFlowBuilder):
    serializer = MysqlDtsClusterReinstallDetailSerializer
    inner_flow_builder = MysqlDtsClusterReinstallFlowParamBuilder
    inner_flow_name = _("MySQL DTS 集群重装")


@builders.BuilderFactory.register(TicketType.MYSQL_DTS_CLUSTER_DESTROY, is_recycle=True)
class MysqlDtsClusterDestroyFlowBuilder(BaseMySQLTicketFlowBuilder):
    serializer = MysqlDtsClusterDestroyDetailSerializer
    inner_flow_builder = MysqlDtsClusterDestroyFlowParamBuilder
    inner_flow_name = _("MySQL DTS 集群销毁")

    def patch_recycle_dts_host_details(self):
        """
        从 MysqlDtsCluster 节点补齐标准化回收主机列表。

        注意：建单入参 `recycle_hosts` 为布尔开关（默认 True）；patch 后会覆盖为 list，
        供成功钩子 `create_recycle_ticket` 消费。显式 False 时写空列表以跳过关联单。
        """
        details = self.ticket.details
        # 派生的 RECYCLE_OLD_HOST 属于 mysql 分组，但必须保留 DTS 子类型和部署目录，
        # 供清机 Flow 选择 DTS 专用脚本，禁止误用 MySQL 通用清机脚本。
        details["cluster_type"] = ClusterType.MySQLDTS.value
        should_recycle = details.get("recycle_hosts", True)
        if should_recycle is False:
            details["recycle_hosts"] = []
            return

        cluster_ids = resolve_destroy_cluster_ids(details)
        dts_clusters = list(MysqlDtsCluster.objects.filter(id__in=cluster_ids))
        if not dts_clusters:
            logger.warning(gettext_runtime("DTS 销毁补齐回收主机失败: 集群 {} 不存在").format(cluster_ids))
            details["recycle_hosts"] = []
            return

        if len(dts_clusters) == 1 and dts_clusters[0].deploy_path:
            details["dts_deploy_path"] = dts_clusters[0].deploy_path

        host_keys = []
        seen = set()
        path_by_host_id: dict[int, str] = {}
        recycle_hosts = []
        for dts_cluster in dts_clusters:
            for node in list(dts_cluster.master_nodes or []) + list(dts_cluster.worker_nodes or []):
                ip = node.get("ip")
                if not ip:
                    continue
                bk_cloud_id = node.get("bk_cloud_id", dts_cluster.bk_cloud_id)
                key = (ip, bk_cloud_id)
                if key in seen:
                    continue
                seen.add(key)
                host_keys.append((key, dts_cluster.deploy_path))

        for (ip, bk_cloud_id), deploy_path in host_keys:
            machine = Machine.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id).first()
            if not machine or not machine.bk_host_id:
                logger.warning(gettext_runtime("DTS 销毁回收跳过主机 {}:{}，未找到 Machine 或 bk_host_id").format(bk_cloud_id, ip))
                continue
            recycle_hosts.append({"bk_host_id": machine.bk_host_id})
            if deploy_path:
                path_by_host_id[int(machine.bk_host_id)] = deploy_path

        if not recycle_hosts:
            details["recycle_hosts"] = []
            return

        details["recycle_hosts"] = ResourceHandler.standardized_resource_host(recycle_hosts)
        paths = {p for p in path_by_host_id.values() if p}
        if len(paths) > 1:
            details["dts_deploy_path_by_host"] = {str(hid): path for hid, path in path_by_host_id.items()}
        elif paths:
            details["dts_deploy_path"] = next(iter(paths))

    def patch_ticket_detail(self):
        self.patch_recycle_dts_host_details()
        super().patch_ticket_detail()


def _patch_migrate_task_names(ticket) -> None:
    """Ticket 已创建后，按拓扑自动生成 task_name 并写回 details.migrate。"""
    if not getattr(ticket, "id", None):
        return
    patch_migrate_task_names_into_details(ticket.details, ticket.id)


def _patch_migrate_deploy_cluster_names(ticket) -> None:
    """多行 infos 本单部署：cluster_name 追加随机后缀并写回，避免同源/同目标撞名。"""
    if not getattr(ticket, "id", None):
        return
    patch_deploy_cluster_names_into_details(ticket.details, ticket.id)


def _related_destroy_ticket_ids(ticket) -> list[int]:
    # Ticket.flows related_name="flows"（不是 Django 默认的 flow_set）
    flows = getattr(ticket, "flows", None)
    if flows is None:
        return []
    try:
        return [
            flow.details.get("related_ticket")
            for flow in flows.filter(flow_type=FlowType.DELIVERY.value)
            if (flow.details or {}).get("related_ticket")
        ]
    except Exception:
        return []


def _has_related_destroy_for_clusters(ticket, cluster_ids: list[int]) -> bool:
    """父单据是否已关联覆盖相同 ID 集合的 MYSQL_DTS_CLUSTER_DESTROY。"""
    related_ids = _related_destroy_ticket_ids(ticket)
    if not related_ids:
        return False
    wanted = sorted(set(int(cid) for cid in cluster_ids if cid))
    if not wanted:
        return False
    try:
        for destroy_ticket in Ticket.objects.filter(
            id__in=related_ids,
            ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY,
        ):
            existing = sorted(resolve_destroy_cluster_ids(destroy_ticket.details or {}))
            if existing == wanted:
                return True
        return False
    except Exception:
        return False


def _iter_ticket_dts_resources(details: dict) -> list[dict]:
    infos = details.get("infos") or []
    if infos:
        return [row.get("dts_resource") or {} for row in infos]
    resource = details.get("dts_resource") or {}
    return [resource] if resource else []


def _collect_destroy_dts_cluster_ids(ticket) -> list[int]:
    """收集本单应销毁的全部 DTS 集群 ID。"""
    details = ticket.details or {}
    if not resolve_ticket_destroy_policy(details)["destroy_after_migrate"]:
        return []
    resources = _iter_ticket_dts_resources(details)
    if not resources:
        return []

    ids: list[int] = []
    seen: set[int] = set()

    def _add(cid):
        if not cid:
            return
        cid = int(cid)
        if cid not in seen:
            seen.add(cid)
            ids.append(cid)

    need_info_lookup = False
    for resource in resources:
        try:
            intent = infer_dts_resource_intent(resource)
        except ValueError:
            continue
        if intent.dts_cluster_id:
            _add(intent.dts_cluster_id)
        else:
            need_info_lookup = True

    if need_info_lookup:
        try:
            for cid in MysqlDtsInfo.objects.filter(ticket_id=ticket.id).values_list("dts_cluster_id", flat=True):
                _add(cid)
        except Exception:
            logger.exception(
                gettext_runtime("收集销毁 DTS 集群 ID 失败，中止本次销毁创建 ticket_id={}").format(getattr(ticket, "id", None))
            )
            return []
    return ids


DTS_MIGRATE_TICKET_TYPES = frozenset(
    {
        TicketType.MYSQL_DTS_DATA_MIGRATE,
        TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO,
        TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME,
        TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE,
        TicketType.TENDBCLUSTER_DTS_DATA_MIGRATE_RENAME,
    }
)


def _maybe_create_destroy_after_migrate(ticket) -> None:
    """
    迁移单据整单 SUCCEEDED 后，按需串联 MYSQL_DTS_CLUSTER_DESTROY。

    由 ticket_status_trigger 调用，不在 inner post_callback 里挂单，避免校验 PENDING 时再插
    SUCCEEDED 销毁节点卡住 run_next_flow。destroy_after_migrate=true 时生效；多行只建一张。
    创单异常只记日志，不回滚迁移成功态。
    """
    try:
        details = ticket.details or {}
        policy = resolve_ticket_destroy_policy(details)
        if not policy["destroy_after_migrate"]:
            return
        cluster_ids = _collect_destroy_dts_cluster_ids(ticket)
        if not cluster_ids:
            return
        if _has_related_destroy_for_clusters(ticket, cluster_ids):
            logger.info(gettext_runtime("迁移单据 {} 已关联 DTS 集群 {} 的销毁单，跳过重复创建").format(ticket.id, cluster_ids))
            return

        recycle_hosts = policy["recycle_hosts"]
        if len(cluster_ids) == 1:
            destroy_details = {"dts_cluster_id": cluster_ids[0], "recycle_hosts": recycle_hosts}
        else:
            destroy_details = {"dts_cluster_ids": cluster_ids, "recycle_hosts": recycle_hosts}

        destroy_ticket = Ticket.create_ticket(
            ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY,
            creator=ticket.creator,
            bk_biz_id=ticket.bk_biz_id,
            remark=gettext_runtime("迁移单据{}成功后自动销毁 DTS").format(ticket.id),
            details=destroy_details,
            auto_execute=True,
        )
        ticket.add_related_ticket(destroy_ticket, done=True)
    except Exception as e:
        logger.error(gettext_runtime("迁移单据 {} 串联销毁 DTS 失败: {}").format(getattr(ticket, "id", None), str(e)))


class DtsMigratePrecheckFlowParamBuilder(builders.FlowParamBuilder):
    controller = MySQLController.mysql_dts_precheck_scene

    def format_ticket_data(self):
        _drop_target_schema_sql(self.ticket_data)
        top_task = self.ticket_data.get("task")
        rows = self.ticket_data.get("infos") or [self.ticket_data]
        infos = []
        for row in rows:
            entry = {"migrate": row["migrate"]}
            if row.get("task"):
                entry["task"] = row["task"]
            infos.append(entry)
        kept = {key: self.ticket_data[key] for key in ("uid", "ticket_type", "created_by") if key in self.ticket_data}
        self.ticket_data = {
            **kept,
            "bk_biz_id": self.ticket.bk_biz_id,
            "infos": infos,
        }
        if top_task:
            self.ticket_data["task"] = top_task


class DtsMigrateFlowParamBuilder(builders.FlowParamBuilder):
    """三种 DTS 迁移单据共用：写入 ticket_id；可选整单 migrate_type。

    migrate_plan 由 flow 内 build_migrate_plan(self.data) 构建，勿写入 ticket_data（不可 JSON 序列化）。
    """

    migrate_type = None

    def format_ticket_data(self):
        _drop_target_schema_sql(self.ticket_data)
        self.ticket_data["ticket_id"] = self.ticket.id
        if self.migrate_type:
            self.ticket_data["migrate_type"] = self.migrate_type
        # 行内 resource_spec 保持原位：批量资源申请（ResourceBatchApplyFlow）按行读取并回填


class DtsMigrateFlowBuilder(BaseMySQLTicketFlowBuilder):
    """三种 DTS 迁移单据共用 patch_ticket_detail。"""

    precheck_flow_builder = None

    def build_flows_after_itsm(self):
        flows = []
        if self.precheck_flow_builder:
            flows.append(
                Flow(
                    ticket=self.ticket,
                    flow_type=FlowType.INNER_FLOW.value,
                    details=self.precheck_flow_builder(self.ticket).get_params(),
                    flow_alias=_("MySQL DTS 迁移预检查"),
                    retry_type=self.retry_type,
                )
            )
        return flows + super().build_flows_after_itsm()

    @classmethod
    def describe_ticket_flows(cls, flow_config_map):
        flow_desc = super().describe_ticket_flows(flow_config_map)
        if cls.precheck_flow_builder:
            index = int(bool(flow_config_map[cls.ticket_type]["need_itsm"]))
            flow_desc.insert(index, FlowNodeDescription(FlowType.INNER_FLOW, _("MySQL DTS 迁移预检查")))
        return flow_desc

    @property
    def need_resource_pool(self):
        """是否需要资源申请节点。"""
        return True

    def patch_ticket_detail(self):
        _patch_migrate_task_names(self.ticket)
        _patch_migrate_deploy_cluster_names(self.ticket)
        # master 规格缺省时按默认 2c4G 补齐（申请走 cpu/mem 范围，回填沿用 worker 规格）
        _ensure_master_resource_spec(self.ticket.details)
        # 资源申请地域默认取源集群地域：前端未显式传 city 时按行以各自源集群填充，随 resource_spec 透传给资源池
        _patch_resource_location_spec(self.ticket.details)
        super().patch_ticket_detail()


class DtsMigrateResourceParamBuilder(builders.ResourceApplyParamBuilder):
    """三种 DTS 迁移单据共用批量资源申请（ResourceBatchApplyFlow，按行申请）。

    资源池模式下：每行 infos 独立申请 Master/Worker 执行机（规格/标签/地域按行），
    申请完成后在 post_callback 把各行申请到的 IP 回填到对应行的
    dts_resource.deploy.master_hosts / worker_hosts（即 dtshost 参数）。
    """

    # 复用已有 DTS 集群（dts_cluster_id）的行无 resource_spec，跳过其申请而非整单报错
    allow_resource_empty = True

    def validate_spec(self):
        """按行校验：有 deploy 的行必须提供合法 spec_id/count（allow_resource_empty 使基类跳过校验）。

        master 规格固定 2c4G 由 _ensure_master_resource_spec 补齐，不校验其 spec_id。
        """
        for row in self.ticket_data.get("infos") or []:
            if not (row.get("dts_resource") or {}).get("deploy"):
                continue
            for role, role_spec in (row.get("resource_spec") or {}).items():
                if not role_spec or role == "master":
                    continue
                if not role_spec.get("spec_id"):
                    raise TicketResourceApplyException(gettext_runtime("申请资源的规格id不能为0或为空"))
                if not role_spec.get("count"):
                    raise TicketResourceApplyException(gettext_runtime("申请资源的数量不能为0或为空"))

    def format(self):
        _drop_target_schema_sql(self.ticket_data)
        # master 缺省规格在此兜底补齐（历史单据或未走 patch_ticket_detail 的场景），幂等
        _ensure_master_resource_spec(self.ticket_data)
        # ResourceBatchApplyFlow.fetch_apply_params 按行调用基类 fetch_apply_params，
        # 基类强制读取行内 bk_cloud_id（缺省 0=直连区域），从本行 deploy 提取写入
        for row in self.ticket_data.get("infos") or []:
            deploy = (row.get("dts_resource") or {}).get("deploy") or {}
            row["bk_cloud_id"] = int(deploy.get("bk_cloud_id") or 0)

    @staticmethod
    def _collect_hosts(nodes) -> list:
        """从资源申请回写的主机列表提取 {ip, bk_cloud_id}。"""
        hosts = []
        for node in nodes or []:
            ip = node.get("ip")
            if not ip:
                continue
            hosts.append({"ip": ip, "bk_cloud_id": int(node.get("bk_cloud_id") or 0)})
        return hosts

    @classmethod
    def _fill_row_deploy_hosts(cls, infos: list, nodes: dict | None = None) -> bool:
        """按行把申请主机回填到 deploy.{master,worker}_hosts。

        数据源二选一：
        - `ticket_data.infos[i].master/worker`：ResourceBatchApplyFlow.write_node_infos 就地写入
        - 顶层 `nodes["{idx}_{role}"]`：ResourceBatchApplyFlow.update_details 写入 ticket.details
        """
        changed = False
        for idx, row in enumerate(infos):
            deploy = (row.get("dts_resource") or {}).get("deploy")
            if not deploy:
                continue
            if nodes is not None:
                master_hosts = cls._collect_hosts(nodes.get(f"{idx}_master"))
                worker_hosts = cls._collect_hosts(nodes.get(f"{idx}_worker"))
            else:
                master_hosts = cls._collect_hosts(row.get("master"))
                worker_hosts = cls._collect_hosts(row.get("worker"))
            if not master_hosts or not worker_hosts:
                continue
            deploy["master_hosts"] = master_hosts
            deploy["worker_hosts"] = worker_hosts
            changed = True
        return changed

    def post_callback(self):
        next_flow = self.ticket.next_flow()
        ticket_data = next_flow.details["ticket_data"]
        # ResourceBatchApplyFlow 已把主机按行写入 ticket_data.infos[i].master/worker
        self._fill_row_deploy_hosts(ticket_data.get("infos") or [])
        next_flow.save(update_fields=["details"])
        # 同步回写 ticket.details（数据源为顶层 nodes["{idx}_{role}"]）
        if not self._fill_row_deploy_hosts(
            self.ticket.details.get("infos") or [], self.ticket.details.get("nodes") or {}
        ):
            logger.warning(gettext_runtime("DTS 迁移资源申请回填失败: 未获取到各行 master/worker 主机"))
            return
        self.ticket.save(update_fields=["details"])


class MysqlToMysqlMigrateFlowParamBuilder(DtsMigrateFlowParamBuilder):
    controller = MySQLController.mysql_to_mysql_migrate_scene
    migrate_type = "mysql_to_mysql"


@builders.BuilderFactory.register(
    TicketType.MYSQL_DTS_DATA_MIGRATE, iam=ActionEnum.MYSQL_DTS_DATA_MIGRATE, is_apply=True
)
class MysqlToMysqlMigrateFlowBuilder(DtsMigrateFlowBuilder):
    serializer = MysqlToMysqlMigrateDetailSerializer
    precheck_flow_builder = DtsMigratePrecheckFlowParamBuilder
    inner_flow_builder = MysqlToMysqlMigrateFlowParamBuilder
    inner_flow_name = _("MySQL 数据迁移")
    resource_batch_apply_builder = DtsMigrateResourceParamBuilder
    validator = MySQLController.mysql_to_mysql_migrate_scene.validator


_HETERO_SOURCE_CLUSTER_TYPES = {ClusterType.TenDBHA.value, ClusterType.TenDBSingle.value}


def _coerce_cluster_id(value):
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _validate_hetero_cluster_records(clusters: dict, source_ids, *, bk_biz_id: int) -> None:
    """源仅 TenDBHA/TenDBSingle，源和目标都属于当前业务。不存在的集群留给父类报错。"""
    for cluster in clusters.values():
        if bk_biz_id and cluster.bk_biz_id != bk_biz_id:
            raise serializers.ValidationError(gettext_runtime("集群 {} 不属于当前业务").format(cluster.id))
    for cluster_id in source_ids:
        cluster = clusters.get(cluster_id)
        if cluster is not None and cluster.cluster_type not in _HETERO_SOURCE_CLUSTER_TYPES:
            raise serializers.ValidationError(
                gettext_runtime("异构迁移源集群仅支持 TenDBHA/TenDBSingle，集群 {} 类型为 {}").format(cluster.id, cluster.cluster_type)
            )


def _validate_hetero_clusters_before_remote(attrs, *, bk_biz_id: int) -> None:
    """在父类 DRS / SQLSimulation 之前，用单据里的集群 ID 做业务归属和源类型校验。"""
    rows = attrs.get("infos") or [attrs]
    source_ids = []
    all_ids = []
    for row in rows:
        one_to_one = ((row or {}).get("migrate") or {}).get("one_to_one") or {}
        source_id = _coerce_cluster_id((one_to_one.get("source") or {}).get("cluster_id"))
        target_id = _coerce_cluster_id((one_to_one.get("target") or {}).get("cluster_id"))
        if source_id:
            source_ids.append(source_id)
            all_ids.append(source_id)
        if target_id:
            all_ids.append(target_id)
    if not all_ids:
        return
    clusters = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=set(all_ids))}
    _validate_hetero_cluster_records(clusters, source_ids, bk_biz_id=bk_biz_id)


def _validate_hetero_clusters(plans, *, bk_biz_id: int) -> None:
    """计划解析后的源仅 TenDBHA/TenDBSingle，源和目标都属于当前业务。

    集群是否存在由父类校验；目标必须是 TenDBCluster 由 spider_mnt 校验保证。
    """
    clusters = _collect_plans_clusters(plans)
    source_ids = [source.cluster_id for _index, _spec, source in _iter_plan_sources(plans)]
    _validate_hetero_cluster_records(clusters, source_ids, bk_biz_id=bk_biz_id)


class MysqlHaToClusterTargetSerializer(MigrateTargetSerializer):
    spider_mnt = serializers.CharField(
        help_text=_("目标 TenDBCluster 的 Spider 运维节点 IP。同一 IP 有多个运维节点时再传 target_spider=ip:port"),
        error_messages={"required": _("必须指定 Spider 运维节点"), "blank": _("必须指定 Spider 运维节点")},
    )

    def validate(self, attrs):
        spider_mnt = (attrs.get("spider_mnt") or "").strip()
        target_spider = (attrs.get("target_spider") or "").strip()
        cluster_id = attrs["cluster_id"]
        cluster = Cluster.objects.filter(id=cluster_id).first()
        if cluster is None:
            raise serializers.ValidationError({"cluster_id": gettext_runtime("集群 {} 不存在").format(cluster_id)})
        if cluster.cluster_type != ClusterType.TenDBCluster.value:
            raise serializers.ValidationError({"spider_mnt": gettext_runtime("spider_mnt 仅适用于 TenDBCluster 目标集群")})

        spider_port = None
        if target_spider:
            if IP_PORT_DIVIDER not in target_spider:
                raise serializers.ValidationError({"target_spider": gettext_runtime("target_spider 格式必须为 ip:port")})
            spider_ip, port_str = target_spider.split(IP_PORT_DIVIDER, 1)
            spider_ip, port_str = spider_ip.strip(), port_str.strip()
            try:
                spider_port = int(port_str)
            except ValueError as exc:
                raise serializers.ValidationError(
                    {"target_spider": gettext_runtime("target_spider 格式必须为 ip:port")}
                ) from exc
            if spider_mnt and spider_mnt != spider_ip:
                raise serializers.ValidationError(gettext_runtime("spider_mnt 与 target_spider 的 IP 不一致"))
            spider_mnt = spider_mnt or spider_ip

        query = {
            "machine__ip": spider_mnt,
            "tendbclusterspiderext__spider_role": TenDBClusterSpiderRole.SPIDER_MNT,
        }
        if spider_port is not None:
            query["port"] = spider_port
        matches = list(cluster.proxyinstance_set.filter(**query))
        if not matches:
            raise serializers.ValidationError(
                {"spider_mnt": gettext_runtime("{} 不是目标集群 {} 的 Spider 运维节点").format(spider_mnt, cluster.id)}
            )
        if spider_port is None and len(matches) > 1:
            raise serializers.ValidationError(
                {
                    "spider_mnt": gettext_runtime("目标集群 {} 的运维节点 {} 对应多个实例，请同时传入 target_spider 指定 ip:port").format(
                        cluster.id, spider_mnt
                    )
                }
            )
        # 落库同时保留 IP 与 ip:port。二者一致时再次校验（改单、克隆）可以通过。
        attrs["spider_mnt"] = spider_mnt
        attrs["target_spider"] = "{}{}{}".format(spider_mnt, IP_PORT_DIVIDER, matches[0].port)
        return attrs


class MysqlHaToClusterOneToOneSerializer(MigrateOneToOneSerializer):
    target = MysqlHaToClusterTargetSerializer(help_text=_("目标集群"))

    def validate(self, attrs):
        if (attrs["source"].get("sync_scope") or {}).get("table_routes"):
            raise serializers.ValidationError(gettext_runtime("异构同名迁移不支持 table_routes"))
        return attrs


class MysqlHaToClusterMigrateSpecSerializer(serializers.Serializer):
    topology = serializers.ChoiceField(
        choices=[MigrateTopology.ONE_TO_ONE.value],
        help_text=_("迁移拓扑"),
        error_messages={"invalid_choice": _("异构迁移仅支持 one_to_one 拓扑")},
    )
    one_to_one = MysqlHaToClusterOneToOneSerializer()


class MysqlHaToClusterMigrateRowSerializer(MysqlMigrateRowSerializer):
    migrate = MysqlHaToClusterMigrateSpecSerializer(help_text=_("迁移拓扑与源/目标"))


def _drop_target_schema_sql(details: dict) -> None:
    """表结构原文只放 bkrepo。单据和流程参数不保存 DDL 全文。"""
    if not isinstance(details, dict):
        return
    details.pop("target_schema_sql", None)
    for row in details.get("infos") or []:
        if isinstance(row, dict):
            row.pop("target_schema_sql", None)


class MysqlHaToClusterMigrateDetailSerializer(MysqlMigrateBaseDetailSerializer):
    """MySQL → TenDBCluster 异构同名迁移。表结构以 task.schema_file_path 为准，不落 DDL 原文。"""

    migrate = MysqlHaToClusterMigrateSpecSerializer(required=False, help_text=_("迁移拓扑与源/目标"))
    infos = MysqlHaToClusterMigrateRowSerializer(many=True, required=False, help_text=_("多行独立 one_to_one"))

    def validate(self, attrs):
        bk_biz_id = int(self.context.get("bk_biz_id") or 0)
        _validate_hetero_clusters_before_remote(attrs, bk_biz_id=bk_biz_id)
        # 表结构覆盖校验需要业务 ID；只在异构单校验时补入，不写入 details。
        attrs = super().validate({**attrs, "bk_biz_id": bk_biz_id})
        attrs.pop("bk_biz_id", None)
        _validate_same_name_sync_scope_contract(_raw_ticket_details(self, attrs))
        _validate_hetero_clusters(self.context["migrate_plans"], bk_biz_id=bk_biz_id)
        return attrs


class MysqlHaToClusterMigrateFlowParamBuilder(DtsMigrateFlowParamBuilder):
    controller = MySQLController.mysql_ha_to_cluster_migrate_scene
    migrate_type = "ha_to_cluster"


@builders.BuilderFactory.register(
    TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO, iam=ActionEnum.MYSQL_DTS_DATA_MIGRATE_HETERO, is_apply=True
)
class MysqlHaToClusterMigrateFlowBuilder(DtsMigrateFlowBuilder):
    serializer = MysqlHaToClusterMigrateDetailSerializer
    precheck_flow_builder = DtsMigratePrecheckFlowParamBuilder
    inner_flow_builder = MysqlHaToClusterMigrateFlowParamBuilder
    inner_flow_name = _("MySQL DTS 异构迁移")
    resource_batch_apply_builder = DtsMigrateResourceParamBuilder
    validator = MySQLController.mysql_ha_to_cluster_migrate_scene.validator


class MysqlRenameMigrateFlowParamBuilder(DtsMigrateFlowParamBuilder):
    controller = MySQLController.mysql_rename_migrate_scene
    # 不整单写死 migrate_type：由 Serializer / Flow 按行推断


@builders.BuilderFactory.register(
    TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME, iam=ActionEnum.MYSQL_DTS_DATA_MIGRATE, is_apply=True
)
class MysqlRenameMigrateFlowBuilder(DtsMigrateFlowBuilder):
    serializer = MysqlRenameMigrateDetailSerializer
    precheck_flow_builder = DtsMigratePrecheckFlowParamBuilder
    inner_flow_builder = MysqlRenameMigrateFlowParamBuilder
    inner_flow_name = _("MySQL 重命名迁移")
    resource_batch_apply_builder = DtsMigrateResourceParamBuilder
    validator = MySQLController.mysql_rename_migrate_scene.validator
