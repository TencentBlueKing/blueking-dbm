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
import time
from datetime import datetime
from typing import Callable, List, Optional, Tuple

from django.utils import timezone
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

from backend import env
from backend.components import DRSApi, JobApi
from backend.db_meta.enums import InstanceStatus
from backend.db_meta.models import ProxyInstance, StorageInstance
from backend.db_services.mongodb.autofix.enums import MongoAutofixLogEvent, MongoAutofixStatus
from backend.db_services.mongodb.autofix.log import write_autofix_log
from backend.db_services.mongodb.autofix.models import MongoAutofixCore
from backend.db_services.mongodb.autofix.mongodb_autofix_ticket import (
    build_mongod_list_from_core,
    build_mongos_list_from_core,
    create_mongo_ensure_start_ticket,
    create_mongo_fix_status_ticket,
    create_mongo_manual_ticket,
    is_mongos_core,
    maybe_execute_group_replace,
    mongo_create_ticket,
)
from backend.db_services.mongodb.autofix.triage import (
    ACTION_FIX_STATUS,
    ACTION_MANUAL,
    ACTION_RELOAD,
    ACTION_REPLACE,
    decide_autofix_action,
    is_drs_auth_error,
)
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.mongodb.mongodb_script_template import mongodb_fast_execute_script_common_kwargs
from backend.flow.utils.mongodb.mongodb_util import MongoUtil
from backend.ticket.constants import TicketType
from backend.ticket.models import ClusterOperateRecord, Ticket
from backend.utils.string import base64_encode

logger = logging.getLogger("flow")

JOB_POLL_INTERVAL = 2
JOB_POLL_MAX_RETRIES = 15
GSE_SCRIPT_TIMEOUT = 30
GSE_PROBE_ATTEMPTS = 3
GSE_PROBE_INTERVAL_SEC = 60


def _probe_log(log_fn: Optional[Callable[[str], None]], msg: str) -> None:
    if log_fn:
        log_fn(msg)
    else:
        logger.info(msg)


def _now_str() -> str:
    return timezone.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_drs_is_master_ok(rpc_results) -> Optional[float]:
    """
    从 DRS mongodb_rpc 载荷中解析 isMaster.ok。
    允许纯数字，或夹杂 connect/disconnect 行时取最后一个可解析数字。
    """
    if rpc_results is None:
        return None
    if isinstance(rpc_results, bool):
        return 1.0 if rpc_results else 0.0
    if isinstance(rpc_results, (int, float)):
        return float(rpc_results)
    text = str(rpc_results).strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    last_ok = None
    for line in text.splitlines():
        token = line.strip().rstrip(";")
        if not token:
            continue
        lowered = token.lower()
        if lowered.startswith("connect to server") or lowered.startswith("disconnect"):
            continue
        try:
            last_ok = float(token)
        except (TypeError, ValueError):
            continue
    return last_ok


def _preview_text(value, limit: int = 300) -> str:
    text = str(value)
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def _gse_ip_result_brief(data: dict, ip: str) -> str:
    """压缩作业 IP 结果，方便在流程日志里看出 GSE 为何失败。"""
    matched = []
    others = []
    for step in (data or {}).get("step_instance_list") or []:
        for item in step.get("step_ip_result_list") or []:
            if not isinstance(item, dict):
                continue
            brief = "ip={} status={} exit_code={} error_code={}".format(
                item.get("ip"), item.get("status"), item.get("exit_code"), item.get("error_code")
            )
            if item.get("ip") == ip:
                matched.append(brief)
            else:
                others.append(brief)
    chosen = matched or others
    if not chosen:
        return "no_ip_result"
    text = "; ".join(chosen[:3])
    if len(chosen) > 3:
        text += "; ..."
    return text


