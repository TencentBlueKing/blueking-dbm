# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

BKMonitor 后台查询专属 DispatchQueue —— 独立 namespace "bkmonitor"。

模块职责：
    - 定义 :class:`BKMonitorQueueConfig`：BKMonitor 队列的容量/并发配置容器
    - 定义 :class:`BKMonitorQueue`：隔离后台 BKMonitor PromQL 查询的 dispatch 队列

设计要点：
    - 与 ``ai`` / ``nameservice`` / ``cluster_portrait`` 队列物理隔离，按 BKMonitor 下游限流边界独立控速；
    - ``max_reserved`` / ``max_admitted_jobs`` 均支持通过 ``DispatchQueueSettings`` 在线调优；
    - ``REQUEUED`` / ``REQUEUE_EXHAUSTED`` 视为下游拥塞信号，驱动队列 AIMD 退避；
    - 必须由 ``backend/db_periodic_task/dispatch_queues.py`` 显式再导出，保证 Django 启动期完成注册。
"""
from dataclasses import dataclass
from typing import ClassVar

from backend.db_periodic_task.dispatch.config import DispatchQueueConfig
from backend.db_periodic_task.dispatch.outcomes import DispatchOutcomeType
from backend.db_periodic_task.dispatch.queue import DispatchQueue

BKMONITOR_NAMESPACE: str = "bkmonitor"


@dataclass
class BKMonitorQueueConfig(DispatchQueueConfig):
    """BKMonitor 后台查询队列容量与并发配置。"""

    namespace: ClassVar[str] = BKMONITOR_NAMESPACE


class BKMonitorQueue(DispatchQueue):
    """BKMonitor 后台查询专属 DispatchQueue。"""

    config_cls = BKMonitorQueueConfig

    @classmethod
    def is_congestion_outcome(cls, outcome: DispatchOutcomeType) -> bool:
        """将 requeue 类 outcome 视为 BKMonitor 拥塞信号，触发 AIMD 退避。"""
        return outcome in {
            DispatchOutcomeType.REQUEUED,
            DispatchOutcomeType.REQUEUE_EXHAUSTED,
        }


__all__ = (
    "BKMONITOR_NAMESPACE",
    "BKMonitorQueueConfig",
    "BKMonitorQueue",
)
