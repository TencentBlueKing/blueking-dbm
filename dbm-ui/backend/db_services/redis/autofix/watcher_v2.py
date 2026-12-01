# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

dbha-v2 切换到自愈的事件源(watch 阶段)。

与 v1(dbm-ui/backend/db_services/redis/autofix/watcher.py) 完全独立：
独立开关(enable_v2)、独立游标(last_id_v2)、独立等待状态。

watch 阶段只做两件事：
1. 按主机、集群维度聚合 switchqueue/autofix/ 返回的切换记录（不区分 db_type）
2. 判定每台主机的切换完成度，写入对应的表
   - 完整切换  -> RedisAutofixCore（待自愈）
   - 部分切换  -> RedisIgnoreAutofix(ignore_msg=partial)
   - 切换失败  -> RedisIgnoreAutofix(ignore_msg=failed)
   - 等待超时  -> RedisIgnoreAutofix(ignore_msg=timeout)
   - 等待切换  -> 不写表，游标停在最小 uid 上，下一轮重查（快照记录会被原地更新）

   A 一批切完整机          -> t=0s   完整切换, 发起自愈
   B 两批(间隔60s)切完     -> t=60s  完整切换, 发起自愈
   C 两批(间隔240s)切完    -> t=240s 完整切换, 发起自愈
   D 只切了1个实例         -> t=360s 等待超时, 落忽略表(不自愈)
   E 两批(间隔420s)切完    -> t=360s 等待超时, 落忽略表(不自愈)


   OK   3实例主机, 只挂1个实例并切换成功 -> partial
   OK   3实例主机, 3个实例全故障且全成功 -> complete
   OK   3实例主机, 2个故障 1成功1失败   -> partial
   OK   3实例主机, 2个故障 全失败       -> failed
   OK   3实例主机, 1个实例 failed       -> failed
   OK   3实例主机, 切换进行中 doing     -> waiting
   OK   单实例主机, 切换成功            -> complete
   OK   单实例主机, 切换失败            -> failed
