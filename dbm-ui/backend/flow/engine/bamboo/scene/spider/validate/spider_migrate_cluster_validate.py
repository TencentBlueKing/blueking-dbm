# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBCluster 主从成对迁移(TENDBCLUSTER_MIGRATE_CLUSTER)相关的 flow validator
"""
import logging

from backend.flow.engine.validate.mysql_base_validate import MysqlBaseValidator

logger = logging.getLogger("flow")


class TendbClusterMigrateClusterFlowValidator(MysqlBaseValidator):
    """
    TendbClusterMigrateRemoteFlow类对应的validate类(remote 节点主从成对迁移)
    判断传入flow的data参数合法性
    校验内容：
    每行入参校验：
        检验1：传入集群合法性
    集合校验(按集群去重)：
        检验1：集群ctl primary路由表访问与路由节点连通性探活, 异常则拦截提单
    """

    def run_check_for_info(self, info: dict, index: int) -> list:
        """
        @param info 单据每行传入的参数
        @param index 单据每行的编号
        """
        row_key = info.get("row_key", "")
        error_msg_list = []

        # 检查集群是否存在
        log_format_tag = self.create_log_tag(field="cluster_id", index=index, row_key=row_key)
        error_msg = self.pre_check_cluster_exist([info["cluster_id"]], **log_format_tag)
        if error_msg:
            error_msg_list.append(error_msg)

        return error_msg_list

    def check_ctl_primary_routing_for_clusters(self) -> list:
        """
        集群级别的路由探活: 遍历单据 infos 按 cluster_id 去重, 逐集群执行
        ctl primary 路由表访问与路由节点连通性探活
        (主从迁移单据同一集群可能多行, 去重避免对同一集群重复发起 DRS 探活;
        探活方法对不存在的集群静默返回空串, 已由行级存在性检查兜底报错)
        @return: 错误信息列表, 空列表表示全部通过
        """
        error_msgs = []
        cluster_ids = list(dict.fromkeys(int(info["cluster_id"]) for info in self.data["infos"]))

        for cluster_id in cluster_ids:
            # 检验1: ctl primary 路由表访问与路由节点连通性探活
            err = self.pre_check_ctl_primary_routing_accessible(cluster_id)
            if err:
                error_msgs.append(err)

        return error_msgs

    def __call__(self):
        """
        发起校验, 实例函数化
        """

        # 阶段1 检测每个行的数据合法性
        error_msgs = []
        for index, info in enumerate(self.data["infos"]):
            error_msgs += self.run_check_for_info(info, index)
        if error_msgs:
            return error_msgs

        # 阶段2 集群级别的路由探活(按集群去重)
        error_msgs = self.check_ctl_primary_routing_for_clusters()
        if error_msgs:
            return error_msgs

        return None
