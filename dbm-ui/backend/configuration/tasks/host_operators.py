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

import logging
from itertools import islice
from typing import Iterable, Optional

from blueapps.core.celery.celery import app

from backend.components import CCApi
from backend.configuration.constants import PLAT_BIZ_ID
from backend.configuration.models import DBAdministrator
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Machine
from backend.exceptions import ApiError

logger = logging.getLogger("root")
HOST_BATCH_SIZE = 500


def _update_operators(host_admins: Iterable[tuple[int, list[str]]], current_hosts: Optional[dict] = None):
    """只写主备负责人，不修改监控状态和 dbm_meta。"""
    iterator = iter(host_admins)
    last_error = None
    while batch := list(islice(iterator, HOST_BATCH_SIZE)):
        updates = []
        for host_id, users in batch:
            properties = {"operator": users[0], "bk_bak_operator": users[1] if len(users) > 1 else users[0]}
            if current_hosts is not None and all(current_hosts[host_id].get(k) == v for k, v in properties.items()):
                continue
            updates.append({"bk_host_id": host_id, "properties": properties})
        if not updates:
            continue
        try:
            CCApi.batch_update_host({"update": updates}, use_admin=True)
        except ApiError as exc:
            # 单批失败不阻断后续批次，最后由调用任务决定是否重试。
            logger.exception("同步 CMDB 主备负责人失败，bk_host_ids=%s", [item["bk_host_id"] for item in updates])
            last_error = exc
    if last_error:
        raise last_error


@app.task(autoretry_for=(ApiError,), retry_backoff=30, max_retries=3)
def sync_host_operators(bk_biz_id: int, db_type: str):
    """DBA 变更后按业务和组件同步，重试时重新获取配置和主机归属。"""
    users = DBAdministrator.get_host_admins(bk_biz_id, db_type)
    cluster_types = ClusterType.db_type_to_cluster_types(db_type)
    if not users or not cluster_types:
        return

    machines = Machine.objects.filter(cluster_type__in=cluster_types)
    if bk_biz_id == PLAT_BIZ_ID:
        # 业务配置为空列表时也继承平台 DBA。
        overrides = DBAdministrator.objects.filter(db_type=db_type).exclude(users=[]).values("bk_biz_id")
        machines = machines.exclude(bk_biz_id__in=overrides)
    else:
        machines = machines.filter(bk_biz_id=bk_biz_id)
    host_ids = machines.values_list("bk_host_id", flat=True).iterator(chunk_size=HOST_BATCH_SIZE)
    _update_operators((host_id, users) for host_id in host_ids)


def reconcile_host_operators(machines: dict[int, Machine], host_infos: list[dict]):
    """复用全量同步查到的 CMDB 属性，按各主机所属业务、组件批量校正负责人。"""
    current_hosts = {host["bk_host_id"]: host for host in host_infos if host["bk_host_id"] in machines}
    if not current_hosts:
        return
    db_types = {
        cluster_type: db_type
        for db_type, cluster_types in ClusterType.db_type_cluster_types_map().items()
        for cluster_type in cluster_types
    }
    targets = {
        host_id: (machines[host_id].bk_biz_id, db_types[machines[host_id].cluster_type])
        for host_id in current_hosts
        if machines[host_id].bk_biz_id != PLAT_BIZ_ID and machines[host_id].cluster_type in db_types
    }
    if not targets:
        return

    # 只使用实际配置，避免把未配置 DBA 的主机批量改成默认账号 admin。
    biz_ids = {biz_id for biz_id, _ in targets.values()}
    target_types = {db_type for _, db_type in targets.values()}
    admins = {
        (biz_id, db_type): users
        for biz_id, db_type, users in DBAdministrator.objects.filter(
            bk_biz_id__in=biz_ids | {PLAT_BIZ_ID}, db_type__in=target_types
        ).values_list("bk_biz_id", "db_type", "users")
    }
    host_admins = []
    for host_id, (biz_id, db_type) in targets.items():
        users = admins.get((biz_id, db_type)) or admins.get((PLAT_BIZ_ID, db_type))
        if users:
            host_admins.append((host_id, users))
    _update_operators(host_admins, current_hosts)
