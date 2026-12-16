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
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Union

from blueapps.core.celery.celery import app
from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterStatus, ClusterType
from backend.db_meta.models import Cluster
from backend.db_periodic_task.constants import FailoverDrillVersion, failover_drill_has_v2
from backend.db_report.enums import ReportStateType
from backend.flow.utils.failover_drill_dbha import get_dbha_v2_service_ips

from .failover_drill import RedisFailoverDrill, RedisFailoverDrillTaskStatus
from .utils import (
    autofix_done_polling,
    autofix_ticket_polling,
    autofix_tickets_done_polling,
    autofix_tickets_polling,
    create_drill_alarm_shield,
    disable_drill_alarm_shield,
    get_drill_ticket_failure,
    log_with_context,
)

TaskStatus = RedisFailoverDrillTaskStatus


def handle_drill_error(
    rfod: RedisFailoverDrill,
    error_info: str,
    task_status: str,
    log_level: str = "warning",
    state: str = ReportStateType.ABNORMAL,
) -> None:
    log_with_context(log_level, rfod.city, error_info)
    rfod.update_drill_task_report(error_info, state=state, task_status=task_status)
    rfod.send_alert(failure_reason=error_info, task_status=task_status)


def _extract_valid_ticket_id(ticket: Any) -> Optional[int]:
    raw_ticket_id = getattr(ticket, "id", None)
    if not isinstance(raw_ticket_id, bool) and isinstance(raw_ticket_id, int) and raw_ticket_id > 0:
        return raw_ticket_id
    return None


def _poll_autofix_result(
    rfod: RedisFailoverDrill,
    drill_start_time: datetime,
    drill_ticket_id: Optional[int],
    retry_settings: Dict[str, Any],
):
    target_ips = rfod.get_drill_ip_list()
    polling_restriction: Dict[str, Any] = {
        "bk_biz_id": rfod.bk_biz_id,
        "earliest_create_allowed": drill_start_time,
    }
    if drill_ticket_id is not None:
        polling_restriction["drill_ticket_id"] = drill_ticket_id

    if len(rfod.get_roles()) == 1:
        polling_restriction["ip"] = target_ips[0] if target_ips else rfod.get_drill_ip()
        autofix_generated, ticket_id = autofix_ticket_polling(polling_restriction, **retry_settings)
        autofix_done = autofix_done_polling(ticket_id, **retry_settings) if autofix_generated else False
        autofix_ticket_ids = [ticket_id] if autofix_generated and ticket_id and ticket_id > 0 else []
        return autofix_generated, autofix_done, autofix_ticket_ids

    polling_restriction["ips"] = target_ips
    autofix_generated, ticket_ids = autofix_tickets_polling(polling_restriction, **retry_settings)
    autofix_done = autofix_tickets_done_polling(ticket_ids, **retry_settings) if autofix_generated else False
    autofix_ticket_ids = [tid for tid in (ticket_ids or []) if tid and tid > 0]
    return autofix_generated, autofix_done, autofix_ticket_ids


def _finalize_drill_report(
    rfod: RedisFailoverDrill,
    dbha_info: Dict[str, Any],
    switch_success: bool,
    autofix_generated: bool,
    autofix_done: bool,
    autofix_ticket_ids: list,
    drill_failure: Optional[str],
    timeout_minutes: int,
) -> None:
    if dbha_info.get("query_failed"):
        # 查不到切换队列时无法判断是否切换，不能记为"未切换"或"演练成功"
        error_info = _("DBHA({}) 切换队列查询失败，无法判断是否切换: {}").format(rfod.version, dbha_info["error"].strip())
        handle_drill_error(rfod, error_info, TaskStatus.DBHA_QUERY_FAILED)
    elif not switch_success:
        if not autofix_generated and drill_failure:
            handle_drill_error(rfod, drill_failure, TaskStatus.DRILL_TICKET_FAILED)
        else:
            fail_info = (
                _("存在演练实例未完成DBHA切换")
                if autofix_generated
                else _("没有监测到Redis自愈发生, timeout: {}min".format(timeout_minutes))
            )
            handle_drill_error(rfod, fail_info, TaskStatus.SWITCH_FAILED)
    elif autofix_generated and autofix_done:
        succ_info = _("自愈成功，演练正常结束")
        log_with_context("info", rfod.city, succ_info)
        rfod.update_drill_task_report(succ_info, ReportStateType.NORMAL, TaskStatus.SUCCESS)
    elif autofix_generated:
        autofix_err_info = _("自愈结果异常，自愈单据: {}").format(autofix_ticket_ids) if autofix_ticket_ids else _("自愈结果异常")
        handle_drill_error(rfod, autofix_err_info, TaskStatus.SWITCHED_AUTOFIX_ERROR)
    else:
        no_autofix_info = _("没有监测到Redis自愈发生, timeout: {}min".format(timeout_minutes))
        handle_drill_error(rfod, no_autofix_info, TaskStatus.SWITCHED_NO_AUTOFIX)


