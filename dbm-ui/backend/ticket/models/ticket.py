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
import importlib
import json
import logging
from collections import defaultdict
from typing import Any, Dict, List, Union

from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from backend import env
from backend.bk_dataview.prometheus import metrics
from backend.bk_dataview.prometheus.handlers import observe
from backend.bk_web.constants import LEN_L_LONG, LEN_LONG, LEN_NORMAL, LEN_SHORT
from backend.bk_web.models import AuditedModel
from backend.configuration.constants import PLAT_BIZ_ID, DBType, SystemSettingsEnum
from backend.configuration.models import DBAdministrator, SystemSettings
from backend.core.encrypt.constants import AsymmetricCipherConfigType
from backend.core.encrypt.handlers import AsymmetricHandler
from backend.db_monitor.exceptions import AutofixException
from backend.flow.engine.revoke.base import RevokeFlowBase
from backend.ticket.constants import (
    CLUSTER_TAG_WILDCARD_VALUE,
    EXCLUSIVE_TICKET_EXCEL_PATH,
    TICKET_RUNNING_STATUS_SET,
    FlowContext,
    FlowErrCode,
    FlowRetryType,
    FlowType,
    FlowTypeConfig,
    TicketFlowStatus,
    TicketModifyType,
    TicketStatus,
    TicketType,
    TodoStatus,
)
from backend.ticket.flow_config import expire_days_to_hours
from backend.utils.excel import ExcelHandler
from backend.utils.time import calculate_cost_time

logger = logging.getLogger("root")


class Flow(models.Model):
    """
    单据流程
    """

    create_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    update_at = models.DateTimeField(_("更新时间"), auto_now=True)
    ticket = models.ForeignKey("Ticket", help_text=_("关联工单"), related_name="flows", on_delete=models.CASCADE)
    flow_type = models.CharField(help_text=_("流程类型"), max_length=LEN_SHORT, choices=FlowType.get_choices())
    flow_alias = models.CharField(help_text=_("流程别名"), max_length=LEN_LONG, null=True, blank=True)
    # 若 flow_type 为 itsm，则 flow_obj_id 为 ITSM 单据号；若为 job，则对应 job_id；内置流程为 root_id；可扩展
    flow_obj_id = models.CharField(_("单据流程对象ID"), max_length=LEN_NORMAL, blank=True, db_index=True)
    details = models.JSONField(_("单据流程详情"), default=dict)
    status = models.CharField(
        _("单据流程状态"),
        choices=TicketFlowStatus.get_choices(),
        max_length=LEN_SHORT,
        default=TicketFlowStatus.PENDING,
    )
    err_msg = models.TextField(_("错误信息"), null=True, blank=True)
    err_code = models.FloatField(_("错误代码"), null=True, blank=True)
    retry_type = models.CharField(
        _("重试类型(专用于inner_flow)"), max_length=LEN_SHORT, choices=FlowRetryType.get_choices(), blank=True, null=True
    )
    # 流程上下文不适用于存储大量数据，定义详见dataclass/FlowContext
    context = models.JSONField(_("流程上下文(用于扩展字段)"), default=dict)

    class Meta:
        verbose_name_plural = verbose_name = _("单据流程(Flow)")
        indexes = [models.Index(fields=["err_code"])]

    @property
    def flow_output(self):
        # TODO: 后续废弃
        flow_output = self.details.get("__flow_output")
        if not flow_output:
            return {}

        data = flow_output["data"]
        if flow_output["is_sensitive"]:
            data = json.loads(AsymmetricHandler.decrypt(name=AsymmetricCipherConfigType.PASSWORD.value, content=data))

        return data

    @property
    def output_data(self):
        if not hasattr(self, "flowsummary"):
            return []
        return self.flowsummary.summary

    def update_details(self, **kwargs):
        self.details.update(kwargs)
        self.save(update_fields=["details", "update_at"])
        return kwargs

    def update_status(self, status: TicketFlowStatus):
        if self.status != status:
            self.status = status
            self.save(update_fields=["status", "update_at"])
        return status

    def update_context(self, **kwargs):
        self.context.update(kwargs)
        self.save(update_fields=["context", "update_at"])
        return self.context

    def get_inner_controller_func(self):
        if self.flow_type != FlowType.INNER_FLOW:
            return None
        controller_info = self.details["controller_info"]
        controller_class = getattr(importlib.import_module(controller_info["module"]), controller_info["class_name"])
        controller_inst = controller_class(root_id=self.flow_obj_id, ticket_data=self.details["ticket_data"])
        controller_func = getattr(controller_inst, controller_info["func_name"])
        return controller_func


