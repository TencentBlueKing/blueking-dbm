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

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components import DRSApi
from backend.db_meta.enums import InstanceRole
from backend.db_meta.models import Cluster, StorageInstance, StorageInstanceTuple
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.common.pause import resolve_pause_ticket
from backend.ticket.todos.pipeline_todo import PipelineTodo

logger = logging.getLogger("flow")

# 中控 mysql.servers 中主库路由名前缀(SPT{N}), 从库为 SPT_SLAVE{N}
MASTER_SERVER_PREFIX = "SPT"
SLAVE_SERVER_PREFIX = "SPT_SLAVE"


class CheckSameHostUnswitchedService(BaseService):
    """
    TenDB Cluster 主库实例故障切换前的同主机实例检查

    实例级切换只切换单据指定的实例, 故障主机上可能还有其他实例未一并切换。
    该节点用元数据(StorageInstanceTuple)和中控路由(mysql.servers)双重确认同主机其他实例的当前角色:
        - 仍是主库(未切换), 或元数据与路由不一致: 打印实例清单并创建待办, 等用户确认后继续
        - 全部已切换: 直接通过, 不阻塞流程
    同一张单据中同主机的多个实例会一起切换, 通过 switch_pairs 的实例 id 集合排除, 不会误报
    """

    __need_schedule__ = True

    def _execute(self, data, parent_data):
        kwargs = data.get_one_of_inputs("kwargs")
        global_data = data.get_one_of_inputs("global_data") or {}
        # 默认不需要等待回调, 发现未切换实例且能关联单据时才进入待办等待
        self._pass_without_todo = True

        cluster = Cluster.objects.get(id=kwargs["cluster_id"])
        switch_pairs = kwargs["switch_pairs"]
        ctl_primary = kwargs["ctl_primary"]

        # 本次切换涉及的实例 id 集合, 同主机上这些实例随本单据一起切换, 不属于"未切换"
        switching_ids = {pair["master"]["id"] for pair in switch_pairs}
        switching_ids.update(pair["slave"]["id"] for pair in switch_pairs)
        master_ips = sorted({pair["master"]["ip"] for pair in switch_pairs})

        routing_map = self._query_ctl_routing(cluster, ctl_primary)
        if routing_map is None:
            return False

        unswitched = self._find_unswitched_instances(cluster, master_ips, switching_ids, routing_map)
        if not unswitched:
            self.log_info(_("同主机无其他未切换实例, 检查通过"))
            return True

        for item in unswitched:
            self.log_warning(
                _("实例 {} 与本次切换的主库同主机但未一并切换, 元数据角色: {}, 中控路由: {}").format(
                    item["ip_port"], item["meta_role"], item["server_name"]
                )
            )
        self.log_warning(_("请确认以上实例的处理方式: 可中止本单据, 将同主机实例一并提单切换; 或确认无误后继续执行"))

        ticket = resolve_pause_ticket(global_data.get("uid"))
        if not ticket:
            # scene 直驱等无单据场景无法创建待办, 打印告警后直接放行
            self.log_warning(_("uid 非有效单据 ID, 无法创建待办, 直接放行: {}").format(global_data.get("uid")))
            return True

        self._pass_without_todo = False
        flow = ticket.current_flow()
        PipelineTodo.create(ticket, flow, self.runtime_attrs.get("root_pipeline_id"), self.runtime_attrs.get("id"))
        return True

    def need_schedule(self):
        if getattr(self, "_pass_without_todo", True):
            return False
        return super().need_schedule()

    def _schedule(self, data, parent_data, callback_data=None):
        # 用户确认待办后回调, 记录回调内容并结束节点
        if callback_data is not None:
            self.log_info("callback_data: {}".format(callback_data))
            data.outputs.callback_data = callback_data
        self.finish_schedule()
        return True

    def _query_ctl_routing(self, cluster: Cluster, ctl_primary: str):
        """
        查询中控 mysql.servers 路由表, 返回 {ip:port: Server_name}
        查询失败时返回 None, 节点按失败处理, 无法确认路由状态时不放行
        """
        rpc_params = {
            "addresses": [ctl_primary],
            "cmds": [
                "set tc_admin=1",
                "select Server_name, Host, Port from mysql.servers",
            ],
            "force": False,
            "bk_cloud_id": cluster.bk_cloud_id,
        }
        res = DRSApi.rpc(rpc_params)
        if res[0]["error_msg"]:
            self.log_error(_("查询中控路由失败: {}").format(res[0]["error_msg"]))
            return None
        cmd_results = res[0].get("cmd_results") or []
        for cmd_result in cmd_results:
            if cmd_result.get("error_msg"):
                self.log_error(_("查询中控路由 SQL 执行失败: {}").format(cmd_result["error_msg"]))
                return None
        if len(cmd_results) < 2:
            self.log_error(_("查询中控路由返回结果不完整: {}").format(cmd_results))
            return None
        # cmd_results[1] 才是第二条 select 语句的结果
        return {
            "{}:{}".format(row["Host"], row["Port"]): row["Server_name"]
            for row in (cmd_results[1].get("table_data") or [])
        }

    def _find_unswitched_instances(self, cluster: Cluster, master_ips, switching_ids, routing_map):
        """
        找出故障主机上未随本单据切换的其他实例, 元数据与路由任一方显示仍是主库即视为未切换
        """
        unswitched = []
        for master_ip in master_ips:
            candidates = StorageInstance.objects.filter(cluster=cluster, machine__ip=master_ip).exclude(
                id__in=switching_ids
            )
            for inst in candidates:
                meta_role = self._get_meta_role(inst)
                server_name = routing_map.get(inst.ip_port)
                route_role = self._parse_route_role(server_name)
                if route_role is None or meta_role != route_role or meta_role == InstanceRole.REMOTE_MASTER:
                    unswitched.append(
                        {
                            "ip_port": inst.ip_port,
                            "meta_role": meta_role,
                            "server_name": server_name or _("路由表中不存在"),
                        }
                    )
        return unswitched

    @staticmethod
    def _get_meta_role(inst: StorageInstance) -> str:
        """以 StorageInstanceTuple 为准判断实例当前元数据角色"""
        if StorageInstanceTuple.objects.filter(ejector=inst).exists():
            return InstanceRole.REMOTE_MASTER.value
        return InstanceRole.REMOTE_SLAVE.value

    @staticmethod
    def _parse_route_role(server_name):
        """
        解析中控路由名对应的角色, SPT{N} 为主库, SPT_SLAVE{N} 为从库
        实例不在路由表中时返回 None, 视为状态未知需要人工确认
        """
        if server_name is None:
            return None
        if server_name.startswith(SLAVE_SERVER_PREFIX):
            return InstanceRole.REMOTE_SLAVE.value
        if server_name.startswith(MASTER_SERVER_PREFIX):
            return InstanceRole.REMOTE_MASTER.value
        return None


class CheckSameHostUnswitchedComponent(Component):
    name = _("检查同主机未切换实例")
    code = "check_same_host_unswitched"
    bound_service = CheckSameHostUnswitchedService
