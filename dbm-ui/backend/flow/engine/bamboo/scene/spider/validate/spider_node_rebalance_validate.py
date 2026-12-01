# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBCluster 集群容量变更(TENDBCLUSTER_NODE_REBALANCE)相关的 flow validator
"""
import logging

from backend.flow.engine.bamboo.scene.spider.validate.spider_migrate_cluster_validate import (
    TendbClusterMigrateClusterFlowValidator,
)

logger = logging.getLogger("flow")


class TendbClusterNodeRebalanceFlowValidator(TendbClusterMigrateClusterFlowValidator):
    """
    TenDBRemoteRebalanceFlow类对应的validate类(remote 节点扩缩容同步数据, 集群容量变更)
    校验逻辑与主从迁移单据完全一致(两项校验均只依赖 cluster_id), 直接继承复用, 零逻辑复制
    校验内容：
    每行入参校验：
        检验1：传入集群合法性
    集合校验(按集群去重)：
        检验1：集群ctl primary路由表访问与路由节点连通性探活, 异常则拦截提单
    后续容量变更需要专属检测项时, 在本类上扩展而不影响主从迁移
    """

    pass