def sort_flows_by_next_flow(flows):
    """按 context.next_flow 指针在内存中排序流程。

    - 存量数据未写入 next_flow，退化为按 id 排序(与建单顺序一致，即原 last-first 语义)
    - 改单在中间插入流程时会为整单流程补充 next_flow，形成完整单链表
    """
    flows = list(flows)
    if not flows:
        return flows

    next_flow_key = FlowContext.NEXT_FLOW.value
    # 没有任何节点写入 next_flow，视为存量数据，按 id 排序
    if not any(f.context.get(next_flow_key) for f in flows):
        return sorted(flows, key=lambda f: f.id)

    by_id = {f.id: f for f in flows}
    # 头节点：未被任何其它节点指向的节点
    pointed = {f.context.get(next_flow_key) for f in flows if f.context.get(next_flow_key)}
    heads = [f for f in flows if f.id not in pointed]
    if len(heads) > 1:
        logger.error("ticket flow chain broken: multiple heads %s", [f.id for f in heads])

    ordered = []
    visited = set()
    node = heads[0] if heads else flows[0]
    while node is not None and node.id not in visited:
        visited.add(node.id)
        ordered.append(node)
        node = by_id.get(node.context.get(next_flow_key))

    missing = [f for f in flows if f.id not in visited]
    if missing:
        logger.error("ticket flow chain broken: unreachable flows %s", [f.id for f in missing])
    # 兜底：链表断裂/多链时，把遗漏节点按 id 补在尾部
    ordered.extend(sorted(missing, key=lambda f: f.id))
    return ordered


class FlowSummary(models.Model):
    """流程运行时摘要/交付结果"""

    flow = models.OneToOneField(Flow, on_delete=models.PROTECT, unique=True)
    summary = models.JSONField(_("流程摘要"), default=list, blank=True, null=True)


class TicketSnapshot(AuditedModel):
    """
    单据改单快照
    - 与 ticket/flow 仅做逻辑关联(存 ticket_id/flow_id)，不建外键，避免大表外键约束
    - details 存的是前端传入、尚未经过单据初始化(patch_ticket_detail)的原始详情
    """

    ticket_id = models.IntegerField(_("关联工单ID"), db_index=True)
    flow_id = models.IntegerField(_("关联流程节点ID"), default=0)
    mode = models.CharField(_("改单模式"), choices=TicketModifyType.get_choices(), max_length=LEN_SHORT)
    operator = models.CharField(_("操作人"), max_length=LEN_NORMAL, default="")
    remark = models.CharField(_("说明"), max_length=LEN_L_LONG, default="")
    details = models.JSONField(_("改单详情(前端传入未初始化的详情)"), default=dict)
    change_details = models.JSONField(_("修改详情记录"), default=list)
    change_count = models.IntegerField(_("差异字段数"), default=0)
    config = models.JSONField(_("单据配置"), default=dict, blank=True, null=True)

    class Meta:
        verbose_name_plural = verbose_name = _("单据改单快照(TicketSnapshot)")


