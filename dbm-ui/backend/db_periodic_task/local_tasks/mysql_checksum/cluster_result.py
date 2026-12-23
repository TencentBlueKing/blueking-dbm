import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from django.utils.translation import gettext as _

from backend.components import DRSApi
from backend.db_meta.enums import InstanceInnerRole
from backend.db_meta.models import Cluster, StorageInstance, StorageInstanceTuple
from backend.db_report.enums import ReportStateType
from backend.db_report.models import ChecksumCheckReport, ChecksumInstance
from backend.flow.consts import (
    CHECKSUM_MARKER_DB_TBL,
    CHECKSUM_SKIP_REASON_MAP,
    ROLLBACK_DB_TAIL,
    STAGE_DB_HEADER,
    SYSTEM_DBS,
    InstanceStatus,
)
from backend.utils.time import datetime2str

logger = logging.getLogger("celery")

CHECKSUM_SERIAL_RS = "checksum-rs"
CHECKSUM_GO_DAILY_MARKER = "_dba_fake_daily"
CHECKSUM_GO_ROUND_START_MARKER = "_dba_fake_round_start"


@dataclass
class ChecksumResult:
    ip: str
    port: int
    master_ip: str = "0.0.0.0"
    master_port: int = 0
    reported: bool = False
    inconsistent_details: Dict[str, List[str]] = field(default_factory=dict)
    skipped_details: Dict[str, List[str]] = field(default_factory=dict)

    def add_inconsistent_table(self, db: str, table: str) -> None:
        tables = self.inconsistent_details.setdefault(db, [])
        if table not in tables:
            tables.append(table)

    def add_skipped_table(self, db: str, table: str) -> None:
        tables = self.skipped_details.setdefault(db, [])
        if table not in tables:
            tables.append(table)


def calc_failed_days(cluster: Cluster, log_end_time: datetime) -> int:
    """
    计算连续失败天数：
    - 找最近一个正常（ReportStateType.NORMAL）的报告（按 id 倒序），如果找不到则取最早的一条报告（按 id 升序）
    - 以 log_end_time - report.create_at 的天数差返回
    - 如果没有任何报告则返回 1（首次失败）
    """
    report = (
        ChecksumCheckReport.objects.filter(cluster=cluster, state=ReportStateType.NORMAL.value).order_by("-id").first()
    )
    if not report:
        report = ChecksumCheckReport.objects.filter(cluster=cluster).order_by("id").first()
    if not report:
        return 1
    # 确保天数差至少为 1
    delta_days = max(1, (log_end_time - report.create_at).days)
    return delta_days


def _build_go_checksum_cmds(ip: str, port: int, enabled: bool) -> List[str]:
    """
    构造 checksum-go 查询校验结果的 SQL，参数 ip/port 为主库地址。

    - enabled=False：只返回 1 条 SQL
      1. 最近 24h 是否存在 _dba_fake_daily marker；有则校验已执行，无则校验未执行
    - enabled=True：返回 3 条 SQL
      1. 最近 24h 非 fake 校验记录数（排除 _dba_fake_daily、_dba_fake_round_start）；
         为 0 时需再结合第 3 条判断是空库还是校验未执行
      2. 最近 24h 不一致的表（this_cnt <> master_cnt 或 this_crc <> master_crc）
      3. 可校验表数量（排除系统库、stage_truncate、rollback、bak 库）；为 0 表示空库
    """
    if not enabled:
        return [
            "SELECT COUNT(*) AS cnt FROM infodba_schema.checksum_history \
            WHERE ts >= DATE_SUB(NOW(), INTERVAL 24 HOUR) AND (master_ip = '{}' AND master_port = {}) \
            AND db = '{}'".format(
                ip,
                port,
                CHECKSUM_GO_DAILY_MARKER,
            ),
        ]

    system_dbs = ", ".join(f"'{db}'" for db in SYSTEM_DBS)
    return [
        "SELECT COUNT(*) AS cnt FROM infodba_schema.checksum_history \
        WHERE ts >= DATE_SUB(NOW(), INTERVAL 24 HOUR) AND (master_ip = '{}' AND master_port = {}) \
        AND db NOT IN ('{}', '{}')".format(
            ip,
            port,
            CHECKSUM_GO_DAILY_MARKER,
            CHECKSUM_GO_ROUND_START_MARKER,
        ),
        "SELECT db, tbl, COUNT(*) AS inconsistent_cnt FROM infodba_schema.checksum_history \
        WHERE ts >= DATE_SUB(NOW(), INTERVAL 24 HOUR) \
        AND (this_cnt <> master_cnt OR this_crc <> master_crc) \
        AND (master_ip = '{}' AND master_port = {}) GROUP BY db, tbl".format(
            ip,
            port,
        ),
        "SELECT COUNT(*) AS table_cnt FROM information_schema.tables \
        WHERE table_type = 'BASE TABLE' \
        AND table_schema NOT IN ({}) \
        AND LEFT(table_schema, CHAR_LENGTH('{}')) <> '{}' \
        AND RIGHT(table_schema, CHAR_LENGTH('{}')) <> '{}' \
        AND LEFT(table_schema, 4) <> 'bak_'".format(
            system_dbs,
            STAGE_DB_HEADER,
            STAGE_DB_HEADER,
            ROLLBACK_DB_TAIL,
            ROLLBACK_DB_TAIL,
        ),
    ]


