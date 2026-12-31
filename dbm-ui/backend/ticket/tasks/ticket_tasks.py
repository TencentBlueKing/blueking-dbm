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
import os
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Union

from celery import shared_task
from celery.result import AsyncResult
from django.core.cache import cache
from django.db.models import Max, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _

from backend import env
from backend.bk_dataview.grafana.constants import DASHBOARD_APP_ID, DASHBOARD_JSON_PATH
from backend.components import BKMonitorV3Api
from backend.components.bklog.handler import BKLogHandler
from backend.configuration.constants import PLAT_BIZ_ID, DBType, SystemSettingsEnum
from backend.configuration.models import BizSettings, DBAdministrator, SystemSettings
from backend.constants import DEFAULT_SYSTEM_USER
from backend.core import notify
from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster, StorageInstance
from backend.db_services.cmdb.biz import get_resource_biz
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.db_services.dbresource.models import ResourceReplenishRecord
from backend.db_services.dbresource.serializers import ResourceHcmReplenishSerializer
from backend.exceptions import ApiResultError
from backend.ticket.builders.common.base import fetch_cluster_ids
from backend.ticket.builders.common.constants import MYSQL_CHECKSUM_TABLE, MySQLDataRepairTriggerMode
from backend.ticket.constants import (
    FLOW_TASK_TYPES,
    TICKET_EXPIRE_DEFAULT_CONFIG,
    TODO_RUNNING_STATUS,
    FlowErrCode,
    FlowType,
    FlowTypeConfig,
    TicketExpireType,
    TicketFlowStatus,
    TicketStatus,
    TicketType,
    TodoType,
)
from backend.ticket.exceptions import TicketTaskTriggerException
from backend.ticket.models import Todo
from backend.ticket.models.ticket import Flow, FlowSummary, Ticket, TicketFlowsConfig, TodoStatus
from backend.ticket.tasks.notice import get_mail_context, get_rtx_context
from backend.utils.time import date2str

logger = logging.getLogger("root")