class Ticket(AuditedModel):
    """
    单据
    """

    bk_biz_id = models.IntegerField(_("业务ID"))
    ticket_type = models.CharField(
        _("单据类型"),
        choices=TicketType.get_choices(),
        max_length=LEN_NORMAL,
        default=TicketType.MYSQL_SINGLE_APPLY,
    )
    group = models.CharField(_("单据分组类型"), choices=DBType.get_choices(), max_length=LEN_NORMAL, default=DBType.MySQL)
    status = models.CharField(
        _("单据状态"),
        choices=TicketStatus.get_choices(),
        max_length=LEN_SHORT,
        default=TicketStatus.PENDING,
    )
    remark = models.CharField(_("备注"), max_length=LEN_L_LONG)
    details = models.JSONField(_("单据差异化详情"), default=dict)
    # TODO: send_msg_config字段后续删除，统一归纳到config字段
    send_msg_config = models.JSONField(_("单据通知设置"), default=dict)
    config = models.JSONField(_("单据配置"), default=dict, blank=True, null=True)
    is_reviewed = models.BooleanField(_("单据是否审阅过"), default=False)

    class Meta:
        verbose_name_plural = verbose_name = _("单据(Ticket)")
        ordering = ("-id",)
        indexes = [
            models.Index(fields=["creator"]),
            models.Index(fields=["bk_biz_id"]),
            models.Index(fields=["group"]),
            models.Index(fields=["status"]),
        ]

    @property
    def url(self):
        return f"{env.BK_SAAS_HOST}/ticket/{self.id}"

    @property
    def iframe_url(self):
        """iframe 单据链接，目前仅用在itsm表单"""
        return f"{env.BK_SAAS_HOST}/ticket/{self.id}"

    @property
    def helpers(self):
        """单据协助人，一个单据协助人优先取单据粒度，其次取业务粒度"""
        self.config = self.config or {}
        return self.config.get("helpers", [])

    @property
    def context(self):
        """单据上下文"""
        self.config = self.config or {}
        return self.config.get("context", {})

    @property
    def msg_config(self):
        """单据通知配置"""
        self.config = self.config or {}
        return self.config.get("send_msg_config", {})

    def set_status(self, status):
        self.status = status
        self.save()

    def get_cost_time(self):
        # 计算耗时
        if self.status in [TicketStatus.PENDING, *TICKET_RUNNING_STATUS_SET]:
            return calculate_cost_time(timezone.now(), self.create_at)
        return calculate_cost_time(self.update_at, self.create_at)

    def get_terminate_reason(self):
        # 获取单据终止原因
        if self.status != TicketStatus.TERMINATED:
            return ""

        flow = self.current_flow()
        # 系统终止
        if flow.err_code == FlowErrCode.SYSTEM_TERMINATED_ERROR:
            expire_hours = flow.context.get(FlowContext.EXPIRE_TIME_HOURS)
            if expire_hours is None:
                expire_hours = expire_days_to_hours(flow.context.get(FlowContext.EXPIRE_TIME))
            if expire_hours is not None and expire_hours > 0:
                return _("system已处理（备注: 超过{}小时未处理自动终止）").format(expire_hours)
            return _("system已处理（备注: 系统自动终止）")
        # 用户终止，获取flow的备注
        remark = flow.context.get("remark", "")
        return _("{}已处理（人工终止，备注: {}）").format(self.updater, remark)

    def get_current_operators(self):
        # 获取当前流程处理人和协助人
        running_todo = self.todo_of_ticket.filter(status=TodoStatus.TODO).first()
        operators = running_todo.operators if running_todo else []
        helpers = running_todo.helpers if running_todo else []
        return {"operators": operators, "helpers": helpers}

    def update_details(self, **kwargs):
        self.details.update(kwargs)
        self.save(update_fields=["details", "update_at"])

    def update_flow_details(self, **kwargs):
        self.current_flow().update_details(**kwargs)

    def ordered_flows(self, flows=None):
        """返回按 next_flow 排序后的流程列表(内存排序，无标记时按 id 排序)"""
        if flows is None:
            flows = self.flows.all()
        return sort_flows_by_next_flow(flows)

    def current_flow(self) -> Flow:
        """
        当前的流程
         1. 取 TicketFlow 中最后一个非 PENDING 的流程
         2. 若 TicketFlow 中流程都为空，则代表整个单据未开始，取第一个流程
        """
        flows = self.ordered_flows()
        if any(f.status != TicketFlowStatus.PENDING for f in flows):
            return next(f for f in reversed(flows) if f.status != TicketFlowStatus.PENDING)
        # 初始化时，当前节点和下一个节点为同一个
        return self.next_flow()

    def next_flow(self) -> Flow:
        """
        下一个流程，即 TicketFlow 中第一个为PENDING的流程
        """
        next_flows = [f for f in self.ordered_flows() if f.status == TicketFlowStatus.PENDING]

        # 支持跳过人工审批和确认环节
        if env.ITSM_FLOW_SKIP:
            next_flows = [f for f in next_flows if f.flow_type not in [FlowType.BK_ITSM, FlowType.PAUSE]]

        return next_flows[0] if next_flows else None

    def add_related_ticket(self, related_ticket: Union[int, "Ticket"], desc: str = "", done: bool = False):
        """
        将一个单据关联另一个单据
        :param related_ticket: 关联单据
        :param desc: 流程描述
        :param done: 当前单据是否完成。若单据仍有运行中/失败的流程，会强制按未完成处理
        """
        # 将关联单据的ID转换为Ticket对象
        if isinstance(related_ticket, (str, int)):
            related_ticket = Ticket.objects.get(id=related_ticket)
        if not isinstance(related_ticket, Ticket):
            raise TypeError(_("关联单据类型错误，请保证类型为int,str或Ticket"))
        # 对原单据动态插入一个描述flow，关联这个回收单
        desc = desc or TicketType.get_choice_label(related_ticket.ticket_type)
        # 如果当前单据未完成，则新建的flow状态需要时pending，否则会影响current_flow方法的判断：
        # 流程结束回调会把这个已完成的flow当作当前流程，导致主流程状态无法推进
        if done and self.flows.filter(status__in=[TicketFlowStatus.RUNNING, TicketFlowStatus.FAILED]).exists():
            logger.warning(_("单据{}仍有未结束的流程，关联单据{}的流程按未完成插入").format(self.id, related_ticket.id))
            done = False
        flow_status = TicketFlowStatus.PENDING if not done else TicketFlowStatus.SUCCEEDED
        Flow.objects.create(
            ticket=self,
            flow_type=FlowType.DELIVERY.value,
            details={"related_ticket": related_ticket.id},
            flow_alias=desc,
            status=flow_status,
        )

    @classmethod
    def create_ticket(
        cls,
        ticket_type: TicketType,
        creator: str,
        bk_biz_id: int,
        remark: str,
        details: Dict[str, Any],
        auto_execute: bool = True,
        send_msg_config: dict = None,
        helpers: list = None,
    ) -> "Ticket":
        """
        自动创建单据
        :param ticket_type: 单据类型
        :param creator: 创建者
        :param bk_biz_id: 业务ID
        :param remark: 备注
        :param details: 单据参数details
        :param auto_execute: 是否自动初始化执行单据
        :param send_msg_config: 消息发送类配置
        :param helpers: 单据协助人
        """

        from backend.ticket.builders import BuilderFactory

        with observe(metrics.ticket_create_duration_histogram, bk_biz_id=bk_biz_id, ticket_type=ticket_type):
            with transaction.atomic():
                config = {"send_msg_config": send_msg_config or {}, "helpers": helpers or []}
                ticket = Ticket.objects.create(
                    group=BuilderFactory.get_builder_cls(ticket_type).group,
                    creator=creator,
                    updater=creator,
                    bk_biz_id=bk_biz_id,
                    ticket_type=ticket_type,
                    remark=remark,
                    details=details,
                    config=config,
                )
                logger.info(_("正在自动创建单据，单据详情: {}").format(ticket.__dict__))
                builder = BuilderFactory.create_builder(ticket)
                builder.patch_ticket_detail()
                builder.init_ticket_flows()

        if auto_execute:
            # 开始单据流程
            from backend.ticket.flow_manager.manager import TicketFlowManager

            logger.info(_("单据{}正在初始化流程").format(ticket.id))
            TicketFlowManager(ticket=ticket).run_next_flow()

        return ticket

    @classmethod
    def create_recycle_ticket(cls, revoke_ticket_id: int, hosts: list, ticket_type: TicketType):
        """
        从一个终止单据派生产生另一个清理单据
        :param revoke_ticket_id: 终止单据ID
        :param hosts: 回收机器列表
        :param ticket_type: 回收单据类型
        """

        from backend.db_meta.models import Machine

        revoke_ticket = Ticket.objects.get(id=revoke_ticket_id)

        # 执行机下架单：无论信号与 post_callback 谁先执行，都按最新 destroyed_exec_hosts 补齐
        if ticket_type == TicketType.RECYCLE_OLD_HOST and revoke_ticket.ticket_type == TicketType.EXEC_HOST_DESTROY:
            from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import (
                collect_exec_host_destroy_recycle_hosts,
            )

            hosts = collect_exec_host_destroy_recycle_hosts(revoke_ticket_id)
            if Ticket.objects.filter(
                ticket_type=TicketType.RECYCLE_OLD_HOST, details__parent_ticket=revoke_ticket_id
            ).exists():
                logger.info(_("单据{}已存在旧主机回收单，跳过重复派发").format(revoke_ticket_id))
                return

        # 已下架回收单据，如果存在元数据主机或者不存在回收主机，则不允许发起回收单据
        if ticket_type == TicketType.RECYCLE_OLD_HOST:
            host_ids = [host["bk_host_id"] for host in hosts]
            if not host_ids:
                logger.error(_("不存在可回收主机，跳过旧主机回收"))
                return

            if Machine.objects.filter(bk_host_id__in=host_ids).exists():
                logger.error(_("回收校验不通过，存在元数据主机: {}").format(host_ids))
                return

        # 对于新机回收，如果未定义revoke flow，则不发起回收单
        if ticket_type == TicketType.RECYCLE_APPLY_HOST:
            flow = revoke_ticket.current_flow()
            if flow.flow_type != FlowType.INNER_FLOW:
                logger.error(_("当前流程并非inner flow，跳过新机回收").format(flow))
                return

            func = flow.get_inner_controller_func()
            if not hasattr(func, RevokeFlowBase.revoke_flow.__name__):
                logger.error(_("{} 未定义revoke_flow，跳过新机回收").format(func.__name__))
                return

        # 主机回收时用于判断是否托管在业务下，mysql需要用到集群类型，别的db则是用db type即可
        def __add_cluster_types(clusters, group):
            if not clusters or group != DBType.MySQL.value:
                return group
            cluster_types = [clusters[cluster_id]["cluster_type"] for cluster_id in clusters]
            if len(set(cluster_types)) == 1:
                return cluster_types[0]
            return group

        # 回收单的创建者为业务第一DBA，协助人为其他DBA，如果没有dba则取原单据创建者
        dba, second_dba, other_dba = DBAdministrator.get_dba_for_db_type(revoke_ticket.bk_biz_id, revoke_ticket.group)
        creator = dba[0] if dba else revoke_ticket.creator
        helpers = [*second_dba, *other_dba]
        # 支持通过终止单据设置立刻执行清理单据
        immediate_recycle = revoke_ticket.details.get("immediate_recycle", False)
        send_msg_config = revoke_ticket.details.get("send_msg_config", None)
        # 创建回收单据流程
        recycle_ticket = Ticket.create_ticket(
            ticket_type=ticket_type,
            creator=creator,
            helpers=helpers,
            bk_biz_id=revoke_ticket.bk_biz_id,
            remark=_("单据{}结束后自动发起{}单据").format(revoke_ticket.id, TicketType.get_choice_label(ticket_type)),
            details={
                "parent_ticket": revoke_ticket_id,
                "parent_ticket_type": revoke_ticket.ticket_type,
                "group": revoke_ticket.group,
                "cluster_type": revoke_ticket.details.get("cluster_type")
                or __add_cluster_types(revoke_ticket.details.get("clusters", {}), revoke_ticket.group),
                "dts_deploy_path": revoke_ticket.details.get("dts_deploy_path", ""),
                "dts_deploy_path_by_host": revoke_ticket.details.get("dts_deploy_path_by_host") or {},
                "recycle_hosts": hosts,
                "immediate_recycle": immediate_recycle,
            },
            send_msg_config=send_msg_config,
        )

        # 对原单据动态插入一个描述flow，关联这个回收单
        revoke_ticket.add_related_ticket(recycle_ticket, done=True)

    @classmethod
    def create_ticket_from_bk_monitor(cls, callback_data):
        """
        从蓝鲸监控告警事件发起创建单据
        """
        from backend.ticket.builders import BuilderFactory

        for ticket_type in callback_data["ticket_types"]:
            alarm_transform_serializer = BuilderFactory.get_builder_cls(ticket_type).alarm_transform_serializer
            if alarm_transform_serializer is None:
                raise AutofixException(_("不支持该类型的单据"))
            ticket_details = alarm_transform_serializer().to_internal_value(callback_data)
            cls.create_ticket(
                ticket_type=ticket_type,
                creator=callback_data["creator"],
                bk_biz_id=callback_data["callback_message"]["event"]["dimensions"]["appid"],
                remark=_("发起故障自愈，告警事件 ID：").format(callback_data["callback_message"]["event"]["id"]),
                details=ticket_details,
            )


