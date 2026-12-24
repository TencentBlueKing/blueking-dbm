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
from backend.db_meta.api.cluster_state.fields.common import ClusterLoadField
from backend.db_meta.api.cluster_state.registry import register_state_schema
from backend.db_meta.api.cluster_state.schemas.common import CommonClusterStateSchema
from backend.db_meta.enums import ClusterType

REDIS_CLUSTER_TYPES = [cluster_type.value for cluster_type in ClusterType.redis_cluster_types()]


@register_state_schema(cluster_types=REDIS_CLUSTER_TYPES)
class RedisClusterStateSchema(CommonClusterStateSchema):
    """Redis 系列集群状态"""

    load_status = ClusterLoadField()
