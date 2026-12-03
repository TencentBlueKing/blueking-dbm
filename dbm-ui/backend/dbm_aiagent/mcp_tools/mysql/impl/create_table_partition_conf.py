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

from typing import Any, Dict, List, Optional

from django.utils.translation import gettext as _

from backend.components import DRSApi
from backend.components.mysql_partition.client import DBPartitionApi
from backend.db_meta.api.cluster.base.handler import ClusterHandler
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache, Cluster
from backend.db_services.partition.constants import QUERY_PARTITION_FIELD_TYPE
from backend.db_services.partition.exceptions import (
    DBPartitionCreateException,
    DBPartitionInternalServerError,
    DBPartitionInvalidFieldException,
)
from backend.db_services.partition.handlers import PartitionHandler
from backend.dbm_aiagent.mcp_tools.exceptions import (
    DBMMcpBaseException,
    DBMMcpClusterNotFoundException,
    DBMMcpNotSupportClusterTypeException,
)
from backend.dbm_aiagent.mcp_tools.mysql.helpers.sql_safety import quote_string_literal
from backend.dbm_aiagent.mcp_tools.mysql.serializers.create_table_partition_conf import PARTITION_TYPE_COLUMN_TYPES
from backend.exceptions import ApiRequestError, ApiResultError

_ALLOWED_CLUSTER_TYPES = [ClusterType.TenDBSingle, ClusterType.TenDBHA, ClusterType.TenDBCluster]
# 分区服务 MCP 写入允许 date。页面用的 query_field_type_v2 不接受 date，这里单独查，避免改已有接口。
_MCP_COLUMN_DATA_TYPES = {"date", "datetime", "timestamp", "int", "bigint"}


def create_table_partition_conf(
    cluster_domain: str,
    db_name: str,
    table_name: str,
    partition_column: str,
    partition_type: int,
    partition_time_interval: int,
    expire_time: int,
    username: str,
    partition_column_type: Optional[str] = None,
    execute: bool = False,
) -> Dict[str, Any]:
    try:
        cluster = Cluster.objects.get(immute_domain=cluster_domain)
    except Cluster.DoesNotExist as exc:
        raise DBMMcpClusterNotFoundException(msg=_("集群域名 {} 不存在").format(cluster_domain)) from exc
    if cluster.cluster_type not in _ALLOWED_CLUSTER_TYPES:
        raise DBMMcpNotSupportClusterTypeException(cluster_type=cluster.cluster_type)

    column_type = _resolve_column_data_type(
        cluster=cluster,
        db_name=db_name,
        table_name=table_name,
        partition_column=partition_column,
        partition_type=partition_type,
        partition_column_type=partition_column_type,
    )
    warning = _verify_partition_field(
        cluster=cluster,
        db_name=db_name,
        table_name=table_name,
        partition_column=partition_column,
        partition_column_type=column_type,
    )

    resp = _create_remote_conf(
        cluster=cluster,
        db_name=db_name,
        table_name=table_name,
        partition_column=partition_column,
        partition_column_type=column_type,
        partition_type=partition_type,
        partition_time_interval=partition_time_interval,
        expire_time=expire_time,
        username=username,
    )
    items = (resp.get("data") or {}).get("items") or []
    if not items:
        raise DBMMcpBaseException(msg=_("分区配置创建失败：分区服务未返回配置"))

    tickets: List[Dict[str, Any]] = []
    # 先不执行，等待用户确认后去平台执行
    # if execute:
    #     tickets = _execute_created_configs(username, items)

    return {
        "cluster_domain": cluster.immute_domain,
        "db_name": db_name,
        "table_name": table_name,
        "partition_column": partition_column,
        "partition_column_type": column_type,
        "partition_type": partition_type,
        "created": True,
        "executed": bool(tickets),
        "configs": [_format_config(item) for item in items],
        "tickets": tickets,
        "warning": warning,
        "error": None,
    }


def create_table_partition_conf_batch(configs: List[Dict[str, Any]], username: str) -> Dict[str, Any]:
    """按条写入。一条失败只记在该条的 error 上，不回滚已经写成功的配置。"""
    results = []
    for item in configs:
        try:
            results.append(
                create_table_partition_conf(
                    cluster_domain=item["cluster_domain"],
                    db_name=item["db_name"],
                    table_name=item["table_name"],
                    partition_column=item["partition_column"],
                    partition_type=item["partition_type"],
                    partition_time_interval=item["partition_time_interval"],
                    expire_time=item["expire_time"],
                    username=username,
                    partition_column_type=item.get("partition_column_type"),
                    execute=bool(item.get("execute")),
                )
            )
        except DBMMcpBaseException as exc:
            results.append(_failed_partition_conf(item, getattr(exc, "message", None) or str(exc)))
    return {"results": results}