class TicketFlowsConfig(AuditedModel):
    """
    单据流程配置，暂时只可配置单据审批、人工确认
    """

    bk_biz_id = models.IntegerField(_("业务ID"), default=0)
    cluster_ids = models.JSONField(_("集群ID列表"), default=list)
    cluster_tags = models.JSONField(_("集群标签列表"), default=list)
    group = models.CharField(_("单据分组类型"), choices=DBType.get_choices(), max_length=LEN_NORMAL)
    ticket_type = models.CharField(_("单据类型"), choices=TicketType.get_choices(), max_length=128)
    # 兼容旧版本保留字段，本版本不再用于业务判断，下个版本再删除。
    editable = models.BooleanField(_("是否支持用户配置"), default=True)
    configs = models.JSONField(_("单据配置 eg: {'need_itsm': false, 'need_manual_confirm': false}"), default=dict)
    remark = models.CharField(_("备注"), max_length=LEN_L_LONG, default=None, null=True)

    class Meta:
        verbose_name_plural = verbose_name = _("单据流程配置(TicketFlowsConfig)")
        indexes = [models.Index(fields=["group"]), models.Index(fields=["bk_biz_id"])]

    @classmethod
    def get_cluster_configs(cls, ticket_type, bk_biz_id, cluster_ids):
        """
        获取集群生效的流程配置。

        匹配规则：
        1. 单个集群的匹配优先级：集群精确配置 > 标签配置 > 业务默认配置 > 平台默认配置。
        2. 业务默认配置指 cluster_ids=[] 且 cluster_tags=[] 且 bk_biz_id != 0的自定义配置；仅在集群配置和标签配置都未命中时使用。
        3. 若当前业务没有业务默认配置，则业务默认使用平台默认配置。
        4. 同一维度允许多条配置，按 update_at 倒序匹配，优先使用最新命中的配置。
        5. 同一条标签配置内，同一个 tag_key 下多个 tag_value 是 OR 关系，不同 tag_key 之间是 AND 关系。
        6. 标签值为 CLUSTER_TAG_WILDCARD_VALUE 时，表示集群在该 tag_key 下存在任意标签值即可命中该 key。
        7. '人工确认'配置统一用平台默认配置
        """
        # 流程优先级：集群维度 > 标签维度 > 业务维度 > 平台维度
        # 全局配置
        from backend.db_meta.models import Cluster

        global_cfg = cls.objects.get(bk_biz_id=PLAT_BIZ_ID, ticket_type=ticket_type)

        def with_global_manual_confirm(config):
            # '人工确认'配置统一用平台默认配置
            need_manual_confirm_key = FlowTypeConfig.NEED_MANUAL_CONFIRM.value
            config.configs = {
                **config.configs,
                need_manual_confirm_key: global_cfg.configs.get(need_manual_confirm_key),
            }
            return config

        # 当前业务下该单据类型的所有配置；cluster_ids/cluster_tags 均为空的记录是业务默认配置。
        biz_configs = cls.objects.filter(bk_biz_id=bk_biz_id, ticket_type=ticket_type)
        biz_cfg = biz_configs.filter(cluster_ids=[], cluster_tags=[]).first() or global_cfg
        # 同一个 ticket_type 允许存在多条集群/标签子配置，按更新时间倒序匹配，优先使用最新配置。
        cluster_configs = list(biz_configs.exclude(cluster_ids=[]).order_by("-update_at"))
        tag_configs = list(biz_configs.exclude(cluster_tags=[]).order_by("-update_at"))

        # 单据不涉及集群，无法匹配集群/标签维度，直接返回业务默认配置或平台默认配置。
        if not cluster_ids:
            return [with_global_manual_confirm(biz_cfg)]

        # 集群维度为精确匹配：当前 cluster_id 出现在配置的 cluster_ids 中即命中。
        # cluster_cfg.cluster_ids 存储的是 [{"id": 1, "immute_domain": "..."}]
        cluster_cfg_rule_list = [
            (cluster_cfg, {cluster["id"] for cluster in cluster_cfg.cluster_ids}) for cluster_cfg in cluster_configs
        ]
        # 将一条标签配置的 cluster_tags 按 tag_key 分组：
        # 1. 同一个 tag_key 下多个 tag_value 是 OR 关系；
        # 2. 同一条配置里的不同 tag_key 之间在 match_tag_rules 中按 AND 关系判断。
        tag_cfg_rule_list = []
        for tag_cfg in tag_configs:
            tag_cfg_rules = defaultdict(set)
            for tag in tag_cfg.cluster_tags:
                tag_key = tag.get("tag_key")
                tag_value = tag.get("tag_value")
                if tag_key is None or tag_value is None:
                    continue
                tag_cfg_rules[tag_key].add(tag_value)
            tag_cfg_rule_list.append((tag_cfg, tag_cfg_rules))

        # 查询当前单据涉及的集群标签，整理成 {cluster_id: {tag_key: {tag_value1, tag_value2}}}，便于和 tag_cfg_rules 对比。
        cluster_tag_map = {}
        for cluster in Cluster.objects.prefetch_related("tags").filter(id__in=cluster_ids):
            cluster_tag_map[cluster.id] = defaultdict(set)
            for tag in cluster.tags.all():
                cluster_tag_map[cluster.id][tag.key].add(tag.value)

        def match_tag_rules(cluster_id, tag_cfg_rules):
            # tag_cfg_rules 为一条 TicketFlowsConfig 的 cluster_tags 字段按 tag_key 分组后的匹配规则。
            cluster_tags = cluster_tag_map.get(cluster_id, {})

            for tag_key, tag_values in tag_cfg_rules.items():
                cluster_tag_values = cluster_tags.get(tag_key, set())
                # 单个 tag_key 命中条件：
                # 1. 配置值包含通配符，且集群在该 tag_key 下存在任意标签值；
                # 2. 或者集群该 tag_key 下的标签值与配置值存在交集。
                tag_value_matched = (CLUSTER_TAG_WILDCARD_VALUE in tag_values and bool(cluster_tag_values)) or bool(
                    cluster_tag_values & tag_values
                )
                if not tag_value_matched:
                    # 同一条标签配置里的不同 tag_key 是 AND 关系，有任意 tag_key 不命中则整条配置不生效。
                    return False
            return True

        def get_matched_tag_cfg(cluster_id):
            # tag_cfg_rule_list 已按 update_at 倒序排列，返回第一条命中的标签配置。
            for tag_cfg, tag_cfg_rules in tag_cfg_rule_list:
                if tag_cfg_rules and match_tag_rules(cluster_id, tag_cfg_rules):
                    return tag_cfg
            return None

        def get_matched_cluster_cfg(cluster_id):
            # cluster_cfg_rule_list 已按 update_at 倒序排列，返回第一条包含该 cluster_id 的集群配置。
            for cluster_cfg, cluster_cfg_ids in cluster_cfg_rule_list:
                if cluster_id in cluster_cfg_ids:
                    return cluster_cfg
            return None

        cluster_configs = []
        for cluster_id in cluster_ids:
            # 单个集群只有在集群配置和标签配置都未命中时，才使用业务默认配置或平台默认配置。
            matched_cfg = get_matched_cluster_cfg(cluster_id) or get_matched_tag_cfg(cluster_id) or biz_cfg
            cluster_configs.append(with_global_manual_confirm(matched_cfg))
        return cluster_configs

    @classmethod
    def get_config(cls, ticket_type):
        """获取平台配置"""
        global_cfg = cls.objects.get(bk_biz_id=PLAT_BIZ_ID, ticket_type=ticket_type)
        return global_cfg


