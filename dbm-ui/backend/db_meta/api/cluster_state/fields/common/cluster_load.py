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
from django.utils.translation import gettext_lazy as _

from backend.db_meta.api.cluster_state.fields.base import StoredStateField
from backend.db_meta.enums import StateValueType


class ClusterLoadField(StoredStateField):
    """
    集群负载情况，取值为 high / low，没有采集到时为空（没有默认值）。
    由负载计算周期任务 sync_cluster_load_state_by_cluster_type 写入：计算结果为高/低负载时写入，
    其余情况清除状态，避免展示过期的负载状态
    """

    key = "load_status"
    name = _("负载情况")
    help_text = _("集群当前的高/低负载判定结果，由负载计算任务动态写入")
    value_type = StateValueType.ENUM.value
    choices = [("low", _("低负载")), ("high", _("高负载"))]
    filterable = True
    # 由后台任务通过 ClusterStateService 写入，不允许前端开关接口手动修改
    writable = False