def _failed_partition_conf(item: Dict[str, Any], message: str) -> Dict[str, Any]:
    return {
        "cluster_domain": item.get("cluster_domain") or "",
        "db_name": item.get("db_name") or "",
        "table_name": item.get("table_name") or "",
        "partition_column": item.get("partition_column") or "",
        "partition_column_type": item.get("partition_column_type") or "",
        "partition_type": item.get("partition_type") or 0,
        "created": False,
        "executed": False,
        "configs": [],
        "tickets": [],
        "warning": None,
        "error": message,
    }


def _resolve_column_data_type(
    cluster: Cluster,
    db_name: str,
    table_name: str,
    partition_column: str,
    partition_type: int,
    partition_column_type: Optional[str],
) -> str:
    actual_type = _query_column_data_type(cluster, db_name, table_name, partition_column)
    requested_type = (partition_column_type or "").strip().lower()
    if requested_type and requested_type != actual_type:
        raise DBMMcpBaseException(msg=_("传入的分区字段类型 {} 与实例字段类型 {} 不一致").format(requested_type, actual_type))

    column_type = requested_type or actual_type
    allowed = PARTITION_TYPE_COLUMN_TYPES[partition_type]
    if column_type not in allowed:
        raise DBMMcpBaseException(
            msg=_("分区类型 {} 与字段类型 {} 不匹配，允许的字段类型：{}").format(partition_type, column_type, "、".join(allowed))
        )
    return column_type


def _like_pattern(db_name: str) -> str:
    """保留调用方传入的 %，转义 LIKE 里的 \\ 和 _。TenDBCluster 逻辑库名常带下划线。"""
    return db_name.replace("\\", "\\\\").replace("_", "\\_")


def _query_column_data_type(cluster: Cluster, db_name: str, table_name: str, partition_column: str) -> str:
    # tendbsingle/tendbha 查存储主库；tendbcluster 的 get_remote_address 是 spider master。
    # 逻辑库的字段和索引在 spider 上，分片库名_分片号要到执行阶段才拼出来。
    address = ClusterHandler.get_exact_handler(bk_biz_id=cluster.bk_biz_id, cluster_id=cluster.id).get_remote_address()
    fields_type_sql = QUERY_PARTITION_FIELD_TYPE.format(
        table_sts=f"table_name = {quote_string_literal(table_name)}",
        db_sts=f"table_schema like {quote_string_literal(_like_pattern(db_name))} escape '\\\\'",
        field_sts=f"column_name = {quote_string_literal(partition_column)}",
    )
    rpc_results = DRSApi.rpc({"bk_cloud_id": cluster.bk_cloud_id, "addresses": [address], "cmds": [fields_type_sql]})
    if not rpc_results or not isinstance(rpc_results, list):
        raise DBMMcpBaseException(msg=_("字段信息查询错误：DRS 返回为空"))

    first_result = rpc_results[0]
    cmd_results = first_result.get("cmd_results")
    if not cmd_results:
        raise DBMMcpBaseException(msg=_("字段信息查询错误：{}").format(first_result.get("error_msg") or _("结果集为空")))

    table_data = cmd_results[0].get("table_data") or []
    if not table_data:
        raise DBMMcpBaseException(msg=_("分区字段【{}】不存在或库表信息错误").format(partition_column))

    checked_rows = []
    for row in table_data:
        normalized = {str(key).lower(): value for key, value in row.items()}
        required_keys = ("column_name", "data_type", "table_name", "table_schema")
        missing_keys = [key for key in required_keys if not normalized.get(key)]
        if missing_keys:
            raise DBMMcpBaseException(msg=_("字段信息查询错误：返回结果缺少字段 {}").format(",".join(missing_keys)))
        checked_rows.append(normalized)

    invalid_rows = [row for row in checked_rows if str(row["data_type"]).lower() not in _MCP_COLUMN_DATA_TYPES]
    if invalid_rows:
        detail = "; ".join(
            "{}.{}.{}({})".format(row["table_schema"], row["table_name"], row["column_name"], row["data_type"])
            for row in invalid_rows
        )
        raise DBMMcpBaseException(msg=_("分区字段类型仅支持 date/datetime/timestamp/int/bigint，实际结果：{}").format(detail))

    first_type = str(checked_rows[0]["data_type"]).lower()
    inconsistent = any(
        row["column_name"] != checked_rows[0]["column_name"] or str(row["data_type"]).lower() != first_type
        for row in checked_rows
    )
    if inconsistent:
        detail = "; ".join(
            "{}.{}.{}({})".format(row["table_schema"], row["table_name"], row["column_name"], row["data_type"])
            for row in checked_rows
        )
        raise DBMMcpBaseException(msg=_("分区字段查询结果不一致，所有库表的字段名与类型必须一致，实际结果：{}").format(detail))
    return first_type


