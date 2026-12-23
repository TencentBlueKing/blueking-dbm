import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from blueapps.core.celery.celery import app
from celery import shared_task
from django.utils.translation import gettext as _

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import LevelName
from backend.configuration.constants import DBType
from backend.configuration.helpers import mysql_checksum_serial
from backend.configuration.models import DBAdministrator
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, StorageInstance
from backend.db_periodic_task.local_tasks.mysql_checksum.cluster_result import get_results, save_report
from backend.db_report.portrait import MysqlPortraitDimensionCode, ingest_summary
from backend.db_report.portrait.exceptions import PortraitSDKBaseException
from backend.flow.utils.mysql.mysql_bk_config import get_cluster_config, get_engine_from_bk_mysql_config
from backend.ticket.builders.common.constants import MYSQL_CHECKSUM_TABLE, MySQLDataRepairTriggerMode
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket
from backend.utils.time import date2str

logger = logging.getLogger("celery")


@app.task
def generate_cluster_report(index: int, cluster_id: int, now: Optional[datetime] = None):
    """
    单个集群的检查任务：
    - 获取集群、实例信息
    - 解析是否有数据不一致或校验未执行实例
    - 写入 db_report 表
    """
    cluster_obj = Cluster.objects.get(pk=cluster_id)

    end_time = now
    start_time = end_time - timedelta(hours=24)

    checksum_enabled = _checksum_enabled(cluster_obj)
    serial = mysql_checksum_serial(
        bk_biz_id=cluster_obj.bk_biz_id,
        cluster_id=cluster_obj.pk,
        immute_domain=cluster_obj.immute_domain,
    )
    logger.info(
        "[mysql_checksum_daily_report] report start: index=%s cluster_id=%s domain=%s bk_cloud_id=%s serial=%s enabled=%s "
        "window=[%s, %s]",
        index,
        cluster_id,
        cluster_obj.immute_domain,
        cluster_obj.bk_cloud_id,
        serial,
        checksum_enabled,
        start_time,
        end_time,
    )

    inconsistent_list, not_executed_list = get_results(cluster_obj, cluster_obj.bk_cloud_id, checksum_enabled, serial)
    logger.info(
        "[mysql_checksum_daily_report] report summary: domain=%s inconsistent=%d not_executed=%d "
        "inconsistent_instances=%s not_executed_instances=%s",
        cluster_obj.immute_domain,
        len(inconsistent_list),
        len(not_executed_list),
        ["{}:{}".format(r.ip, r.port) for r in inconsistent_list],
        ["{}:{}".format(r.ip, r.port) for r in not_executed_list],
    )

    report = save_report(cluster_obj, inconsistent_list, not_executed_list, start_time, end_time)
    logger.info(
        "[mysql_checksum_daily_report] report saved: id=%d index=%d cluster=%s status=%s state=%s msg=%s",
        report.id,
        index,
        cluster_obj.immute_domain,
        report.status,
        report.state,
        report.msg,
    )

    # 基于真实不一致实例生成画像和修复单据，仅跳过表不生成
    if not inconsistent_list:
        return

    real_inconsistent = [ele for ele in inconsistent_list if ele.inconsistent_details]
    if not real_inconsistent:
        return

    _ingest_checksum_portrait(cluster_obj, real_inconsistent)
    _submit_repair_ticket(cluster_obj, cluster_id, real_inconsistent, now)


def _checksum_enabled(cluster_obj: Cluster) -> bool:
    """判断集群是否开启校验：排除 rocksdb/tokudb，且 checksum.yaml 未禁用。"""
    cluster_config = get_cluster_config(
        cluster_obj.immute_domain,
        cluster_obj.major_version,
        cluster_obj.db_module_id,
        cluster_obj.cluster_type,
        str(cluster_obj.bk_biz_id),
    )
    engine = get_engine_from_bk_mysql_config(cluster_config)
    checksum_yaml = DBConfigApi.query_conf_item(
        {
            "bk_biz_id": f"{cluster_obj.bk_biz_id}",
            "level_name": LevelName.CLUSTER,
            "level_value": cluster_obj.immute_domain,
            "conf_file": "checksum.yaml",
            "conf_type": "checksum",
            "namespace": cluster_obj.cluster_type.lower(),
            "level_info": {"module": f"{cluster_obj.db_module_id}"},
            "format": "map.",
        }
    )["content"]
    return engine.lower() not in ["rocksdb", "tokudb"] and checksum_yaml.get("enable", True)


