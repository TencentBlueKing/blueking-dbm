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
from typing import Dict, Iterable, List, Optional

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

from backend.components import DRSApi
from backend.db_meta.enums import InstanceStatus
from backend.db_meta.models import Cluster, ProxyInstance, StorageInstance
from backend.db_services.redis.util import is_predixy_proxy_type, is_twemproxy_proxy_type
from backend.flow.consts import DEFAULT_REDIS_DBNUM, DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_proxy_util import (
    parse_online_predixy_version,
    parse_online_redis_version,
    parse_online_twemproxy_version,
)

logger = logging.getLogger("flow")

DEFAULT_UPDATE_VERSION_DRS_CHUNK_SIZE = 30
DEFAULT_UPDATE_VERSION_DRS_TIMEOUT = 15
DEFAULT_UPDATE_VERSION_DRS_RETRY_TIMES = 1
DEFAULT_UPDATE_VERSION_PASSWORD_BATCH_SIZE = 200


def _chunks(items: List[str], size: int) -> Iterable[List[str]]:
    step = max(int(size or DEFAULT_UPDATE_VERSION_DRS_CHUNK_SIZE), 1)
    for start in range(0, len(items), step):
        yield items[start : start + step]


class RedisUpdateVersionService(BaseService):
    """
    更新 instance version :
    {
        "cluster_ids": [1111, 2222],  # 批量模式 (与 cluster_id / domain_name 兼容)
        "cluster_id": 1111,           # 或者传: domain_name
        "bk_biz_id": 0,
        "update_all": True,
        "update_proxy": True,
        "update_storage": False,
    }
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        update_args = kwargs["cluster"]

        clusters = self._load_clusters(update_args)
        do_proxy = bool(update_args.get("update_proxy", False) or update_args.get("update_all", False))
        do_storage = bool(update_args.get("update_storage", False) or update_args.get("update_all", False))

        clusters_needing_pwd = [
            c for c in clusters if do_storage or (do_proxy and is_predixy_proxy_type(c.cluster_type))
        ]
        password_cache: Dict[int, Dict] = (
            PayloadHandler.redis_batch_get_cluster_passwords(
                clusters_needing_pwd, chunk_size=DEFAULT_UPDATE_VERSION_PASSWORD_BATCH_SIZE
            )
            if clusters_needing_pwd
            else {}
        )

        proxies_to_update: List[ProxyInstance] = []
        storages_to_update: List[StorageInstance] = []
        for cluster in clusters:
            passwd_ret = password_cache.get(cluster.id) or {}
            if do_proxy:
                proxies_to_update.extend(self._collect_proxy_version_updates(cluster, passwd_ret))
            if do_storage:
                storages_to_update.extend(self._collect_storage_version_updates(cluster, passwd_ret))

        if proxies_to_update:
            ProxyInstance.objects.bulk_update(proxies_to_update, ["version"])
        if storages_to_update:
            StorageInstance.objects.bulk_update(storages_to_update, ["version"])

        domains = ",".join(c.immute_domain for c in clusters)
        self.log_info(
            "cluster [{}] all instance version updated successfully (proxies={}, storages={})".format(
                domains, len(proxies_to_update), len(storages_to_update)
            )
        )
        return True

    @staticmethod
    def _load_clusters(update_args: Dict) -> List[Cluster]:
        qs = Cluster.objects.prefetch_related(
            "proxyinstance_set__machine",
            "storageinstance_set__machine",
        )
        bk_biz_id = update_args.get("bk_biz_id")
        if update_args.get("cluster_ids"):
            cluster_ids = [int(cid) for cid in update_args["cluster_ids"]]
            filters = {"id__in": cluster_ids}
            if bk_biz_id is not None:
                filters["bk_biz_id"] = bk_biz_id
            clusters = list(qs.filter(**filters))
            found_ids = {c.id for c in clusters}
            missing = sorted(set(cluster_ids) - found_ids)
            if missing:
                raise Cluster.DoesNotExist(_("集群 {} 不存在").format(missing))
            by_id = {c.id: c for c in clusters}
            return [by_id[cid] for cid in cluster_ids if cid in by_id]
        if update_args.get("cluster_id", None) is not None:
            return [qs.get(bk_biz_id=bk_biz_id, id=update_args["cluster_id"])]
        # 新集群部署时, 还没有 ClusterID
        return [qs.get(bk_biz_id=bk_biz_id, immute_domain=update_args["domain_name"])]

    def _collect_proxy_version_updates(
        self, cluster: Cluster, passwd_ret: Optional[Dict] = None
    ) -> List[ProxyInstance]:
        running_proxies = [p for p in cluster.proxyinstance_set.all() if p.status == InstanceStatus.RUNNING]
        if not running_proxies:
            return []

        if is_predixy_proxy_type(cluster.cluster_type):
            if passwd_ret is None:
                passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster.id)
            proxy_pwd = passwd_ret.get("redis_proxy_password", "")
            addr_to_proxy = {f"{p.machine.ip}:{p.port}": p for p in running_proxies}
            results = self._probe_chunked(
                rpc_fn=DRSApi.redis_rpc,
                addresses=list(addr_to_proxy.keys()),
                command="info Proxy",
                password=proxy_pwd,
                bk_cloud_id=cluster.bk_cloud_id,
                domain=cluster.immute_domain,
            )
            for addr, proxy in addr_to_proxy.items():
                proxy.version = parse_online_predixy_version(results.get(addr, ""))
        elif is_twemproxy_proxy_type(cluster.cluster_type):
            addr_to_proxy = {
                f"{p.machine.ip}:{p.port + DEFAULT_TWEMPROXY_ADMIN_PORT_EXTRA}": p for p in running_proxies
            }
            results = self._probe_chunked(
                rpc_fn=DRSApi.twemproxy_rpc,
                addresses=list(addr_to_proxy.keys()),
                command="stats",
                password="",
                bk_cloud_id=cluster.bk_cloud_id,
                domain=cluster.immute_domain,
            )
            for addr, proxy in addr_to_proxy.items():
                proxy.version = parse_online_twemproxy_version(results.get(addr, ""))
        else:
            return []

        self.log_info("cluster [{}] proxy version updated successfully:".format(cluster.immute_domain))
        return running_proxies

    def _collect_storage_version_updates(
        self, cluster: Cluster, passwd_ret: Optional[Dict] = None
    ) -> List[StorageInstance]:
        running_storages = [s for s in cluster.storageinstance_set.all() if s.status == InstanceStatus.RUNNING]
        if not running_storages:
            return []

        if passwd_ret is None:
            passwd_ret = PayloadHandler.redis_get_password_by_cluster_id(cluster.id)
        redis_pwd = passwd_ret.get("redis_password", "")
        addr_to_storage = {f"{s.machine.ip}:{s.port}": s for s in running_storages}
        results = self._probe_chunked(
            rpc_fn=DRSApi.redis_rpc,
            addresses=list(addr_to_storage.keys()),
            command="INFO SERVER",
            password=redis_pwd,
            bk_cloud_id=cluster.bk_cloud_id,
            domain=cluster.immute_domain,
        )
        for addr, storage in addr_to_storage.items():
            storage.version = parse_online_redis_version(results.get(addr, ""))

        self.log_info("cluster [{}] storage version updated successfully:".format(cluster.immute_domain))
        return running_storages

    @staticmethod
    def _probe_chunked(
        rpc_fn,
        addresses: List[str],
        command: str,
        password: str,
        bk_cloud_id: int,
        domain: str,
    ) -> Dict[str, str]:
        results: Dict[str, str] = {}
        for chunk in _chunks(addresses, DEFAULT_UPDATE_VERSION_DRS_CHUNK_SIZE):
            resp = rpc_fn(
                {
                    "addresses": chunk,
                    "db_num": DEFAULT_REDIS_DBNUM,
                    "password": password,
                    "command": command,
                    "bk_cloud_id": bk_cloud_id,
                },
                timeout=DEFAULT_UPDATE_VERSION_DRS_TIMEOUT,
                retry_times=DEFAULT_UPDATE_VERSION_DRS_RETRY_TIMES,
            )
            for item in resp or []:
                addr = item.get("address")
                if not addr:
                    continue
                if item.get("error_msg"):
                    raise Exception(_("集群 {} 实例 {} 查询版本失败: {}").format(domain, addr, item["error_msg"]))
                results[addr] = item.get("result") or ""
        return results

    def update_proxy_instance(self, cluster: Cluster, passwd_ret: Optional[Dict] = None):
        proxies = self._collect_proxy_version_updates(cluster, passwd_ret=passwd_ret)
        if proxies:
            ProxyInstance.objects.bulk_update(proxies, ["version"])

    def update_storage_instance(self, cluster: Cluster, passwd_ret: Optional[Dict] = None):
        storages = self._collect_storage_version_updates(cluster, passwd_ret=passwd_ret)
        if storages:
            StorageInstance.objects.bulk_update(storages, ["version"])

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class RedisUpdateVersionComponent(Component):
    name = __name__
    code = "redis_update_version"
    bound_service = RedisUpdateVersionService
