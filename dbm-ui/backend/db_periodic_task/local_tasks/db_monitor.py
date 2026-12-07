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
import copy
import itertools
import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

from celery import shared_task
from celery.schedules import crontab
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from django.utils.translation import gettext as _

from backend import env
from backend.components import BKMonitorV3Api
from backend.components.bkmonitorv3.client import BKMonitorV3EventApi
from backend.configuration.constants import PLAT_BIZ_ID, DBType, SystemSettingsEnum
from backend.configuration.models import DBAdministrator, SystemSettings
from backend.core.notify.constants import MsgType
from backend.core.notify.handlers import BkChatHandler, CmsiHandler
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_monitor import tag_policy
from backend.db_monitor.constants import (
    BK_MONITOR_SAVE_DISPATCH_GROUP_TEMPLATE,
    BK_MONITOR_SAVE_USER_GROUP_TEMPLATE,
    DEFAULT_PLAT_PRIORITY,
    MONITOR_EVENTS,
    TAG_POLICY_SYNC_LOCK_KEY,
    TAG_POLICY_SYNC_LOCK_TTL,
    TAG_POLICY_SYNC_MAX_WORKERS,
    MonitorEventType,
)
from backend.db_monitor.dataclass import BaseEventBody, MonitorEvent
from backend.db_monitor.exceptions import DutyNoticeScheduleException
from backend.db_monitor.models import CollectInstance, DispatchGroup, DutyRule, MonitorPolicy, NoticeGroup
from backend.db_monitor.tasks import sync_biz_dispatch_policy, update_app_policy, update_dba_notice_group
from backend.db_periodic_task.constants import GET_AND_DELETE_SET_LUA
from backend.db_periodic_task.local_tasks.context_manager import start_new_span
from backend.db_periodic_task.local_tasks.register import register_periodic_task
from backend.db_periodic_task.utils import TimeUnit, calculate_countdown
from backend.exceptions import ApiResultError
from backend.flow.models import FlowTree
from backend.flow.utils.cc_manage import operate_collector, parser_operate_collector_cache_key
from backend.ticket.constants import FlowType, TicketStatus
from backend.ticket.models import Ticket
from backend.utils.redis import RedisConn

logger = logging.getLogger("celery")


@register_periodic_task(run_every=crontab(hour="0", minute="0"))
def update_local_notice_group():
    """同步告警组"""
    dba_ids = DBAdministrator.objects.values_list("id", flat=True)
    count = len(dba_ids)
    # 同步 DBA 内置告警组
    for index, dba_id in enumerate(dba_ids):
        countdown = calculate_countdown(count=count, index=index, duration=8 * TimeUnit.HOUR)
        logger.info("dba_id({}) update notice group will be run after {} seconds.".format(dba_id, countdown))
        with start_new_span(update_dba_notice_group):
            update_dba_notice_group.apply_async(kwargs={"dba_id": dba_id}, countdown=countdown)

    # 同步非内置的，包含 CC 角色的告警组
    groups = NoticeGroup.objects.filter(receivers__contains=[{"type": "group"}], is_built_in=False)
    for group in groups:
        group.save_monitor_group()


@register_periodic_task(run_every=crontab(minute="*/5"))
def sync_plat_monitor_policy(action_id=None, db_type=None, force=False):
    """同步平台告警策略"""
    MonitorPolicy.sync_plat_monitor_policy(callback_actions=action_id, db_type=db_type, force=force)


