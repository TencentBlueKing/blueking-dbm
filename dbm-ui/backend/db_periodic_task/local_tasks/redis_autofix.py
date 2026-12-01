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
from datetime import timedelta

from celery.schedules import crontab
from django.utils import timezone
from django.utils import timezone as datetime
from django.utils.translation import gettext as _

from backend.db_periodic_task.local_tasks.register import register_periodic_task
from backend.db_services.redis.autofix.bill import generate_autofix_ticket
from backend.db_services.redis.autofix.const import SWITCH_SMALL
from backend.db_services.redis.autofix.enums import AutofixItem, AutofixStatus
from backend.db_services.redis.autofix.message import send_msg_2_qywx
from backend.db_services.redis.autofix.models import RedisAutofixCore, RedisAutofixCtl
from backend.db_services.redis.autofix.watcher import (
    check_and_process,
    save_swithed_host_by_cluster,
    watcher_get_by_hosts,
)
from backend.db_services.redis.autofix.watcher_v2 import classify_and_process as classify_and_process_v2
from backend.db_services.redis.autofix.watcher_v2 import get_switch_cursor as get_v2_switch_cursor
from backend.db_services.redis.autofix.watcher_v2 import save_switch_cursor as save_v2_switch_cursor
from backend.db_services.redis.autofix.watcher_v2 import watcher_get_by_hosts as watcher_get_by_hosts_v2
from backend.ticket.constants import TicketStatus
from backend.ticket.models import Ticket
from backend.utils.time import datetime2str

logger = logging.getLogger("root")


@register_periodic_task(run_every=crontab(minute="*/1"))
def watch_dbha_switch():
    """监控DBHA切换日志列表"""

    try:
        onoff = RedisAutofixCtl.objects.get(ctl_name=AutofixItem.AUTOFIX_ENABLE.value)
        if onoff.ctl_value == "off":
            logger.info("hi and bye ^_^")
            return
    except RedisAutofixCtl.DoesNotExist:
        RedisAutofixCtl.objects.create(
            bk_cloud_id=0, bk_biz_id=0, ctl_value="off", ctl_name=AutofixItem.AUTOFIX_ENABLE.value
        ).save()
        return

    # 获取切换列表
    current_id, switch_hosts = watcher_get_by_hosts()
    if len(switch_hosts) == 0:
        RedisAutofixCtl.objects.filter(ctl_name=AutofixItem.DBHA_ID.value).update(
            ctl_value=current_id, update_at=datetime2str(datetime.datetime.now(datetime.utc))
        )
        logger.info("no hosts switched , heartbeat update ! next sw_id: {}".format(current_id))
        return

    logger.info("query switch logs :: {}:{}".format(current_id, switch_hosts))

    next_id, wstart_autofix = check_and_process(current_id, switch_hosts)
    # 先落自愈表，再推进游标：避免"Redis 自愈锁已 setnx 但自愈表未写入"的丢单场景
    # 以集群维度聚合 # AutofixStatus.AF_REQRES.value
    save_swithed_host_by_cluster(wstart_autofix)
    RedisAutofixCtl.objects.filter(ctl_name=AutofixItem.DBHA_ID.value).update(
        ctl_value=next_id, update_at=datetime2str(datetime.datetime.now(datetime.utc))
    )


@register_periodic_task(run_every=crontab(minute="*/1"))
def watch_dbha_v2_switch():
    """
    监控 dbha-v2 自愈切换队列

    与 v1(watch_dbha_switch) 完全独立：独立开关(enable_v2)、独立游标(last_id_v2)、
    独立等待状态与异常处理，接口不可用或未开启时不影响 v1 自愈。
    """
    try:
        onoff = RedisAutofixCtl.objects.get(ctl_name=AutofixItem.AUTOFIX_V2_ENABLE.value)
        if onoff.ctl_value == "off":
            logger.info("dbha-v2 autofix is off, bye ^_^")
            return
    except RedisAutofixCtl.DoesNotExist:
        RedisAutofixCtl.objects.create(
            bk_cloud_id=0, bk_biz_id=0, ctl_value="off", ctl_name=AutofixItem.AUTOFIX_V2_ENABLE.value
        ).save()
        return

    # 游标未初始化（首次接入或初始化接口失败）时，本轮不拉取，避免回放历史切换
    if get_v2_switch_cursor() is None:
        return

    current_id, window_max_uid, switch_hosts = watcher_get_by_hosts_v2()
    if current_id == SWITCH_SMALL:
        # 接口异常或游标不可用，游标原地不动，下一轮重试
        return

    if len(switch_hosts) == 0:
        save_v2_switch_cursor(current_id)
        logger.info("no hosts switched by dbha-v2, heartbeat update ! next sw_id: {}".format(current_id))
        return

    logger.info(
        "query dbha-v2 switch logs :: {}:{} window max {}".format(current_id, switch_hosts.keys(), window_max_uid)
    )
    # watch 阶段只做聚合 + 分类 + 落表，返回下一轮游标
    next_id = classify_and_process_v2(current_id, window_max_uid, switch_hosts)
    save_v2_switch_cursor(next_id)


