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
import functools
import logging
import operator
from datetime import datetime
from typing import Any, Dict

from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.db import models, transaction
from django.db.models import Q
from django.utils.timezone import localtime, now
from django.utils.translation import gettext_lazy as _

from backend.bk_web.constants import LEN_LONG, LEN_NORMAL, LEN_SHORT
from backend.bk_web.models import AuditedModel
from backend.db_meta.exceptions import ClusterExclusiveOperateException

logger = logging.getLogger("root")


class MysqlDtsClusterStatus(StrStructuredEnum):
    DEPLOYING = EnumField("deploying", _("deploying"))
    RUNNING = EnumField("running", _("running"))
    DESTROYING = EnumField("destroying", _("destroying"))
    DESTROYED = EnumField("destroyed", _("destroyed"))


class MysqlDtsStatus(StrStructuredEnum):
    """MySQL DTS 迁移记录状态（独立于 SQL Server DtsStatus）。"""

    ToDo = EnumField("todo", _("待执行"))
    Terminated = EnumField("terminated", _("已终止"))
    Disconnected = EnumField("disconnected", _("已断开"))

    FullOnline = EnumField("full_online", _("全量传输中"))
    FullFailed = EnumField("full_failed", _("全量传输失败"))


class MysqlDtsCluster(AuditedModel):
    """MySQL DTS 集群业务表"""

    name = models.CharField(_("集群名称"), max_length=LEN_NORMAL)
    bk_biz_id = models.IntegerField(_("业务ID"), default=0)
    bk_cloud_id = models.IntegerField(_("云区域ID"), default=0)
    cluster_id = models.IntegerField(
        _("DBM Cluster ID"),
        default=0,
        help_text=_("已废弃，恒为 0；仅兼容历史数据（曾关联 ClusterType.MySQLDTS）"),
    )
    status = models.CharField(
        _("状态"),
        max_length=LEN_SHORT,
        choices=MysqlDtsClusterStatus.get_choices(),
        default=MysqlDtsClusterStatus.DEPLOYING.value,
    )
    master_nodes = models.JSONField(_("Master节点列表"), default=list)
    worker_nodes = models.JSONField(_("Worker节点列表"), default=list)
    master_addr = models.CharField(_("dmctl入口"), max_length=LEN_LONG, default="")
    deploy_path = models.CharField(_("部署路径"), max_length=LEN_LONG, default="")
    version = models.CharField(_("版本"), max_length=LEN_NORMAL, default="")

    class Meta:
        verbose_name = verbose_name_plural = _("MySQL DTS集群表")