def _build_rs_checksum_cmds(ip: str, port: int, enabled: bool) -> List[str]:
    """
    构造 checksum-rs 查询校验结果的 SQL，参数 ip/port 为主库地址。

    注意：_dbm_checksum_marker 是 checksum-rs 在整轮校验最后才写的，
    因此最近 24h 必须存在该 marker，否则说明校验没有正常跑完（异常退出或未执行）。

    - enabled=False：只返回 1 条 SQL
      1. 最近 24h 是否存在 _dbm_checksum_marker；有则校验正常，无则判为校验未执行
    - enabled=True：返回 2 条 SQL
      1. 最近 24h 是否存在 _dbm_checksum_marker；没有 marker 说明校验未正常跑完，
         无论有无记录都判为校验未执行
      2. 最近 24h 不一致的表：this_cnt <> master_cnt、this_crc <> master_crc，
         或 this_cnt < 0（rs 跳过表，this_cnt/master_cnt 为相同负值 -1 ~ -5，min_this_cnt 带出原因码）
    """
    cmds = [
        "SELECT COUNT(*) AS cnt FROM infodba_schema.checksum_history \
        WHERE ts >= DATE_SUB(NOW(), INTERVAL 24 HOUR) AND (master_ip = '{}' AND master_port = {}) \
        AND db = '{}'".format(
            ip,
            port,
            CHECKSUM_MARKER_DB_TBL,
        ),
    ]
    if enabled:
        cmds.append(
            "SELECT db, tbl, COUNT(*) AS inconsistent_cnt, MIN(this_cnt) AS min_this_cnt \
            FROM infodba_schema.checksum_history \
            WHERE ts >= DATE_SUB(NOW(), INTERVAL 24 HOUR) \
            AND (this_cnt <> master_cnt OR this_crc <> master_crc OR this_cnt < 0) \
            AND (master_ip = '{}' AND master_port = {}) GROUP BY db, tbl".format(
                ip,
                port,
            )
        )
    return cmds


CHECKSUM_CMD_BUILDERS = {
    CHECKSUM_SERIAL_RS: _build_rs_checksum_cmds,
    "checksum-go": _build_go_checksum_cmds,
}


def _exec_checksum_drs(
    cluster: Cluster,
    inst: StorageInstance,
    master_inst: StorageInstance,
    bk_cloud_id: int,
    enabled: bool,
    serial: str,
) -> List[dict]:
    """通过 DRS 查询实例的校验结果，返回 cmd_results，失败抛异常。"""
    drs_raw_res = DRSApi.rpc(
        {
            "bk_cloud_id": bk_cloud_id,
            "addresses": [inst.ip_port],
            "cmds": CHECKSUM_CMD_BUILDERS[serial](master_inst.machine.ip, master_inst.port, enabled),
        }
    )

    inst_addr = "{}:{}".format(inst.machine.ip, inst.port)
    master_addr = "{}:{}".format(master_inst.machine.ip, master_inst.port)
    if drs_raw_res[0]["error_msg"]:
        error = drs_raw_res[0]["error_msg"]
        logger.error(
            "[mysql_checksum_daily_report] drs failed: cluster=%s inst=%s master=%s serial=%s enabled=%s error=%s",
            cluster.immute_domain,
            inst_addr,
            master_addr,
            serial,
            enabled,
            error,
        )
        raise Exception(error)  # noqa

    cmd_results = drs_raw_res[0]["cmd_results"]
    for cmd_result in cmd_results:
        if cmd_result.get("error_msg"):
            error = cmd_result["error_msg"]
            logger.error(
                "[mysql_checksum_daily_report] sql failed: cluster=%s inst=%s master=%s serial=%s enabled=%s cmd=%s error=%s",
                cluster.immute_domain,
                inst_addr,
                master_addr,
                serial,
                enabled,
                cmd_result.get("cmd", ""),
                error,
            )
            raise Exception(error)  # noqa
    return cmd_results


