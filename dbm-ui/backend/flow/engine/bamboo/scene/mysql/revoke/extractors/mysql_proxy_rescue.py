# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

TenDBHA Proxy 救援单据（MYSQL_PROXY_RESCUE）的候选主机 Extractor。

模块职责：
  - 从 ``info["new_proxies"]`` 中提取本单新申领的 proxy，每台产出 1 个 :class:`ResourceGroup`
  - 装配逻辑与 Proxy 扩容完全一致，唯一差异是集群 ID 字段为 ``cluster_id``（单数），
    因此继承 :class:`MysqlProxyAddExtractor`，仅规整集群 ID 后复用父类实现

边界：
  - ``cluster_id`` 缺失或非整数 → 抛 :class:`NormalTenDBFlowException`
  - 其余边界（``new_proxies`` / 元数据）参见父类 docstring
"""
from typing import Any, Dict, List

from backend.flow.engine.bamboo.scene.mysql.common.exceptions import NormalTenDBFlowException
from backend.flow.engine.bamboo.scene.mysql.revoke.base.models import ResourceGroup
from backend.flow.engine.bamboo.scene.mysql.revoke.extractors.mysql_proxy_add import MysqlProxyAddExtractor

#: 日志/异常前缀：便于在 revoke_flow 顶层兜底日志中快速定位来源
_ERR_PREFIX: str = "[MysqlProxyRescueExtractor]"


class MysqlProxyRescueExtractor(MysqlProxyAddExtractor):
    """TenDBHA Proxy 救援单据的候选主机 Extractor。

    使用方式：
      extractor = MysqlProxyRescueExtractor()
      groups = extractor.extract(ticket_data)

    线程安全：是（无实例状态）
    边界：参见模块 docstring
    """

    #: 日志/异常前缀：供基类统一错误消息使用
    _err_prefix: str = _ERR_PREFIX

    def _extract_one_info(
        self,
        info: Dict[str, Any],
        info_idx: int,
        bk_biz_id: int,
    ) -> List[ResourceGroup]:
        """处理单条 info，把 ``cluster_id`` 规整为 ``cluster_ids`` 后复用父类装配逻辑。

        :param info: 已校验为 dict 的单条 info（含 ``cluster_id`` / ``new_proxies``）
        :param info_idx: info 索引
        :param bk_biz_id: 业务 id
        :return: ``List[ResourceGroup]``；长度 = len(new_proxies)，每组恰 1 个 unit
        边界：参见模块 docstring
        """
        cluster_id: Any = info.get("cluster_id")
        if not isinstance(cluster_id, int) or isinstance(cluster_id, bool):
            raise NormalTenDBFlowException(
                message="{} infos[{}].cluster_id illegal: {!r}".format(_ERR_PREFIX, info_idx, cluster_id)
            )
        return super()._extract_one_info(
            info={**info, "cluster_ids": [cluster_id]}, info_idx=info_idx, bk_biz_id=bk_biz_id
        )