class ClusterOperateRecordManager(models.Manager):
    def filter_actives(self, cluster_id, *args, **kwargs):
        """获得集群正在运行的单据记录"""
        return self.filter(
            cluster_id=cluster_id,
            ticket__status__in=[TicketStatus.RUNNING, TicketStatus.INNER_TODO, TicketStatus.FAILED],
            *args,
            **kwargs,
        )

    def filter_inner_actives(self, cluster_id, *args, **kwargs):
        """
        获取集群正在 运行/失败 的inner flow的单据记录。此时认为集群会在互斥阶段
        todo 下版本废弃
        """
        # 排除特定的单据，如自身单据重试排除自身
        exclude_ticket_ids = kwargs.pop("exclude_ticket_ids", [])
        return (
            self.select_related("ticket")
            .filter(
                cluster_id=cluster_id,
                flow__flow_type=FlowType.INNER_FLOW,
                flow__status__in=[TicketFlowStatus.RUNNING, TicketFlowStatus.FAILED],
                *args,
                **kwargs,
            )
            .exclude(flow__ticket_id__in=exclude_ticket_ids)
        )

    @transaction.atomic()
    def filter_inner_actives_with_lock(self, cluster_id, *args, **kwargs):
        """
        获取集群正在 运行/失败 的inner flow的单据记录。此时认为集群会在互斥阶段
        这里读取加锁，避免并发产生异常
        """

        # 排除特定的单据，如自身单据重试排除自身
        exclude_ticket_ids = kwargs.pop("exclude_ticket_ids", [])
        return (
            self.select_related("ticket")
            .select_for_update()
            .filter(
                cluster_id=cluster_id,
                flow__flow_type=FlowType.INNER_FLOW,
                flow__status__in=[TicketFlowStatus.RUNNING, TicketFlowStatus.FAILED],
                *args,
                **kwargs,
            )
            .exclude(flow__ticket_id__in=exclude_ticket_ids)
        )

    def get_cluster_active_operations(self, cluster_id, **kwargs):
        """集群上的正在运行任务的操作列表"""
        return [r.summary for r in self.filter_actives(cluster_id, **kwargs)]

    def has_exclusive_operations(self, ticket_type, cluster_id, **kwargs):
        """
        判断当前单据类型与集群正在进行中的单据是否互斥
        todo 目前没有调用，下版本废弃，全面用has_exclusive_operations_with_lock方法
        """
        active_records = self.filter_inner_actives(cluster_id, **kwargs)
        exclusive_ticket_map = self.get_exclusive_ticket_map()
        exclusive_infos = []
        for record in active_records:
            # 优化判断活跃record的解锁信息，如果能命中，就改记录不产生互斥行为
            if "*" in record.unlock_ticket_type_condition or ticket_type in record.unlock_ticket_type_condition:
                # *号表示全解锁, 或者此时单据类型在解锁范围，跳过
                continue
            active_ticket_type = record.ticket.ticket_type
            # 记录互斥信息。不存在互斥表默认为互斥
            if exclusive_ticket_map.get(ticket_type, {}).get(active_ticket_type, True):
                exclusive_infos.append({"exclusive_ticket": record.ticket, "root_id": record.flow.flow_obj_id})
        return exclusive_infos

    @transaction.atomic()
    def has_exclusive_operations_with_lock(self, ticket_type, cluster_id, **kwargs):
        """
        判断当前单据类型与集群正在进行中的单据是否互斥
        这里检查是加锁处理
        """
        active_records = self.filter_inner_actives_with_lock(cluster_id, **kwargs)
        exclusive_ticket_map = self.get_exclusive_ticket_map()
        exclusive_infos = []
        for record in active_records:
            # 优化判断活跃record的解锁信息，如果能命中，就改记录不产生互斥行为
            if "*" in record.unlock_ticket_type_condition or ticket_type in record.unlock_ticket_type_condition:
                # *号表示全解锁, 或者此时单据类型在解锁范围，跳过
                continue
            active_ticket_type = record.ticket.ticket_type
            # 记录互斥信息。不存在互斥表默认为互斥
            if exclusive_ticket_map.get(ticket_type, {}).get(active_ticket_type, True):
                exclusive_infos.append({"exclusive_ticket": record.ticket, "root_id": record.flow.flow_obj_id})
        return exclusive_infos

    @staticmethod
    def get_exclusive_ticket_map(force=False):
        """获取单据互斥状态表, force为True表示强制刷新"""
        exclusive_map = SystemSettings.get_setting_value(key=SystemSettingsEnum.EXCLUSIVE_TICKET_MAP, default={})
        if exclusive_map and not force:
            return exclusive_map

        exclusive_map = defaultdict(dict)
        exclusive_matrix = ExcelHandler.paser_matrix(EXCLUSIVE_TICKET_EXCEL_PATH)
        # 缓存 label -> value 的解析结果，避免对同一标签重复触发 get_choice_value 的全量惰性翻译扫描
        label_value_map = {TicketType.get_choice_label(v): v for v in TicketType.get_values()}

        for row_label, inner_dict in exclusive_matrix.items():
            for col_label, value in inner_dict.items():
                row_key, col_key = label_value_map[row_label], label_value_map[col_label]
                exclusive_map[row_key][col_key] = value == "N"

        SystemSettings.insert_setting_value(
            key=SystemSettingsEnum.EXCLUSIVE_TICKET_MAP, value=exclusive_map, value_type="dict"
        )
        return exclusive_map