@register_periodic_task(run_every=crontab(minute="0", hour="2"))
def sync_plat_default_dispatch_policy():
    """同步平台兜底策略"""
    # 先获取平台兜底策略相关配置
    platform_alert_group = SystemSettings.get_setting_value(
        key=SystemSettingsEnum.PLATFORM_ALERT_GROUP_INFO, default={}
    )
    monitor_group_id = platform_alert_group.get("monitor_group_id")
    monitor_dispatch_id = platform_alert_group.get("monitor_dispatch_id")
    details = platform_alert_group.get("details", {})
    users = platform_alert_group.get("users", ["admin"])
    rules = []

    # 先更新或者创建告警组，目的是防止users发生了变化
    save_monitor_group_params = copy.deepcopy(BK_MONITOR_SAVE_USER_GROUP_TEMPLATE)
    # 更新差异字段
    save_monitor_group_params.update(
        {
            "name": _("DBM平台兜底告警组"),
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
        }
    )
    duty_arranges_users = [{"id": user, "type": "user"} for user in users]
    save_monitor_group_params["duty_arranges"][0]["users"] = duty_arranges_users

    # 有则修改， 没有则创建
    if monitor_group_id:
        save_monitor_group_params["id"] = monitor_group_id

    resp = BKMonitorV3Api.save_user_group(save_monitor_group_params, use_admin=True, raw=True)
    if not monitor_group_id:
        monitor_group_id = resp["data"]["id"]
        platform_alert_group["monitor_group_id"] = monitor_group_id

    # 创建或者修改兜底分派规则
    # 兜底分派规则和内置规则一致，但需要剔除appid
    latest_rules = DispatchGroup.get_rules(PLAT_BIZ_ID)
    # 剔除appid, 更换告警组
    for db_type_rules in latest_rules:
        db_type_rules["user_groups"] = [monitor_group_id]
        new_conditions = []
        for condition in db_type_rules.get("conditions", []):
            if condition["field"] != "appid":
                new_conditions.append(condition)
        # 覆盖conditions
        db_type_rules["conditions"] = new_conditions

    data = copy.deepcopy(BK_MONITOR_SAVE_DISPATCH_GROUP_TEMPLATE)
    data.update(
        {
            "name": _("DBM平台兜底规则_勿动"),
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            # 优先级最低
            "priority": DEFAULT_PLAT_PRIORITY,
            "rules": latest_rules,
        }
    )

    if monitor_dispatch_id:
        data["id"] = monitor_dispatch_id
        data["assign_group_id"] = monitor_dispatch_id

        # 复用旧的rule_id
        for index, rule_id in enumerate(details.get("rules", [])[: len(rules)]):
            data["rules"][index]["id"] = rule_id

    res = BKMonitorV3Api.save_rule_group(data)
    platform_alert_group["monitor_dispatch_id"] = res.get("assign_group_id", 0)
    platform_alert_group["details"] = res

    # 保存系统配置
    SystemSettings.insert_setting_value(
        key=SystemSettingsEnum.PLATFORM_ALERT_GROUP_INFO, value=platform_alert_group, value_type="dict"
    )


@register_periodic_task(run_every=crontab(minute=0, hour="*/2"))
def sync_plat_dispatch_policy():
    """同步平台分派通知策略
    按照app_id->db_type来拆分策略：
        bk_biz_id=0: db_type=redis and policy=1,2,3 -> notify_group: 1
        bk_biz_id>0: db_type=redis and policy=1,2,3 and appid=6 -> notify_group: 2
    """

    logger.info("sync_plat_dispatch_policy started")
    biz_ids = NoticeGroup.objects.exclude(monitor_group_id=0).values_list("bk_biz_id", flat=True).distinct()
    count = len(biz_ids)
    # 同步平台/业务分派策略
    for index, bk_biz_id in enumerate(biz_ids):
        countdown = calculate_countdown(count=count, index=index, duration=2 * TimeUnit.HOUR)
        logger.info("biz({}) sync dispatch policy will be run after {} seconds.".format(bk_biz_id, countdown))
        with start_new_span(sync_biz_dispatch_policy):
            sync_biz_dispatch_policy.apply_async(kwargs={"bk_biz_id": bk_biz_id}, countdown=countdown)