@app.task
def failover_drill_unit(target: Union[Dict[str, str], str], conf: Dict[str, Any]) -> None:
    """
    Redis 容灾演练单元

    步骤：
    1. 屏蔽演练集群 [Proxy or Backend] 与DBHA服务的通信（v2 同时停止探针）
    2. 监测 Redis 自愈发生
    3. 通过 HADBAPI 获取切换队列，确认演练目标IP发生切换
    4. 记录演练结果

    target: {"city": str, "immute_domain": str}；兼容旧消息直接传 city
    """
    if isinstance(target, str):
        target = {"city": target, "immute_domain": ""}

    drill_meta_data = {
        "bk_biz_id": conf["bk_biz_id"],
        "bk_cloud_id": conf["bk_cloud_id"],
        "labels": conf["labels"],
        "instance_type": conf["target_type"],
        "version": conf.get("version") or FailoverDrillVersion.V1.value,
        "cluster_type": conf.get("cluster_type") or ClusterType.TendisTwemproxyRedisInstance.value,
    }

    rfod = RedisFailoverDrill(
        city=target["city"],
        immute_domain=target["immute_domain"],
        **drill_meta_data,
    )

    log_with_context("info", rfod.city, _("容灾演练资源检查"))

    if not rfod.get_immute_domain():
        error_info = _("容灾演练配置未指定演练集群域名(cluster_domain)，退出演练")
        handle_drill_error(rfod, error_info, TaskStatus.NO_CLUSTER_DOMAIN)
        return

    cluster: Optional[Cluster] = None
    try:
        cluster = Cluster.objects.get(**rfod.cluster_filters())
    except Cluster.DoesNotExist:
        error_info = _("没有部署容灾演练集群，或集群的业务/类型与配置不一致，退出演练")
        handle_drill_error(rfod, error_info, TaskStatus.NO_CLUSTER)
        return
    except Exception as e:
        error_info = _("获取集群信息时发生错误: {}".format(e))
        handle_drill_error(rfod, error_info, TaskStatus.CLUSTER_ERROR)
        return

    if cluster.status != ClusterStatus.NORMAL:
        error_info = _("集群状态异常，退出演练")
        handle_drill_error(rfod, error_info, TaskStatus.ABNORMAL_CLUSTER)
        return

    try:
        rfod.get_failover_drill_params()
    except Exception as e:
        error_info = _("获取演练目标信息时发生错误: {}".format(e))
        handle_drill_error(rfod, error_info, TaskStatus.CLUSTER_ERROR)
        return

    if failover_drill_has_v2(rfod.version):
        for logical_city_id in rfod.get_drill_logical_city_ids():
            if not get_dbha_v2_service_ips(rfod.bk_cloud_id, logical_city_id):
                error_info = _("拿不到 dbha-v2 服务 IP，退出演练")
                handle_drill_error(rfod, error_info, TaskStatus.NO_DBHA_V2_SERVICE_IP)
                return

    # 配置自愈和HADB API切换队列检查参数
    retry_settings = {
        "max_retries": conf["max_retry"],
        "interval": conf["interval"],
    }
    timeout_minutes = (conf["max_retry"] - 1) * conf["interval"]
    shield_duration_seconds = max(timeout_minutes * 60 + 3600, 7200)
    alarm_shield_id = create_drill_alarm_shield(
        bk_biz_id=rfod.bk_biz_id,
        immute_domain=rfod.get_immute_domain(),
        ips=rfod.get_drill_ip_list(),
        duration_seconds=shield_duration_seconds,
    )

    try:
        # 创建容灾单据触发 DBHA
        log_with_context("info", rfod.city, _("开始触发DBHA"))
        drill_start_time = datetime.now().astimezone(timezone.utc)
        drill_ticket_id = _extract_valid_ticket_id(rfod.create_run_failover_drill_ticket())
        if drill_ticket_id is not None:
            rfod.update_drill_task_report(
                _("已创建容灾演练单据 #{}").format(drill_ticket_id),
                task_status="running",
            )
            drill_failure = get_drill_ticket_failure(drill_ticket_id)
            if drill_failure:
                handle_drill_error(rfod, drill_failure, TaskStatus.DRILL_TICKET_FAILED)
                return

        autofix_generated, autofix_done, autofix_ticket_ids = _poll_autofix_result(
            rfod, drill_start_time, drill_ticket_id, retry_settings
        )

        drill_failure = get_drill_ticket_failure(drill_ticket_id)
        dbha_info, switch_success = rfod.get_dbha_info()
        rfod.update_drill_report(dbha_info)

        switch_status_info = _("DBHA切换状态: {}").format(switch_success)
        log_with_context("info", rfod.city, switch_status_info)
        rfod.update_drill_task_report(switch_status_info)

        _finalize_drill_report(
            rfod,
            dbha_info,
            switch_success,
            autofix_generated,
            autofix_done,
            autofix_ticket_ids,
            drill_failure,
            timeout_minutes,
        )
    except Exception as e:
        error_info = _("容灾演练执行异常: {}").format(e)
        handle_drill_error(rfod, error_info, TaskStatus.DRILL_TICKET_FAILED, log_level="exception")
        raise
    finally:
        disable_drill_alarm_shield(alarm_shield_id)
