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
from collections import defaultdict
from dataclasses import replace
from typing import Dict, List, Optional, Set, Tuple

from django.utils.translation import gettext as _

from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import ClusterType, InstanceRole, InstanceStatus
from backend.db_meta.enums.comm import RedisVerUpdateNodeType
from backend.db_meta.models import Cluster, NosqlStorageSetDtl, StorageInstance, StorageInstanceTuple
from backend.db_package.models.db_version import DBVersion
from backend.db_services.redis.redis_modules.models.redis_module_support import ClusterRedisModuleAssociate
from backend.db_services.redis.util import (
    is_predixy_standalone_type,
    is_redis_cluster_protocal,
    is_tendisssd_instance_type,
    is_twemproxy_proxy_type,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.common import (
    _SUPPORTED_BACKEND_UPGRADE_CLUSTER_TYPES,
    get_cluster_ids_from_info_item,
)
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import (
    ClusterMeta,
    PairPlan,
    PrecheckSpec,
    PrecheckTargetSpec,
    UpgradePlan,
)
from backend.flow.utils.redis.redis_package_resolver import (
    RedisUpgradeTarget,
    RedisUpgradeTargetError,
    resolve_ticket_upgrade_targets,
    validate_proxy_upgrade,
    validate_storage_upgrade,
)
from backend.flow.utils.redis.redis_version_upgrade_validate import register_pair_entry, validate_pair_buckets


def validate_master_upgrade_supported(cluster_type: str, immute_domain: str):
    """master 升级支持 RedisCluster failover 或 Twemproxy/Predixy 主从版的代理后端切换.

    (TendisRedisInstance 主从版走 instance_pair_buckets, 不经过这里.)
    """
    if not (
        is_redis_cluster_protocal(cluster_type)
        or is_twemproxy_proxy_type(cluster_type)
        or is_predixy_standalone_type(cluster_type)
    ):
        raise Exception(_("集群 {} 架构 {} 没有 master 在线版本升级的实现, 请只提交 slave").format(immute_domain, cluster_type))


def validate_master_slave_pairing(
    immute_domain: str,
    master_ip: str,
    ips: Set[str],
    master_ip_to_slave_ip: Dict[str, str],
):
    """非 TendisRedisInstance Backend: master 升级必须与对应 slave 同批提交, 不允许只升 master."""
    slave_ip = master_ip_to_slave_ip.get(master_ip)
    if not slave_ip:
        raise Exception(_("集群 {} Master {} 没有找到对应的 Slave").format(immute_domain, master_ip))
    if slave_ip not in ips:
        raise Exception(
            _("集群 {} 的 Master {} 升级必须同时将对应 Slave {} 加入升级列表, 当前 ips={}").format(
                immute_domain, master_ip, slave_ip, sorted(ips)
            )
        )


class RedisVersionUpdatePlanner:
    """Zero-RPC build-time planner: batched ORM preload + static validation -> UpgradePlan."""

    def __init__(self, data: Optional[Dict]):
        self.data = data or {}
        self._cluster_objs: Dict[int, Cluster] = {}
        self._cluster_metas: Dict[int, ClusterMeta] = {}
        self._cluster_masters: Dict[int, List[StorageInstance]] = {}
        self._tuples_by_ejector: Dict[int, List[StorageInstanceTuple]] = defaultdict(list)

        self.target_db_versions: Dict[int, DBVersion] = {}
        self.upgrade_targets: Dict[int, RedisUpgradeTarget] = {}

        self.proxy_buckets: Dict[int, Dict[int, Set[str]]] = defaultdict(lambda: defaultdict(set))
        self.backend_buckets: Dict[int, Dict[int, Set[str]]] = defaultdict(lambda: defaultdict(set))
        self.instance_pair_buckets: Dict[Tuple[str, str], Dict] = {}
        self.instance_ip_index: Dict[str, Dict] = {}
        self.instance_cluster_meta: Dict[int, Dict] = {}

    def build(self) -> UpgradePlan:
        infos = self.data.get("infos") or []
        self._validate_info_items_structure(infos)

        all_cluster_ids = self._collect_input_cluster_ids(infos)
        if all_cluster_ids:
            self._preload_clusters_and_topology(all_cluster_ids)

        try:
            self.target_db_versions = resolve_ticket_upgrade_targets(infos)
        except RedisUpgradeTargetError as e:
            raise Exception(_("目标版本解析失败: {}").format(e))

        self.upgrade_targets = {
            db_version_id: RedisUpgradeTarget.from_db_version(db_version)
            for db_version_id, db_version in self.target_db_versions.items()
        }

        for input_item in infos:
            self._index_info_item(input_item)

        self._validate_proxy_buckets_static()
        self._validate_backend_has_no_modules()
        self._validate_backend_buckets_static()
        pair_plans = self._validate_and_build_instance_pairs_static()
        self._preload_tendisssd_server_shards()

        return self._assemble_plan(pair_plans)

    @staticmethod
    def _validate_info_items_structure(infos: List[Dict]):
        for input_item in infos:
            cluster_ids = get_cluster_ids_from_info_item(input_item)
            node_type = input_item.get("node_type")
            if node_type not in (RedisVerUpdateNodeType.Proxy.value, RedisVerUpdateNodeType.Backend.value):
                raise Exception(
                    _("未知的结点类型: '{}' 必须是 '{}' 或 '{}'").format(
                        node_type, RedisVerUpdateNodeType.Proxy.value, RedisVerUpdateNodeType.Backend.value
                    )
                )
            if not input_item.get("target_versions"):
                raise Exception(_("redis集群 {} 目标版本为空?").format(cluster_ids))

    @staticmethod
    def _collect_input_cluster_ids(infos: List[Dict]) -> List[int]:
        ids: List[int] = []
        seen: Set[int] = set()
        for input_item in infos:
            for raw_cid in get_cluster_ids_from_info_item(input_item):
                cid = int(raw_cid)
                if cid not in seen:
                    seen.add(cid)
                    ids.append(cid)
        return ids

    def _preload_clusters_and_topology(self, cluster_ids: List[int]):
        """Bulk-load Cluster, ProxyInstance+Machine, StorageInstance+Machine, and StorageInstanceTuple."""
        clusters_qs = Cluster.objects.filter(id__in=cluster_ids).prefetch_related(
            "proxyinstance_set__machine",
            "storageinstance_set__machine",
        )
        self._cluster_objs = {c.id: c for c in clusters_qs}
        for cid in cluster_ids:
            if cid not in self._cluster_objs:
                raise Exception(_("redis集群 {} 不存在").format(cid))

        master_storage_ids: List[int] = []
        proxies_by_cluster: Dict[int, list] = {}
        for cid in cluster_ids:
            cluster = self._cluster_objs[cid]
            proxies = list(cluster.proxyinstance_set.all())
            storages = list(cluster.storageinstance_set.all())
            proxies_by_cluster[cid] = proxies

            not_running_proxies = [p for p in proxies if p.status != InstanceStatus.RUNNING]
            if not_running_proxies:
                raise Exception(
                    _("redis集群 {} 存在 {} 个状态非 running 的 proxy").format(cluster.immute_domain, len(not_running_proxies))
                )

            not_running_storages = [s for s in storages if s.status != InstanceStatus.RUNNING]
            if not_running_storages:
                raise Exception(
                    _("redis集群 {} 存在 {} 个状态非 running 的 redis").format(cluster.immute_domain, len(not_running_storages))
                )

            masters = [s for s in storages if s.instance_role == InstanceRole.REDIS_MASTER.value]
            if not masters:
                raise Exception(_("redis集群 {} 没有master??").format(cluster.immute_domain))
            self._cluster_masters[cid] = masters
            master_storage_ids.extend(m.id for m in masters)

        if master_storage_ids:
            for tup in StorageInstanceTuple.objects.filter(ejector_id__in=master_storage_ids).select_related(
                "receiver__machine"
            ):
                self._tuples_by_ejector[tup.ejector_id].append(tup)

        for cid in cluster_ids:
            cluster = self._cluster_objs[cid]
            proxies = proxies_by_cluster[cid]
            masters = self._cluster_masters[cid]
            self._cluster_metas[cid] = self._build_cluster_meta(cluster, proxies, masters)

    def _build_cluster_meta(self, cluster: Cluster, proxies: list, masters: List[StorageInstance]) -> ClusterMeta:
        master_ports: Dict[str, List[int]] = defaultdict(list)
        slave_ports: Dict[str, List[int]] = defaultdict(list)
        master_ip_to_slave_ip: Dict[str, str] = {}
        slave_ip_to_master_ip: Dict[str, str] = {}
        master_ins_to_slave_ins: Dict[str, str] = {}
        master_slave_ins_pairs: List[Dict] = []

        for master_obj in masters:
            master_ip = master_obj.machine.ip
            master_port = master_obj.port
            master_ports[master_ip].append(master_port)

            ejector_tuples = self._tuples_by_ejector.get(master_obj.id) or []
            if not ejector_tuples:
                raise Exception(
                    _("redis集群{} master {} 没有 slave").format(
                        cluster.immute_domain,
                        f"{master_ip}{IP_PORT_DIVIDER}{master_port}",
                    )
                )

            slave_obj = ejector_tuples[0].receiver
            slave_ip = slave_obj.machine.ip
            slave_port = slave_obj.port
            for extra_tup in ejector_tuples[1:]:
                if extra_tup.receiver.machine.ip != slave_ip:
                    raise Exception(
                        "unsupport mutil slave with cluster {} 4:{}".format(cluster.immute_domain, master_ip)
                    )

            existing_slave = master_ip_to_slave_ip.get(master_ip)
            if existing_slave and existing_slave != slave_ip:
                raise Exception("unsupport mutil slave with cluster {} 4:{}".format(cluster.immute_domain, master_ip))
            master_ip_to_slave_ip[master_ip] = slave_ip

            existing_master = slave_ip_to_master_ip.get(slave_ip)
            if existing_master and existing_master != master_ip:
                raise Exception("unsupport mutil master for cluster {}:{}".format(cluster.immute_domain, slave_ip))
            slave_ip_to_master_ip[slave_ip] = master_ip

            slave_ports[slave_ip].append(slave_port)
            master_ins_to_slave_ins[
                f"{master_ip}{IP_PORT_DIVIDER}{master_port}"
            ] = f"{slave_ip}{IP_PORT_DIVIDER}{slave_port}"
            master_slave_ins_pairs.append(
                {
                    "master": {"ip": master_ip, "port": master_port},
                    "slave": {"ip": slave_ip, "port": slave_port},
                }
            )

        proxy_port = proxies[0].port if proxies else 0
        proxy_ips = tuple(sorted({p.machine.ip for p in proxies}))
        return ClusterMeta(
            cluster_id=cluster.id,
            bk_biz_id=cluster.bk_biz_id,
            bk_cloud_id=cluster.bk_cloud_id,
            cluster_name=cluster.name,
            immute_domain=cluster.immute_domain,
            cluster_type=cluster.cluster_type,
            major_version=cluster.major_version,
            proxy_port=proxy_port,
            proxy_ips=proxy_ips,
            master_ports=dict(master_ports),
            slave_ports=dict(slave_ports),
            master_ip_to_slave_ip=master_ip_to_slave_ip,
            master_ins_to_slave_ins=master_ins_to_slave_ins,
            master_slave_ins_pairs=tuple(master_slave_ins_pairs),
        )

    def _version_names(self, db_version_ids) -> List[str]:
        return sorted(self.upgrade_targets[i].version_name for i in db_version_ids)

    def _index_info_item(self, input_item: Dict):
        cluster_ids = get_cluster_ids_from_info_item(input_item)
        node_type = input_item.get("node_type")
        for raw_cid in cluster_ids:
            cid = int(raw_cid)
            cluster = self._cluster_objs[cid]
            if node_type == RedisVerUpdateNodeType.Backend.value and (
                cluster.cluster_type == ClusterType.TendisRedisInstance
            ):
                self._index_instance_backend_entry(cluster, input_item)
                continue
            target_map = (
                self.proxy_buckets[cid]
                if node_type == RedisVerUpdateNodeType.Proxy.value
                else self.backend_buckets[cid]
            )
            for target in input_item["target_versions"]:
                target_map[target["db_version_id"]].add(target["ip"])

    def _index_instance_backend_entry(self, cluster: Cluster, input_item: Dict):
        versions_in_item = {t["db_version_id"] for t in input_item["target_versions"]}
        if len(versions_in_item) > 1:
            raise Exception(
                _("集群 {} 的 target_versions 里包含多个目标版本 {}, 主从版升级不支持此组合").format(
                    cluster.immute_domain, self._version_names(versions_in_item)
                )
            )
        target_version = next(iter(versions_in_item))
        ips_in_item = {t["ip"] for t in input_item["target_versions"]}
        meta = self._cluster_metas[cluster.id]
        master_ip = meta.first_master_ip
        slave_ip = meta.master_ip_to_slave_ip[master_ip]
        register_pair_entry(
            cluster=cluster,
            target_version=target_version,
            ips_in_item=ips_in_item,
            pair_buckets=self.instance_pair_buckets,
            ip_index=self.instance_ip_index,
            cluster_meta=self.instance_cluster_meta,
            master_slave_ips=(master_ip, slave_ip),
        )

    def _backend_cluster_ids(self) -> List[int]:
        ids: List[int] = list(self.backend_buckets.keys())
        seen = set(ids)
        for bucket in self.instance_pair_buckets.values():
            for cid in bucket["cluster_ids"]:
                cid = int(cid)
                if cid not in seen:
                    seen.add(cid)
                    ids.append(cid)
        return ids

    def _validate_proxy_buckets_static(self):
        """Static proxy pkg_type validation (live no-op check deferred to summary runtime precheck)."""
        for cid, target_pairs in self.proxy_buckets.items():
            cluster = self._cluster_objs[cid]
            for db_version_id in target_pairs:
                validate_proxy_upgrade(
                    self.target_db_versions[db_version_id],
                    cluster.cluster_type,
                    cluster.immute_domain,
                    ip_versions={},
                )

    def _validate_backend_has_no_modules(self):
        cluster_ids = self._backend_cluster_ids()
        if not cluster_ids:
            return
        module_map = {
            row["cluster_id"]: row["module_names"] or []
            for row in ClusterRedisModuleAssociate.objects.filter(cluster_id__in=cluster_ids).values(
                "cluster_id", "module_names"
            )
        }
        for cid in cluster_ids:
            module_names = [name for name in module_map.get(cid, []) if name]
            if not module_names:
                continue
            cluster = self._cluster_objs[cid]
            raise Exception(
                _("集群 {} 已安装 redis module {}, 不允许进行 Backend 在线版本升级").format(
                    cluster.immute_domain, sorted(module_names)
                )
            )

    def _validate_backend_buckets_static(self):
        """Static non-TendisRedisInstance backend checks (architecture, pkg_type, pairing)."""
        for cid, target_pairs in self.backend_buckets.items():
            cluster = self._cluster_objs[cid]
            if len(target_pairs) > 1:
                raise Exception(
                    _("集群 {} Backend 不允许在同一单据中升级到多个目标版本: {}").format(
                        cluster.immute_domain, self._version_names(target_pairs.keys())
                    )
                )
            meta = self._cluster_metas[cid]
            for db_version_id, ips in target_pairs.items():
                if cluster.cluster_type not in _SUPPORTED_BACKEND_UPGRADE_CLUSTER_TYPES:
                    raise Exception(_("集群 {} 架构 {} 暂不支持在线版本升级").format(cluster.immute_domain, cluster.cluster_type))
                validate_storage_upgrade(
                    self.target_db_versions[db_version_id],
                    cluster.cluster_type,
                    cluster.immute_domain,
                    ip_versions={},
                )
                for ip in ips:
                    if ip in meta.master_ports:
                        validate_master_upgrade_supported(cluster.cluster_type, cluster.immute_domain)
                        validate_master_slave_pairing(cluster.immute_domain, ip, ips, meta.master_ip_to_slave_ip)
                    elif ip not in meta.slave_ports:
                        raise Exception(_("集群 {} IP {} 既不是master也不是slave").format(cluster.immute_domain, ip))

    def _validate_and_build_instance_pairs_static(self) -> Dict[Tuple[str, str], PairPlan]:
        """TendisRedisInstance rules 1-4 + host port completeness via a single bulk StorageInstance query."""
        if not self.instance_pair_buckets:
            return {}

        pair_ips = sorted({ip for pair_key in self.instance_pair_buckets for ip in pair_key})
        host_ports: Dict[str, Set[int]] = defaultdict(set)
        host_role_clusters: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
        for ip, port, role, cid in StorageInstance.objects.filter(machine__ip__in=pair_ips).values_list(
            "machine__ip", "port", "instance_role", "cluster__id"
        ):
            host_ports[ip].add(port)
            if cid is not None:
                host_role_clusters[(ip, role)].add(cid)

        validate_pair_buckets(
            pair_buckets=self.instance_pair_buckets,
            ip_index=self.instance_ip_index,
            cluster_meta=self.instance_cluster_meta,
            db_versions=self.target_db_versions,
            host_role_clusters=host_role_clusters,
            check_online_versions=False,
        )

        pair_plans: Dict[Tuple[str, str], PairPlan] = {}
        for pair_key, bucket in self.instance_pair_buckets.items():
            master_ip, slave_ip = pair_key
            cluster_ids = tuple(int(cid) for cid in bucket["cluster_ids"])
            master_ports_union: List[int] = []
            slave_ports_union: List[int] = []
            for cid in cluster_ids:
                cm = self._cluster_metas[cid]
                if master_ip not in cm.master_ports or slave_ip not in cm.slave_ports:
                    raise Exception(
                        _("集群 {} 的主从拓扑 {} 与 pair ({}/{}) 不一致").format(
                            cm.immute_domain, cm.master_ip_to_slave_ip, master_ip, slave_ip
                        )
                    )
                master_ports_union.extend(cm.master_ports[master_ip])
                slave_ports_union.extend(cm.slave_ports[slave_ip])

            actual_master_ports = host_ports.get(master_ip, set())
            if actual_master_ports != set(master_ports_union):
                raise Exception(
                    _("master_ip {} 上实际端口 {} 与请求升级端口集合 {} 不一致, 可能存在未加入升级的兄弟集群, 请检查 precheck").format(
                        master_ip, sorted(actual_master_ports), sorted(master_ports_union)
                    )
                )
            actual_slave_ports = host_ports.get(slave_ip, set())
            if actual_slave_ports != set(slave_ports_union):
                raise Exception(
                    _("slave_ip {} 上实际端口 {} 与请求升级端口集合 {} 不一致, 可能存在未加入升级的兄弟集群, 请检查 precheck").format(
                        slave_ip, sorted(actual_slave_ports), sorted(slave_ports_union)
                    )
                )

            target_version_id = bucket["target_version"]
            pair_plans[pair_key] = PairPlan(
                master_ip=master_ip,
                slave_ip=slave_ip,
                cluster_ids=cluster_ids,
                target_version_id=target_version_id,
                upgrade_target=self.upgrade_targets[target_version_id],
                upgrade_master=bool(bucket["upgrade_master"]),
                master_ports_union=tuple(master_ports_union),
                slave_ports_union=tuple(slave_ports_union),
            )
        return pair_plans

    def _preload_tendisssd_server_shards(self):
        """Bulk-load NosqlStorageSetDtl for TwemproxyTendisSSDInstance clusters needing makesync."""
        ssd_cluster_ids = [
            cid for cid in self.backend_buckets if is_tendisssd_instance_type(self._cluster_metas[cid].cluster_type)
        ]
        if not ssd_cluster_ids:
            return

        dtl_by_cluster: Dict[int, Dict[str, str]] = defaultdict(dict)
        for row in NosqlStorageSetDtl.objects.filter(cluster_id__in=ssd_cluster_ids).select_related(
            "instance__machine"
        ):
            ipport = f"{row.instance.machine.ip}{IP_PORT_DIVIDER}{row.instance.port}"
            dtl_by_cluster[row.cluster_id][ipport] = row.seg_range

        for cid in ssd_cluster_ids:
            ipport_to_segment = dtl_by_cluster.get(cid, {})
            shards: Dict[str, Dict[str, str]] = defaultdict(dict)
            for master_obj in self._cluster_masters.get(cid, ()):
                ejector_tuples = self._tuples_by_ejector.get(master_obj.id) or []
                if not ejector_tuples:
                    continue
                master_ipport = f"{master_obj.machine.ip}{IP_PORT_DIVIDER}{master_obj.port}"
                seg_range = ipport_to_segment.get(master_ipport, "switched-0")
                shards[master_obj.machine.ip][master_ipport] = seg_range
                for tup in ejector_tuples:
                    slave_obj = tup.receiver
                    slave_ipport = f"{slave_obj.machine.ip}{IP_PORT_DIVIDER}{slave_obj.port}"
                    shards[slave_obj.machine.ip][slave_ipport] = seg_range
            self._cluster_metas[cid] = replace(self._cluster_metas[cid], server_shards=dict(shards))

    def _assemble_plan(self, pair_plans: Dict[Tuple[str, str], PairPlan]) -> UpgradePlan:
        proxy_targets: Dict[int, Dict[int, Tuple[str, ...]]] = {
            cid: {vid: tuple(sorted(ips)) for vid, ips in target_pairs.items()}
            for cid, target_pairs in self.proxy_buckets.items()
        }
        backend_cluster_targets: Dict[int, Dict[int, Tuple[str, ...]]] = {
            cid: {vid: tuple(sorted(ips)) for vid, ips in target_pairs.items()}
            for cid, target_pairs in self.backend_buckets.items()
        }

        precheck_cluster_ids: List[int] = []
        seen_cids: Set[int] = set()
        for cid in list(proxy_targets.keys()) + list(backend_cluster_targets.keys()):
            if cid not in seen_cids:
                seen_cids.add(cid)
                precheck_cluster_ids.append(cid)
        for pair in pair_plans.values():
            for cid in pair.cluster_ids:
                if cid not in seen_cids:
                    seen_cids.add(cid)
                    precheck_cluster_ids.append(cid)

        proxy_precheck_targets: List[PrecheckTargetSpec] = [
            PrecheckTargetSpec(cluster_id=cid, db_version_id=vid, ips=ips)
            for cid, target_pairs in proxy_targets.items()
            for vid, ips in target_pairs.items()
        ]
        storage_precheck_targets: List[PrecheckTargetSpec] = [
            PrecheckTargetSpec(cluster_id=cid, db_version_id=vid, ips=ips)
            for cid, target_pairs in backend_cluster_targets.items()
            for vid, ips in target_pairs.items()
        ]
        databases_check_cluster_ids: List[int] = []
        for pair in pair_plans.values():
            target_ips = (pair.master_ip, pair.slave_ip) if pair.upgrade_master else (pair.slave_ip,)
            for cid in pair.cluster_ids:
                storage_precheck_targets.append(
                    PrecheckTargetSpec(
                        cluster_id=cid,
                        db_version_id=pair.target_version_id,
                        ips=target_ips,
                    )
                )
                databases_check_cluster_ids.append(cid)

        precheck_spec = PrecheckSpec(
            cluster_ids=tuple(precheck_cluster_ids),
            proxy_targets=tuple(proxy_precheck_targets),
            storage_targets=tuple(storage_precheck_targets),
            databases_check_cluster_ids=tuple(databases_check_cluster_ids),
        )
        return UpgradePlan(
            clusters=dict(self._cluster_metas),
            target_db_versions=dict(self.target_db_versions),
            upgrade_targets=dict(self.upgrade_targets),
            proxy_targets=proxy_targets,
            backend_cluster_targets=backend_cluster_targets,
            instance_pairs=pair_plans,
            precheck_spec=precheck_spec,
        )


def build_upgrade_plan(data: Optional[Dict]) -> UpgradePlan:
    """Build a validated, immutable UpgradePlan from ticket data with zero external RPCs."""
    return RedisVersionUpdatePlanner(data).build()
