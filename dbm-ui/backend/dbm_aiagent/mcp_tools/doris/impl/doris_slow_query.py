# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Doris 慢查询分析：在 Doris FE 上执行固定的慢查询分析动作。
"""

import json
import logging
import re
import time
import uuid
from typing import Dict, Iterable, List

from django.utils.translation import gettext as _

from backend import env
from backend.components import JobApi
from backend.db_meta.enums import InstanceRole, InstanceStatus
from backend.db_meta.models import Cluster
from backend.dbm_aiagent.mcp_tools.doris.impl.cluster_meta import validate_doris_cluster
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpBaseException
from backend.flow.consts import DBA_ROOT_USER
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.utils.string import base64_encode

logger = logging.getLogger("root")

# dbactuator 把 JSON 结果夹在这两行之间，避免和作业平台自己的日志混在一起。
_RESULT_BEGIN = "DORIS_SLOW_QUERY_RESULT_BEGIN"
_RESULT_END = "DORIS_SLOW_QUERY_RESULT_END"
# 轮询间隔。总超时与 APIGW 后端超时对齐，超时后调用方会看到作业仍在跑。
_POLL_INTERVAL = 3
_POLL_TIMEOUT = 120
# 失败时只回传日志尾部，避免整段作业日志进入异常信息。
_MAX_ERROR_LOG_CHARS = 2000
# 作业名只带 uid 前缀，避免任务名过长。
_UID_PREFIX_LENGTH = 8
_RESULT_PATTERN = re.compile(rf"{re.escape(_RESULT_BEGIN)}\s*(.*?)\s*{re.escape(_RESULT_END)}", re.DOTALL)
# dbactuator 中执行慢查询分析的子命令。
_ACTUATOR_SUBCOMMAND = "slow_query"
# 旧版 dbactuator 没有该子命令时，doris 父命令的 ValidateSubCommand 会输出这行错误。
_UNSUPPORTED_SUBCOMMAND_PATTERN = re.compile(rf"Unknown subcommand {re.escape(_ACTUATOR_SUBCOMMAND)}\b")
# 密码服务中 Doris 账号按集群域名存储，端口固定为 0。
# 写入见 flow/plugins/components/collections/doris/rewrite_doris_config.py 的 write_auth_to_prv_manager。
_DORIS_AUTH_PORT = 0
# 以 Doris 内置 admin 账号执行查询。执行端会排除 root、admin 的审计记录，工具自身的查询也随之排除。
_DORIS_QUERY_USER = "admin"


def query_doris_audit_logs(
    cluster_domain: str,
    start_time: str,
    end_time: str,
    min_query_time_ms: int,
    limit: int,
    db_name: str = "",
) -> Dict:
    """查询指定时间范围内的 Doris 慢查询审计日志。

    实际 SQL 由 dbactuator 生成，这里只传结构化过滤条件。
    min_query_time_ms、limit 的默认值和上下限由入参序列化器负责，这里不重复维护。

    @param cluster_domain: 集群访问域名
    @param start_time: 开始时间，集群本地时间，包含该时刻
    @param end_time: 结束时间，集群本地时间，不包含该时刻
    @param min_query_time_ms: 最小查询耗时，单位毫秒
    @param limit: 最多返回条数
    @param db_name: 按库名过滤，空字符串表示不过滤
    @return: dbactuator 返回的审计结果
    """
    return _query_doris_slow_query(
        cluster_domain=cluster_domain,
        payload={
            "sql_type": "audit_logs",
            "start_time": start_time,
            "end_time": end_time,
            "min_query_time_ms": min_query_time_ms,
            "limit": limit,
            "db_name": db_name,
        },
    )


def query_doris_show_create_tables(cluster_domain: str, tables: Iterable[Dict]) -> Dict:
    """批量查询库表的建表语句。重复的库表只查询一次。

    @param cluster_domain: 集群访问域名
    @param tables: 库表列表，每项包含 db_name 和 table_name
    @return: dbactuator 返回的建表语句结果
    """
    return _query_doris_slow_query(
        cluster_domain=cluster_domain,
        payload={"sql_type": "show_create_tables", "tables": _unique_tables(tables)},
    )


def _unique_tables(tables: Iterable[Dict]) -> List[Dict]:
    """按 (db_name, table_name) 去重，保留首次出现的顺序。

    Doris 库表名默认区分大小写，这里按原样比较。

    @param tables: 库表列表，每项包含 db_name 和 table_name
    @return: 去重后的库表列表
    """
    seen = set()
    unique = []
    for table in tables:
        key = (table["db_name"], table["table_name"])
        if key in seen:
            continue
        seen.add(key)
        unique.append({"db_name": table["db_name"], "table_name": table["table_name"]})
    return unique


def _query_doris_slow_query(cluster_domain: str, payload: Dict) -> Dict:
    """在一台 Follower FE 上执行固定的慢查询动作。

    审计表是集群共享表，查一台 FE 即可。只选 RUNNING 的 Follower；没有时直接报错，
    不下发到状态异常的机器上空等作业超时。
    连接账号固定为 Doris 内置 admin，密码从密码服务按集群域名、端口 0 读取。

    @param cluster_domain: 集群访问域名
    @param payload: 不含连接信息的查询参数，sql_type 决定动作
    @return: 结果标记之间的 JSON
    """
    if payload.get("sql_type") not in ("audit_logs", "show_create_tables"):
        raise DBMMcpBaseException(msg=_("不支持的 Doris SQL 类型"))

    cluster = validate_doris_cluster(cluster_domain)
    follower = (
        cluster.storageinstance_set.select_related("machine")
        .filter(
            instance_role=InstanceRole.DORIS_FOLLOWER,
            status=InstanceStatus.RUNNING,
        )
        .first()
    )
    if follower is None:
        raise DBMMcpBaseException(msg=_("Doris 集群 {} 没有 running 状态的 Follower FE，无法执行慢查询分析").format(cluster_domain))

    password = PayloadHandler.get_bigdata_password_by_cluster(cluster, _DORIS_AUTH_PORT, _DORIS_QUERY_USER)
    if not password:
        raise DBMMcpBaseException(
            msg=_("密码服务中没有 Doris 集群 {} 的 {} 账号密码，无法执行慢查询分析").format(cluster_domain, _DORIS_QUERY_USER)
        )

    exec_payload = {
        **payload,
        "host": "127.0.0.1",
        "query_port": follower.port,
        "username": _DORIS_QUERY_USER,
        "password": password,
    }
    job_instance_id = _execute_actuator_job(
        cluster=cluster,
        target_ip=follower.machine.ip,
        payload=exec_payload,
    )
    logs = _wait_for_job_logs(job_instance_id)
    return _parse_job_logs(logs, job_instance_id, secret=password, target_ip=follower.machine.ip)


def _execute_actuator_job(cluster: Cluster, target_ip: str, payload: Dict) -> int:
    """把 dbactuator 拷到独立工作目录后执行，避免并发作业共用日志目录。

    @param cluster: 目标集群
    @param target_ip: Follower FE 所在机器
    @param payload: 含连接信息的执行参数，密码只放在 payload 里
    @return: 作业实例 ID
    """
    uid = uuid.uuid4().hex
    root_id = f"doris-mcp-{uid}"
    encoded_payload = base64_encode(json.dumps(payload, ensure_ascii=False))
    script = f"""set -e