class MysqlDtsInfo(AuditedModel):
    """MySQL DTS 数据迁移记录表"""

    bk_biz_id = models.IntegerField(default=0, help_text=_("关联的业务id"))
    source_cluster_ids = models.JSONField(default=list, help_text=_("源集群ID列表"))
    target_cluster_id = models.IntegerField(default=0, help_text=_("目标集群ID"))
    dts_cluster_id = models.IntegerField(default=0, help_text=_("DTS集群ID"))
    migrate_type = models.CharField(max_length=LEN_SHORT, default="", help_text=_("迁移类型"))
    migrate_topology = models.CharField(max_length=LEN_SHORT, default="", help_text=_("迁移拓扑"))
    ticket_id = models.PositiveIntegerField(default=0, help_text=_("关联的单据id"))
    root_id = models.CharField(max_length=64, default="", help_text=_("关联root_id"))
    status = models.CharField(
        max_length=64,
        choices=MysqlDtsStatus.get_choices(),
        default=MysqlDtsStatus.ToDo.value,
        help_text=_("状态"),
    )
    sync_scope_snapshot = models.JSONField(default=dict, help_text=_("同步范围快照"))
    dts_task_config_snapshot = models.JSONField(default=dict, help_text=_("任务配置快照"))
    # 临时账号快照（不含密码），供终态 drop_user 使用：
    # {"user": "dts_m_xxxxxxxx", "grant_hosts": [...], "grant_targets": [{"bk_cloud_id", "address", ...}]}
    temp_account_snapshot = models.JSONField(default=dict, help_text=_("DTS临时账号快照(不含密码)"))
    dts_task_id = models.CharField(max_length=LEN_NORMAL, default="", help_text=_("DTS任务ID"))
    dts_source_names = models.JSONField(default=list, help_text=_("DTS Source名称列表"))

    class Meta:
        verbose_name = verbose_name_plural = _("MySQL DTS数据迁移记录表")

    def to_dict(self):
        opts = self._meta
        data = {}
        for field in opts.concrete_fields:
            value = field.value_from_object(self)
            if isinstance(value, datetime):
                value = localtime(value).isoformat(timespec="seconds")
            elif isinstance(field, models.FileField):
                value = value.url if value else None
            data[field.name] = value
        return data

    # 互斥占用态集合（dts_info_clusive 的唯一判定依据，不联查 Ticket.status）：
    # - ToDo：正式迁移 InnerFlow 入口原子预占，等待 update_meta 推进或中止/失败释放
    # - FullOnline：迁移进行中（由 MysqlDtsUpdateMetaService 显式写入）
    # 非占坑态：Disconnected（已切换完成）、Terminated（已中止/释放）、FullFailed（执行失败）
    ACTIVE_EXCLUSIVE_STATUSES = (
        MysqlDtsStatus.ToDo.value,
        MysqlDtsStatus.FullOnline.value,
    )

    @classmethod
    def dts_info_clusive(cls, ticket_id: int, ticket_type: str, details: Dict[str, Any]):
        """校验当前单据涉及的源/目标集群是否存在活跃 MySQL DTS 迁移互斥记录。

        具体判断步骤：
        1. 从单据 details 中通过 fetch_cluster_ids() 提取本次操作涉及的全部集群 ID（含源集群与目标集群）。
        2. 构造集群重叠查询条件（OR 关系，只要任一集群与已有记录重叠即视为命中）：
           - 已有记录的 target_cluster_id 落在本次 cluster_ids 中；
           - 或已有记录的 source_cluster_ids（JSON 列表）包含本次 cluster_ids 中的任意一个 ID
             （使用 source_cluster_ids__contains 逐个构造 Q 对象并 OR 合并）。
        3. 叠加活跃状态过滤 status__in=ACTIVE_EXCLUSIVE_STATUSES（仅 ToDo / FullOnline），
           并 exclude(ticket_id=ticket_id) 排除本单自身（避免重试或先预占后校验时与自己冲突）。
           注意：只看 MysqlDtsInfo.status，不联查 Ticket.status；因此任何单据中止/终止路径
           都必须把占坑记录更新为 Terminated，否则后续新单仍会被本方法拦截。
        4. 若命中任一记录，立即抛出 ClusterExclusiveOperateException（文案包含关联单据 ID）；
           若无命中则静默返回。本方法纯只读，不会写入或修改任何占坑记录。

        调用分工：
        - 预检查 InnerFlow：仅调用本方法做只读校验，不提前占坑。
        - 正式迁移 InnerFlow：通过 check_exclusive_and_reserve() 在事务内执行「预占 → 加锁 → 调用本方法校验」。
        """
        # 延迟导入，避免 models ↔ ticket.builders 循环依赖
        from backend.ticket.builders.common.base import fetch_cluster_ids
        from backend.ticket.constants import TicketType

        # 步骤 1：提取本次单据涉及的全部源/目标集群 ID
        cluster_ids = fetch_cluster_ids(details=details)
        # 步骤 2：目标集群匹配 + JSON 数组源集群包含匹配（二者为 OR 关系）
        conflict_q = Q(target_cluster_id__in=cluster_ids)
        if cluster_ids:
            # JSON 列表元素重叠：任一源集群 ID 落在单据集群集合中即互斥
            source_q = functools.reduce(operator.or_, [Q(source_cluster_ids__contains=cid) for cid in cluster_ids])
            conflict_q = source_q | conflict_q
        # 步骤 3：仅筛选处于占坑态（ToDo/FullOnline）的其他单据记录，排除当前单据自身
        dts_infos = cls.objects.filter(conflict_q & Q(status__in=cls.ACTIVE_EXCLUSIVE_STATUSES)).exclude(
            ticket_id=ticket_id
        )
        # 步骤 4：只要命中任意一条活跃冲突记录即阻断当前单据
        for dts_info in dts_infos:
            raise ClusterExclusiveOperateException(
                _("当前操作「{}(单据：{})」与迁移记录(关联单据：{})存在执行互斥").format(
                    TicketType.get_choice_label(ticket_type), ticket_id, dts_info.ticket_id
                )
            )

    @classmethod
    @transaction.atomic
    def reserve_todo_placeholders(
        cls,
        *,
        ticket_id: int,
        bk_biz_id: int,
        details: Dict[str, Any],
        migrate_type: str = "",
        creator: str = "",
    ) -> list["MysqlDtsInfo"]:
        """先锁定复用集群，再按 task_spec 预占；与回收的 DESTROYING 状态切换串行化。"""
        from backend.flow.utils.mysql.dts.migrate_plan import build_migrate_plans

        plans = build_migrate_plans({**details, "bk_biz_id": bk_biz_id}, require_task_name=False)
        cluster_ids = {plan.dts_cluster_id for plan in plans if plan.dts_cluster_id}
        clusters = list(MysqlDtsCluster.objects.select_for_update().filter(id__in=cluster_ids).order_by("id"))
        if len(clusters) != len(cluster_ids) or any(
            cluster.bk_biz_id != bk_biz_id
            or cluster.status not in (MysqlDtsClusterStatus.DEPLOYING.value, MysqlDtsClusterStatus.RUNNING.value)
            for cluster in clusters
        ):
            raise ClusterExclusiveOperateException(_("DTS 集群不存在、已开始回收或不属于当前业务，不能复用"))

        reserved: list[MysqlDtsInfo] = []
        for plan in plans:
            topology = getattr(plan, "topology", "") or ""
            row_type = migrate_type or getattr(plan, "migrate_type", "") or ""
            for spec in plan.task_specs:
                task_name = (spec.task_name or "").strip()
                if not task_name:
                    # patch_ticket_detail 应已写入；兜底保证 get_or_create 键稳定
                    task_name = f"mysql-dts-{ticket_id}-target-{spec.target_cluster_id}"
                source_cluster_ids = [s.cluster_id for s in spec.sources]
                existing = cls.objects.filter(ticket_id=ticket_id, dts_task_id=task_name).first()
                if existing:
                    if plan.dts_cluster_id:
                        existing.dts_cluster_id = plan.dts_cluster_id
                        existing.save(update_fields=["dts_cluster_id", "update_at"])
                    # 重试：非进行中行收回 ToDo；已 FullOnline 保持不动
                    if existing.status != MysqlDtsStatus.FullOnline.value:
                        existing.bk_biz_id = bk_biz_id
                        existing.source_cluster_ids = source_cluster_ids
                        existing.target_cluster_id = spec.target_cluster_id
                        existing.migrate_type = row_type or existing.migrate_type
                        existing.migrate_topology = topology or existing.migrate_topology
                        existing.status = MysqlDtsStatus.ToDo.value
                        if creator:
                            existing.updater = creator
                        existing.save(
                            update_fields=[
                                "bk_biz_id",
                                "source_cluster_ids",
                                "target_cluster_id",
                                "migrate_type",
                                "migrate_topology",
                                "status",
                                "updater",
                                "update_at",
                            ]
                        )
                    reserved.append(existing)
                    continue
                reserved.append(
                    cls.objects.create(
                        bk_biz_id=bk_biz_id,
                        source_cluster_ids=source_cluster_ids,
                        target_cluster_id=spec.target_cluster_id,
                        dts_cluster_id=plan.dts_cluster_id or 0,
                        migrate_type=row_type,
                        migrate_topology=topology,
                        ticket_id=ticket_id,
                        status=MysqlDtsStatus.ToDo.value,
                        dts_task_id=task_name,
                        creator=creator,
                        updater=creator,
                    )
                )
        return reserved

    @classmethod
    def check_exclusive_and_reserve(
        cls,
        *,
        ticket_id: int,
        ticket_type: str,
        details: Dict[str, Any],
        bk_biz_id: int,
        migrate_type: str = "",
        creator: str = "",
    ) -> None:
        """正式迁移入口原子预占 ToDo + 互斥校验（同一事务，缩小 check→update_meta 并发窗口）。

        具体执行机制：
        1. 调用 reserve_todo_placeholders()：
           - 若本单复用已有 DTS 集群，先 select_for_update() 锁定对应 MysqlDtsCluster，
             校验集群存在、归属当前业务且未进入回收态（防止迁移预占与集群回收并发冲突）；
           - 按 task_spec 写入本单的 ToDo 占位行（重试时若已有非 FullOnline 行则重置回 ToDo）。
        2. 对当前表内所有活跃占坑记录（ToDo/FullOnline）执行 select_for_update() 并按 id 排序加锁，
           尽量避免两个并发单据同时通过校验（注：按 id 排序用于降低死锁风险）。
        3. 调用 dts_info_clusive() 检查本次单据集群是否与其他单据的活跃占坑重叠（会排除本单自身）。
           - 若命中冲突：抛出 ClusterExclusiveOperateException，整个 atomic 事务回滚，
             步骤 1 写入的 ToDo 占位行不会落库。
           - 若无冲突：事务提交，ToDo 占位行正式生效，后续由 update_meta 显式推进为 FullOnline。

        注意：只应在正式迁移 InnerFlow 中调用；只读预检查 InnerFlow 应仅调用 dts_info_clusive()，
        避免在后续资源池申请/审批等待或中止期间无谓占坑甚至残留 ToDo。
        """
        from django.db import transaction

        with transaction.atomic():
            # 步骤 1：锁定复用 DTS 集群并写入/重置本单 ToDo 占位行
            cls.reserve_todo_placeholders(
                ticket_id=ticket_id,
                bk_biz_id=bk_biz_id,
                details=details,
                migrate_type=migrate_type,
                creator=creator,
            )
            # 步骤 2：按 id 排序锁定活跃占坑行，串行化并发预占（降低死锁概率）
            list(cls.objects.filter(status__in=cls.ACTIVE_EXCLUSIVE_STATUSES).select_for_update().order_by("id"))
            # 步骤 3：互斥校验；抛异常时整个事务回滚，上面预占的 ToDo 不会保留
            cls.dts_info_clusive(ticket_id=ticket_id, ticket_type=ticket_type, details=details)

    @classmethod
    def release_todo_placeholders(cls, ticket_id: int) -> int:
        """释放本单尚未进入正式迁移的 ToDo 占坑记录（置为 Terminated）。

        状态边界：
        - 仅更新 status == ToDo 的行，可安全幂等调用。
        - FullOnline 表示迁移已启动，须由 pipeline REVOKED 信号统一收成 Terminated（同时尽力回收临时账号）。
        - Disconnected 表示切换已完成，严禁被本方法覆盖。

        触发路径：InnerFlow.run() 异常回滚与 InnerFlow._revoke()。
        """
        return cls.objects.filter(ticket_id=ticket_id, status=MysqlDtsStatus.ToDo.value).update(
            status=MysqlDtsStatus.Terminated.value,
            update_at=now(),
        )
