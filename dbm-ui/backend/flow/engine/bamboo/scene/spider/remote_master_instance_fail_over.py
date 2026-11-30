"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import logging
from collections import defaultdict
from dataclasses import asdict
from typing import Dict, List, cast

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.api.cluster.tendbcluster.handler import TenDBClusterClusterHandler
from backend.db_meta.enums import InstanceStatus
from backend.db_meta.exceptions import ClusterNotExistException, DBMetaException
from backend.db_meta.models import Cluster
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.mysql.common.common_sub_flow import check_sub_flow
from backend.flow.engine.bamboo.scene.mysql.deploy_peripheraltools.subflow import (
    standardize_mysql_cluster_by_ip_subflow,
)
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.plugins.components.collections.spider.check_same_host_unswitched import (
    CheckSameHostUnswitchedComponent,
)
from backend.flow.plugins.components.collections.spider.spider_db_meta import SpiderDBMetaComponent
from backend.flow.utils.mysql.mysql_act_dataclass import DBMetaOPKwargs, DownloadMediaKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_context_dataclass import SpiderSwitchContext
from backend.flow.utils.spider.spider_db_meta import SpiderDBMeta

logger = logging.getLogger("flow")


class RemoteMasterInstanceFailOverFlow(object):
    """
    TenDB Cluster 主库实例故障切换流程, 独立实现, 与主从互切/主机级故障切换流程互不依赖

    与主机级切换的区别:
        - 单据按 ip:port 指定主库实例, 只切换指定实例, 同主机其他实例不受影响
        - 切换对在流程构建时以 StorageInstanceTuple 复制关系解析, 兼容同主机部分实例已被 DBHA 切换的场景
        - 不做主从延迟检测和变量一致性检测, 故障场景下从库复制已中断, 检测必然失败
        - 不做从分片路由(SPT_SLAVE)切换, 切换后由 Slave 重建单据收敛

    入参数据结构说明:
    data = {
        "bk_biz_id": 100000,
        "infos": [
            {
                "cluster_id": 1,
                "switch_tuples": [
                    {
                        "master": {"ip": "192.168.1.100", "port": 20000, "bk_cloud_id": 0},
                        "slave": {"ip": "192.168.1.101", "bk_cloud_id": 0}
                    }
                ]
            }
        ],
        "is_check_process": True,    # 是否检查业务来源连接
        "is_verify_checksum": False, # 是否验证checksum结果
        "force": True                # 实例级故障切换固定强制
    }
    """

    def __init__(self, root_id: str, data: Dict):
        """
        @param root_id: 任务流程定义的root_id
        @param data: 单据传递参数, 结构见类文档字符串
        """
        self.root_id = root_id
        self.data = data

    def remote_instance_fail_over(self) -> None:
        """构建并执行主库实例故障切换流程, 多集群并行"""
        cluster_ids = list({info["cluster_id"] for info in self.data["infos"]})
        switch_pipeline = Builder(root_id=self.root_id, data=self.data, need_random_pass_cluster_ids=cluster_ids)

        # 按集群聚合切换组, 同一集群的切换放在同一个子流水线里串行执行
        cluster_switch_map = defaultdict(list)
        for info in self.data["infos"]:
            cluster_switch_map[info["cluster_id"]].extend(info["switch_tuples"])

        sub_pipelines = []
        batch_idx = 1000
        for cluster_id, switch_tuples in cluster_switch_map.items():
            sub_pipeline = self._build_single_cluster_pipeline(cluster_id, switch_tuples, batch_idx)
            sub_pipelines.append(sub_pipeline)
            batch_idx += 1

        switch_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        switch_pipeline.run_pipeline(is_drop_random_user=True, init_trans_data_class=SpiderSwitchContext())

    def _build_single_cluster_pipeline(self, cluster_id: int, switch_tuples: List[Dict], batch_idx: int):
        """构建单个集群的子流水线"""
        logger.info(_("构建集群 {} 的主库实例故障切换子流水线").format(cluster_id))
        sub_flow_context = copy.deepcopy(self.data)
        sub_flow_context.pop("infos")

        cluster = self.get_cluster_and_validate(cluster_id)
        spiders, ctl_primary = self.get_cluster_components(cluster)
        # 以复制关系解析切换实例对, 后续预检测、切换、元数据节点都使用这份结果
        switch_pairs = TenDBClusterClusterHandler.get_instance_switch_pairs(cluster, switch_tuples)
        # 防御: 切换组全部重复或为空时不允许构建空流程, 避免流程成功但实际未切换任何实例
        if not switch_pairs:
            raise DBMetaException(message=_("集群 {} 没有需要切换的实例, 请核对单据").format(cluster.immute_domain))

        check_client_conn_inst, verify_checksum_tuples, slave_addr_tuples = self.calculate_check_parameters(
            sub_flow_context, switch_pairs, spiders
        )

        sub_pipeline = SubBuilder(root_id=self.root_id, data=copy.deepcopy(sub_flow_context))

        self.add_pre_check_sub_flow(
            sub_pipeline, sub_flow_context, cluster, check_client_conn_inst, verify_checksum_tuples, slave_addr_tuples
        )
        self.add_same_host_check_act(sub_pipeline, cluster, ctl_primary, switch_pairs)
        self.add_download_media_act(sub_pipeline, cluster, ctl_primary)
        self.add_master_switch_act(sub_pipeline, cluster, ctl_primary, cluster_id, switch_pairs, batch_idx)
        self.add_meta_update_act(sub_pipeline, cluster_id, switch_pairs)
        self.add_standardization_flows(sub_pipeline, sub_flow_context, cluster, switch_tuples)

        return sub_pipeline.build_sub_process(sub_name=_("[{}]主库实例故障切换".format(cluster.name)))

    def get_cluster_and_validate(self, cluster_id: int) -> Cluster:
        """获取并验证集群对象"""
        try:
            return cast(Cluster, Cluster.objects.get(id=cluster_id, bk_biz_id=int(self.data["bk_biz_id"])))
        except Cluster.DoesNotExist:
            raise ClusterNotExistException(
                cluster_id=cluster_id, bk_biz_id=int(self.data["bk_biz_id"]), message=_("集群不存在")
            )

    def get_cluster_components(self, cluster: Cluster):
        """获取集群的spider实例列表和中控primary地址"""
        spiders = cluster.proxyinstance_set.filter(status=InstanceStatus.RUNNING)
        ctl_primary = cluster.tendbcluster_ctl_primary_address()
        return spiders, ctl_primary

    def calculate_check_parameters(self, sub_flow_context: Dict, switch_pairs: List[Dict], spiders):
        """计算预检测需要的参数, 只覆盖本次切换对涉及的实例"""
        check_client_conn_inst = []
        if sub_flow_context["is_check_process"]:
            check_client_conn_inst = [s.ip_port for s in spiders]

        verify_checksum_tuples = []
        slave_addr_tuples = []
        for pair in switch_pairs:
            master_addr = "{}:{}".format(pair["master"]["ip"], pair["master"]["port"])
            slave_addr = "{}:{}".format(pair["slave"]["ip"], pair["slave"]["port"])
            verify_checksum_tuples.append({"master": master_addr, "slave": slave_addr})
            slave_addr_tuples.append(slave_addr)

        return check_client_conn_inst, verify_checksum_tuples, slave_addr_tuples

    def add_pre_check_sub_flow(
        self,
        sub_pipeline,
        sub_flow_context,
        cluster,
        check_client_conn_inst,
        verify_checksum_tuples,
        slave_addr_tuples,
    ):
        """添加预检测子流程, 不做延迟检测和变量一致性检测"""
        sub_flow = check_sub_flow(
            uid=self.data["uid"],
            root_id=self.root_id,
            cluster=cluster,
            is_check_client_conn=sub_flow_context["is_check_process"],
            is_verify_checksum=sub_flow_context["is_verify_checksum"],
            check_client_conn_inst=check_client_conn_inst,
            verify_checksum_tuples=verify_checksum_tuples,
            # 故障场景下从库复制已中断, 延迟检测必然失败, 固定不检测
            is_check_delay=False,
            slave_addr_tuples=slave_addr_tuples,
        )
        if sub_flow:
            sub_pipeline.add_sub_pipeline(sub_flow=sub_flow)

    def add_same_host_check_act(self, sub_pipeline, cluster: Cluster, ctl_primary: str, switch_pairs: List[Dict]):
        """添加同主机未切换实例检查活动, 有发现时创建待办等用户确认, 无发现直接通过"""
        sub_pipeline.add_act(
            act_name=_("检查同主机未切换实例"),
            act_component_code=CheckSameHostUnswitchedComponent.code,
            kwargs={
                "cluster_id": cluster.id,
                "ctl_primary": ctl_primary,
                "switch_pairs": switch_pairs,
            },
        )

    def add_download_media_act(self, sub_pipeline, cluster: Cluster, ctl_primary: str):
        """添加下发db-actuator介质活动, 介质下发到中控primary机器"""
        sub_pipeline.add_act(
            act_name=_("下发db-actuator介质"),
            act_component_code=TransFileComponent.code,
            kwargs=asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=cluster.bk_cloud_id,
                    exec_ip=ctl_primary.split(":")[0],
                    file_list=GetFileList(db_type=DBType.MySQL).get_db_actuator_package(),
                )
            ),
        )

    def add_master_switch_act(self, sub_pipeline, cluster, ctl_primary, cluster_id, switch_pairs, batch_idx):
        """添加主节点切换活动, switch_pairs 只包含单据指定的实例"""
        sub_pipeline.add_act(
            act_name=_("执行切换主节点路由"),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(
                ExecActuatorKwargs(
                    bk_cloud_id=cluster.bk_cloud_id,
                    get_mysql_payload_func=MysqlActPayload.tendb_cluster_inst_failover_switch.__name__,
                    exec_ip=ctl_primary.split(":")[0],
                    cluster={
                        "cluster_id": cluster_id,
                        "ctl_port": int(ctl_primary.split(":")[1]),
                        "switch_pairs": switch_pairs,
                        "batch_id": batch_idx,
                    },
                )
            ),
            write_payload_var=SpiderSwitchContext.get_new_masters_bin_pos_var_name(),
        )

    def add_meta_update_act(self, sub_pipeline, cluster_id: int, switch_pairs: List[Dict]):
        """添加元数据更新活动"""
        sub_pipeline.add_act(
            act_name=_("变更db_meta元信息"),
            act_component_code=SpiderDBMetaComponent.code,
            kwargs=asdict(
                DBMetaOPKwargs(
                    db_meta_class_func=SpiderDBMeta.remote_instance_switch.__name__,
                    cluster={"cluster_id": cluster_id, "switch_pairs": switch_pairs},
                )
            ),
        )

    def add_standardization_flows(self, sub_pipeline, sub_flow_context, cluster, switch_tuples):
        """添加标准化流程, 只处理单据指定的从库主机, 故障的主库主机不做"""
        slave_ips = [info["slave"]["ip"] for info in switch_tuples]

        standardization_flow = standardize_mysql_cluster_by_ip_subflow(
            root_id=self.root_id,
            data={
                **copy.deepcopy(sub_flow_context),
                "cluster_ids": [cluster.id],
            },
            bk_cloud_id=cluster.bk_cloud_id,
            bk_biz_id=cluster.bk_biz_id,
            ips=slave_ips,
            with_actuator=True,
            with_cc_standardize=True,
            with_instance_standardize=False,
            with_bk_plugin=False,
            with_collect_sysinfo=False,
        )

        sub_pipeline.add_sub_pipeline(sub_flow=standardization_flow)