def _parse_checksum_result(
    cluster: Cluster,
    inst: StorageInstance,
    master_inst: StorageInstance,
    cmd_results: List[dict],
    enabled: bool,
    serial: str,
) -> Optional[ChecksumResult]:
    """
    解析 DRS 结果：
    - checksum-go 关闭校验：有 _dba_fake_daily marker 返回 None，无则返回 reported=False 的结果
    - checksum-go 开启校验：空库或一致返回 None，校验未执行返回 reported=False 的结果，不一致返回 reported=True 的结果
    - checksum-rs 关闭校验：有 _dbm_checksum_marker 返回 None，无则返回 reported=False 的结果
    - checksum-rs 开启校验：无 marker 返回 reported=False 的结果，一致返回 None；
      不一致表写入 inconsistent_details，跳过表写入 skipped_details，两者都返回 reported=True 的结果
    """
    checksum = ChecksumResult(
        ip=inst.machine.ip,
        port=inst.port,
        master_ip=master_inst.machine.ip,
        master_port=master_inst.port,
    )
    checksum_cnt = int(cmd_results[0]["table_data"][0]["cnt"])
    log_prefix = (
        "[mysql_checksum_daily_report] result: cluster={} inst={}:{} master={}:{} serial={} enabled={}".format(
            cluster.immute_domain,
            inst.machine.ip,
            inst.port,
            master_inst.machine.ip,
            master_inst.port,
            serial,
            enabled,
        )
    )

    if serial == CHECKSUM_SERIAL_RS:
        if checksum_cnt <= 0:
            logger.info("%s marker_cnt=%d outcome=not_executed", log_prefix, checksum_cnt)
            return checksum
        if not enabled:
            logger.info("%s marker_cnt=%d outcome=ok", log_prefix, checksum_cnt)
            return None
    elif not enabled:
        if checksum_cnt > 0:
            logger.info("%s daily_marker_cnt=%d outcome=ok", log_prefix, checksum_cnt)
            return None
        logger.info("%s daily_marker_cnt=%d outcome=not_executed", log_prefix, checksum_cnt)
        return checksum
    elif checksum_cnt <= 0:
        table_cnt = int(cmd_results[2]["table_data"][0]["table_cnt"])
        if table_cnt <= 0:
            logger.info("%s record_cnt=%d table_cnt=%d outcome=ok_empty_db", log_prefix, checksum_cnt, table_cnt)
            return None
        logger.info("%s record_cnt=%d table_cnt=%d outcome=not_executed", log_prefix, checksum_cnt, table_cnt)
        return checksum

    inconsistent_rows = cmd_results[1]["table_data"]
    if not inconsistent_rows:
        logger.info("%s cnt=%d inconsistent_tables=0 outcome=ok", log_prefix, checksum_cnt)
        return None

    checksum.reported = True
    inconsistent_cnt = 0
    skipped_cnt = 0
    for inconsistent_row in inconsistent_rows:
        table = inconsistent_row["tbl"]
        min_this_cnt = int(inconsistent_row.get("min_this_cnt") or 0)
        if min_this_cnt < 0:
            reason = CHECKSUM_SKIP_REASON_MAP.get(min_this_cnt, _("未知原因({})").format(min_this_cnt))
            checksum.add_skipped_table(inconsistent_row["db"], f"{table}（跳过：{reason}）")
            skipped_cnt += 1
        else:
            checksum.add_inconsistent_table(inconsistent_row["db"], table)
            inconsistent_cnt += 1
    logger.info(
        "%s cnt=%d inconsistent_tables=%d skipped_tables=%d outcome=inconsistent inconsistency=%s skipped=%s",
        log_prefix,
        checksum_cnt,
        inconsistent_cnt,
        skipped_cnt,
        checksum.inconsistent_details,
        checksum.skipped_details,
    )
    return checksum