@register_periodic_task(run_every=crontab(minute="*/5"))
def sync_custom_monitor_policy():
    """同步自定义监控策略的告警组设置
    1. 提取各业务各db类型的最新"业务dba"告警组
    2. 逐个业务逐个db类型比对:
    """

    logger.info("sync_custom_monitor_policy started")
    cloned_policies = MonitorPolicy.objects.exclude(bk_biz_id=PLAT_BIZ_ID)
    bk_biz_ids = cloned_policies.values_list("bk_biz_id", flat=True).distinct()

    for bk_biz_id in bk_biz_ids:
        plat_groups = NoticeGroup.get_groups(PLAT_BIZ_ID, id_name="id")
        expected_groups = NoticeGroup.get_groups(bk_biz_id, id_name="id")

        # 逐个db类型更新
        for db_type in cloned_policies.filter(bk_biz_id=bk_biz_id).values_list("db_type", flat=True).distinct():
            plat_group = plat_groups.get(db_type)
            expected_group = expected_groups.get(db_type, plat_group)

            try:
                logger.info("sync_custom_monitor_policy: %s, %s, %s", bk_biz_id, expected_group, db_type)
                update_app_policy(bk_biz_id, expected_group, db_type)
            except Exception as e:
                logger.error("sync_custom_monitor_policy error: %s", e)


# TODO: 暂时去掉，cache没生效，频繁刷新
# @register_periodic_task(run_every=crontab(minute="*/5"))
def sync_monitor_policy_events():
    """
    同步各监控策略的告警事件数量
    """

    logger.info("sync_monitor_policy_events started")

    event_counts = {}
    for bk_biz_id in MonitorPolicy.objects.values_list("bk_biz_id", flat=True).distinct():
        monitor_policy_ids = list(
            MonitorPolicy.objects.filter(bk_biz_id=bk_biz_id).values_list("monitor_policy_id", flat=True).distinct()
        )

        bk_biz_id = bk_biz_id or env.DBA_APP_BK_BIZ_ID
        biz_event_counts = MonitorPolicy.bkm_search_event(
            bk_biz_ids=[bk_biz_id], strategy_id=monitor_policy_ids, days=14
        )
        event_counts.update(biz_event_counts)

    logger.info("sync_monitor_policy_events -> policy_event_counts = %s", event_counts)
    cache.set(MONITOR_EVENTS, json.dumps(event_counts))


# todo: 暂时去掉，cache没生效，频繁刷新
# @register_periodic_task(run_every=crontab(minute="*/5"))
def sync_monitor_collect_strategy():
    """
    同步监控采集项
    新增一个周期任务来做周期刷新，处理非DBM业务中的采集项
    """

    key = "unmanaged_biz"
    logger.info("sync_monitor_collect_strategy started")
    unmanaged_biz = set(
        SystemSettings.get_setting_value(SystemSettingsEnum.INDEPENDENT_HOSTING_BIZS.value, default=[])
    )
    cached_unmanaged_biz = set(cache.get(key, []))
    logger.info(
        "sync_monitor_collect_strategy: unmanaged_biz = %s, cached_unmanaged_biz = %s",
        unmanaged_biz,
        cached_unmanaged_biz,
    )
    if cached_unmanaged_biz == unmanaged_biz:
        logger.info("sync_monitor_collect_strategy skipped for: %s", unmanaged_biz)
        return

    logger.info("sync_monitor_collect_strategy update for: %s", unmanaged_biz)
    CollectInstance.sync_collect_strategy()
    cache.set(key, list(unmanaged_biz))


@register_periodic_task(run_every=crontab(minute="*/1"))
def cycle_trigger_operator_collector():
    script = RedisConn.register_script(GET_AND_DELETE_SET_LUA)
    # 获取当前的任务列表并清空
    task_list = script(keys=["operate_collector"])
    for cache_key in task_list:
        # 获取采集下发相关信息
        bk_biz_id, db_type, machine_type, action = parser_operate_collector_cache_key(cache_key)
        # 获取当前任务缓存的实例ID，下发采集任务
        instance_id_to_host_id = script(keys=[cache_key])
        operate_collector(bk_biz_id, db_type, machine_type, instance_id_to_host_id, action)