class ClusterOperateRecord(AuditedModel):
    """
    集群操作记录
    """

    cluster_id = models.IntegerField(_("集群ID"))
    flow = models.ForeignKey("Flow", help_text=_("关联流程任务"), on_delete=models.CASCADE)
    ticket = models.ForeignKey("Ticket", help_text=_("关联工单"), on_delete=models.CASCADE)
    unlock_ticket_type_condition = models.JSONField(
        default=list, help_text=_("流程运行中解锁的单据类型，默认空list，运行中保持互斥条件，如果使用'*', 表示全解锁，每个元素应该是平台定义好的ticket_type")
    )
    is_pause = models.BooleanField(default=False, help_text=_("代表记录是否处于暂停待执行的节点中"))
    objects = ClusterOperateRecordManager()

    class Meta:
        # cluster_id, flow和ticket组成唯一性校验
        unique_together = (("cluster_id", "flow", "ticket"),)

    @property
    def summary(self):
        return {
            "operator": self.creator,
            "cluster_id": self.cluster_id,
            "flow_id": self.flow.id,
            "ticket_id": self.ticket.id,
            "ticket_type": self.ticket.ticket_type,
            "title": str(TicketType.get_choice_label(self.ticket.ticket_type)),
            "status": self.ticket.status,
        }

    @classmethod
    def get_cluster_records_map(cls, cluster_ids: List[int]):
        """获取集群与操作记录之间的映射关系"""
        records = (
            cls.objects.select_related("ticket", "flow")
            .filter(cluster_id__in=cluster_ids, ticket__status__in=TICKET_RUNNING_STATUS_SET)
            .order_by("-update_at")
        )
        cluster_operate_records_map: Dict[int, List] = defaultdict(list)
        for record in records:
            cluster_operate_records_map[record.cluster_id].append(record.summary)
        return cluster_operate_records_map

    def unlock_ticket_type_operations(self, unlock_ticket_type_list: list = None):
        """
        给运行的单据中对某些单据类型解锁
        @param unlock_ticket_type_list: 解锁列表
        """
        if unlock_ticket_type_list is None:
            # 如果不传默认，全解锁
            unlock_ticket_type_list = ["*"]

        if not isinstance(unlock_ticket_type_list, list):
            raise TypeError(_("参数必须是列表类型"))

        if "*" in unlock_ticket_type_list:
            self.unlock_ticket_type_condition = ["*"]
            self.save()
            return
        old_list = self.unlock_ticket_type_condition
        # 去重合并保存
        self.unlock_ticket_type_condition = list(set(old_list + unlock_ticket_type_list))
        self.save()
        return

    def remove_unlock_ticket_type_config_operations(self, remove_ticket_type_list: list = None):
        """
        给运行的单据中对某些单据类型解锁
        @param remove_ticket_type_list: 移除解锁列表
        """
        if remove_ticket_type_list is None:
            # 如果不传默认，全解锁
            remove_ticket_type_list = []

        if not isinstance(remove_ticket_type_list, list):
            raise TypeError(_("参数必须是列表类型"))

        if "*" in remove_ticket_type_list:
            # *号代表全部移除
            self.unlock_ticket_type_condition = []
            self.save()
            return
        old_list = self.unlock_ticket_type_condition
        # 去重合并保存
        self.unlock_ticket_type_condition = list(set(old_list) - set(remove_ticket_type_list))
        self.save()
        return

    @transaction.atomic()
    def has_exclusive_operations_pause(self):
        """
        在暂停节点中，
        判断当前单据类型与集群正在进行中的单据是否互斥
        这里判断流程是否在暂停节点的状态
        如果没有产生互斥，则暂停节点可以运行，同时记录的is_pause=False
        排除自身的单据id
        """
        exclusive_infos = self.__class__.objects.has_exclusive_operations_with_lock(
            self.ticket.ticket_type, self.cluster_id, is_pause=False, exclude_ticket_ids=[self.ticket.id]
        )
        if not exclusive_infos:
            # 表示当前没有互斥单据, 可以运行
            self.is_pause = False
            self.save()
            return True, []
        # 表示存在互斥单据，且不在pause状态的
        return False, exclusive_infos

    @transaction.atomic()
    def update_is_pause_with_pause(self):
        """
        流程暂停时，相关的记录设置is_pause=True
        """
        self.is_pause = True
        self.save()


