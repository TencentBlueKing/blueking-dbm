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
from typing import Any, Dict, List, Mapping

from django.db.models import QuerySet
from django.utils.translation import gettext as _

from backend.db_meta.api.cluster_state.fields.base import RESERVED_FIELD_KEYS
from backend.db_meta.api.cluster_state.service import ClusterStateService, split_lookup
from backend.db_meta.exceptions import ClusterStateException
from backend.db_meta.models import Cluster
from backend.exceptions import ValidationError

STATE_FILTER_PREFIX = "state__"


def collect_state_filters(params: Mapping[str, Any]) -> Dict[str, str]:
    """从请求参数中收集 state__ 开头的过滤参数"""
    return {key: params[key] for key in params if key.startswith(STATE_FILTER_PREFIX)}


def parse_state_lookups(state_filters: Dict[str, str]) -> Dict[str, List[str]]:
    """
    列表接口的 state__* 参数转为 ClusterStateService.filter_cluster_ids 的 lookup：
    state__{key}=a,b -> {"{key}": ["a", "b"]}，state__{key}__gte=80 -> {"{key}__gte": ["80"]}；
    取值按逗号拆分，校验与归一化由状态框架完成
    """
    return {
        param[len(STATE_FILTER_PREFIX) :]: [item.strip() for item in str(raw).split(",") if item.strip()]
        for param, raw in state_filters.items()
    }


def filter_by_states(
    queryset: QuerySet[Cluster], cluster_types: List[str], state_filters: Dict[str, str]
) -> QuerySet[Cluster]:
    """
    在 queryset 范围内按 state__* 参数过滤集群，多个参数之间 AND，校验失败转为 ValidationError。
    会把 queryset 范围内的集群 ID 读到内存，应在其他过滤条件之后调用
    """
    if not state_filters:
        return queryset
    lookups = parse_state_lookups(state_filters)
    # 字段名不会与参数名重名（Schema 定义时已校验），这里出现的是非法参数，避免被当作 batch_get 的参数
    reserved = sorted({split_lookup(lookup)[0] for lookup in lookups} & RESERVED_FIELD_KEYS)
    if reserved:
        raise ValidationError(_("状态过滤参数不合法: 不存在状态字段 {}").format(reserved))
    try:
        cluster_ids = ClusterStateService.filter_cluster_ids(queryset, cluster_types=cluster_types, **lookups)
    except ClusterStateException as err:
        raise ValidationError(_("状态过滤参数不合法: {}").format(err.message))
    return queryset.filter(id__in=cluster_ids)