@shared_task
def send_duty_schedule(db_type):
    """发送轮值排班表"""

    def __format_arrange_str(rule, arranges):
        # 格式化排版表文本
        date_space = " " * 10  # 2000-01-01
        work_time_space = " " * (max([len(d["work_times"]) for d in arranges]) * 12)  # 00:00--23:59
        content = _("日期{}时段{}轮值人员").format(date_space, work_time_space)
        for arrange in arranges:
            arrange_str = f"{arrange['date']}  {','.join(arrange['work_times'])}  {','.join(arrange['members'])}"
            content += f"\n{arrange_str}"

        # 格式化标题
        now_date = f"{now.month}.{now.day}"
        after_now = now + timedelta(days=notice_after)
        after_date = f"{after_now.month}.{after_now.day}"
        title = _("[{} {}] {}-{} 轮值排班表").format(DBType.get_choice_label(db_type), rule.name, now_date, after_date)

        return title, content

    # 获取对应组件的轮值通知设置
    notice_cfg = SystemSettings.get_setting_value(SystemSettingsEnum.BKM_DUTY_NOTICE.value, default={}).get(db_type)
    if not notice_cfg:
        raise DutyNoticeScheduleException(_("轮值通知配置[{}]不存在").format(db_type))

    # 轮值通知天数包含今天，所以-1
    notice_after = notice_cfg["after"] - 1
    now = datetime.now(timezone.utc)

    # 获取有效的轮值规则
    duty_rules = DutyRule.objects.filter(db_type=db_type, is_enabled=True)
    for rule in duty_rules:
        # 获取排班表和接收人
        arranges = rule.get_date_schedule(date=now, after=notice_after)
        members = list(set(itertools.chain(*[a["members"] for a in arranges])))
        if not arranges:
            continue

        # 获取通知内容
        title, arrange_content = __format_arrange_str(rule, arranges)
        # 根据通知渠道进行通知
        msg_types = [msg_type for msg_type in notice_cfg["channels"] if notice_cfg["channels"][msg_type]]
        for msg_type in msg_types:
            receivers = members
            # 企业微信机器人通知，通知人群ID，加上@所有人
            if msg_type == MsgType.WECOM_ROBOT:
                receivers = [notice_cfg["channels"][msg_type]]
                arrange_content += _("\n<@所有人>")

            try:
                if msg_type in BkChatHandler.get_msg_type() and env.BKCHAT_APIGW_DOMAIN:
                    BkChatHandler(title, arrange_content, receivers).send_custom_msg()
                else:
                    CmsiHandler(title, arrange_content, receivers).send_msg(msg_type, context=None)
            except (ApiResultError, Exception) as e:
                logger.error("[%s]send_duty_schedule error: %s", msg_type, e)


@register_periodic_task(run_every=crontab(hour="0", minute="0"))
def sync_monitor_subscribe():
    """同步监控订阅"""

    # 拉取全量的告警订阅策略
    subscribe_list = BKMonitorV3Api.list_full_subscribe(bk_biz_id=env.DBA_APP_BK_BIZ_ID)
    metric_config = SystemSettings.get_setting_value(key=SystemSettingsEnum.BKM_SUBSCRIBE_METRIC, default={})

    # 获取用户订阅过的所有集群
    cluster_subscribe_map = {}
    for sub in subscribe_list:
        conditions_map = {c["field"]: c["value"] for c in sub["conditions"]}
        cluster_subscribe_map[conditions_map["tags.cluster_domain"][0]] = sub

    clusters = Cluster.objects.filter(immute_domain__in=list(set(cluster_subscribe_map.keys())))
    cluster_map = {c.immute_domain: c for c in clusters}

    # 获取所有需要删除和更新的订阅
    delete_subscribe_list = []
    update_subscribe_list = []
    for domain, sub in cluster_subscribe_map.items():
        if domain not in cluster_map:
            delete_subscribe_list.append(sub["id"])
            continue

        cluster = cluster_map[domain]
        metric_list = [m["id"] for m in metric_config.get(cluster.cluster_type, [])]
        metric_list = list(itertools.chain(*[x if isinstance(x, list) else [x] for x in metric_list]))

        for condition in sub["conditions"]:
            if condition["field"] != "alert.metric":
                continue
            if set(condition["value"]) == set(metric_list):
                continue
            condition["value"] = metric_list
            sub["sub_username"] = sub["username"]
            update_subscribe_list.append(sub)

    # 分批删除/更新订阅
    if delete_subscribe_list:
        BKMonitorV3Api.bulk_delete_subscribe({"bk_biz_id": env.DBA_APP_BK_BIZ_ID, "ids": delete_subscribe_list})

    if update_subscribe_list:
        BKMonitorV3Api.bulk_save_subscribe_in_batch(env.DBA_APP_BK_BIZ_ID, update_subscribe_list)