class TicketTask(object):
    """关联单据的异步任务集合类"""

    def __init__(self, ticket_id: int) -> None:
        self.ticket = Ticket.objects.get(id=ticket_id)

    def run_next_flow(self) -> None:
        """调用单据下一流程"""
        logger.info(f"{self.ticket.current_flow().flow_alias} has done, run next flow....")

        from backend.ticket.flow_manager.manager import TicketFlowManager

        TicketFlowManager(ticket=self.ticket).run_next_flow()

    @classmethod
    def retry_exclusive_inner_flow(cls) -> None:
        """重试互斥错误的inner flow"""
        from backend.ticket.flow_manager.inner import InnerFlow

        to_retry_flows = Flow.objects.filter(err_code=FlowErrCode.AUTO_EXCLUSIVE_ERROR)
        if not to_retry_flows:
            return

        logger.info(
            f"Automatically retry the mutually exclusive flow, "
            f"there are still {to_retry_flows.count()} flows waiting to be retried...."
        )

        for flow in to_retry_flows:
            InnerFlow(flow_obj=flow).retry()

    @classmethod
    def auto_create_data_repair_ticket(cls):
        """根据例行校验的结果自动创建修复单据"""

        # 例行时间校验默认间隔一天
        now = datetime.now(timezone.utc).astimezone()
        start_time, end_time = now - timedelta(days=1), now

        total_checksum_logs = BKLogHandler.query_logs(
            collector="mysql_checksum_result", start_time=start_time, end_time=end_time, query_string="*", size=-1
        )
        # 根据集群ID聚合日志，提前跳过校验一致的log
        cluster__checksum_logs_map: Dict[int, List[Dict]] = defaultdict(list)
        for log in total_checksum_logs:
            if log["master_crc"] == log["this_crc"] and log["master_cnt"] == log["this_cnt"]:
                continue
            cluster__checksum_logs_map[log["cluster_id"]].append(log)

        cluster_map = {c.id: c for c in Cluster.objects.filter(id__in=list(cluster__checksum_logs_map.keys()))}
        biz__db_type__repair_infos: Dict[int, Dict[DBType, List]] = defaultdict(lambda: defaultdict(list))

        # 为每个待修复的集群生成修复单据
        for cluster_id, checksum_logs in cluster__checksum_logs_map.items():
            # 忽略不在dbm meta信息中的集群
            if cluster_id not in cluster_map:
                logger.error(_("无法在dbm meta中查询到集群{}的相关信息，请排查该集群的状态".format(cluster_id)))
                continue

            cluster = cluster_map[cluster_id]
            logger.info(_("为集群{}生成修复单据信息".format(cluster.immute_domain)))

            # 获取logs中的ip:port实例
            inst_filter_list = []
            for log in checksum_logs:
                inst_filter_list.append(f"{log['ip']}:{log['port']}")
                inst_filter_list.append(f"{log['master_ip']}:{log['master_port']}")
            # 过滤需要进行修复的实例
            ip_port__instance_id_map: Dict[str, StorageInstance] = {
                f"{inst.machine.ip}:{inst.port}": inst
                for inst in StorageInstance.objects.select_related("machine").filter(cluster=cluster_id)
                if f"{inst.machine.ip}:{inst.port}" in inst_filter_list
            }

            data_repair_infos: List[Dict[str, Any]] = []
            master_slave_exists: Dict[str, Dict[str, bool]] = defaultdict(lambda: defaultdict(bool))
            for log in checksum_logs:
                master_ip_port, slave_ip_port = (
                    f"{log['master_ip']}:{log['master_port']}",
                    f"{log['ip']}:{log['port']}",
                )
                # 如果在meta信息中查询不出master或slave，则跳过
                if (
                    master_ip_port not in ip_port__instance_id_map.keys()
                    or slave_ip_port not in ip_port__instance_id_map.keys()
                ):
                    continue

                # 如果数据校验一致 or 重复的主从对，则跳过
                is_consistent = log["master_crc"] == log["this_crc"] and log["master_cnt"] == log["this_cnt"]
                if is_consistent or master_slave_exists[master_ip_port][slave_ip_port]:
                    continue

                # 标记需要检验的master/slave，并缓存到修复信息中
                master_slave_exists[master_ip_port][slave_ip_port] = True
                master = ip_port__instance_id_map[master_ip_port]
                master_data_repair_info = {
                    "id": master.id,
                    "bk_biz_id": log["bk_biz_id"],
                    "ip": log["master_ip"],
                    "port": log["master_port"],
                    "bk_host_id": master.machine.bk_host_id,
                    "bk_cloud_id": master.machine.bk_cloud_id,
                }
                slave = ip_port__instance_id_map[slave_ip_port]
                slave_data_repair_info = {
                    "id": slave.id,
                    "bk_biz_id": log["bk_biz_id"],
                    "ip": log["ip"],
                    "port": log["port"],
                    "bk_host_id": slave.machine.bk_host_id,
                    "bk_cloud_id": slave.machine.bk_cloud_id,
                    "is_consistent": is_consistent,
                }
                # 注意这里要区别集群类型
                if cluster.cluster_type == ClusterType.TenDBCluster or not data_repair_infos:
                    data_repair_infos.append({"master": master_data_repair_info, "slaves": [slave_data_repair_info]})
                elif cluster.cluster_type == ClusterType.TenDBHA:
                    data_repair_infos[0]["slaves"].append(slave_data_repair_info)

            # 如果不存在需要修复的slave，则跳过
            if not data_repair_infos:
                logger.info(_("集群{}数据校验正确，不需要进行数据修复".format(cluster_id)))
                continue

            # 获取修复单据详情信息
            ticket_infos = [
                {"cluster_id": cluster_id, "master": data_info["master"], "slaves": data_info["slaves"]}
                for data_info in data_repair_infos
            ]
            db_type = ClusterType.cluster_type_to_db_type(cluster.cluster_type)
            biz__db_type__repair_infos[cluster.bk_biz_id][db_type].extend(ticket_infos)

        # 构造修复单据
        for biz, db_type__repair_infos in biz__db_type__repair_infos.items():
            for db_type, repair_infos in db_type__repair_infos.items():
                dba, second_dba, other_dba = DBAdministrator.get_dba_for_db_type(biz, db_type)
                ticket_details = {
                    # "非innodb表是否修复"这个参数与校验保持一致，默认为false
                    "is_sync_non_innodb": False,
                    "is_ticket_consistent": False,
                    "checksum_table": MYSQL_CHECKSUM_TABLE,
                    "trigger_type": MySQLDataRepairTriggerMode.ROUTINE.value,
                    "start_time": date2str(start_time),
                    "end_time": date2str(end_time),
                    "infos": [
                        {
                            "cluster_id": data_info["cluster_id"],
                            "master": data_info["master"],
                            "slaves": data_info["slaves"],
                        }
                        for data_info in repair_infos
                    ],
                }
                ticket_type = getattr(TicketType, f"{db_type.upper()}_DATA_REPAIR")
                _create_ticket.apply_async(
                    kwargs={
                        "ticket_type": ticket_type,
                        "creator": dba[0],
                        "bk_biz_id": biz,
                        "remark": _("集群存在数据不一致，自动创建的数据修复单据"),
                        "details": ticket_details,
                        "helpers": [*second_dba, *other_dba],
                    }
                )

    @classmethod
    def auto_clear_expire_flow(cls):
        """清理过期的单据和flow，避免重试带来问题"""
        from backend.ticket.handler import TicketHandler
        from backend.ticket.models import Todo

        # 一次批量只操作100个单据
        batch = 100
        now = datetime.now(timezone.utc)
        # 只考虑平台级别的过期配置，暂不考虑业务和集群粒度
        ticket_configs = TicketFlowsConfig.objects.filter(bk_biz_id=PLAT_BIZ_ID)
        ticket_type__config = {config.ticket_type: config for config in ticket_configs}

        # Flow 驱动类型：候选单据来自运行中的 Flow，计时起点取对应等待环节待办的 create_at
        expire_type_flow_filter_map = {
            # 待审批
            TicketExpireType.ITSM: Q(flow_type=FlowType.BK_ITSM, status=TicketFlowStatus.RUNNING),
            # 待确认
            TicketExpireType.PAUSE: Q(flow_type=FlowType.PAUSE, status=TicketFlowStatus.RUNNING),
        }
        expire_type_flow_todo_filter_map = {
            TicketExpireType.ITSM: Q(
                type=TodoType.ITSM,
                status__in=TODO_RUNNING_STATUS,
                flow__flow_type=FlowType.BK_ITSM.value,
                flow__status=TicketFlowStatus.RUNNING,
            ),
            TicketExpireType.PAUSE: Q(
                type=TodoType.APPROVE,
                status__in=TODO_RUNNING_STATUS,
                flow__flow_type=FlowType.PAUSE.value,
                flow__status=TicketFlowStatus.RUNNING,
            ),
        }
        # Todo 驱动类型：候选单据与计时起点同源，一次聚合查询取每个单据最新等待环节待办的 create_at
        expire_type_todo_filter_map = {
            # 待继续
            TicketExpireType.FLOW_TODO: Q(type=TodoType.INNER_APPROVE, status__in=TODO_RUNNING_STATUS),
            # 定时中
            TicketExpireType.TIMER: Q(type=TodoType.TIMER, status__in=TODO_RUNNING_STATUS),
            # 待补货
            TicketExpireType.RESOURCE_REPLENISH: Q(type=TodoType.RESOURCE_REPLENISH, status__in=TODO_RUNNING_STATUS),
            # 待确认修改
            TicketExpireType.CONFIRM_MODIFY: Q(type=TodoType.CONFIRM_MODIFY, status__in=TODO_RUNNING_STATUS),
        }

        def get_ticket_infos(expire_type):
            """返回超时计时所需的 (ticket_id, ticket_type, 计时起点) 列表。

            计时起点取当前等待环节对应待办的创建时间(todo.create_at)，单据保存/重新编辑不会刷新它；
            已失败的任务流程取失败 Flow 的更新时间，避免流程未生成 INNER_FAILED 待办时被漏掉。
            """
            if expire_type == TicketExpireType.INNER_FLOW:
                start_at_map = dict(
                    Flow.objects.filter(flow_type__in=FLOW_TASK_TYPES, status=TicketFlowStatus.FAILED)
                    .order_by("ticket_id", "update_at")
                    .values_list("ticket_id", "update_at")
                )
            elif expire_type in expire_type_todo_filter_map:
                start_at_map = {
                    item["ticket_id"]: item["start_at"]
                    for item in Todo.objects.filter(expire_type_todo_filter_map[expire_type])
                    .values("ticket_id")
                    .annotate(start_at=Max("create_at"))
                }
            else:
                ticket_ids = list(
                    Flow.objects.filter(expire_type_flow_filter_map[expire_type]).values_list("ticket_id", flat=True)
                )
                # 同一单据存在多条候选待办时，按 create_at 升序后覆盖，取最新创建的一条作为当前等待环节
                start_at_map = dict(
                    Todo.objects.filter(ticket_id__in=ticket_ids)
                    .filter(expire_type_flow_todo_filter_map[expire_type])
                    .order_by("ticket_id", "create_at")
                    .values_list("ticket_id", "create_at")
                )
            tickets = Ticket.objects.filter(id__in=start_at_map.keys()).values("id", "ticket_type")
            return [(ticket["id"], ticket["ticket_type"], start_at_map[ticket["id"]]) for ticket in tickets]

        def find_expire_flow_tickets(expire_type, ticket_infos):
            """获取超时过期的单据"""
            for ticket_id, ticket_type, start_at in ticket_infos:
                if ticket_type not in ticket_type__config:
                    continue
                cnf = ticket_type__config[ticket_type]
                expire = cnf.configs.get(FlowTypeConfig.EXPIRE_CONFIG, {}).get(
                    expire_type
                ) or TICKET_EXPIRE_DEFAULT_CONFIG.get(expire_type)
                # -1表示无限制，不参与终止
                if expire > 0 and start_at < now - timedelta(days=expire):
                    expire_ticket_ids.append(ticket_id)

        def notify_expire_tickets(expire_type, ticket_infos):
            """获取即将超时需要提醒的单据"""
            deadline_hours = [3, 72]

            for hour in deadline_hours:
                for ticket_id, ticket_type, start_at in ticket_infos:
                    if ticket_type not in ticket_type__config:
                        continue
                    cnf = ticket_type__config[ticket_type]
                    expire = cnf.configs.get(FlowTypeConfig.EXPIRE_CONFIG, {}).get(
                        expire_type
                    ) or TICKET_EXPIRE_DEFAULT_CONFIG.get(expire_type)
                    # -1表示无限制，不参与提醒
                    if expire < 0:
                        continue
                    # 超时提醒的区间是1小时，左闭右开，
                    # 即 terminate - hour - 1 <= now < terminate - hour; terminate = start_at + expire_days
                    st = now - timedelta(days=expire) + timedelta(hours=hour)
                    ed = now - timedelta(days=expire) + timedelta(hours=hour + 1)
                    if st <= start_at < ed:
                        notify.send_msg.apply_async(args=(ticket_id, hour))

        # 根据超时保护类型，获取需要过期处理的单据
        expire_ticket_ids = []
        for expire_type in TicketExpireType.get_values():
            ticket_infos = get_ticket_infos(expire_type)
            find_expire_flow_tickets(expire_type, ticket_infos)
            notify_expire_tickets(expire_type, ticket_infos)

        # 终止单据
        remark = _("超时自动终止")
        TicketHandler.revoke_ticket(ticket_ids=expire_ticket_ids[:batch], operator=DEFAULT_SYSTEM_USER, remark=remark)

    @classmethod
    def auto_clear_unexecuted_redis_backup_auto_ticket(cls):
        """
        周期巡检自动提交的 Redis 备份单据：若超过约定时间 DBA 仍未触发执行，则自动终止。

        不使用 Celery 长 countdown/eta，避免 broker 未持久化、worker 重启或 visibility_timeout
        配置不当导致的延迟任务丢失/重复投递问题。
        """
        from backend.ticket.handler import TicketHandler

        batch = 100
        candidate_limit = 500
        now = timezone.now()
        waiting_for_operator_status = [
            TicketStatus.PENDING,
            TicketStatus.APPROVE,
            TicketStatus.TODO,
            TicketStatus.RESOURCE_REPLENISH,
            TicketStatus.INNER_TODO,
        ]
        tickets = Ticket.objects.filter(
            ticket_type=TicketType.REDIS_BACKUP_AUTO,
            status__in=waiting_for_operator_status,
            details__has_key="auto_terminate_at",
        ).values("id", "details")[:candidate_limit]
        ticket_ids = []
        for ticket in tickets:
            auto_terminate_at = parse_datetime(ticket["details"].get("auto_terminate_at", ""))
            if not auto_terminate_at:
                continue
            if timezone.is_naive(auto_terminate_at):
                auto_terminate_at = timezone.make_aware(auto_terminate_at, timezone.get_current_timezone())
            if auto_terminate_at <= now:
                ticket_ids.append(ticket["id"])
            if len(ticket_ids) >= batch:
                break

        if not ticket_ids:
            return

        logger.info(_("自动终止超时未执行的 Redis 备份单据，ticket_ids={}").format(ticket_ids))
        TicketHandler.revoke_ticket(
            ticket_ids=ticket_ids,
            operator=DEFAULT_SYSTEM_USER,
            remark=_("自动提交的 Redis 备份单据超过约定时间 DBA 未触发执行，系统自动终止"),
        )

    @classmethod
    def auto_create_replenish_ticket(cls):
        """自动创建补货单据"""

        # 如果有正在进行的补货记录，则跳过（与手动提单防重逻辑一致）
        if ResourceReplenishRecord.is_latest_running():
            logger.info(_("有正在进行的补货记录，跳过自动补货"))
            return

        # 获取最新的资源水位数据
        water_level_data = ResourceHandler.calc_resource_water_level()
        water_level_infos = water_level_data["water_level"]
        operator = SystemSettings.get_setting_value(SystemSettingsEnum.HCM_REPLENISH_MAINTAINER) or DEFAULT_SYSTEM_USER

        # 根据参考水位和资源水位计算补货数量
        replenish_infos = []
        for info in water_level_infos:
            count = info["machine_refer_count"] - info["resource_count"]
            if count <= 0:
                continue

            # 完善补货信息
            info.update(count=count, operator=operator)
            slz = ResourceHcmReplenishSerializer(data=info)
            slz.is_valid()
            replenish_infos.append(slz.data)

        if not replenish_infos:
            return

        # 创建补货单据
        bk_biz_id = get_resource_biz()
        remark = _("资源池自动补货单")
        ResourceHandler.create_replenish(operator, bk_biz_id, replenish_infos, remark)


