# -*- coding: utf-8 -*-
# pyright: reportCallIssue=false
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
from typing import List

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

from backend.db_meta.models import Cluster
from backend.db_services.dbbase.cluster.tags import add_cluster_tag_keys
from backend.flow.plugins.components.collections.common.base_service import BaseService

logger = logging.getLogger("flow")


class BindClusterTagsService(BaseService):
    """
    为集群绑定标签

    入参（kwargs）：
      业务参数位于 kwargs["cluster"] 子字典中（流程侧用 asdict(act_kwargs) 下发）；
      为兼容不同调用方写法，顶层同名 key 也会被读取。
      - tags: 标签列表，格式 [{"env": "test"}]；为空则跳过绑定并直接成功
      - cluster_ids: 集群 ID 列表，与 immute_domain 二选一
      - immute_domain: 集群访问域名，用于在部署流程里按域名反查集群（集群 ID 在部署时尚未写入上下文）
      - bk_biz_id: 业务 ID，缺省取单据的 bk_biz_id

    说明：
      - 标签的最终写入统一走 add_cluster_tag_keys，保证与「集群详情-批量增加标签」的行为一致：
        标签不存在则新建，已存在同名标签键则跳过，不会覆盖。
      - add_cluster_tag_keys 返回 False 表示「传了标签但一条都没落地」，此时本节点直接失败，
        不允许静默通过（标签定义非法、集群不属于该业务都会走到这里）。
      - bk_biz_id 一律显式 int 转换：流程参数来自单据 JSON，可能是字符串；
        Cluster.bk_biz_id 与 Tag.bk_biz_id 都是整型字段，直接传字符串会导致查不到集群而静默不绑定。
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        global_data = data.get_one_of_inputs("global_data") or {}
        # 流程侧统一用 asdict(act_kwargs) 下发，业务参数都包在 cluster 子字典里
        # （与 RedisDBMetaService 读 kwargs["cluster"] 一致），顶层只放 exec_ip 等执行参数。
        # 这里两种位置都兼容，避免调用方写法不同导致取不到值。
        cluster_kwargs = kwargs.get("cluster") or {}

        def _get(key):
            value = cluster_kwargs.get(key)
            return value if value is not None else kwargs.get(key)

        tags = _get("tags") or []
        if not tags:
            self.log_info(_("未指定集群标签，跳过绑定"))
            return True

        raw_bk_biz_id = _get("bk_biz_id")
        if raw_bk_biz_id in (None, ""):
            raw_bk_biz_id = global_data.get("bk_biz_id")
        if isinstance(raw_bk_biz_id, bool) or not isinstance(raw_bk_biz_id, (int, str)):
            self.log_error(msg=_("业务ID非法，无法绑定集群标签: {}").format(raw_bk_biz_id))
            return False
        try:
            bk_biz_id = int(raw_bk_biz_id)
        except (TypeError, ValueError):
            self.log_error(_("业务ID非法，无法绑定集群标签: {}").format(raw_bk_biz_id))
            return False

        cluster_ids = [int(cluster_id) for cluster_id in (_get("cluster_ids") or [])]
        if not cluster_ids:
            immute_domain = _get("immute_domain")
            if not immute_domain:
                self.log_error(_("cluster_ids 与 immute_domain 至少需要一个"))
                return False
            cluster_ids = list(
                Cluster.objects.filter(bk_biz_id=bk_biz_id, immute_domain=immute_domain).values_list("id", flat=True)
            )
            if not cluster_ids:
                self.log_error(_("业务 {} 下未找到域名 {} 对应的集群").format(bk_biz_id, immute_domain))
                return False

        self.log_info(_("开始绑定集群标签: bk_biz_id={}, cluster_ids={}, tags={}").format(bk_biz_id, cluster_ids, tags))
        # add_cluster_tag_keys 带 @transaction.atomic，类型检查器会把装饰后的函数误判为
        # Atomic 实例，从而报「func 参数缺失 / bk_biz_id 等参数不存在」。这是环境性误报
        # （doris/es/kafka 等既有调用点存在同样报错），运行时行为正常。
        # 故在本文件关闭 reportCallIssue，见文件顶部 pyright 指令。
        if not add_cluster_tag_keys(
            bk_biz_id=bk_biz_id,
            cluster_ids=cluster_ids,
            tags=tags,
        ):
            # 传了标签却没有一条落地（标签定义非法/集群不属于该业务等），必须让节点失败
            self.log_error(_("绑定集群标签失败: bk_biz_id={}, cluster_ids={}, tags={}").format(bk_biz_id, cluster_ids, tags))
            return False
        self.log_info(_("绑定集群标签完成: cluster_ids={}").format(cluster_ids))
        return True

    def inputs_format(self) -> List[Service.InputItem]:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class BindClusterTagsComponent(Component):
    name = _("绑定集群标签")
    code = "bind_cluster_tags"
    bound_service = BindClusterTagsService
