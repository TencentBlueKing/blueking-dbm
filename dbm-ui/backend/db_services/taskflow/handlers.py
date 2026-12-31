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
import re
import time
from datetime import timedelta
from json import JSONDecodeError
from operator import itemgetter
from typing import Any, Callable, Dict, List, Optional

from bamboo_engine.api import EngineAPIResult
from bamboo_engine.eri import NodeType
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _

from backend import env
from backend.bk_web.constants import LogLevelName
from backend.components import BKLogApi
from backend.configuration.constants import (
    DEFAULT_LOG_LINES_CONFIG,
    LOG_LINES_PREFIX_KEY,
    LOG_LINES_SUFFIX_KEY,
    SystemSettingsEnum,
)
from backend.configuration.models.system import SystemSettings
from backend.db_services.taskflow import task
from backend.db_services.taskflow.constants import LOG_START_STRIP_PATTERN
from backend.db_services.taskflow.exceptions import (
    CallbackNodeException,
    ForceFailNodeException,
    GetNodeDataException,
    OperateNodeException,
    RevokePipelineException,
    SkipNodeException,
)
from backend.flow.consts import PENDING_STATES, FlowNodeOperateType, StateType
from backend.flow.engine.bamboo.engine import BambooEngine
from backend.flow.models import FlowNode, FlowNodeOperateRecord, FlowTree
from backend.utils.string import format_json_string
from backend.utils.time import calculate_cost_time, datetime2str

logger = logging.getLogger("root")


def _node_log_lines() -> tuple:
    """读取节点日志预览行数配置 LOG_LINES_CONFIG，返回 (前缀最大展示行数, 后缀最大展示行数)。

    配置形态: {"prefix_max": 前N行, "suffix_max": 后N行}。
    prefix_max 默认 100、suffix_max 默认 9889，默认值即上限：只能调小，不能调大。
    字段缺失、非正数、非法值或大于默认值时，静默回落到默认值。
    """
    config = SystemSettings.get_setting_value(SystemSettingsEnum.LOG_LINES_CONFIG.value, default={})
    if not isinstance(config, dict):
        config = {}

    def parse(key: str) -> int:
        default = DEFAULT_LOG_LINES_CONFIG[key]
        try:
            parsed = int(config.get(key, default))
        except (TypeError, ValueError):
            return default
        return parsed if 0 < parsed <= default else default

    return parse(LOG_LINES_PREFIX_KEY), parse(LOG_LINES_SUFFIX_KEY)


LOG_SORT_FIELDS = ("dtEventTimeStamp", "gseIndex", "iterationIndex")


def _log_sort_list(order: str) -> list:
    """构造与本地归并一致的 ES sort_list。"""
    return [[field, order] for field in LOG_SORT_FIELDS]


def _hit_order_key(hit: dict) -> tuple:
    source = hit["_source"]
    return (
        int(source["dtEventTimeStamp"]),
        int(source["gseIndex"]),
        int(source["iterationIndex"]),
    )