@register_periodic_task(run_every=crontab(minute="*/1"))
def scan_running_tickets_and_alert():
    """
    定时任务：扫描Running单据的内建执行流程，若超过10分钟未生成流程树则告警
    """
    try:
        ten_minutes_ago = timezone.now() - timedelta(minutes=10)
        running_tickets = Ticket.objects.filter(status=TicketStatus.RUNNING).prefetch_related("flows")

        for ticket in running_tickets:
            timeout_flows = ticket.flows.filter(flow_type=FlowType.INNER_FLOW, update_at__lt=ten_minutes_ago)

            if not timeout_flows.exists():
                continue

            if not FlowTree.objects.filter(uid=str(ticket.id)).exists():
                # 构造告警内容
                alert_content = (
                    f"单据流程树创建超时 | "
                    f"业务ID: {ticket.bk_biz_id}, "
                    f"单据类型: {ticket.ticket_type}, "
                    f"组件类型: {ticket.group}, "
                    f"单据ID: {ticket.id}, "
                    f"流程最后更新时间已超过10分钟。"
                )
                logger.info(alert_content)

                # 增加cluster type维度，主要是匹配告警分派规则
                cluster_types = ClusterType.db_type_to_cluster_types(ticket.group)
                cluster_type = cluster_types[0] if cluster_types else ""
                # 发送告警事件
                BKMonitorV3EventApi.send_event(
                    events=[
                        MonitorEvent(
                            event_name=MonitorEventType.TICKET_FLOW_TREE_MISSING,
                            target=str(ticket.id),
                            event=BaseEventBody(content=alert_content),
                            dimension={
                                "appid": ticket.bk_biz_id,
                                "ticket_type": ticket.ticket_type,
                                "ticket_id": ticket.id,
                                "cluster_type": cluster_type,
                            },
                            timestamp=0,
                        )
                    ]
                )

                logger.warning(f"已发送流程树缺失告警: 单据ID={ticket.id}")

    except Exception as e:
        logger.error(f"定时任务 scan_running_tickets_and_alert 执行失败: {e}")


@register_periodic_task(run_every=crontab(minute="0"))
def fix_dba_administrator_update_at():
    """
    定时任务：每小时检查 configuration_dbadministrator 表中 update_at 为空的记录，
    打印为空记录的字段，随后将 update_at 更新为当前时间
    """
    query_sql = (
        "SELECT bk_biz_id, db_type, users, updater, update_at FROM configuration_dbadministrator "
        "WHERE update_at IS NULL OR CAST(update_at AS CHAR) = '0000-00-00 00:00:00.000000'"
    )
    update_sql = (
        "UPDATE configuration_dbadministrator SET update_at = NOW() "
        "WHERE update_at IS NULL OR CAST(update_at AS CHAR) = '0000-00-00 00:00:00.000000'"
    )

    try:
        with connection.cursor() as cursor:
            cursor.execute(query_sql)
            empty_rows = cursor.fetchall()
            for row in empty_rows:
                logger.info(
                    "configuration_dbadministrator update_at 为空: "
                    "bk_biz_id=%s, db_type=%s, users=%s, updater=%s, update_at=%s",
                    *row,
                )

            if empty_rows:
                cursor.execute(update_sql)
                logger.info("共修复 {} 条 update_at 为空的记录".format(cursor.rowcount))
    except Exception as e:  # pylint: disable=broad-except
        logger.error("定时任务 fix_dba_administrator_update_at 执行失败: {}".format(e))


