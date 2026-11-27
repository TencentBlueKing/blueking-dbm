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
from typing import Dict, List

from django.core.cache import cache


def get_clone_data_list(details: Dict) -> List[Dict]:
    """
    获取权限克隆实际要执行的数据，与 MySQLClientCloneRulesFlowBuilder.patch_ticket_detail 保持一致：
    - clone_uid：前置检查后缓存的数据（正常提单流程）
    - clone_plugin_infos：插件直接传入的克隆信息
    鉴权/提单校验必须以这份数据为准，不能读请求里的 clone_data_list（可伪造、也可不传）
    """
    details = details or {}
    clone_uid = details.get("clone_uid")
    if clone_uid:
        return cache.get(clone_uid) or []

    clone_plugin_infos = details.get("clone_plugin_infos")
    return clone_plugin_infos if isinstance(clone_plugin_infos, list) else []


def get_clone_addresses(clone_data_list: List[Dict]) -> List[str]:
    """克隆数据涉及的实例地址（source + target），target 兼容字符串与列表两种形态"""
    addresses = []
    for clone_data in clone_data_list:
        for key in ("source", "target"):
            value = clone_data.get(key)
            addresses.extend(value if isinstance(value, list) else [value])

    # 去重并保持顺序
    return list(dict.fromkeys([address for address in addresses if address]))