# ----------------------------- 异步执行任务函数 ----------------------------------------
@shared_task
def _create_ticket(
    ticket_type, creator, bk_biz_id, remark, details, auto_execute=True, send_msg_config=None, helpers=None
) -> None:
    """创建一个新单据"""
    Ticket.create_ticket(ticket_type, creator, bk_biz_id, remark, details, auto_execute, send_msg_config, helpers)


@shared_task
def _apply_ticket_task(ticket_id: int, func_name: str, params: dict):
    """执行异步任务函数体"""
    params = params or {}
    getattr(TicketTask(ticket_id=ticket_id), func_name)(**params)


def apply_ticket_task(
    ticket_id: int, func_name: str, params: dict = None, eta: Union[int, datetime] = None
) -> AsyncResult:
    """执行异步任务"""
    if not eta:
        logger.info(_("任务{}立即执行").format(func_name))
        res = _apply_ticket_task.apply_async((ticket_id, func_name, params))
    else:
        logger.info(_("任务{}定时执行，定时触发时间:{}").format(func_name, eta))
        if isinstance(eta, datetime):
            # 注意⚠️：如果传入的是无时区datetime，需要手动将美国时间转化成对应当前服务器时区时间，在settings设置的时区只对周期任务生效
            # eta = eta + (datetime.utcnow() - datetime.now())
            res = _apply_ticket_task.apply_async((ticket_id, func_name, params), eta=eta)
        elif isinstance(eta, int):
            res = _apply_ticket_task.apply_async((ticket_id, func_name, params), countdown=eta)
        else:
            raise TicketTaskTriggerException(_("不支持的定时类型: {}").format(eta))

    return res