def _sync_one_tag_condition_policy(policy_id, force=False):
    """线程内执行单策略同步，结束时释放线程独占的数据库连接"""
    try:
        return tag_policy.sync_policy(policy_id, force=force)
    except Exception as e:  # pylint: disable=broad-except
        logger.error("[sync_tag_condition_monitor_policy] policy %s failed: %s", policy_id, e)
        return False
    finally:
        connection.close()


def _sync_tag_condition_policies(policy_ids, force=False):
    """多线程重算策略的集群域名，返回实际发生变更的策略数"""
    if not policy_ids:
        return 0

    changed = 0
    with ThreadPoolExecutor(max_workers=TAG_POLICY_SYNC_MAX_WORKERS) as executor:
        futures = [executor.submit(_sync_one_tag_condition_policy, policy_id, force) for policy_id in policy_ids]
        for future in as_completed(futures):
            if future.result():
                changed += 1
    return changed


@register_periodic_task(run_every=crontab(minute="*/1"))
def sync_tag_condition_monitor_policy():
    """按集群标签配置的告警子策略：集群/标签变化后准实时重算监控目标

    集群部署、卸载、打标签、删标签等场景不侵入业务代码，统一由本任务对比快照发现：
    只处理有变动的集群，只重算受影响的策略，结果有变化才回写监控。
    """
    token = tag_policy.try_lock(TAG_POLICY_SYNC_LOCK_KEY, TAG_POLICY_SYNC_LOCK_TTL)
    if not token:
        # 上一轮还没执行完：变更仍在库里，下一轮会继续处理，不会丢
        logger.info("[sync_tag_condition_monitor_policy] previous round is running, skip this round")
        return

    try:
        biz_ids = tag_policy.list_policy_biz_ids()
        if not biz_ids:
            return

        affected_pairs, changed_clusters = tag_policy.diff_cluster_tags(biz_ids)
        if not affected_pairs:
            return

        policy_ids = tag_policy.list_sync_policy_ids(affected_pairs)
        changed_policies = _sync_tag_condition_policies(policy_ids)
        logger.info(
            "[sync_tag_condition_monitor_policy] changed clusters: %s, affected policies: %s, synced: %s",
            changed_clusters,
            len(policy_ids),
            changed_policies,
        )
    except Exception as e:  # pylint: disable=broad-except
        logger.error("[sync_tag_condition_monitor_policy] failed: %s", e)
    finally:
        tag_policy.unlock(TAG_POLICY_SYNC_LOCK_KEY, token)


@register_periodic_task(run_every=crontab(minute="30", hour="3"))
def sync_all_tag_condition_monitor_policy():
    """按集群标签配置的告警子策略：每日全量重算，修正增量同步的遗漏或不一致"""
    token = tag_policy.try_lock(TAG_POLICY_SYNC_LOCK_KEY, TAG_POLICY_SYNC_LOCK_TTL)
    if not token:
        logger.info("[sync_all_tag_condition_monitor_policy] previous round is running, skip this round")
        return

    try:
        tag_policy.cleanup_snapshots(tag_policy.list_policy_biz_ids())

        policy_ids = tag_policy.list_sync_policy_ids()
        changed_policies = _sync_tag_condition_policies(policy_ids, force=True)
        logger.info(
            "[sync_all_tag_condition_monitor_policy] total policies: %s, synced: %s",
            len(policy_ids),
            changed_policies,
        )
    except Exception as e:  # pylint: disable=broad-except
        logger.error("[sync_all_tag_condition_monitor_policy] failed: %s", e)
    finally:
        tag_policy.unlock(TAG_POLICY_SYNC_LOCK_KEY, token)