@register_periodic_task(run_every=crontab(minute="*/1"))
def start_autofix_flow():
    """请求自愈需要的资源"""

    try:
        ten_minutes_ago = datetime.datetime.now(timezone.utc) - timedelta(minutes=10)
        fixlists = RedisAutofixCore.objects.filter(
            deal_status=AutofixStatus.AF_TICKET.value
        ) | RedisAutofixCore.objects.filter(
            deal_status=AutofixStatus.AF_START.value,
            update_at__lte=ten_minutes_ago,
            ticket_id__lte=0,  # 未创建单据的才重试
        )
    except RedisAutofixCore.DoesNotExist:
        logger.info("waiting request resource items ... ")
        return
    if len(fixlists) == 0:
        logger.info("waiting request resource items ... ")
        return

    # 拉到后先更新状态， 表示我这一批要处理的
    # 推荐：原子批量更新，缩小竞态窗口
    from django.db import transaction

    with transaction.atomic():
        ids = list(fixlists.values_list("id", flat=True))
        if not ids:
            return
        RedisAutofixCore.objects.filter(id__in=ids).update(deal_status=AutofixStatus.AF_START.value)
        fixlists = RedisAutofixCore.objects.filter(id__in=ids)
    generate_autofix_ticket(fixlists)


@register_periodic_task(run_every=crontab(minute="*/2"))
def watch_autofix_flow():
    """监控自愈状态,已期进行流转"""

    try:
        fixlists = RedisAutofixCore.objects.filter(
            deal_status__in=[
                AutofixStatus.AF_WFLOW.value,
                AutofixStatus.AF_REUSE.value,
                AutofixStatus.AF_RUNNING.value,
            ]
        )
    except RedisAutofixCore.DoesNotExist:
        logger.info("waiting other flow items ... ")
        return
    if len(fixlists) == 0:
        logger.info("waiting other flow  items ... ")
        return

    for flow in fixlists:
        try:
            ticket_obj = Ticket.objects.get(id=flow.ticket_id)
            msgs, title = {}, ""
            msgs["BKID"] = flow.bk_biz_id
            msgs[_("集群类型")] = flow.cluster_type
            msgs[_("切换来源")] = flow.switch_source
            msgs[_("故障机器")] = json.dumps(flow.fault_machines)

            if ticket_obj.status == TicketStatus.RUNNING.value:
                flow.deal_status = AutofixStatus.AF_RUNNING.value
            elif ticket_obj.status == TicketStatus.APPROVE.value:
                #     APPROVE = EnumField("APPROVE", _("待审批"))
                continue
            elif ticket_obj.status == TicketStatus.SUCCEEDED.value:
                flow.deal_status = AutofixStatus.AF_SUCC.value
                title = _("{} - 自愈成功".format(flow.immute_domain))
                msgs[_("其他说明")] = _("还有一个故障机下架单,请DBA自行处理")
                send_msg_2_qywx(title, msgs)
            else:
                flow.deal_status = AutofixStatus.AF_FAIL.value
                flow.status_version = ticket_obj.status
                title = _("{} - 自愈失败☹️".format(flow.immute_domain))
                msgs[_("失败原因")] = flow.status_version
                send_msg_2_qywx(title, msgs)

            flow.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            flow.save(update_fields=["status_version", "deal_status", "update_at"])
        except Exception as e:
            flow.deal_status = AutofixStatus.AF_UNKOWN.value
            flow.status_version = e
            flow.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            flow.save(update_fields=["status_version", "deal_status", "update_at"])