@shared_task
def create_recycle_ticket(revoke_ticket_id: int, recycle_hosts: list, recycle_type: TicketType):
    """创建主机回收单据"""
    Ticket.create_recycle_ticket(revoke_ticket_id, recycle_hosts, recycle_type)


@shared_task
def create_dts_destroy_after_migrate(ticket_id: int):
    """迁移单据 SUCCEEDED 后按需串联 MYSQL_DTS_CLUSTER_DESTROY。"""
    from backend.ticket.builders.mysql.dts.mysql_dts_tickets import _maybe_create_destroy_after_migrate

    try:
        ticket = Ticket.objects.get(id=ticket_id)
    except Ticket.DoesNotExist:
        return
    _maybe_create_destroy_after_migrate(ticket)


def _create_rollback_switch(ticket_id: int, switch_ticket_type: str):
    """新机回档单据人工确认执行后，自动发起构造回档切换单据，并关联到新机回档单据"""
    try:
        new_host_ticket = Ticket.objects.get(id=ticket_id)
    except Ticket.DoesNotExist:
        logger.error(_("单据{}不存在，跳过发起构造回档切换单据").format(ticket_id))
        return

    # 避免任务重试时重复发起
    if new_host_ticket.details.get("switch_ticket_id"):
        logger.info(_("单据{}已发起构造回档切换单据{}，跳过").format(ticket_id, new_host_ticket.details["switch_ticket_id"]))
        return

    apply_details = new_host_ticket.details.get("apply_details") or {}
    source_cluster_id = new_host_ticket.details["infos"][0]["cluster_id"]
    # 回档目标集群由单据流程中的部署节点创建，优先取回档节点回填的集群ID
    destination_cluster_id = new_host_ticket.details.get("target_cluster_id")
    if not destination_cluster_id:
        target_cluster = Cluster.objects.filter(name=apply_details.get("cluster_name")).first()
        if not target_cluster:
            logger.error(_("单据{}未找到回档目标集群{}，跳过发起构造回档切换单据").format(ticket_id, apply_details.get("cluster_name")))
            return
        destination_cluster_id = target_cluster.id

    switch_ticket = Ticket.create_ticket(
        ticket_type=switch_ticket_type,
        creator=new_host_ticket.creator,
        bk_biz_id=new_host_ticket.bk_biz_id,
        remark=_("单据{}执行完成并确认后，自动发起构造回档切换单据").format(new_host_ticket.id),
        details={
            "bk_cloud_id": apply_details.get("bk_cloud_id", 0),
            "module": apply_details.get("db_module_id"),
            "infos": [{"source_cluster_id": source_cluster_id, "destination_cluster_id": destination_cluster_id}],
            "parent_ticket": new_host_ticket.id,
            "parent_ticket_type": new_host_ticket.ticket_type,
        },
        send_msg_config=new_host_ticket.config.get("send_msg_config"),
        helpers=new_host_ticket.config.get("helpers") or [],
    )

    # 关联新机回档单据，便于在单据详情直接跳转构造回档切换单据
    new_host_ticket.add_related_ticket(switch_ticket, desc=_("构造回档切换"), done=True)
    new_host_ticket.update_details(switch_ticket_id=switch_ticket.id)