"""
import datetime
import logging
from typing import Dict, Optional, Tuple

from django.utils import timezone

from backend.components.hadbv2.client import HADBApiV2
from backend.db_meta.api.cluster.apis import query_cluster_by_hosts_biz
from backend.exceptions import ApiRequestError, ApiResultError
from backend.utils.time import datetime2str, datetime2timestamp

from .const import SWITCH_MAX_WAIT_SECONDS, SWITCH_SMALL, RedisSwitchHost
from .enums import AutofixItem, DBHASwitchResult, SwitchSource, SwitchStage
from .global_msg import GetOrSaveSwitchWait, NeedStartAutofix
from .models import RedisAutofixCtl
from .watcher import save_ignore_host, save_swithed_host_by_cluster

logger = logging.getLogger("root")

# 初始化游标时只取最新一条记录，避免把历史切换全部回放成自愈
INIT_PAGE_LIMIT = 1

# 本事件源标识，落到 RedisAutofixCore / 自愈消息 / 单据备注上
SWITCH_SOURCE = SwitchSource.DBHA_V2.value

# dbha-v2 在白名单外不会真正切换，会写一条 status=failed + 固定文案的快照记录并交给 v1 处理
# （见 dbha-v2 internal/analysis/workflow/workflow.go filterByWhitelistForSwitch）
# 这类记录不是切换失败，watch 阶段直接跳过，避免误落忽略表
HANDED_OVER_MARKERS = ("handed over to dbha-v1", "skip switch")


def _create_ctl(ctl_name: str, ctl_value) -> None:
    RedisAutofixCtl.objects.create(bk_cloud_id=0, bk_biz_id=0, ctl_value=ctl_value, ctl_name=ctl_name).save()


def init_switch_cursor() -> Optional[int]:
    """
    首次接入时初始化 dbha-v2 游标。

    接口条件是 uid >= cursor 且不限制条数，若从 0 开始会把全部历史切换记录当成待自愈事件回放，
    对早已修复的机器批量发起自愈，因此这里先取当前最新一条记录的最大 uid，游标从它之后开始。
    接口不可用时返回 None（本轮不处理），下次任务再重试初始化，避免错误地从 0 开始。
    """
    try:
        latest = (
            HADBApiV2.switch_queue_autofix(params={"query_args": {"uid": 0}, "page_args": {"limit": INIT_PAGE_LIMIT}})
            or []
        )
    except (ApiResultError, ApiRequestError, Exception) as error:  # pylint: disable=broad-except
        logger.warning("init dbha-v2 autofix cursor failed, retry next round: %s", error)
        return None

    cursor = 0
    if latest:
        cursor = max(int(item["uid"]) for item in latest) + 1
    _create_ctl(AutofixItem.DBHA_V2_ID.value, cursor)
    logger.info("init dbha-v2 autofix cursor to %s", cursor)
    return cursor


def get_switch_cursor() -> Optional[int]:
    """读取 dbha-v2 切换到自愈的独立游标，缺失时初始化；返回 None 表示本轮不处理"""
    try:
        ctl = RedisAutofixCtl.objects.filter(ctl_name=AutofixItem.DBHA_V2_ID.value).get()
        return int(ctl.ctl_value)
    except RedisAutofixCtl.DoesNotExist:
        return init_switch_cursor()


def save_switch_cursor(cursor: int) -> None:
    RedisAutofixCtl.objects.filter(ctl_name=AutofixItem.DBHA_V2_ID.value).update(
        ctl_value=cursor, update_at=datetime2str(datetime.datetime.now(timezone.utc))
    )


def _add_switch_inst(host: RedisSwitchHost, port: int, status: str) -> None:
    """
    记录实例切换状态。dbha-v2 按 uid 窗口返回记录，同一端口可能出现多次，
    这里以最新记录为准，避免重复端口让主机永远等不到"全部切换完成"。
    """
    if port in host.switch_ports:
        for ports in host.sw_result.values():
            if port in ports:
                ports.remove(port)
                break
    else:
        host.switch_ports.append(port)

    buckets = host.sw_result.setdefault(status, [])
    if port not in buckets:
        buckets.append(port)
    # 清理被搬空的旧状态桶，避免影响"是否只有 success"的判断
    for key in [k for k, v in host.sw_result.items() if not v]:
        host.sw_result.pop(key)


def _is_handed_over(switch_inst: Dict) -> bool:
    """判断这条切换记录是否只是"不在 v2 白名单、已移交 v1"的占位记录"""
    result = str(switch_inst.get("switch_result") or "").lower()
    return any(marker in result for marker in HANDED_OVER_MARKERS)


def classify_host(host: RedisSwitchHost) -> str:
    """
    判定单台主机的切换完成度（只看事实，不看 db_type）：

    自愈是主机维度的，所以只有该主机上所有实例都切换成功才能发起自愈；
    一台主机可能由多批切换共同完成（切换队列按 uid 窗口返回，聚合时按主机累计端口）：
    - 还存在 doing 等未出最终结果的状态          -> 等待切换完成
    - 有成功也有失败                            -> 部分切换
    - 全部 failed                              -> 切换失败
    - 全部 success 但主机仍有实例没切到          -> 等待切换完成（等后续批次补齐，超时落 timeout）
    - 全部 success 且主机所有实例均已切换        -> 完整切换
    """
    statuses = set(host.sw_result.keys())
    succ, fail = DBHASwitchResult.SUCC.value, DBHASwitchResult.FAIL.value
    # 还有 doing 等未出最终结果的状态，先等
    if any(status not in (succ, fail) for status in statuses):
        return SwitchStage.WAITING.value
    if succ in statuses and fail in statuses:
        return SwitchStage.PARTIAL.value
    if statuses == {fail}:
        return SwitchStage.FAILED.value
    # 全部 success，但主机上还有实例没切换过（例如只切了单实例）-> 继续等，凑不齐则超时
    if any(port not in host.switch_ports for port in host.cluster_ports):
        return SwitchStage.WAITING.value
    return SwitchStage.COMPLETE.value


def watcher_get_by_hosts() -> Tuple[int, int, Dict]:
    """
    从 dbha-v2 自愈切换队列拿到切换实例列表，按主机、集群维度聚合。

    返回 (批次最小 uid, 本轮窗口最大 uid, 故障机器字典)：
    - 批次最小 uid 为 SWITCH_SMALL 表示接口异常或游标不可用，本轮不推进游标
    - 记录按 uid 升序聚合，与 v1 的游标推进语义保持一致
    """
    cursor = get_switch_cursor()
    if cursor is None:
        return SWITCH_SMALL, SWITCH_SMALL, {}

    logger.info("watch dbha-v2 autofix switch queue from id %s", cursor)
    try:
        switch_queues = HADBApiV2.switch_queue_autofix(params={"query_args": {"uid": cursor}}) or []
    except (ApiRequestError, ApiResultError, Exception) as error:  # pylint: disable=broad-except
        logger.error("query dbha-v2 autofix switch queue failed from id %s: %s", cursor, error)
        return SWITCH_SMALL, SWITCH_SMALL, {}

    if not switch_queues:
        return cursor, cursor, {}

    switch_queues = sorted(switch_queues, key=lambda item: int(item["uid"]))
    window_max_uid = max(int(item["uid"]) for item in switch_queues)
    switch_hosts, batch_small_id = {}, SWITCH_SMALL
    handed_over_cnt = 0
    for switch_inst in switch_queues:
        switch_ip, switch_uid = switch_inst["ip"], int(switch_inst["uid"])
        # 白名单外移交 v1 的记录不算切换失败，也不产生自愈事件，直接跳过
        if _is_handed_over(switch_inst):
            handed_over_cnt += 1
            logger.info(
                "skip dbha-v2 handed-over record ip {}:{} uid {}, cluster {}".format(
                    switch_ip, switch_inst["port"], switch_uid, switch_inst.get("cluster", "")
                )
            )
            continue
        if not switch_hosts.get(switch_ip):
            logger.info(
                "get new switched_fault_ip {}:{}, uid {}, cluster {}, db_type: {}:{}".format(
                    switch_ip,
                    switch_inst["port"],
                    switch_uid,
                    switch_inst.get("cluster", ""),
                    switch_inst["db_type"],
                    switch_inst["db_role"],
                )
            )
            # 忽略没有集群信息、或者多集群共用的情况；集群信息以 db_meta 为准
            cluster = query_cluster_by_hosts_biz(
                [switch_ip], int(switch_inst["app"]), int(switch_inst["cloud_id"])
            )  # return: [{},{}]
            if not cluster:
                logger.info("will ignore got none cluster info by ip {}".format(switch_ip))
                continue
            one_cluster, all_ports = cluster[0], []
            for cls_obj in cluster:
                all_ports.extend(cls_obj["cs_ports"])
            switch_hosts[switch_ip] = RedisSwitchHost(
                bk_biz_id=one_cluster["bk_biz_id"],
                cluster_id=one_cluster["cluster_id"],
                immute_domain=";".join([cls_obj["cluster"] for cls_obj in cluster]),
                cluster_type=one_cluster["cluster_type"],
                instance_type=one_cluster["instance_role"],
                bk_host_id=one_cluster["bk_host_id"],
                cluster_ports=all_ports,
                ip=switch_ip,
                switch_ports=[],
                sw_max_id=0,
                sw_min_id=SWITCH_SMALL,
                ignore_fix=False,
                sw_result={},
            )

        current_host = switch_hosts[switch_ip]
        if switch_uid > current_host.sw_max_id:
            current_host.sw_max_id = switch_uid
        if switch_uid < current_host.sw_min_id:
            current_host.sw_min_id = switch_uid
        _add_switch_inst(current_host, switch_inst["port"], switch_inst["status"])
        if switch_uid < batch_small_id:
            batch_small_id = switch_uid

    if not switch_hosts:
        # 记录都查不到集群信息时跳过这批记录，避免游标卡死在同一位置反复重查
        batch_small_id = window_max_uid + 1
    logger.info(
        "get smallest v2 switchID {} from {} window max {}, with hosts: {}, handed-over records: {}".format(
            batch_small_id, cursor, window_max_uid, switch_hosts.keys(), handed_over_cnt
        )
    )
    return batch_small_id, window_max_uid, switch_hosts


def classify_and_process(batch_small: int, window_max_uid: int, switch_hosts: Dict) -> int:
    """
    watch 阶段：按主机判定切换完成度，并把结果写进对应的表，返回下一轮游标。

    - 完整切换：加自愈锁后写入 RedisAutofixCore（待自愈）
    - 部分切换 / 切换失败 / 等待超时：写入 RedisIgnoreAutofix（只落表，不通知、不辅助提单）
    - 等待切换完成：不写表，游标停在最小 uid 上，下一轮重查
    只有所有主机都出了终态才把游标推到窗口之后，否则停在最早一台未完成主机的位置。
    """
    now_timestamp = datetime2timestamp(datetime.datetime.now(timezone.utc))
    will_autofix, waiting = {}, {}
    for host in switch_hosts.values():
        stage = classify_host(host)
        logger.info(
            "dbha-v2 switch cluster {} ip {} stage {}, sw_result {}".format(
                host.immute_domain, host.ip, stage, host.sw_result
            )
        )
        if stage == SwitchStage.COMPLETE.value:
            try:
                if NeedStartAutofix(host):
                    will_autofix[host.ip] = host
                else:
                    logger.info("dbha-v2 autofix already started, ignore %s", host.ip)
            except Exception as e:  # pylint: disable=broad-except
                # 单台主机的锁异常不影响其它主机落表
                logger.error("dbha-v2 NeedStartAutofix failed for ip %s: %s", host.ip, e)
        elif stage == SwitchStage.WAITING.value:
            # progress 传入已切完的端口列表：有新实例切完就刷新等待起点，支持一台机分多批切完
            waiter = GetOrSaveSwitchWait(host.ip, host.sw_result, "v2", progress=sorted(host.switch_ports))
            if (now_timestamp - float(waiter["start"])) > SWITCH_MAX_WAIT_SECONDS * 5:
                logger.info(
                    "dbha-v2 machine NOT all instance swithed, wait timeout ip %s ports %s entry %s",
                    host.ip,
                    host.switch_ports,
                    waiter,
                )
                save_ignore_host(host, SwitchStage.TIMEOUT.value, notify=False, source=SWITCH_SOURCE)
            else:
                waiting[host.ip] = host
        else:
            # 部分切换 / 切换失败：终态，直接落忽略表
            save_ignore_host(host, stage, notify=False, source=SWITCH_SOURCE)

    if will_autofix:
        save_swithed_host_by_cluster(will_autofix, source=SWITCH_SOURCE)
    if waiting:
        next_id = min(host.sw_min_id for host in waiting.values())
        logger.info("dbha-v2 still waiting for hosts %s, next watch id %s", list(waiting), next_id)
        return max(batch_small, next_id)
    logger.info("dbha-v2 all hosts reach final stage, next watch id %s", window_max_uid + 1)
    return window_max_uid + 1