def _ingest_checksum_portrait(cluster_obj: Cluster, inconsistent_list: list) -> None:
    """向画像上报集群校验不一致摘要，上报失败只记录日志。"""
    try:
        ingest_summary(
            db_type=DBType.TenDBCluster if cluster_obj.cluster_type == ClusterType.TenDBCluster else DBType.MySQL,
            dimension=MysqlPortraitDimensionCode.MYSQL_CHECKSUM_CHECK,
            bk_biz_id=cluster_obj.bk_biz_id,
            cluster_domain=cluster_obj.immute_domain,
            report_time=datetime.now(),
            summary=":".join(
                [
                    f"master {ele.master_ip}:{ele.master_port} <-> {ele.ip}:{ele.port} "
                    f"data inconsistent: f{ele.inconsistent_details}"
                    for ele in inconsistent_list
                ]
            ),
        )
    except PortraitSDKBaseException:
        logger.exception("[mysql_checksum_daily_report] portrait report failed: cluster=%s", cluster_obj.immute_domain)


def _group_inconsistent_slaves(inconsistent_list: list) -> defaultdict:
    """按 master_ip:master_port 聚合存在不一致明细的从库实例。"""
    master_to_slaves = defaultdict(set)
    for item in inconsistent_list:
        if item.inconsistent_details:
            master_key = f"{item.master_ip}:{item.master_port}"
            master_to_slaves[master_key].add(f"{item.ip}:{item.port}")
    return master_to_slaves


def _build_repair_ticket_details(cluster_obj: Cluster, cluster_id: int, inconsistent_list: list, now) -> dict:
    """组装数据修复单据参数；没有可修复主从对时返回空字典。"""
    master_to_slaves = _group_inconsistent_slaves(inconsistent_list)
    if not master_to_slaves:
        return {}

    return {
        # "非innodb表是否修复"这个参数与校验保持一致，默认为false
        "is_sync_non_innodb": False,
        "is_ticket_consistent": False,
        "checksum_table": MYSQL_CHECKSUM_TABLE,
        "trigger_type": MySQLDataRepairTriggerMode.ROUTINE.value,
        # 为了兼容时区问题, 修复范围扩大一天
        "start_time": date2str(now - timedelta(hours=24)),
        "end_time": date2str(now + timedelta(hours=24)),
        "infos": [
            {
                "cluster_id": cluster_id,
                "master": _build_repair_instance_info(cluster_obj, master),
                "slaves": [
                    {
                        **_build_repair_instance_info(cluster_obj, slave),
                        "is_consistent": False,
                    }
                    for slave in slaves
                ],
            }
            for master, slaves in master_to_slaves.items()
        ],
    }


def _submit_repair_ticket(cluster_obj: Cluster, cluster_id: int, inconsistent_list: list, now) -> None:
    """提交数据修复单据，失败只记录日志不抛出。"""
    try:
        ticket_details = _build_repair_ticket_details(cluster_obj, cluster_id, inconsistent_list, now)
        if not ticket_details:
            logger.info(
                "[mysql_checksum_daily_report] no master-slave pair found: cluster=%s", cluster_obj.immute_domain
            )
            return

        logger.info(
            "[mysql_checksum_daily_report] create repair ticket: cluster=%s details=%s",
            cluster_obj.immute_domain,
            ticket_details,
        )

        db_type = ClusterType.cluster_type_to_db_type(cluster_obj.cluster_type)
        dba, second_dba, other_dba = DBAdministrator.get_dba_for_db_type(cluster_obj.bk_biz_id, db_type)
        ticket_type = getattr(TicketType, f"{db_type.upper()}_DATA_REPAIR")

        _create_repair_ticket.apply_async(
            kwargs={
                "ticket_type": ticket_type,
                "creator": dba[0],
                "bk_biz_id": cluster_obj.bk_biz_id,
                "remark": _("集群存在数据不一致，自动创建的数据修复单据"),
                "details": ticket_details,
                "helpers": [*second_dba, *other_dba],
            }
        )
    except Exception:  # noqa
        logger.exception(
            "[mysql_checksum_daily_report] create repair ticket failed: cluster=%s", cluster_obj.immute_domain
        )


@shared_task
def _create_repair_ticket(
    ticket_type, creator, bk_biz_id, remark, details, auto_execute=True, send_msg_config=None, helpers=None
) -> None:
    """Celery 任务：创建修复单据。"""
    Ticket.create_ticket(ticket_type, creator, bk_biz_id, remark, details, auto_execute, send_msg_config, helpers)


def _build_repair_instance_info(cluster_obj: Cluster, ip_port: str) -> dict:
    """把 ip:port 转为修复单据需要的实例信息。"""
    ip, port = ip_port.split(":")
    inst_obj = StorageInstance.objects.get(cluster=cluster_obj, machine__ip=ip, port=port)
    return {
        "id": inst_obj.id,
        "bk_biz_id": cluster_obj.bk_biz_id,
        "ip": ip,
        "port": int(port),
        "bk_host_id": inst_obj.machine.bk_host_id,
        "bk_cloud_id": cluster_obj.bk_cloud_id,
    }