class TaskFlowHandler:
    def __init__(self, root_id: str):
        self.root_id = root_id

    def revoke_pipeline(self, operator: str, remark: str = ""):
        """撤销当前流程"""

        # 不管是否成功，优先插入操作记录
        FlowNodeOperateRecord.insert_root_record(self.root_id, operator, FlowNodeOperateType.PIPELINE_TERMINATE)

        tree = FlowTree.objects.defer("tree").get(root_id=self.root_id)
        if tree.status == StateType.REVOKED:
            return EngineAPIResult(result=True, message=_("pipeline已撤销"))

        # 如果当前的pipeline未被创建，则直接更新FlowTree的状态为撤销态
        if tree.status in PENDING_STATES:
            tree.status = StateType.REVOKED
            tree.save(update_fields=["status", "updated_at"])
            result = EngineAPIResult(result=True, message=_("pipeline未创建，仅更新FlowTree"))
        # 撤销pipeline
        else:
            bamboo_engine = BambooEngine(root_id=self.root_id)
            result = bamboo_engine.revoke_pipeline()
            if not result.result:
                raise RevokePipelineException(",".join(result.exc.args))
            # 终止正在运行的节点，并将节点状态设置为revoke
            running_nodes = FlowNode.objects.filter(root_id=self.root_id, status=StateType.RUNNING)
            running_node_ids = list(running_nodes.values_list("node_id", flat=True))
            for node_id in running_node_ids:
                bamboo_engine.runtime.set_state(node_id=node_id, to_state=StateType.REVOKED)

        return result

    def retry_node(self, node_id: str, operator: str, remark: str = "", is_force: bool = False):
        """重试节点"""
        operate_type = FlowNodeOperateType.FORCE_RETRY if is_force else FlowNodeOperateType.RETRY
        flow = FlowNodeOperateRecord.insert_record(node_id, operator, operate_type, remark, root_id=self.root_id)
        return task.retry_node(root_id=self.root_id, flow_node=flow, retry_times=1, is_force=is_force)

    def skip_node(self, node_id: str, operator: str, remark: str = "", is_force: bool = False):
        """跳过节点"""
        operate_type = FlowNodeOperateType.FORCE_SKIP if is_force else FlowNodeOperateType.SKIP
        FlowNodeOperateRecord.insert_record(node_id, operator, operate_type, remark, root_id=self.root_id)

        try:
            from backend.exec_host.allocator import ExecHostAllocator

            ExecHostAllocator.reacquire_by_root_id(self.root_id)
        except Exception as reacquire_err:  # pylint: disable=broad-except
            error_msg = _("重新占用 ExecHost 槽位失败: {}").format(reacquire_err)
            logger.warning("reacquire ExecHost lease failed root_id=%s err=%s", self.root_id, reacquire_err)
            raise SkipNodeException(error_msg)

        result = BambooEngine(root_id=self.root_id).skip_node(node_id=node_id, is_force=is_force)
        if not result.result:
            raise SkipNodeException(",".join(result.exc.args))

        return result

    def force_fail_node(self, node_id: str, operator: str):
        """强制失败节点"""
        FlowNodeOperateRecord.insert_record(node_id, operator, FlowNodeOperateType.FORCE_FAIL, root_id=self.root_id)

        result = BambooEngine(root_id=self.root_id).force_fail_node(node_id=node_id, ex_data=_("人工强制失败"))
        if not result.result:
            raise ForceFailNodeException(",".join(result.exc.args))

        return result

    def batch_operate_nodes(
        self,
        func: Callable,
        node_status: StateType,
        operator: str,
        some_nodes: List[str] = None,
        is_force: bool = False,
        remark: str = "",
    ):
        """批量操作节点"""
        node_ids = self.get_specific_node_ids(status=node_status)
        # 支持部分节点重试
        if some_nodes:
            node_ids = list(set(node_ids) & set(some_nodes))

        errors = []
        for node_id in node_ids:
            try:
                if is_force:
                    func(node_id, operator, is_force=is_force, remark=remark)
                else:
                    func(node_id, operator)
            except Exception as err:
                errors.append(f"{node_id} operate failed, err is {err}")

        if errors:
            success, fail = len(node_ids) - len(errors), len(errors)
            raise OperateNodeException(_("成功{}个节点, 失败{}个节点, 错误信息:{}").format(success, fail, errors))

    def batch_retry_nodes(self, operator: str, some_nodes: List[str] = None, is_force: bool = False, remark: str = ""):
        """批量重试节点"""
        self.batch_operate_nodes(self.retry_node, StateType.FAILED, operator, some_nodes, is_force, remark)

    def batch_force_fail_nodes(self, operator: str, some_nodes: List[str] = None):
        """批量强制失败节点"""
        self.batch_operate_nodes(self.force_fail_node, StateType.RUNNING, operator, some_nodes)

    def batch_skip_nodes(self, operator: str, some_nodes: List[str] = None, is_force: bool = False, remark: str = ""):
        """批量强制失败节点"""
        self.batch_operate_nodes(self.skip_node, StateType.FAILED, operator, some_nodes, is_force, remark)

    def callback_node(self, node_id: str, desc: Optional[Any]):
        """回调节点"""
        engine = BambooEngine(root_id=self.root_id)
        result = engine.callback(node_id=node_id, desc=desc)
        logger.info(
            f"callback node----root_id:{self.root_id}, node_id:{node_id}\n"
            f"flow_tree:{engine.get_pipeline_tree_states()}"
        )
        if not result.result:
            raise CallbackNodeException(",".join(result.exc.args))

        return result

    def get_specific_node_ids(self, status: StateType) -> List[str]:
        """
        获取特定状态节点ID列表
        """
        node_ids = []
        tree_states = BambooEngine(root_id=self.root_id).get_pipeline_tree_states() or {}
        activities = tree_states.get("activities", {})

        def recurse_activities(current_activities):
            for act_id, activity in current_activities.items():
                # 如果有子流程，递归检查子流程内的活动
                if "pipeline" in activity:
                    pipeline_activities = activity["pipeline"].get("activities", {})
                    recurse_activities(pipeline_activities)
                if activity.get("status") == status and activity.get("type") == NodeType.ServiceActivity.value:
                    node_ids.append(act_id)

        recurse_activities(activities)
        return node_ids

    def get_specific_nodes(self, status: StateType, with_node_name: bool = False) -> List[Dict[str, str]]:
        """
        获取特定状态节点详情（节点ID、版本ID、可选节点名称）
        """
        # 获取特定状态节点ID列表
        node_ids = self.get_specific_node_ids(status=status)
        if not node_ids:
            return []

        # 获取节点版本ID映射
        nodes = FlowNode.objects.filter(root_id=self.root_id, node_id__in=node_ids)
        version_map = {node.node_id: node.version_id for node in nodes}

        # 获取节点名称映射
        name_map = {}
        if with_node_name:
            engine = BambooEngine(root_id=self.root_id)
            engine.recursion_activity_name(engine.get_pipeline_tree()["activities"], name_map)

        return [
            {"node_id": node_id, "version_id": version_map.get(node_id), "node_name": name_map.get(node_id, "")}
            for node_id in node_ids
        ]

    def get_node_histories(self, node_id: str) -> List[Dict[str, Any]]:
        """获取节点历史版本信息"""
        histories = [
            {
                "started_time": history["started_time"],
                "finished_time": history["archived_time"],
                "cost_time": calculate_cost_time(history["archived_time"], history["started_time"]),
                "version": history["version"],
            }
            for history in BambooEngine(root_id=self.root_id).get_node_short_histories(node_id=node_id)
        ]
        # 补充当前节点的版本
        flow_node = FlowNode.objects.get(root_id=self.root_id, node_id=node_id)
        histories.append(
            {
                "started_time": flow_node.started_at,
                "finished_time": flow_node.updated_at,
                "cost_time": calculate_cost_time(flow_node.updated_at, flow_node.started_at),
                "version": flow_node.version_id,
            }
        )
        return sorted(histories, key=itemgetter("started_time"), reverse=True)

    def get_node_execution_data(self, node_id: str) -> Dict[str, Any]:
        """获取节点执行数据"""
        result = BambooEngine(root_id=self.root_id).get_node_execution_data(node_id=node_id)
        if result.result:
            return result.data

        # 节点执行中：bamboo 执行数据可能尚未落库，返回空数据避免前端直接报错
        if FlowNode.objects.filter(root_id=self.root_id, node_id=node_id, status=StateType.RUNNING).exists():
            logger.info("node execution data not ready: root_id=%s, node_id=%s", self.root_id, node_id)
            return {"inputs": {}, "outputs": {}}

        # 其余失败属引擎异常：把原因带出来，且用 str 兜底避免 join 抛 TypeError
        exc = getattr(result, "exc", None)
        args = getattr(exc, "args", ()) or ()
        message = getattr(result, "message", "") or " ".join(str(a) for a in args)
        logger.error(
            "get node execution data error: root_id=%s, node_id=%s, message=%s", self.root_id, node_id, message
        )
        raise GetNodeDataException(message or _("节点执行数据获取失败"))

    def get_node_operate_records(self, node_id: str = None) -> List[Dict[str, Any]]:
        """获取节点历史记录"""
        node_records = FlowNodeOperateRecord.objects.filter(root_id=self.root_id)
        if node_id:
            node_records = node_records.filter(node_id=node_id)
        node_records = list(node_records.order_by("-operate_date").values())
        # 补充节点名称
        node_name_map = {}
        engine = BambooEngine(root_id=self.root_id)
        engine.recursion_activity_name(engine.get_pipeline_tree()["activities"], node_name_map)
        for record in node_records:
            record.update(node_name=node_name_map.get(record["node_id"], ""))
        return node_records

    @classmethod
    def get_node_id_by_component(cls, tree: Dict, component_code: str) -> List[str]:
        """
        根据component获取node id id
        :param tree: 流程树对象
        :param component_code: 组件code名称
        """
        node_ids: List = []

        def component_search(_tree):
            activities: Dict = _tree["activities"]
            for node_id, activity in activities.items():
                if activity.get("component") and activity["component"]["code"] == component_code:
                    node_ids.append(node_id)
                if activity.get("pipeline"):
                    component_search(activity["pipeline"])

        component_search(tree)
        return node_ids

    @staticmethod
    def bklog_esquery_search(
        indices,
        query_string,
        start_time,
        end_time,
        offset: int = 0,
        limit: int = 10000,
        sort_list: list = None,
        search_after: list = None,
    ):
        """esquery搜索；sort_list 非空时按指定字段排序，供首尾取样使用。"""
        params = {
            "indices": indices,
            "start_time": start_time,
            "end_time": end_time,
            "query_string": query_string,
            "start": offset,
            "size": limit,
        }
        if sort_list:
            params["sort_list"] = sort_list
        if search_after:
            params["search_after"] = search_after
        resp = BKLogApi.esquery_search(params)
        return resp["hits"]["hits"]

    def is_node_running(self, node_id: str, version_id: str) -> bool:
        """节点是否仍在执行中(且当前版本仍在产生日志)"""
        node = FlowNode.objects.filter(root_id=self.root_id, node_id=node_id).first()
        return bool(node and node.status == StateType.RUNNING and node.version_id == version_id)

    def take_cursor(self, sorted_hits, key):
        """增量水位：取本次结果里【最新一条】的排序键，方向无关。"""
        best = None
        for hit in sorted_hits:
            k = key(hit)
            if any(k) and (best is None or k > best):  # 用 max，别用 sorted_hits[-1]
                best = k
        return list(best) if best else None

    def _collectors_version_logs(
        self,
        node_id: str,
        version_id: str,
        label_filters: list = None,
        offset: int = 0,
        limit: int = 10000,
        sort_list: list = None,
        search_after: list = None,
    ) -> tuple[list[dict], bool, list[Any] | None]:
        """获取节点日志。get_version_logs 与 get_version_logs_v2 都走这里。

        两个采集源各取 limit 条后按时间归并。正序保留最前 limit 条，倒序保留最新 limit 条。
        """
        running = self.is_node_running(node_id, version_id)
        if not FlowNode.objects.filter(root_id=self.root_id, node_id=node_id).count():
            return [self.generate_log_record(message=_("节点尚未运行，请稍后查看"))], running, None

        try:
            node_histories_map = {h["version"]: h for h in self.get_node_histories(node_id)}
            history = node_histories_map[version_id]
        except KeyError:
            return [self.generate_log_record(message=_("无法找到当前版本{}的节点日志").format(version_id))], running, None

        if history["finished_time"] < timezone.now() - timedelta(days=env.BKLOG_DEFAULT_RETENTION):
            return (
                [self.generate_log_record(message=_("节点日志仅保留{}天").format(env.BKLOG_DEFAULT_RETENTION))],
                running,
                None,
            )

        # 探测日志的pod名称
        detected_pods = ["schedule", "worker", "dbsimulation", "dbpriv"]
        detected_pods_query = " OR ".join([f"__ext.io_kubernetes_pod:*{pod}*" for pod in detected_pods])

        start_time = datetime2str(history["started_time"])
        end_time = datetime2str(history["finished_time"] + timedelta(days=1))
        # 获取pod采集日志
        dbm_logs_query = f'("{self.root_id}" AND "{node_id}" AND {version_id}) AND ({detected_pods_query})'
        logger.info(_("BKLog DBM_LOG 查询DSL: {}").format(dbm_logs_query))
        dbm_logs = self.bklog_esquery_search(
            indices=f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_log",
            query_string=dbm_logs_query,
            start_time=start_time,
            end_time=end_time,
            offset=offset,
            limit=limit,
            sort_list=sort_list,
            search_after=search_after,
        )
        # 获取dbactuator采集日志
        dbm_dbactuator_query = f'"{self.root_id}" AND "{node_id}" AND {version_id}'
        logger.info(_("BKLog DBACTUATOR 查询DSL: {}").format(dbm_dbactuator_query))
        dbm_dbactuator_logs = self.bklog_esquery_search(
            indices=f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_dbactuator,{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_win_dbactuator,",
            query_string=dbm_dbactuator_query,
            start_time=start_time,
            end_time=end_time,
            offset=offset,
            limit=limit,
            sort_list=sort_list,
            search_after=search_after,
        )
        logger.info(_("BKLog DBACTUATOR 查询结果: {}").format(dbm_dbactuator_logs))
        descending = bool(sort_list and sort_list[0][1] == "desc")
        sorted_hits = sorted(dbm_logs + dbm_dbactuator_logs, key=_hit_order_key, reverse=descending)
        cursor = self.take_cursor(sorted_hits, _hit_order_key)
        logs = []
        for hit in sorted_hits:
            log = self._format_log(hit["_source"]["log"], hit["_source"]["serverIp"], hit["_index"])
            # 日志不存在，或者在过滤标签里面，则忽略
            if not log or (label_filters and log.get("label") in label_filters):
                continue
            logs.append(
                self.generate_log_record(
                    timestamp=hit["_source"].get("time"), levelname=log["levelname"], message=log["log"]
                )
            )
        if sort_list:
            logs = logs[:limit]
        if not logs and offset == 0:
            return [self.generate_log_record(message=_("日志上报中，请稍后查看"))], running, None
        return logs, running, cursor

    @staticmethod
    def _render_download_line(record: dict) -> str:
        return f"{record['timestamp']} {record['message']}\n"

    def iter_version_logs(self, node_id: str, version_id: str, label_filters: list = None):
        """正序吐全量日志。两个采集源各自 search_after，缓冲耗尽才翻下一页。"""
        if not FlowNode.objects.filter(root_id=self.root_id, node_id=node_id).count():
            yield self.generate_log_record(message=_("节点尚未运行，请稍后查看"))
            return

        try:
            node_histories_map = {h["version"]: h for h in self.get_node_histories(node_id)}
            history = node_histories_map[version_id]
        except KeyError:
            yield self.generate_log_record(message=_("无法找到当前版本{}的节点日志").format(version_id))
            return

        if history["finished_time"] < timezone.now() - timedelta(days=env.BKLOG_DEFAULT_RETENTION):
            yield self.generate_log_record(message=_("节点日志仅保留{}天").format(env.BKLOG_DEFAULT_RETENTION))
            return

        LOG_DOWNLOAD_PAGE_SIZE = SystemSettings.get_setting_value(
            SystemSettingsEnum.LOG_DOWNLOAD_PAGE_SIZE.value, default=2000
        )
        detected_pods = ["schedule", "worker", "dbsimulation", "dbpriv"]
        detected_pods_query = " OR ".join([f"__ext.io_kubernetes_pod:*{pod}*" for pod in detected_pods])
        start_time = datetime2str(history["started_time"])
        end_time = datetime2str(history["finished_time"] + timedelta(days=1))
        sources = [
            {
                "indices": f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_log",
                "query_string": f'("{self.root_id}" AND "{node_id}" AND {version_id}) AND ({detected_pods_query})',
                "buf": [],
                "cursor": None,
                "done": False,
            },
            {
                "indices": (
                    f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_dbactuator,"
                    f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_win_dbactuator,"
                ),
                "query_string": f'"{self.root_id}" AND "{node_id}" AND {version_id}',
                "buf": [],
                "cursor": None,
                "done": False,
            },
        ]

        def fill(source):
            if source["buf"] or source["done"]:
                return
            hits = self.bklog_esquery_search(
                indices=source["indices"],
                query_string=source["query_string"],
                start_time=start_time,
                end_time=end_time,
                limit=LOG_DOWNLOAD_PAGE_SIZE,
                sort_list=_log_sort_list("asc"),
                search_after=source["cursor"],
            )
            source["buf"] = hits
            source["done"] = len(hits) < LOG_DOWNLOAD_PAGE_SIZE
            if hits:
                # 本页全部留在 buf，消费完才会再 fill，所以水位可以记到本页最后一条
                source["cursor"] = list(_hit_order_key(hits[-1]))

        emitted = False
        while True:
            for source in sources:
                fill(source)
            heads = [source for source in sources if source["buf"]]
            if not heads:
                break
            # 相等时优先 dbm_log（sources[0]），同一条不会被另一源的水位跳过
            chosen = min(heads, key=lambda source: _hit_order_key(source["buf"][0]))
            hit = chosen["buf"].pop(0)
            log = self._format_log(hit["_source"]["log"], hit["_source"]["serverIp"], hit["_index"])
            if not log or (label_filters and log.get("label") in label_filters):
                continue
            emitted = True
            yield self.generate_log_record(
                timestamp=hit["_source"].get("time"), levelname=log["levelname"], message=log["log"]
            )

        if not emitted:
            yield self.generate_log_record(message=_("日志上报中，请稍后查看"))

    def stream_version_logs(self, node_id: str, version_id: str, label_filters: list = None):
        records = self.iter_version_logs(node_id, version_id, label_filters)
        first = next(records)  # 首屏查询失败直接抛，调用方还没开始下发文件

        def chunks():
            yield self._render_download_line(first).encode("utf-8")
            for record in records:
                yield self._render_download_line(record).encode("utf-8")

        filename = f"{self.root_id}-{node_id}-{version_id}.log"
        return StreamingHttpResponse(
            chunks(),
            content_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def get_version_logs(self, node_id: str, version_id: str, label_filters: list = None) -> List[Dict]:
        """获取节点版本日志。"""
        logs, _, _ = self._collectors_version_logs(node_id, version_id, label_filters)
        return logs

    def get_version_logs_v2(
        self, node_id: str, version_id: str, label_filters: list = None, cursor: list = None
    ) -> Dict:
        """先按 prefix_max + suffix_max + 1 正序探测。取不满则返回全量，取满则返回前缀、省略文案和倒序后缀。"""
        is_incremental = cursor is not None  # 必须在查询前保存
        prefix_max, suffix_max = _node_log_lines()
        threshold = prefix_max + suffix_max
        head, running, cursor = self._collectors_version_logs(
            node_id,
            version_id,
            label_filters,
            limit=threshold + 1,
            sort_list=_log_sort_list("asc"),
            search_after=cursor,
        )
        if is_incremental or len(head) <= threshold:
            return {"logs": head, "running": running, "cursor": cursor, "too_large": False}

        tail, running, cursor = self._collectors_version_logs(
            node_id, version_id, label_filters, limit=suffix_max, sort_list=_log_sort_list("desc")
        )
        marker = self.generate_log_record(
            message=_("\n........................\n日志过大，中间部分已省略\n........................"),
            timestamp=head[prefix_max - 1]["timestamp"],
        )
        logs = head[:prefix_max] + [marker] + list(reversed(tail))
        return {"logs": logs, "running": running, "cursor": cursor, "too_large": True}

    def get_version_error_logs(self, node_id: str, version_id: str) -> List[Dict[str, Dict[str, str]]]:
        """获取指定节点版本的错误级别日志。

        默认同时查询 dbm_log（pod 采集）与 dbactuator 采集日志，按时间合并后返回。
        """
        if not FlowNode.objects.filter(root_id=self.root_id, node_id=node_id).count():
            return [self.generate_log_record(message=_("节点尚未运行，请稍后查看"))]

        try:
            node_histories_map = {h["version"]: h for h in self.get_node_histories(node_id)}
            history = node_histories_map[version_id]
        except KeyError:
            return [self.generate_log_record(message=_("无法找到当前版本{}的节点日志").format(version_id))]

        if history["finished_time"] < timezone.now() - timedelta(days=env.BKLOG_DEFAULT_RETENTION):
            return [self.generate_log_record(message=_("节点日志仅保留{}天").format(env.BKLOG_DEFAULT_RETENTION))]

        start_time = datetime2str(history["started_time"])
        end_time = datetime2str(history["finished_time"] + timedelta(days=1))
        error_filter = 'AND "levelname: error"'

        # 默认扫描 dbm_log 错误日志（与 get_version_logs 同一套 pod 探测）
        detected_pods = ["schedule", "worker", "dbsimulation", "dbpriv"]
        detected_pods_query = " OR ".join([f"__ext.io_kubernetes_pod:*{pod}*" for pod in detected_pods])
        dbm_logs_query = (
            f'("{self.root_id}" AND "{node_id}" AND {version_id}) AND ({detected_pods_query}) {error_filter}'
        )
        logger.info(_("BKLog DBM_LOG ERROR 查询DSL: {}").format(dbm_logs_query))
        dbm_logs = self.bklog_esquery_search(
            indices=f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_log",
            query_string=dbm_logs_query,
            start_time=start_time,
            end_time=end_time,
        )

        # 查询 dbactuator 采集的错误日志
        dbm_dbactuator_query = f'"{self.root_id}" AND "{node_id}" AND {version_id} {error_filter}'
        logger.info(_("BKLog DBACTUATOR ERROR 查询DSL: {}").format(dbm_dbactuator_query))
        dbm_dbactuator_logs = self.bklog_esquery_search(
            indices=f"{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_dbactuator,{env.DBA_APP_BK_BIZ_ID}_bklog.dbm_win_dbactuator,",
            query_string=dbm_dbactuator_query,
            start_time=start_time,
            end_time=end_time,
        )
        logger.info(_("BKLog DBACTUATOR 查询结果: {}").format(dbm_dbactuator_logs))

        logs: List[Dict] = []
        sorted_hits = sorted(
            dbm_logs + dbm_dbactuator_logs,
            key=lambda x: (
                int(x["_source"]["dtEventTimeStamp"]),
                int(x["_source"]["gseIndex"]),
                int(x["_source"]["iterationIndex"]),
            ),
        )

        for hit in sorted_hits:
            log = self._format_log(hit["_source"]["log"], hit["_source"]["serverIp"], hit["_index"])
            if log:
                logs.append(
                    self.generate_log_record(
                        timestamp=hit["_source"].get("time"), levelname=log["levelname"], message=log["log"]
                    )
                )
        return logs

    @staticmethod
    def generate_log_record(
        message: str, levelname: str = LogLevelName.INFO.value, timestamp: Optional[float] = None
    ) -> Dict:
        if not timestamp:
            # 使用13位时间戳
            timestamp = int(round(time.time() * 1000))
        return {"timestamp": timestamp, "levelname": levelname, "message": message}

    @staticmethod
    def _format_log(log: str, ip: str, index: str) -> Optional[Dict[str, str]]:
        """格式化日志，为方便前端组件渲染"""

        # flow日志默认不展示ip
        prefix = "[flow]" if f"{env.DBA_APP_BK_BIZ_ID}_bklog_dbm_log" in index else f"[dbactuator-{ip}]"
        log = re.sub(LOG_START_STRIP_PATTERN, "", log)

        try:
            log = json.loads(log)
        except JSONDecodeError:
            # TODO 日志清洗后则无需json反序列化
            return
        levelname = log.get("levelname", LogLevelName.INFO.value)
        if levelname == LogLevelName.DEBUG.value:
            # 不暴露debug日志给用户
            return
        if levelname in [LogLevelName.INFO.value]:
            # 目前前端组件不支持自定义配色，暂时由后端处理INFO日志，不添加 ## 标签则展示白色
            # TODO 待前端组件优化后可去掉此段处理
            log = f"{prefix}: {format_json_string(log['msg'])}"
        else:
            log = f"##[{levelname.lower()}]{prefix}: {format_json_string(log['msg'])}"

        return {"levelname": levelname, "log": log}
