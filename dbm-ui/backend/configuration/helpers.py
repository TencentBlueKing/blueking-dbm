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
from typing import Optional

from backend.configuration.constants import SystemSettingsEnum
from backend.configuration.models import SystemSettings

DEFAULT_CHECKSUM_V2_SCOPES = {
    "biz_ids": [],
    "cluster_ids": [],
    "immutable_domains": [],
}


def _to_str_set(values) -> set:
    if not values:
        return set()
    return {str(v) for v in values}


def mysql_checksum_serial(
    bk_biz_id: Optional[int] = None,
    cluster_id: Optional[int] = None,
    immute_domain: Optional[str] = None,
) -> str:
    """
    返回 MySQL 数据校验版本: checksum-rs / checksum-go。
    匹配优先级: 集群(id / domain) 命中 > 业务命中 > 默认 checksum-go。
    配置项: SystemSettings.MYSQL_CHECKSUM_V2_SCOPES
        {"biz_ids": [], "cluster_ids": [], "immutable_domains": []}
    """
    scopes = (
        SystemSettings.get_setting_value(
            key=SystemSettingsEnum.MYSQL_CHECKSUM_RS_SCOPES.value,
            default=DEFAULT_CHECKSUM_V2_SCOPES,
        )
        or {}
    )
    if not isinstance(scopes, dict):
        return "checksum-go"

    if cluster_id is not None and str(cluster_id) in _to_str_set(scopes.get("cluster_ids")):
        return "checksum-rs"
    if immute_domain and immute_domain in _to_str_set(scopes.get("immutable_domains")):
        return "checksum-rs"
    if bk_biz_id is not None and str(bk_biz_id) in _to_str_set(scopes.get("biz_ids")):
        return "checksum-rs"
    return "checksum-go"