@shared_task
def create_tendb_rollback_switch(ticket_id: int):
    """TenDBCluster 新机回档单据确认执行后，自动发起构造回档切换单据"""
    _create_rollback_switch(ticket_id, TicketType.TENDBCLUSTER_ROLLBACK_SWITCH)


@shared_task
def create_mysql_rollback_switch(ticket_id: int):
    """MySQL 新机回档单据确认执行后，自动发起构造回档切换单据"""
    _create_rollback_switch(ticket_id, TicketType.MYSQL_ROLLBACK_SWITCH)


@shared_task
def create_cluster_todo(ticket_id, cluster_phase):
    from backend.ticket.todos import ClusterDisableTodoContext, TodoActionType

    logger.info("--------------------create_cluster_todo-----{}-{}".format(ticket_id, cluster_phase))
    ticket = Ticket.objects.get(id=ticket_id)
    flow = Flow.objects.filter(ticket=ticket).order_by("-create_at").first()
    cluster_ids = fetch_cluster_ids(ticket.details)
    if cluster_phase == ClusterPhase.OFFLINE:
        dba, second_dba, other_dba = DBAdministrator.get_dba_for_db_type(ticket.bk_biz_id, ticket.group)
        biz_helpers = BizSettings.get_assistance(ticket.bk_biz_id)
        dba.append(ticket.creator)
        operators = set(dba)
        helpers = list(set(second_dba + other_dba + biz_helpers))
        todo_list = []
        cluster_ids = fetch_cluster_ids(ticket.details)
        cluster_map = {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=cluster_ids)}
        for cluster_id in cluster_ids:
            cluster = cluster_map.get(cluster_id)
            db_type = ClusterType.cluster_type_to_db_type(cluster.cluster_type)
            todo_list.append(
                Todo(
                    name=_("【{}】单据后续相关操作，待处理").format(ticket.get_ticket_type_display()),
                    flow=flow,
                    ticket=ticket,
                    operators=list(operators),
                    helpers=[helper for helper in helpers if helper not in operators],
                    type=TodoType.CLUSTER_DISABLE,
                    context=ClusterDisableTodoContext(
                        flow.id, ticket.id, cluster_id, db_type, cluster.immute_domain
                    ).to_dict(),
                    status=TodoStatus.TODO,
                )
            )
        Todo.objects.bulk_create(todo_list)
    elif cluster_phase in [ClusterPhase.ONLINE, ClusterPhase.DESTROY]:
        for cluster_id in cluster_ids:
            todo = Todo.objects.filter(
                type=TodoType.CLUSTER_DISABLE, status=TodoStatus.TODO, context__cluster_id=cluster_id
            ).first()
            if not todo:
                continue
            if cluster_phase == ClusterPhase.ONLINE:
                action = TodoActionType.ENABLE
            else:
                action = TodoActionType.DESTROY
            todo.set_success(ticket.creator, action)