def _probe_gse_alive_once(
    ip: str,
    bk_cloud_id: int,
    log_fn: Optional[Callable[[str], None]] = None,
    attempt: int = 1,
    script: str = "echo autofix_pre_alive; hostname",
    task_name_prefix: str = "mongo_autofix_pre_gse",
) -> Optional[bool]:
    """
    单次 GSE/Job bash: echo + hostname。
    True: 作业结束且成功；False: 作业结束且失败；None: 平台探测不确定（勿当死机）。
    """
    started = time.monotonic()
    _probe_log(
        log_fn,
        "mongo autofix pre gse once start ip={} attempt={}/{} at={}".format(
            ip, attempt, GSE_PROBE_ATTEMPTS, _now_str()
        ),
    )
    result: Optional[bool] = None
    try:
        body = {
            **mongodb_fast_execute_script_common_kwargs,
            "timeout": GSE_SCRIPT_TIMEOUT,
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "task_name": f"{task_name_prefix}_{ip}",
            "script_content": base64_encode(script),
            "script_language": 1,
            "target_server": {"ip_list": [{"ip": ip, "bk_cloud_id": bk_cloud_id}]},
        }
        try:
            resp = JobApi.fast_execute_script(body, raw=True, use_admin=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mongo autofix pre gse issue fail ip=%s err=%s", ip, exc)
            _probe_log(log_fn, "mongo gse issue fail ip={} bk_cloud_id={} err={}".format(ip, bk_cloud_id, exc))
            return None

        if not resp.get("result") or not resp.get("data"):
            logger.warning("mongo autofix pre gse issue bad resp ip=%s resp=%s", ip, resp)
            _probe_log(
                log_fn,
                "mongo gse issue bad resp ip={} bk_cloud_id={} resp={}".format(ip, bk_cloud_id, _preview_text(resp)),
            )
            return None

        job_instance_id = resp["data"]["job_instance_id"]
        bk_biz_id = resp["data"].get("bk_biz_id") or env.JOB_BLUEKING_BIZ_ID
        _probe_log(
            log_fn,
            "mongo gse job issued ip={} bk_cloud_id={} job_instance_id={}".format(ip, bk_cloud_id, job_instance_id),
        )
        for _i in range(JOB_POLL_MAX_RETRIES):
            try:
                status_resp = JobApi.get_job_instance_status(
                    {
                        "bk_scope_type": "biz_set",
                        "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
                        "bk_biz_id": bk_biz_id,
                        "job_instance_id": job_instance_id,
                        "return_ip_result": True,
                    },
                    raw=True,
                    use_admin=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("mongo autofix pre gse poll fail ip=%s err=%s", ip, exc)
                _probe_log(
                    log_fn,
                    "mongo gse poll fail ip={} job_instance_id={} err={}".format(ip, job_instance_id, exc),
                )
                return None

            data = (status_resp or {}).get("data") or {}
            if data.get("finished"):
                # job status: 3 success, others fail
                job_status = (data.get("job_instance") or {}).get("status")
                result = job_status == 3
                ip_result = _gse_ip_result_brief(data, ip)
                _probe_log(
                    log_fn,
                    "mongo gse job finished ip={} bk_cloud_id={} job_instance_id={} "
                    "job_status={} success={} ip_result={}".format(
                        ip, bk_cloud_id, job_instance_id, job_status, result, ip_result
                    ),
                )
                return result
            time.sleep(JOB_POLL_INTERVAL)

        logger.warning("mongo autofix pre gse timeout ip=%s job=%s", ip, job_instance_id)
        _probe_log(
            log_fn,
            "mongo gse poll timeout ip={} bk_cloud_id={} job_instance_id={} polls={}".format(
                ip, bk_cloud_id, job_instance_id, JOB_POLL_MAX_RETRIES
            ),
        )
        return None
    finally:
        _probe_log(
            log_fn,
            "mongo autofix pre gse once end ip={} attempt={}/{} result={} at={} elapsed_sec={:.1f}".format(
                ip, attempt, GSE_PROBE_ATTEMPTS, result, _now_str(), time.monotonic() - started
            ),
        )


def _probe_gse_alive(ip: str, bk_cloud_id: int, log_fn: Optional[Callable[[str], None]] = None) -> Optional[bool]:
    """
    连续探测 GSE/Job 可达性：最多 GSE_PROBE_ATTEMPTS 次，每次间隔 GSE_PROBE_INTERVAL_SEC 秒。
    任一次得到明确 True/False 即返回；三次皆不确定则返回 None。
    """
    started = time.monotonic()
    _probe_log(log_fn, "mongo autofix pre gse start ip={} at={}".format(ip, _now_str()))
    last: Optional[bool] = None
    try:
        for attempt in range(1, GSE_PROBE_ATTEMPTS + 1):
            last = _probe_gse_alive_once(ip, bk_cloud_id, log_fn=log_fn, attempt=attempt)
            if last is not None:
                return last
            if attempt < GSE_PROBE_ATTEMPTS:
                _probe_log(
                    log_fn,
                    "mongo autofix pre gse wait {}s before next attempt ip={}".format(GSE_PROBE_INTERVAL_SEC, ip),
                )
                time.sleep(GSE_PROBE_INTERVAL_SEC)
        return last
    finally:
        _probe_log(
            log_fn,
            "mongo autofix pre gse end ip={} result={} at={} elapsed_sec={:.1f}".format(
                ip, last, _now_str(), time.monotonic() - started
            ),
        )


def _probe_datadir_writable(
    ip: str, bk_cloud_id: int, log_fn: Optional[Callable[[str], None]] = None
) -> Optional[bool]:
    """
    Optional: try write under common mongo data mounts.
    Returns False if write fails while GSE is up; None if probe inconclusive/skipped.
    """
    started = time.monotonic()
    _probe_log(log_fn, "mongo autofix pre datadir start ip={} at={}".format(ip, _now_str()))
    result: Optional[bool] = None
    try:
        script = r"""
set -e
ok=0
for d in /data1/mongodb /data/mongodb /data1 /data; do
  if [ -d "$d" ] && [ -w "$d" ]; then
    f="$d/.autofix_pre_write_$$"
    if echo ok > "$f" 2>/dev/null; then
      rm -f "$f" 2>/dev/null || true
      ok=1
      break
    fi
  fi
done
if [ "$ok" = "1" ]; then
  echo DATADIR_WRITABLE_OK
  exit 0
fi
echo DATADIR_WRITABLE_FAIL
exit 2
"""
        body = {
            **mongodb_fast_execute_script_common_kwargs,
            "timeout": GSE_SCRIPT_TIMEOUT,
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "task_name": f"mongo_autofix_pre_datadir_{ip}",
            "script_content": base64_encode(script),
            "script_language": 1,
            "target_server": {"ip_list": [{"ip": ip, "bk_cloud_id": bk_cloud_id}]},
        }
        try:
            resp = JobApi.fast_execute_script(body, raw=True, use_admin=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mongo autofix pre datadir probe issue fail ip=%s err=%s", ip, exc)
            return None

        if not resp.get("result") or not resp.get("data"):
            return None

        job_instance_id = resp["data"]["job_instance_id"]
        bk_biz_id = resp["data"].get("bk_biz_id") or env.JOB_BLUEKING_BIZ_ID
        for _i in range(JOB_POLL_MAX_RETRIES):
            try:
                status_resp = JobApi.get_job_instance_status(
                    {
                        "bk_scope_type": "biz_set",
                        "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
                        "bk_biz_id": bk_biz_id,
                        "job_instance_id": job_instance_id,
                        "return_ip_result": True,
                    },
                    raw=True,
                    use_admin=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("mongo autofix pre datadir poll fail ip=%s err=%s", ip, exc)
                return None

            data = (status_resp or {}).get("data") or {}
            if data.get("finished"):
                job_status = (data.get("job_instance") or {}).get("status")
                if job_status == 3:
                    result = True
                    return result
                # exit 2 / fail => not writable
                result = False
                return result
            time.sleep(JOB_POLL_INTERVAL)
        return None
    finally:
        _probe_log(
            log_fn,
            "mongo autofix pre datadir end ip={} result={} at={} elapsed_sec={:.1f}".format(
                ip, result, _now_str(), time.monotonic() - started
            ),
        )


def _probe_drs_login(
    cluster_id: int, ip: str, ports: List[int], log_fn: Optional[Callable[[str], None]] = None
) -> Tuple[bool, bool]:
    """
    DRS direct login on fault ip:port，执行 db.isMaster().ok。
    Returns (drs_ok, drs_auth_error). ok==1 为成功；其它/异常 => drs_ok=False。
    """
    started = time.monotonic()
    _probe_log(
        log_fn,
        "mongo autofix pre drs start ip={} ports={} at={}".format(ip, ports, _now_str()),
    )
    auth_error = False
    all_ok = True
    if not ports:
        _probe_log(
            log_fn,
            "mongo autofix pre drs end ip={} drs_ok=False auth_err=False at={} "
            "elapsed_sec={:.1f} reason=empty_ports".format(ip, _now_str(), time.monotonic() - started),
        )
        return False, False

    session = f"autofix_pre:{datetime.now(timezone.utc).replace(microsecond=0)}"
    for port in ports:
        addr = f"{ip}:{port}"
        try:
            param = MongoUtil.get_mongodb_DRS_args_direct(
                cluster_id=cluster_id,
                addr=addr,
                session=session,
                command="db.isMaster().ok",
                timeout=15,
            )
            rpc_results = DRSApi.mongodb_rpc(param)
            ok_val = _parse_drs_is_master_ok(rpc_results)
            if ok_val != 1:
                logger.warning("mongo autofix pre drs isMaster.ok fail addr=%s result=%s", addr, rpc_results)
                all_ok = False
        except Exception as exc:  # noqa: BLE001
            msg = str(getattr(exc, "message", "") or exc)
            logger.warning("mongo autofix pre drs fail addr=%s err=%s", addr, msg)
            if is_drs_auth_error(msg):
                auth_error = True
            all_ok = False
    if auth_error:
        all_ok = False
        auth_err = True
    else:
        auth_err = False
    _probe_log(
        log_fn,
        "mongo autofix pre drs end ip={} drs_ok={} auth_err={} at={} elapsed_sec={:.1f}".format(
            ip, all_ok, auth_err, _now_str(), time.monotonic() - started
        ),
    )
    return all_ok, auth_err


def _mark_instances_status(ip: str, ports: List[int], status: str, bk_host_id: int = 0) -> None:
    for model in (StorageInstance, ProxyInstance):
        qs = model.objects.filter(machine__ip=ip)
        if ports:
            qs = qs.filter(port__in=ports)
        if bk_host_id:
            qs = qs.filter(machine__bk_host_id=bk_host_id)
        updated = qs.update(status=status)
        logger.info(
            "mongo autofix pre mark status=%s model=%s ip=%s ports=%s count=%s",
            status,
            model.__name__,
            ip,
            ports,
            updated,
        )


def _mark_instances_operating(ip: str, ports: List[int], bk_host_id: int = 0) -> None:
    """流程占用：替换/拉起进行中，周期同步不会把 operating 改回 running。"""
    _mark_instances_status(ip, ports, InstanceStatus.OPERATING.value, bk_host_id=bk_host_id)


def _revert_instances_operating_to_unavailable(ip: str, ports: List[int], bk_host_id: int = 0) -> None:
    """跟单创建失败时，把刚打上的 operating 改回 unavailable，交给同步任务再判断是否恢复。"""
    for model in (StorageInstance, ProxyInstance):
        qs = model.objects.filter(machine__ip=ip, status=InstanceStatus.OPERATING.value)
        if ports:
            qs = qs.filter(port__in=ports)
        if bk_host_id:
            qs = qs.filter(machine__bk_host_id=bk_host_id)
        updated = qs.update(status=InstanceStatus.UNAVAILABLE.value)
        logger.info(
            "mongo autofix pre revert OPERATING->UNAVAILABLE model=%s ip=%s ports=%s count=%s",
            model.__name__,
            ip,
            ports,
            updated,
        )


def _link_pre_related_ticket(pre_ticket_id, followup_ticket: Optional[Ticket], log_fn=None) -> None:
    """
    将后续替换/重启/状态修复单挂到 PRE 确认单上（Delivery Flow + related_ticket）。
    done=False：此时 PRE 的内置流程仍在运行，插入已完成的 Flow 会被 current_flow 误认为当前流程，
    导致 PRE 流程结束后单据状态无法推进；PENDING 节点会在 PRE 内置流程结束后自动流转为完成。
    """
    if not pre_ticket_id or not followup_ticket:
        return
    try:
        pre_ticket = Ticket.objects.get(id=pre_ticket_id)
        pre_ticket.add_related_ticket(followup_ticket, done=False)
        msg = f"mongo autofix pre linked related_ticket={followup_ticket.id} to pre={pre_ticket_id}"
        logger.info(msg)
        if log_fn:
            log_fn(msg)
    except Ticket.DoesNotExist:
        logger.warning("mongo autofix pre ticket missing id=%s, skip relate", pre_ticket_id)
    except Exception as exc:  # noqa: BLE001 — 关联失败不影响主流程
        logger.warning("mongo autofix pre relate fail pre=%s follow=%s err=%s", pre_ticket_id, followup_ticket.id, exc)


def _unlock_pre_for_followup(pre_ticket_id, cluster_ids: List[int], log_fn=None) -> None:
    """
    PRE Inner 仍在 RUNNING 时出后续单会撞集群互斥；先对 PRE 的操作记录解锁 RELOAD/ENSURE_START/FIX_STATUS/AUTOFIX。
    """
    if not pre_ticket_id:
        return
    unlock_types = [
        TicketType.MONGODB_INSTANCE_RELOAD.value,
        TicketType.MONGODB_INSTANCE_ENSURE_START.value,
        TicketType.MONGODB_INSTANCE_FIX_STATUS.value,
        TicketType.MONGODB_AUTOFIX.value,
        TicketType.MONGODB_AUTOFIX_MANUAL.value,
        TicketType.MONGODB_DEFERRED_DEINSTALL.value,
    ]
    qs = ClusterOperateRecord.objects.filter(ticket_id=pre_ticket_id)
    if cluster_ids:
        qs = qs.filter(cluster_id__in=cluster_ids)
    for record in qs:
        record.unlock_ticket_type_operations(unlock_types)
        msg = f"mongo autofix pre unlock cluster={record.cluster_id} " f"for {unlock_types} on ticket={pre_ticket_id}"
        logger.info(msg)
        if log_fn:
            log_fn(msg)


def _create_replace_followup(core, cluster_ids):
    if is_mongos_core(core):
        return mongo_create_ticket(core, cluster_ids, mongos_list=build_mongos_list_from_core(core), mongod_list=[])
    mongod_list = build_mongod_list_from_core(core)
    return mongo_create_ticket(core, cluster_ids, mongos_list=[], mongod_list=mongod_list)


def _create_action_followup(core, action, cluster_ids, confirm_result, creator):
    """按 action 创建跟单并回写 Core。返回 (ticket, ok)；ok=False 表示未知 action。"""
    if action == ACTION_REPLACE:
        followup_ticket = _create_replace_followup(core, cluster_ids)
        core.refresh_from_db()
        core.confirm_result = confirm_result
        if not followup_ticket:
            core.deal_status = MongoAutofixStatus.FAIL.value
            core.status_version = "empty_resource_spec_or_create_fail"
        core.save(update_fields=["confirm_result", "deal_status", "status_version", "update_at"])
        return followup_ticket, True
    if action == ACTION_RELOAD:
        followup_ticket = create_mongo_ensure_start_ticket(core, creator=creator)
    elif action == ACTION_FIX_STATUS:
        followup_ticket = create_mongo_fix_status_ticket(core, creator=creator)
    else:
        core.deal_status = MongoAutofixStatus.FAIL.value
        core.confirm_result = confirm_result
        core.save(update_fields=["confirm_result", "deal_status", "update_at"])
        return None, False
    if followup_ticket:
        core.ticket_id = followup_ticket.id
        core.deal_status = MongoAutofixStatus.TICKETED.value
    else:
        core.deal_status = MongoAutofixStatus.FAIL.value
    core.confirm_result = confirm_result
    core.save(update_fields=["confirm_result", "ticket_id", "deal_status", "update_at"])
    return followup_ticket, True


class MongoAutofixPreTriageService(BaseService):
    """PRE triage: disk/GSE/DRS → follow-up ticket."""

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs") or {}
        global_data = data.get_one_of_inputs("global_data") or {}
        infos = kwargs.get("infos") or global_data.get("infos") or []
        if not infos:
            self.log_error("mongo autofix pre: empty infos")
            return False

        all_ok = True
        for info in infos:
            ok = self._handle_one(info, global_data)
            # 同组还有 PRE 未结束时替换单先挂起；这里在状态落库后决定是否开工
            maybe_execute_group_replace(info.get("autofix_core_id"))
            if not ok:
                all_ok = False
        return all_ok

    def _handle_one(self, info: dict, global_data: dict) -> bool:
        core_id = info.get("autofix_core_id")
        try:
            core = MongoAutofixCore.objects.get(id=core_id)
        except MongoAutofixCore.DoesNotExist:
            self.log_error(f"MongoAutofixCore id={core_id} not found")
            return False

        ip = info.get("ip") or core.ip
        bk_cloud_id = info.get("bk_cloud_id", core.bk_cloud_id)
        bk_host_id = info.get("bk_host_id") or core.bk_host_id
        ports = info.get("ports") or core.ports or []
        cluster_ids = info.get("cluster_ids") or core.cluster_ids or [core.cluster_id]
        cluster_id = info.get("cluster_id") or core.cluster_id or (cluster_ids[0] if cluster_ids else 0)

        disk_rw_ok = info.get("disk_rw_ok", core.disk_rw_ok)
        if disk_rw_ok is None:
            disk_rw_ok = -1

        gse_alive = _probe_gse_alive(ip, bk_cloud_id, log_fn=self.log_info)
        datadir_writable = None
        mongos = bool(info.get("wait_gse_forever")) or is_mongos_core(core)
        if gse_alive is True and not mongos:
            datadir_writable = _probe_datadir_writable(ip, bk_cloud_id, log_fn=self.log_info)

        drs_ok, drs_auth_error = False, False
        # 明确死机不再探 DRS；探测不确定时仍探 DRS，避免 Job 抖动误替换
        if disk_rw_ok != 0 and gse_alive is not False and datadir_writable is not False:
            drs_ok, drs_auth_error = _probe_drs_login(cluster_id, ip, ports, log_fn=self.log_info)

        action, confirm_result = decide_autofix_action(
            disk_rw_ok=disk_rw_ok,
            gse_alive=gse_alive,
            datadir_writable=datadir_writable,
            drs_ok=drs_ok,
            drs_auth_error=drs_auth_error,
        )
        self.log_info(
            f"autofix pre triage ip={ip} action={action} confirm={confirm_result} "
            f"disk_rw_ok={disk_rw_ok} gse={gse_alive} datadir={datadir_writable} "
            f"drs_ok={drs_ok} auth_err={drs_auth_error}"
        )
        write_autofix_log(
            MongoAutofixLogEvent.TRIAGE,
            f"action={action} confirm={confirm_result}",
            core=core,
            context={
                "action": action,
                "confirm_result": confirm_result,
                "disk_rw_ok": disk_rw_ok,
                "gse_alive": gse_alive,
                "datadir_writable": datadir_writable,
                "drs_ok": drs_ok,
                "drs_auth_error": drs_auth_error,
            },
            confirm_result=confirm_result,
        )

        core.confirm_result = confirm_result
        if action == ACTION_MANUAL:
            # 不再静默 IGNORE：出显式人工处理单便于跟踪
            creator = global_data.get("created_by") or "admin"
            pre_ticket_id = global_data.get("uid") or core.pre_ticket_id
            _unlock_pre_for_followup(pre_ticket_id, cluster_ids, log_fn=self.log_info)
            try:
                followup_ticket = create_mongo_manual_ticket(core, creator=creator)
            except Exception as exc:  # noqa: BLE001
                self.log_error(f"create manual ticket fail: {exc}")
                core.deal_status = MongoAutofixStatus.FAIL.value
                core.status_version = str(exc)[:64]
                core.save(update_fields=["confirm_result", "deal_status", "status_version", "update_at"])
                write_autofix_log(MongoAutofixLogEvent.ERROR, f"create MANUAL fail: {exc}", core=core)
                return False
            if followup_ticket:
                core.ticket_id = followup_ticket.id
                core.deal_status = MongoAutofixStatus.TICKETED.value
                core.save(update_fields=["confirm_result", "ticket_id", "deal_status", "update_at"])
                write_autofix_log(
                    MongoAutofixLogEvent.FOLLOWUP_TICKET,
                    f"created follow-up ticket={followup_ticket.id} action={action}",
                    core=core,
                    context={"action": action, "ticket_id": followup_ticket.id},
                )
                _link_pre_related_ticket(pre_ticket_id, followup_ticket, log_fn=self.log_info)
            else:
                core.deal_status = MongoAutofixStatus.FAIL.value
                core.save(update_fields=["confirm_result", "deal_status", "update_at"])
                write_autofix_log(MongoAutofixLogEvent.ERROR, "follow-up MANUAL ticket create failed", core=core)
                return False
            return True

        # REPLACE/RELOAD 打 operating；login_ok 修状态不要先把健康实例打挂
        marked_operating = False
        if action in (ACTION_REPLACE, ACTION_RELOAD):
            _mark_instances_operating(ip=ip, ports=ports, bk_host_id=bk_host_id)
            marked_operating = True

        creator = global_data.get("created_by") or "admin"
        pre_ticket_id = global_data.get("uid") or core.pre_ticket_id
        # PRE 仍持有集群互斥锁时，先放行后续替换/重启
        _unlock_pre_for_followup(pre_ticket_id, cluster_ids, log_fn=self.log_info)
        try:
            followup_ticket, known = _create_action_followup(core, action, cluster_ids, confirm_result, creator)
        except Exception as exc:  # noqa: BLE001
            self.log_error(f"create follow-up ticket fail: {exc}")
            core.confirm_result = confirm_result
            core.deal_status = MongoAutofixStatus.FAIL.value
            core.status_version = str(exc)[:64]
            core.save(update_fields=["confirm_result", "deal_status", "status_version", "update_at"])
            write_autofix_log(MongoAutofixLogEvent.ERROR, f"create follow-up fail: {exc}", core=core)
            if marked_operating:
                _revert_instances_operating_to_unavailable(ip=ip, ports=ports, bk_host_id=bk_host_id)
            return False
        if not known:
            self.log_error(f"unknown action={action}")
            write_autofix_log(MongoAutofixLogEvent.ERROR, f"unknown action={action}", core=core)
            return False

        if followup_ticket:
            write_autofix_log(
                MongoAutofixLogEvent.FOLLOWUP_TICKET,
                f"created follow-up ticket={followup_ticket.id} action={action}",
                core=core,
                context={"action": action, "ticket_id": followup_ticket.id},
            )
        elif core.deal_status == MongoAutofixStatus.FAIL.value:
            write_autofix_log(MongoAutofixLogEvent.ERROR, "follow-up ticket create failed", core=core)
            if marked_operating:
                _revert_instances_operating_to_unavailable(ip=ip, ports=ports, bk_host_id=bk_host_id)

        _link_pre_related_ticket(pre_ticket_id, followup_ticket, log_fn=self.log_info)
        return True

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class MongoAutofixPreTriageComponent(Component):
    name = __name__
    code = "mongo_autofix_pre_triage"
    bound_service = MongoAutofixPreTriageService
