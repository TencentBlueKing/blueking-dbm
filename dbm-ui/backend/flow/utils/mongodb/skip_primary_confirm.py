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

from backend.ticket.constants import TicketType

# 只允许这五类单据按单跳过「primary切换-人工确认」。
# mongod_replace / migrate_mongod_replace 还被故障自愈等流程共用，其它单据即使带上该字段也不跳过。
SKIP_PRIMARY_CONFIRM_TICKET_TYPES = {
    TicketType.MONGODB_SCALE_UPDOWN.value,
    TicketType.MONGODB_REPLICASET_CUTOFF.value,
    TicketType.MONGODB_SHARD_CUTOFF.value,
    TicketType.MONGODB_REPLICASET_MIGRATE.value,
    TicketType.MONGODB_SHARD_MIGRATE.value,
}


def should_skip_primary_confirm(ticket_data: Optional[dict]) -> bool:
    """显式 True 且单据类型在允许列表内时，才跳过 Primary 切换前的暂停。"""

    if not ticket_data:
        return False
    if ticket_data.get("ticket_type") not in SKIP_PRIMARY_CONFIRM_TICKET_TYPES:
        return False
    return ticket_data.get("skip_primary_confirm") is True