def get_results(
    cluster: Cluster, bk_cloud_id: int, enabled: bool, serial: str
) -> Tuple[List[ChecksumResult], List[ChecksumResult]]:
    """
    通过 DRS 查询每个从库实例的校验结果，返回 (不一致实例列表, 校验未执行实例列表)。

    判定策略：
    - enabled=True + checksum-go：
      - 最近 24h 查不到非 fake 校验记录（排除 _dba_fake_daily、_dba_fake_round_start）时，再查可校验表数量：
        - 可校验表数量为 0（空库）→ 忽略，不产生结果
        - 可校验表数量大于 0 → 归为校验未执行
      - 有非 fake 校验记录且存在 this_cnt <> master_cnt 或 this_crc <> master_crc → 归为不一致
      - 有非 fake 校验记录且无不一致行 → 忽略，不产生结果
    - enabled=True + checksum-rs：
      - 最近 24h 没有 _dbm_checksum_marker → 归为校验未执行
      - 有 marker 且存在 this_cnt <> master_cnt、this_crc <> master_crc 或 this_cnt < 0（跳过表）→ 归为不一致，
        其中跳过表单独记在 skipped_details，真实不一致记在 inconsistent_details
      - 有 marker 且无不一致行 → 忽略，不产生结果
    - enabled=False：
      - checksum-go 看 _dba_fake_daily，checksum-rs 看 _dbm_checksum_marker；
        最近 24h 有 marker → 忽略，没有 marker → 归为校验未执行
    """
    inconsistent: List[ChecksumResult] = []
    not_executed: List[ChecksumResult] = []

    # 每条 pair 是 StorageInstanceTuple：
    # - pair.receiver：下游从库/REPEATER 的 StorageInstance（已预加载 machine）
    # - pair.ejector：上游 MASTER 的 StorageInstance（已预加载 machine）
    pairs = (
        StorageInstanceTuple.objects.filter(
            receiver__cluster=cluster,
            receiver__instance_inner_role__in=[InstanceInnerRole.SLAVE.value, InstanceInnerRole.REPEATER.value],
            ejector__instance_inner_role=InstanceInnerRole.MASTER,
        )
        .exclude(receiver__status=InstanceStatus.UNAVAILABLE)
        .select_related("receiver__machine", "ejector__machine")
    )

    for pair in pairs:
        inst = pair.receiver
        master_inst = pair.ejector

        cmd_results = _exec_checksum_drs(cluster, inst, master_inst, bk_cloud_id, enabled, serial)
        checksum = _parse_checksum_result(cluster, inst, master_inst, cmd_results, enabled, serial)
        if checksum is None:
            continue

        if checksum.reported:
            inconsistent.append(checksum)
        else:
            not_executed.append(checksum)

    return inconsistent, not_executed


def save_report(
    cluster: Cluster,
    inconsistent_list: List[ChecksumResult],
    not_executed_list: List[ChecksumResult],
    start_time: datetime,
    end_time: datetime,
) -> ChecksumCheckReport:
    """
    在 db_report 中创建 ChecksumCheckReport 以及对应的 ChecksumInstance
    """
    err_msg = ""
    status = True
    state = ReportStateType.NORMAL.value

    if inconsistent_list:
        status = False
        state = ReportStateType.ABNORMAL.value
        err_msg = "data is not consistent [{}]>[{}]".format(datetime2str(start_time), datetime2str(end_time))

    if not_executed_list:
        status = False
        state = ReportStateType.ABNORMAL.value
        if err_msg:
            err_msg += "; "
        err_msg += "no checksum logs found [{}]>[{}]".format(datetime2str(start_time), datetime2str(end_time))

    if err_msg == "":
        err_msg = "success"

    failed = inconsistent_list + not_executed_list
    try:
        report = ChecksumCheckReport.objects.create(
            bk_biz_id=cluster.bk_biz_id,
            bk_cloud_id=cluster.bk_cloud_id,
            cluster=cluster.immute_domain,
            cluster_type=cluster.cluster_type,
            status=status,
            msg=err_msg,
            fail_slaves=len(failed),
            failed_days=calc_failed_days(cluster, end_time),
            state=state,
        )
    except Exception:
        logger.exception(
            "[mysql_checksum_daily_report] create ChecksumCheckReport failed: cluster=%s", cluster.immute_domain
        )
        raise

    # 创建每个失败或未上报实例的 ChecksumInstance
    for r in failed:
        try:
            details: Dict[str, List[str]] = {}
            for source in (r.inconsistent_details, r.skipped_details):
                for db, tables in source.items():
                    details.setdefault(db, []).extend(tables)
            ChecksumInstance.objects.create(
                ip=r.ip,
                port=r.port,
                master_ip=r.master_ip,
                master_port=r.master_port,
                details=details,
                report=report,
            )
        except Exception:  # noqa
            logger.exception(
                "[mysql_checksum_daily_report] create ChecksumInstance failed: cluster=%s instance=%s:%s",
                cluster.immute_domain,
                r.ip,
                r.port,
            )

    return report
