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
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Set

from django.db.models import Q
from django.utils.translation import gettext as _

from backend.components.bklog.handler import BKLogHandler
from backend.configuration.constants import SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.db_meta.enums import ClusterType
from backend.db_meta.enums.comm import SystemTagEnum
from backend.db_meta.models import Cluster
from backend.db_services.mongodb.restore.constants import BACKUP_LOG_RANGE_DAYS, PITR_SET_QUERY_BATCH, PitrFillType
from backend.exceptions import AppBaseException
from backend.ticket.constants import TicketType
from backend.ticket.models import ClusterOperateRecord, Ticket
from backend.utils.time import find_nearby_time

logger = logging.getLogger("root")


def select_full_backup_logs_by_sets(
    rollback_time: datetime,
    set_names: Set[str],
    full_logs: List[Dict],
    range_days: int,
    start_time: datetime,
    end_time: datetime,
) -> Dict[str, Dict]:
    """按 set_name 选出每个分片的全备。不访问 BKLog，增量链先留空。"""
    full_by_set: Dict[str, List[Dict]] = defaultdict(list)
    for log in full_logs:
        set_name = log.get("set_name")
        if set_name in set_names:
            full_by_set[set_name].append(log)

    missing_full = sorted(set_names - set(full_by_set.keys()))
    if missing_full:
        raise AppBaseException(
            _("距离回档时间点{}天内没有全备日志 set_name: {} from {} to {}").format(range_days, missing_full, start_time, end_time)
        )

    result: Dict[str, Dict] = {}
    for set_name in set_names:
        logs = full_by_set[set_name]
        logs.sort(key=lambda x: x["pitr_last_pos"])
        try:
            idx = find_nearby_time([log["pitr_last_pos"] for log in logs], rollback_time, 1)
        except IndexError:
            raise AppBaseException(_("无法找到时间点{}附近的全备日志记录 set_name:{}").format(rollback_time, set_name))
        result[set_name] = {"full_backup_log": logs[idx], "incr_backup_logs": []}

    return result


def _quote_or(values: List[str]) -> str:
    return " OR ".join('"{}"'.format(name) for name in dict.fromkeys(values))


def pitr_set_query_batch() -> int:
    """单次查询的分片数，来自系统参数 MONGODB_PITR_SET_QUERY_BATCH，缺省或非法时用 80。"""
    raw = SystemSettings.get_setting_value(
        key=SystemSettingsEnum.MONGODB_PITR_SET_QUERY_BATCH.value, default=PITR_SET_QUERY_BATCH
    )
    try:
        batch = int(raw)
    except (TypeError, ValueError):
        return PITR_SET_QUERY_BATCH
    return batch if batch >= 1 else PITR_SET_QUERY_BATCH


def iter_set_name_batches(set_names: List[str], batch_size: int = PITR_SET_QUERY_BATCH) -> List[List[str]]:
    """按出现顺序去重后，每批最多 batch_size 个 set_name。"""
    names = list(dict.fromkeys(set_names))
    return [names[i : i + batch_size] for i in range(0, len(names), batch_size)]


def build_pitr_full_query(cluster_id, set_names: List[str]) -> str:
    """全备只查这一批分片。"""
    return "cluster_id: {} AND pitr_file_type: {} AND set_name: ({})".format(
        cluster_id, PitrFillType.FULL, _quote_or(set_names)
    )


def build_pitr_incr_query(cluster_id, fullnames: List[str], set_names: List[str]) -> str:
    """增量同时按本批 set_name 和已选全备的 pitr_fullname 收窄。

    pitr_fullname 只精确到小时，同分片会共用，所以必须带上 set_name。
    """
    return "cluster_id: {} AND pitr_file_type: {} AND set_name: ({}) AND pitr_fullname: ({})".format(
        cluster_id, PitrFillType.INCR, _quote_or(set_names), _quote_or(fullnames)
    )