@shared_task
def create_monitor_grafana(bk_biz_id, cluster_type):

    # 如果是个列表类型，则表示未获取到准确的集群类型，跳过此次导入
    if isinstance(cluster_type, list):
        logger.error(_("grafana import error, cluster_type is list type"))
        return

    json_file_list = os.listdir(DASHBOARD_JSON_PATH)
    target_files = {}

    for file_name in json_file_list:
        # 先从缓存读取， 如果没有数据则读文件
        data = cache.get(file_name)
        if not data:
            with open(os.path.join(DASHBOARD_JSON_PATH, file_name), "r", encoding="utf-8") as f:
                data = json.load(f)
                # 存入缓存，时效7天
                cache.set(file_name, data, 60 * 60 * 24 * 7)

        # 排查日志平台的大盘
        is_skip = False
        for panel in data.get("panels", []):
            if panel.get("datasource", {}).get("uid") == "${DS_日志平台}":
                is_skip = True
                break

        if is_skip:
            continue

        tags = data.get("tags", [])
        if cluster_type in tags:
            target_files[file_name] = data

    db_type = ClusterType.cluster_type_to_db_type(cluster_type).upper()
    for target_file in target_files:
        configs = {}
        yaml_name = target_file.replace(".json", ".yaml")
        configs[_("grafana/DBM内置仪表盘-{}/{}").format(db_type, yaml_name)] = json.dumps(target_files[target_file])

        if not configs:
            logger.info(_("没有匹配到对应的yaml数据"))
            continue

        try:
            res = BKMonitorV3Api.as_code_import_config(
                {"app": DASHBOARD_APP_ID, "bk_biz_id": bk_biz_id, "overwrite": True, "configs": configs},
                use_admin=True,
            )
            logger.info(res)

        except ApiResultError as e:
            logger.error(_("grafana import error, file name is {}, {}").format(yaml_name, e))