class InstanceOperateRecordManager(models.Manager):
    REBOOT_TICKET_TYPES = {
        TicketType.ES_REBOOT,
        TicketType.KAFKA_REBOOT,
        TicketType.HDFS_REBOOT,
        TicketType.INFLUXDB_REBOOT,
        TicketType.PULSAR_REBOOT,
        TicketType.RIAK_CLUSTER_REBOOT,
        TicketType.DORIS_REBOOT,
    }

    def filter_actives(self, instance_id, **kwargs):
        return self.filter(
            instance_id=instance_id,
            ticket__status=TicketStatus.RUNNING,
            **kwargs,
        )

    def get_locking_operations(self, instance_id, **kwargs):
        """实例上的锁定操列表"""
        return [r.summary for r in self.filter_actives(instance_id, **kwargs)]

    def has_locked_operations(self, instance_id, **kwargs):
        """是否有锁定实例的操作在执行"""
        return self.filter_actives(instance_id, **kwargs).exists()


class InstanceOperateRecord(AuditedModel):
    """
    实例操作记录
    TODO: 是否考虑定期清理
    """

    # 如果是大数据，可以将storage_instance的id作为instance_id存入，如果是其他集群，则将bk_host_id:port存入。
    # 原则上将bk_host_id:port存入是最好的，目前只是兼容大数据的设计
    instance_id = models.CharField(_("实例ID"), max_length=128)

    flow = models.ForeignKey("Flow", help_text=_("关联流程任务"), on_delete=models.CASCADE)
    ticket = models.ForeignKey("Ticket", help_text=_("关联工单"), on_delete=models.CASCADE)

    objects = InstanceOperateRecordManager()

    @property
    def summary(self):
        return {
            "operator": self.creator,
            "instance_id": self.instance_id,
            "flow_id": self.flow.id,
            "ticket_id": self.ticket.id,
            "ticket_type": self.ticket.ticket_type,
            "title": self.ticket.get_ticket_type_display(),
            "status": self.ticket.status,
        }

    @classmethod
    def get_instance_records_map(cls, instance_ids: List[Union[int, str]]):
        """获取实例与操作记录之间的映射关系??????"""
        records = InstanceOperateRecord.objects.select_related("ticket").filter(
            instance_id__in=instance_ids, ticket__status__in=TICKET_RUNNING_STATUS_SET
        )
        instance_operator_record_map: Dict[int, List] = defaultdict(list)
        for record in records:
            instance_operator_record_map[record.instance_id].append(record.summary)
        return instance_operator_record_map