def select_incr_backup_logs_by_sets(
    rollback_time: datetime,
    picked: Dict[str, Dict],
    incr_logs: List[Dict],
    range_days: int,
    start_time: datetime,
    end_time: datetime,
) -> Dict[str, Dict]:
    """按已选全备的 pitr_fullname 填每个分片的增量链。"""
    fullname_by_set = {set_name: rec["full_backup_log"]["pitr_fullname"] for set_name, rec in picked.items()}
    set_names = set(picked.keys())
    incr_by_set: Dict[str, List[Dict]] = defaultdict(list)
    for log in incr_logs:
        set_name = log.get("set_name")
        if set_name not in fullname_by_set:
            continue
        if log.get("pitr_fullname") != fullname_by_set[set_name]:
            continue
        incr_by_set[set_name].append(log)

    missing_incr = sorted(set_names - set(incr_by_set.keys()))
    if missing_incr:
        raise AppBaseException(
            _("距离回档时间点{}天内没有增量备份日志 set_name: {} from {} to {}").format(range_days, missing_incr, start_time, end_time)
        )

    for set_name in set_names:
        logs = incr_by_set[set_name]
        logs.sort(key=lambda x: x["pitr_last_pos"])
        try:
            idx = find_nearby_time([log["pitr_last_pos"] for log in logs], rollback_time, 0)
        except IndexError:
            raise AppBaseException(_("无法找到时间点{}附近的增量备份记录 set_name:{}").format(rollback_time, set_name))
        picked[set_name]["incr_backup_logs"] = logs[: idx + 1]

    return picked


def select_pitr_backup_logs_by_sets(
    rollback_time: datetime,
    set_names: Set[str],
    full_logs: List[Dict],
    incr_logs: List[Dict],
    range_days: int,
    start_time: datetime,
    end_time: datetime,
) -> Dict[str, Dict]:
    """按 set_name 从一批全备/增量日志中选出每个分片的回档链。不访问 BKLog。"""
    picked = select_full_backup_logs_by_sets(
        rollback_time=rollback_time,
        set_names=set_names,
        full_logs=full_logs,
        range_days=range_days,
        start_time=start_time,
        end_time=end_time,
    )
    return select_incr_backup_logs_by_sets(
        rollback_time=rollback_time,
        picked=picked,
        incr_logs=incr_logs,
        range_days=range_days,
        start_time=start_time,
        end_time=end_time,
    )


def to_pitr_task_ids(full: Dict, incr_logs: List[Dict]) -> List[Dict]:
    """把全备+增量日志转成下载节点需要的 task_ids。"""
    src_addr = "{}:{}".format(full["ip"], full["port"])
    records = [
        {
            "task_id": full["bs_taskid"],
            "file_name": full["file_name"],
            "instance": src_addr,
        }
    ]
    for incr_log in incr_logs:
        records.append(
            {
                "task_id": incr_log["bs_taskid"],
                "file_name": incr_log["file_name"],
                "instance": src_addr,
            }
        )
    return records


