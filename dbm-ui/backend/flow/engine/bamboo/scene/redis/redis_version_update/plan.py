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
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from backend.db_package.models.db_version import DBVersion
from backend.flow.utils.redis.redis_context_dataclass import CommonContext
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradeTarget


@dataclass(frozen=True)
class ClusterMeta:
    """Pure DB-loaded cluster metadata snapshot used during upgrade planning and flow building.

    Intentionally excludes plaintext passwords and live DRS attributes (such as `redis_databases`).
    """

    cluster_id: int
    bk_biz_id: int
    bk_cloud_id: int
    cluster_name: str
    immute_domain: str
    cluster_type: str
    major_version: str
    proxy_port: int = 0
    proxy_ips: Tuple[str, ...] = ()
    master_ports: Dict[str, List[int]] = field(default_factory=dict)
    slave_ports: Dict[str, List[int]] = field(default_factory=dict)
    master_ip_to_slave_ip: Dict[str, str] = field(default_factory=dict)
    master_ins_to_slave_ins: Dict[str, str] = field(default_factory=dict)
    master_slave_ins_pairs: Tuple[Dict[str, Dict[str, Any]], ...] = ()
    server_shards: Dict[str, Dict[str, str]] = field(default_factory=dict)

    @property
    def first_master_ip(self) -> str:
        return next(iter(self.master_ports))

    def to_init_payload_dict(self) -> Dict[str, Any]:
        """Minimal metadata for GetRedisActPayloadComponent (no passwords, no topology maps)."""
        return {
            "cluster_id": self.cluster_id,
            "cluster_type": self.cluster_type,
            "bk_biz_id": self.bk_biz_id,
            "bk_cloud_id": self.bk_cloud_id,
            "immute_domain": self.immute_domain,
            "major_version": self.major_version,
        }

    def to_proxy_atom_cluster_info(self) -> Dict[str, Any]:
        """Preloaded cluster_info dict accepted by ClusterProxysUpgradeAtomJob."""
        return {
            "cluster_id": self.cluster_id,
            "bk_biz_id": self.bk_biz_id,
            "bk_cloud_id": self.bk_cloud_id,
            "cluster_type": self.cluster_type,
            "cluster_port": self.proxy_port,
            "proxy_ips": list(self.proxy_ips),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ClusterMeta":
        """Build a ClusterMeta from a plain dict, ignoring sensitive or DRS-only keys."""
        return cls(
            cluster_id=int(data["cluster_id"]),
            bk_biz_id=int(data["bk_biz_id"]),
            bk_cloud_id=int(data.get("bk_cloud_id", 0)),
            cluster_name=str(data.get("cluster_name", "")),
            immute_domain=str(data["immute_domain"]),
            cluster_type=str(data["cluster_type"]),
            major_version=str(data["major_version"]),
            proxy_port=int(data.get("proxy_port", 0) or 0),
            proxy_ips=tuple(data.get("proxy_ips") or ()),
            master_ports={ip: list(ports) for ip, ports in (data.get("master_ports") or {}).items()},
            slave_ports={ip: list(ports) for ip, ports in (data.get("slave_ports") or {}).items()},
            master_ip_to_slave_ip=dict(data.get("master_ip_to_slave_ip") or {}),
            master_ins_to_slave_ins=dict(data.get("master_ins_to_slave_ins") or {}),
            master_slave_ins_pairs=tuple(data.get("master_slave_ins_pairs") or ()),
            server_shards={ip: dict(shards) for ip, shards in (data.get("server_shards") or {}).items()},
        )


@dataclass(frozen=True)
class PrecheckTargetSpec:
    """One (cluster_id, db_version_id, ips) target passed to RedisVersionUpdatePrecheckComponent."""

    cluster_id: int
    db_version_id: int
    ips: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "db_version_id": self.db_version_id,
            "ips": list(self.ips),
        }


@dataclass(frozen=True)
class PrecheckSpec:
    """Serialized input spec for the single summary runtime precheck activity."""

    cluster_ids: Tuple[int, ...] = ()
    proxy_targets: Tuple[PrecheckTargetSpec, ...] = ()
    storage_targets: Tuple[PrecheckTargetSpec, ...] = ()
    databases_check_cluster_ids: Tuple[int, ...] = ()

    def to_kwargs(self) -> Dict[str, Any]:
        return {
            "set_trans_data_dataclass": CommonContext.__name__,
            "cluster_ids": list(self.cluster_ids),
            "proxy_targets": [t.to_dict() for t in self.proxy_targets],
            "storage_targets": [t.to_dict() for t in self.storage_targets],
            "databases_check_cluster_ids": list(self.databases_check_cluster_ids),
        }


@dataclass(frozen=True)
class PairPlan:
    """Validated TendisRedisInstance upgrade unit keyed by physical (master_ip, slave_ip) pair."""

    master_ip: str
    slave_ip: str
    cluster_ids: Tuple[int, ...]
    target_version_id: int
    upgrade_target: RedisUpgradeTarget
    upgrade_master: bool
    master_ports_union: Tuple[int, ...] = ()
    slave_ports_union: Tuple[int, ...] = ()


@dataclass(frozen=True)
class UpgradePlan:
    """Immutable build-time upgrade plan produced with zero external RPCs."""

    clusters: Dict[int, ClusterMeta]
    target_db_versions: Dict[int, DBVersion]
    upgrade_targets: Dict[int, RedisUpgradeTarget]
    proxy_targets: Dict[int, Dict[int, Tuple[str, ...]]]
    backend_cluster_targets: Dict[int, Dict[int, Tuple[str, ...]]]
    instance_pairs: Dict[Tuple[str, str], PairPlan]
    precheck_spec: PrecheckSpec

    def backend_cluster_ids(self) -> List[int]:
        pair_cids = (cid for pair in self.instance_pairs.values() for cid in pair.cluster_ids)
        return list(dict.fromkeys([*self.backend_cluster_targets, *pair_cids]))

    def all_cluster_ids(self) -> List[int]:
        return list(dict.fromkeys([*self.proxy_targets, *self.backend_cluster_ids()]))