workdir=/data/install/dbactuator-{uid}
trap 'rm -rf "$workdir"' EXIT
mkdir -p "$workdir/logs"
cp /data/install/dbactuator "$workdir/dbactuator"
cd "$workdir"
chmod +x dbactuator
./dbactuator doris {_ACTUATOR_SUBCOMMAND} --uid "{uid}" --root_id "{root_id}" --node_id "{uid}" \\
  --payload "{encoded_payload}" 2>&1
"""
    body = {
        "bk_scope_type": "biz_set",
        "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
        "task_name": f"DBM_Doris_Slow_Query_{uid[:_UID_PREFIX_LENGTH]}",
        "script_content": base64_encode(script),
        "script_language": 1,
        "target_server": {
            "ip_list": [{"ip": target_ip, "bk_cloud_id": cluster.bk_cloud_id}],
        },
        "account_alias": DBA_ROOT_USER,
        "timeout": _POLL_TIMEOUT,
    }
    response = JobApi.fast_execute_script(body, raw=True, use_admin=True)
    if response.get("code") != 0 or not response.get("result"):
        raise DBMMcpBaseException(msg=response.get("message") or _("执行 Doris 慢查询分析作业失败"))
    job_instance_id = (response.get("data") or {}).get("job_instance_id")
    if not job_instance_id:
        raise DBMMcpBaseException(msg=_("Doris 慢查询分析作业未返回 job_instance_id"))
    return job_instance_id


def _wait_for_job_logs(job_instance_id: int) -> str:
    """轮询作业直到结束，并取回脚本日志。

    @param job_instance_id: 作业实例 ID
    @return: 脚本输出
    """
    deadline = time.monotonic() + _POLL_TIMEOUT
    while time.monotonic() < deadline:
        status = JobApi.get_job_instance_status(
            {
                "bk_scope_type": "biz_set",
                "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
                "job_instance_id": job_instance_id,
                "return_ip_result": True,
            },
            use_admin=True,
        )
        if status.get("finished"):
            logs = _fetch_job_logs(job_instance_id, status)
            if logs:
                return logs
            raise DBMMcpBaseException(msg=_("Doris 慢查询分析作业已结束，但没有获取到执行日志"))
        time.sleep(_POLL_INTERVAL)
    raise DBMMcpBaseException(msg=_("Doris 慢查询分析作业超时，job_instance_id: {}").format(job_instance_id))


def _fetch_job_logs(job_instance_id: int, status: Dict) -> str:
    """按作业步骤和主机拉取脚本日志。

    @param job_instance_id: 作业实例 ID
    @param status: 作业状态接口的返回
    @return: 合并后的日志；缺少步骤或主机时返回空串
    """
    step_instances = status.get("step_instance_list") or []
    if not step_instances:
        return ""
    step_instance_id = step_instances[0].get("step_instance_id")
    ip_results = step_instances[0].get("step_ip_result_list") or []
    host_ids = [item["bk_host_id"] for item in ip_results if item.get("bk_host_id")]
    if not step_instance_id or not host_ids:
        return ""
    result = JobApi.batch_get_job_instance_ip_log(
        {
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "job_instance_id": job_instance_id,
            "step_instance_id": step_instance_id,
            "host_id_list": host_ids,
        },
        use_admin=True,
    )
    logs = [item.get("log_content", "") for item in result.get("script_task_logs") or []]
    return "\n".join(logs)


def _parse_job_logs(logs: str, job_instance_id: int, secret: str = "", target_ip: str = "") -> Dict:
    """从作业日志中截取结果标记之间的 JSON。

    找不到标记时，先判断是否是目标机 dbactuator 版本过旧；否则把日志尾部放进异常，并抹掉明文密码。

    @param logs: 作业日志
    @param job_instance_id: 作业实例 ID，写入失败信息
    @param secret: 需要从失败日志中抹掉的密码
    @param target_ip: 执行作业的 FE 机器，写入版本过旧的提示
    @return: 解析后的结果，包含 sql_type 和 data
    """
    match = _RESULT_PATTERN.search(logs or "")
    if not match:
        if _UNSUPPORTED_SUBCOMMAND_PATTERN.search(logs or ""):
            raise DBMMcpBaseException(
                msg=_("FE 机器 {} 上的 dbactuator 版本过旧，不支持 doris {} 子命令，请先更新 dbactuator 后重试，job_instance_id: {}").format(
                    target_ip, _ACTUATOR_SUBCOMMAND, job_instance_id
                )
            )
        short_logs = (logs or "").strip()[-_MAX_ERROR_LOG_CHARS:]
        if secret:
            short_logs = short_logs.replace(secret, "***")
        raise DBMMcpBaseException(
            msg=_("Doris 慢查询分析失败，job_instance_id: {}，执行输出: {}").format(job_instance_id, short_logs)
        )
    try:
        result = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise DBMMcpBaseException(msg=_("解析 Doris 慢查询分析结果失败: {}").format(exc)) from exc
    if not isinstance(result, dict) or "data" not in result:
        raise DBMMcpBaseException(msg=_("Doris 慢查询分析返回了无效结果"))
    return result