class MongoDBRestoreHandler(object):
    """mongodb定点构造函数封装"""

    def __init__(self, cluster_id: int):
        self.cluster_id = cluster_id
        # self.cluster = Cluster.objects.get(id=cluster_id)

    @staticmethod
    def _get_log_from_bklog(
        collector: str, start_time: datetime, end_time: datetime, query_string="*", size=-1
    ) -> List[Dict]:
        return BKLogHandler.query_logs(collector, start_time, end_time, query_string, size)

    def _query_latest_log_and_index(self, rollback_time: datetime, query_string: str, time_key: str, flag: int):
        """查询距离rollback_time最近的备份记录"""
        """ end_time 要获得rollback_time后的一个incr文件，这里多查一天，就比较稳了"""
        end_time = rollback_time + timedelta(days=1)
        start_time = end_time - timedelta(days=BACKUP_LOG_RANGE_DAYS)

        backup_logs = self._get_log_from_bklog(
            collector="mongo_backup_result",
            start_time=start_time,
            end_time=end_time,
            query_string=query_string,
        )
        if not backup_logs:
            raise AppBaseException(
                _("距离回档时间点{}天内没有备份日志 query_string: {} from {} to {}").format(
                    BACKUP_LOG_RANGE_DAYS, query_string, start_time, end_time
                )
            )

        # 获取距离回档时间最近的全备日志
        backup_logs.sort(key=lambda x: x[time_key])
        time_keys = [log[time_key] for log in backup_logs]
        try:
            latest_backup_log_index = find_nearby_time(time_keys, rollback_time, flag)
        except IndexError:
            raise AppBaseException(_("无法找到时间点{}附近的全备日志记录 query_string:{}").format(rollback_time, query_string))

        return backup_logs, latest_backup_log_index

    def query_latest_backup_log(self, rollback_time: datetime, set_name: str = None) -> Dict[str, Any]:
        """
        查询距离rollback_time最近的全备-增量备份文件
        @param rollback_time: 回档时query_ticket_backup_log间
        @param set_name: 指定SetName. cluster_type为ReplicaSet时，只有一个set_name， 可以为空.
        """
        # 获取距离回档时间最近的全备日志
        query_string = f"cluster_id: {self.cluster_id} AND pitr_file_type: {PitrFillType.FULL}"
        if set_name is not None:
            query_string += f" AND set_name: {set_name}"
        full_backup_logs, full_latest_index = self._query_latest_log_and_index(
            rollback_time, query_string, time_key="pitr_last_pos", flag=1
        )
        latest_full_backup_log = full_backup_logs[full_latest_index]
        logger.info("latest_full_backup_log {}".format(latest_full_backup_log))
        # 找到与全备日志pitr_fullname相同的增量备份日志
        pitr_fullname = latest_full_backup_log["pitr_fullname"]
        query_string = (
            f"cluster_id: {self.cluster_id} AND pitr_file_type: {PitrFillType.INCR} AND pitr_fullname: {pitr_fullname}"
        )
        if set_name is not None:
            query_string += f" AND set_name: {set_name}"

        incr_backup_logs, incr_latest_index = self._query_latest_log_and_index(
            rollback_time, query_string, time_key="pitr_last_pos", flag=0
        )
        # 找到第一个大于等于rollback_time的增量备份ai, 此时a1, a2, ..., ai为合法的增量备份
        incr_backup_logs = incr_backup_logs[: incr_latest_index + 1]

        return {"full_backup_log": latest_full_backup_log, "incr_backup_logs": incr_backup_logs}

    def query_latest_backup_logs_by_sets(self, rollback_time: datetime, set_names: List[str]) -> Dict[str, Dict]:
        """按批查询各分片全备和增量。每批最多 PITR_SET_QUERY_BATCH 个 set_name。

        给 ShardedCluster PITR 用：flow 构建期不再对每个分片打 BKLog。
        """
        if not set_names:
            raise AppBaseException(_("set_names 不能为空"))

        end_time = rollback_time + timedelta(days=1)
        start_time = end_time - timedelta(days=BACKUP_LOG_RANGE_DAYS)
        result: Dict[str, Dict] = {}
        for batch in iter_set_name_batches(set_names, pitr_set_query_batch()):
            full_logs = self._get_log_from_bklog(
                collector="mongo_backup_result",
                start_time=start_time,
                end_time=end_time,
                query_string=build_pitr_full_query(self.cluster_id, batch),
            )
            picked = select_full_backup_logs_by_sets(
                rollback_time=rollback_time,
                set_names=set(batch),
                full_logs=full_logs or [],
                range_days=BACKUP_LOG_RANGE_DAYS,
                start_time=start_time,
                end_time=end_time,
            )
            fullnames = sorted(rec["full_backup_log"]["pitr_fullname"] for rec in picked.values())
            incr_logs = self._get_log_from_bklog(
                collector="mongo_backup_result",
                start_time=start_time,
                end_time=end_time,
                query_string=build_pitr_incr_query(self.cluster_id, fullnames, batch),
            )
            result.update(
                select_incr_backup_logs_by_sets(
                    rollback_time=rollback_time,
                    picked=picked,
                    incr_logs=incr_logs or [],
                    range_days=BACKUP_LOG_RANGE_DAYS,
                    start_time=start_time,
                    end_time=end_time,
                )
            )
        return result

    @classmethod
    def _aggregate_ticket_backup_logs(cls, backup_logs):
        """根据单据ID聚合备份记录"""
        ticket_id__logs = defaultdict(list)
        for log in backup_logs:
            bill_id = log.get("related_bill_id") or log.get("releate_bill_id")
            if not bill_id:
                continue
            ticket_id__logs[int(bill_id)].append(log)

        id__ticket = {ticket.id: ticket for ticket in Ticket.objects.filter(id__in=ticket_id__logs.keys())}
        ticket_backup_logs: List[Dict[str, Any]] = []
        # 获取每个单据的单据信息和备份记录
        for ticket_id, logs in ticket_id__logs.items():
            if ticket_id not in id__ticket:
                continue
            ticket = id__ticket[ticket_id]
            info = {
                "ticket_id": ticket.id,
                "create_at": ticket.create_at,
                "ticket_type": ticket.ticket_type,
                "backup_logs": logs,
            }
            ticket_backup_logs.append(info)

        return ticket_backup_logs

    @classmethod
    def _query_shard_ticket_backup_log(cls, cluster_id, start_time, end_time):
        """查询通过单据备份的分片集群备份记录"""
        backup_logs = cls._get_log_from_bklog(
            collector="mongo_backup_result",
            start_time=start_time,
            end_time=end_time,
            query_string=f"cluster_id: {cluster_id} AND related_bill_id: /[0-9]*/",
        )
        if not backup_logs:
            raise AppBaseException(_("{}-{}内没有通过单据备份的日志").format(start_time, end_time))

        # 分片集群查询的是每个分片的备份记录
        ticket_backup_logs = cls._aggregate_ticket_backup_logs(backup_logs)
        return ticket_backup_logs

    @classmethod
    def _query_replicaset_ticket_backup_log(cls, cluster_ids, start_time, end_time):
        """查询通过单据备份的副本集集群备份记录"""
        backup_logs = cls._get_log_from_bklog(
            collector="mongo_backup_result",
            start_time=start_time,
            end_time=end_time,
            query_string=f"cluster_type: {ClusterType.MongoReplicaSet} AND related_bill_id: /[0-9]*/",
        )
        if not backup_logs:
            raise AppBaseException(_("{}-{}内没有通过单据备份的日志").format(start_time, end_time))

        # 副本集群查询的是单个集群的记录
        ticket_backup_logs = cls._aggregate_ticket_backup_logs(backup_logs)

        # 过滤必须包含查询集群的备份记录
        valid_ticket_backup_logs: List[Dict[str, Any]] = []
        for info in ticket_backup_logs:
            log_cluster_ids = [int(log["cluster_id"]) for log in info["backup_logs"]]
            if not set(cluster_ids).issubset(set(log_cluster_ids)):
                continue

            valid_backup_logs = [log for log in info["backup_logs"] if int(log["cluster_id"]) in cluster_ids]
            info["backup_logs"] = valid_backup_logs
            valid_ticket_backup_logs.append(info)

        return valid_ticket_backup_logs

    @classmethod
    def query_ticket_backup_log(
        cls, cluster_ids: List[int], cluster_type: str, start_time: datetime, end_time: datetime
    ):
        """
        查询通过单据备份的集群备份记录
        @param cluster_ids: 集群ID列表
        @param cluster_type: 集群类型
        @param start_time: 查询开始时间
        @param end_time: 查询结束时间
        """
        if cluster_type == ClusterType.MongoShardedCluster:
            # 分片集只有一个集群
            return cls._query_shard_ticket_backup_log(cluster_ids[0], start_time, end_time)
        else:
            return cls._query_replicaset_ticket_backup_log(cluster_ids, start_time, end_time)

    @classmethod
    def query_clusters_backup_log(
        cls, cluster_ids: List[int], cluster_type: str, start_time: datetime, end_time: datetime, cond: str = None
    ):
        """
        通过集群ID查询集群的备份记录
        @param cluster_ids: 集群ID列表
        @param cluster_type: 集群类型
        @param start_time: 查询开始时间
        @param end_time: 查询结束时间
        @param cond: 其他条件,默认为None
        """
        # 根据集群类型和集群ID过滤备份记录
        cluster_id_query = " OR ".join(map(str, cluster_ids))
        query_string = f"cluster_type: {cluster_type} AND cluster_id: {cluster_id_query}"
        if len(cond) > 0:
            query_string += f" AND {cond}"

        backup_logs = cls._get_log_from_bklog(
            collector="mongo_backup_result",
            start_time=start_time,
            end_time=end_time,
            query_string=query_string,
        )

        # 根据集群ID聚合备份记录
        cluster_id__backup_logs: Dict[int, List[Dict]] = defaultdict(list)
        for log in backup_logs:
            cluster_id__backup_logs[int(log["cluster_id"])].append(log)
        return cluster_id__backup_logs

    @classmethod
    def query_restore_record(cls, bk_biz_id: int, limit: int, offset: int, filters: Q = None):
        """
        查询MongoDB回档临时集群的记录
        @param bk_biz_id: 业务ID
        @param limit: 单页限制
        @param offset: 单页起始
        @param filters: 过滤参数
        """
        filters = filters or Q()
        # 查询临时集群信息
        temp_clusters = (
            Cluster.objects.prefetch_related("storageinstance_set", "proxyinstance_set")
            .filter(
                bk_biz_id=bk_biz_id,
                cluster_type__in=[ClusterType.MongoShardedCluster, ClusterType.MongoReplicaSet],
                tags__key=SystemTagEnum.TEMPORARY,
            )
            .filter(filters)
        )
        temp_clusters_count = temp_clusters.count()
        temp_clusters = temp_clusters[offset : limit + offset]
        id__temp_cluster = {cluster.id: cluster for cluster in temp_clusters}

        # 查询定点回档记录
        records = ClusterOperateRecord.objects.select_related("ticket").filter(
            cluster_id__in=id__temp_cluster.keys(), ticket__ticket_type=TicketType.MONGODB_PITR_RESTORE
        )
        # 查询源集群的信息
        source_cluster_names = [cluster.name.rsplit("-", 2)[0] for cluster in temp_clusters]
        source_clusters = Cluster.objects.filter(
            bk_biz_id=bk_biz_id,
            cluster_type__in=[ClusterType.MongoShardedCluster, ClusterType.MongoReplicaSet],
            name__in=source_cluster_names,
        )
        name__source_cluster = {cluster.name: cluster for cluster in source_clusters}
        # 获取源集群和构造集群的操作记录
        cluster_records_map = ClusterOperateRecord.get_cluster_records_map(
            cluster_ids=[*id__temp_cluster.keys(), *list(source_clusters.values_list("id", flat=True))]
        )

        # 填充定点回档实例记录
        restore_records: List[Dict[str, Any]] = []
        for record in records:
            ticket_data = record.ticket.details
            target_cluster = id__temp_cluster.get(record.cluster_id)
            storage_machines = list(target_cluster.storageinstance_set.all().values_list("machine__ip", flat=True))
            proxy_machines = list(target_cluster.proxyinstance_set.all().values_list("machine__ip", flat=True))
            source_cluster_name = target_cluster.name.rsplit("-", 2)[0]
            restore_records.append(
                {
                    "source_cluster": {
                        **name__source_cluster[source_cluster_name].simple_desc,
                        "access_port": name__source_cluster[source_cluster_name].access_port,
                        "operations": cluster_records_map[name__source_cluster[source_cluster_name].id],
                    },
                    "target_cluster": {
                        **target_cluster.simple_desc,
                        "access_port": target_cluster.access_port,
                        "operations": cluster_records_map[target_cluster.id],
                    },
                    "target_cluster_id": target_cluster.id,
                    "target_nodes": list({*storage_machines, *proxy_machines}),
                    "ticket_id": record.ticket.id,
                    "instance_per_host": record.ticket.details.get("instance_per_host"),
                    "ns_filter": record.ticket.details.get("ns_filter"),
                    "rollback_time": ticket_data.get("rollback_time", ""),
                    "backupinfo": ticket_data.get("backupinfo", {}),
                }
            )

        return {"count": temp_clusters_count, "results": restore_records}