def _verify_partition_field(
    cluster: Cluster, db_name: str, table_name: str, partition_column: str, partition_column_type: str
) -> Optional[str]:
    try:
        warning = PartitionHandler.verify_partition_field(
            bk_biz_id=cluster.bk_biz_id,
            cluster_id=cluster.id,
            dblikes=[db_name],
            tblikes=[table_name],
            partition_column=partition_column,
            partition_column_type=partition_column_type,
        )
    except (DBPartitionInvalidFieldException, DBPartitionInternalServerError, DBPartitionCreateException) as exc:
        raise DBMMcpBaseException(msg=str(exc)) from exc
    return warning or None


def _create_remote_conf(
    cluster: Cluster,
    db_name: str,
    table_name: str,
    partition_column: str,
    partition_column_type: str,
    partition_type: int,
    partition_time_interval: int,
    expire_time: int,
    username: str,
) -> Dict[str, Any]:
    try:
        app = AppCache.objects.get(bk_biz_id=cluster.bk_biz_id)
    except AppCache.DoesNotExist as exc:
        raise DBMMcpBaseException(msg=_("集群所属业务不存在：{}").format(cluster.bk_biz_id)) from exc

    payload = {
        "bk_biz_id": cluster.bk_biz_id,
        "bk_biz_name": app.bk_biz_name,
        "db_app_abbr": app.db_app_abbr,
        "bk_cloud_id": cluster.bk_cloud_id,
        "cluster_id": cluster.id,
        "cluster_type": cluster.cluster_type,
        "immute_domain": cluster.immute_domain,
        "port": _partition_port(cluster),
        "time_zone": cluster.time_zone,
        "creator": username,
        "updator": username,
        "dblikes": [db_name],
        "tblikes": [table_name],
        "partition_column": partition_column,
        "partition_column_type": partition_column_type,
        "partition_type": partition_type,
        "partition_time_interval": partition_time_interval,
        "expire_time": expire_time,
    }
    try:
        resp = DBPartitionApi.mcp_create_conf(params=payload, raw=True)
    except (ApiRequestError, ApiResultError) as exc:
        raise DBMMcpBaseException(msg=_("分区配置创建失败：{}").format(exc)) from exc

    if resp.get("code") != 0:
        raise DBMMcpBaseException(msg=resp.get("message") or _("分区配置创建失败"))
    return resp


def _partition_port(cluster: Cluster) -> int:
    """tendbsingle 取存储端口，tendbha 取 proxy 端口，tendbcluster 取 spider master 端口。"""
    try:
        port = cluster.get_partition_port()
    except AttributeError as exc:
        raise DBMMcpBaseException(msg=_("集群 {} 没有可用的分区端口").format(cluster.immute_domain)) from exc
    if not port:
        raise DBMMcpBaseException(msg=_("集群 {} 没有可用的分区端口").format(cluster.immute_domain))
    return port


def _execute_created_configs(username: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    configs = []
    for item in items:
        config = dict(item)
        config["config_id"] = config.pop("id")
        configs.append(config)

    tickets = PartitionHandler.execute_partition_v2(
        username,
        bk_biz_id=configs[0].get("bk_biz_id"),
        partition_infos=[{"cluster_id": configs[0]["cluster_id"], "configs": configs, "force": False}],
    )
    return [
        {
            "ticket_id": ticket.get("id"),
            "ticket_type": ticket.get("ticket_type"),
            "status": ticket.get("status"),
        }
        for ticket in tickets
    ]


def _format_config(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "config_id": item.get("id"),
        "dblike": item.get("dblike"),
        "tblike": item.get("tblike"),
        "partition_column": item.get("partition_column"),
        "partition_column_type": item.get("partition_column_type"),
        "partition_type": item.get("partition_type"),
        "partition_time_interval": item.get("partition_time_interval"),
        "expire_time": item.get("expire_time"),
        "phase": item.get("phase"),
    }