@shared_task
def async_run_flow(flow_id):
    """异步构建并执行 inner flow 的 pipeline tree"""
    from backend.ticket.flow_manager.manager import TicketFlowManager
    from backend.ticket.models import Flow

    logger.info("async_run_inner_flow start: flow_id=%s", flow_id)

    flow = Flow.objects.get(id=flow_id)
    inner_flow = TicketFlowManager.get_ticket_flow_cls(flow.flow_type)(flow)

    try:
        inner_flow._run()  # noqa
    except Exception as err:  # pylint: disable=broad-except
        inner_flow.run_error_status_handler(err)
        return


@shared_task
def send_ticket_delivery_info(ticket_id):
    ticket = Ticket.objects.get(id=ticket_id)
    flow_ids = ticket.flows.all().values_list("id", flat=True)
    flow_summary = FlowSummary.objects.filter(flow_id__in=flow_ids)
    if not flow_summary:
        return

    ticket_dir = f"{env.BK_SAAS_HOST}/ticket/{ticket_id}"
    title = _("【DBM交付】 {}").format(TicketType.get_choice_label(ticket.ticket_type))

    send_msg_config = ticket.config.get("send_msg_config") or {}
    receivers = send_msg_config.get("receiver__username", "").split(",") + send_msg_config.get(
        "default_receiver_username", ""
    ).split(",")
    receivers = [receiver for receiver in set(receivers) if receiver]
    for msg_type in send_msg_config.get("msg_type") or []:
        if msg_type == notify.constants.MsgType.MAIL.value:
            context = get_mail_context(ticket_id, flow_summary, ticket_dir)
            notify.handlers.CmsiHandler(title, context, receivers).send_msg(
                notify.constants.MsgType.MAIL.value, context=None
            )
        elif msg_type == notify.constants.MsgType.RTX.value:
            context = get_rtx_context(ticket_id, flow_summary)
            msg_info = {
                "title": title,
                "approvers": [],
                "receiver": receivers,
                "receive_group": [],
                "summary": context,
                "actions": [],
                "click": {"click_url": ticket_dir, "name": _("查看详情")},
            }
            notify.handlers.BkChatApi.send_ticket_msg(msg_info, use_admin=True)
