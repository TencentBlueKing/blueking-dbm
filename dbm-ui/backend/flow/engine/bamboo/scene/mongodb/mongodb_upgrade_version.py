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
import os
from typing import Dict, List, Optional, Tuple

from django.db.models import Q
from django.utils.translation import gettext as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstancePhase
from backend.db_meta.models import Machine, ProxyInstance, StorageInstance
from backend.db_package.models import Package
from backend.flow.consts import MediumEnum, MongoDBClusterRole
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.mongodb.base_flow import MongoBaseFlow
from backend.flow.engine.bamboo.scene.mongodb.sub_task.send_media import SendMedia
from backend.flow.engine.bamboo.scene.mongodb.sub_task.upgrade_version import MongoUpgradeVersionSubTask
from backend.flow.plugins.components.collections.mongodb.mongo_update_version import MongoUpdateVersionComponent
from backend.flow.utils.mongodb.mongodb_repo import MongoDBCluster, MongoNode, MongoRepository, ReplicaSet
from backend.flow.utils.mongodb.mongodb_util import MongoUtil
from backend.flow.utils.mongodb.version_utils import (
    _resolve_package_full_version,
    compare_mongodb_versions,
    extract_mongodb_version_tuple,
    get_cluster_live_instance_version,
    is_mongodb_major_minor_only,
    lookup_mongodb_package,
    normalize_mongodb_full_version,
    resolve_mongodb_persist_version,
)

logger = logging.getLogger("flow")

_MONGO_CLUSTER_TYPES = (ClusterType.MongoReplicaSet.value, ClusterType.MongoShardedCluster.value)
# MongoDB >= 8.0 要求 glibc >= 2.28，原地升级前校验目标主机操作系统是否为 tlinux4
MONGODB_TLINUX4_OS_NAMES = ("tlinux-4", "tlinux-4.4")
MONGODB_MAJOR_MINOR_UPGRADE_CHAIN = (
    "3.0",
    "3.2",
    "3.4",
    "3.6",
    "4.0",
    "4.2",
    "4.4",
    "5.0",
    "6.0",
    "7.0",
    "8.0",
)
_UPGRADE_CHAIN_INDEX = {v: i for i, v in enumerate(MONGODB_MAJOR_MINOR_UPGRADE_CHAIN)}


class MongoUpgradeVersionFlow(MongoBaseFlow):
    class Serializer(serializers.Serializer):
        class InfoRow(serializers.Serializer):
            cluster_id_list = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False)
            current_version = serializers.CharField()
            dest_version = serializers.CharField()
            strategy = serializers.ChoiceField(choices=["rolling", "full_stop"])
            bk_cloud_id = serializers.IntegerField()

            def validate(self, attrs):
                current_version = attrs["current_version"]
                dest_version = attrs["dest_version"]
                if current_version == dest_version:
                    raise serializers.ValidationError("dest_version can not be equal to current_version")
                current_mm = MongoUpgradeVersionFlow._version_major_minor(current_version)
                dest_mm = MongoUpgradeVersionFlow._version_major_minor(dest_version)
                if current_mm == dest_mm:
                    try:
                        if compare_mongodb_versions(current_version, dest_version) >= 0:
                            raise serializers.ValidationError("dest_version must be higher than current_version")
                    except ValueError as err:
                        raise serializers.ValidationError(str(err)) from err
                return attrs

        uid = serializers.CharField()
        ticket_id = serializers.CharField()
        bk_biz_id = serializers.IntegerField()
        bk_cloud_id = serializers.IntegerField()
        ticket_type = serializers.ChoiceField(choices=["MONGODB_UPGRADE_VERSION"])
        created_by = serializers.CharField()
        infos = InfoRow(many=True, allow_empty=False)

    def __init__(self, root_id: str, data: Optional[Dict]):
        super().__init__(root_id, data)
        self.cluster_infos: List[Dict] = []
        self.global_hops: List[Tuple[str, str]] = []
        self._unique_ticket_nodes: List[MongoNode] = []
        self._validate_and_normalize()

    def _validate_and_normalize(self):
        serializer = self.Serializer(data=self.payload)
        serializer.is_valid(raise_exception=True)
        payload = serializer.validated_data

        cluster_id_list = []
        for row in payload["infos"]:
            cluster_id_list.extend(row["cluster_id_list"])
        self.check_cluster_id_list(cluster_id_list)
        clusters = MongoRepository.fetch_many_cluster_dict(id__in=cluster_id_list)

        for info in payload["infos"]:
            for cluster_id in info["cluster_id_list"]:
                cluster = clusters.get(cluster_id)
                self.check_cluster_valid(cluster, payload)
                effective_current, effective_dest = self._resolve_effective_upgrade_versions(cluster, info)
                current_version_mm = self._version_major_minor(effective_current)
                dest_version_mm = self._version_major_minor(effective_dest)
                hops = self._expand_upgrade_hops(
                    current_version_mm=current_version_mm,
                    dest_version_mm=dest_version_mm,
                    current_full=effective_current,
                    dest_full=effective_dest,
                )
                hop_plans = []
                for from_version_mm, to_version_mm in hops:
                    hop_is_patch = from_version_mm == to_version_mm
                    if hop_is_patch:
                        target_pkg = self._get_target_package_for_dest(effective_dest)
                        hop_current = normalize_mongodb_full_version(effective_current)
                        hop_dest = normalize_mongodb_full_version(effective_dest)
                        persist_dest = effective_dest
                    else:
                        target_pkg = self._get_target_package(to_version_mm)
                        hop_current = from_version_mm
                        hop_dest = to_version_mm
                        persist_dest = to_version_mm
                    hop_plans.append(
                        {
                            "hop_key": (from_version_mm, to_version_mm),
                            "current_version": hop_current,
                            "dest_version": hop_dest,
                            "display_current_version": info["current_version"],
                            "display_dest_version": info["dest_version"],
                            "target_pkg": target_pkg,
                            "pkg_version": target_pkg.version,
                            "persist_version": self._resolve_persist_version(
                                target_pkg=target_pkg, dest_version=persist_dest
                            ),
                            "is_patch_hop": hop_is_patch,
                        }
                    )
                if not hop_plans:
                    raise serializers.ValidationError(_("集群 {} 已达目标版本 {}").format(cluster.name, effective_dest))
                hop_plan_map = {p["hop_key"]: p for p in hop_plans}
                self.cluster_infos.append(
                    {
                        "cluster": cluster,
                        "info": info,
                        "exec_groups": self._build_exec_groups(cluster),
                        "hop_plans": hop_plans,
                        "hop_plan_map": hop_plan_map,
                    }
                )
        if self.cluster_infos:

            def _hop_sequence(item: Dict) -> Tuple[Tuple[str, str], ...]:
                return tuple(p["hop_key"] for p in item["hop_plans"])

            first_seq = _hop_sequence(self.cluster_infos[0])
            for item in self.cluster_infos[1:]:
                if _hop_sequence(item) != first_seq:
                    # 与 global_hops barrier、同机多实例介质替换节奏一致；路径不同会导致 hop 对齐与运维风险。
                    raise serializers.ValidationError(
                        _("同一工单内各集群的 MongoDB 主次版本升级阶梯必须一致，" "以便同机多实例在同一 hop 完成后再进入下一版本。")
                    )
            self.global_hops = list(first_seq)
            seen_nodes = set()
            self._unique_ticket_nodes = []
            for item in self.cluster_infos:
                for node in self._collect_all_nodes(item["exec_groups"]):
                    key = (node.bk_cloud_id, node.ip, node.port)
                    if key not in seen_nodes:
                        seen_nodes.add(key)
                        self._unique_ticket_nodes.append(node)
            if any(
                extract_mongodb_version_tuple(plan["dest_version"])[:2] >= (8, 0)
                for item in self.cluster_infos
                for plan in item["hop_plans"]
            ):
                self._validate_tlinux4_hosts(self._unique_ticket_nodes)
        self._validate_hosts_multi_instance_all_clusters_in_ticket(
            cluster_infos=self.cluster_infos,
            ticket_cluster_ids=set(cluster_id_list),
            bk_biz_id=payload["bk_biz_id"],
        )
        logger.info(
            "MongoUpgradeVersionFlow payload normalized, clusters=%s",
            [i["cluster"].cluster_id for i in self.cluster_infos],
        )

    @staticmethod
    def _validate_tlinux4_hosts(nodes: List[MongoNode]) -> None:
        """MongoDB 8.0 requires glibc >= 2.28; in DBM only tlinux4 hosts are supported."""
        hosts = {(node.bk_cloud_id, node.ip) for node in nodes}
        machines = Machine.objects.filter(
            ip__in=[ip for _, ip in hosts], bk_cloud_id__in=[cloud_id for cloud_id, _ in hosts]
        ).only("ip", "bk_cloud_id", "bk_os_name")
        host_os = {(machine.bk_cloud_id, machine.ip): machine.bk_os_name for machine in machines}
        invalid = [
            "{}(cloud={}, os={})".format(ip, cloud_id, host_os.get((cloud_id, ip)) or "unknown")
            for cloud_id, ip in sorted(hosts)
            if host_os.get((cloud_id, ip)) not in MONGODB_TLINUX4_OS_NAMES
        ]
        if invalid:
            raise serializers.ValidationError(
                _("MongoDB 8.0 仅支持在 tlinux4 主机上原地升级，不兼容主机：{}").format(", ".join(invalid))
            )

    @staticmethod
    def _validate_hosts_multi_instance_all_clusters_in_ticket(
        *,
        cluster_infos: List[Dict],
        ticket_cluster_ids: set,
        bk_biz_id: int,
    ) -> None:
        """
        同一主机若存在多个 MongoDB 实例（多集群混部等），共享 mongod/mongos 介质升级须同窗单覆盖该机所有相关集群。
        """
        nodes = []
        for item in cluster_infos:
            nodes.extend(MongoUpgradeVersionFlow._collect_all_nodes(item["exec_groups"]))
        hosts = {(n.bk_cloud_id, n.ip) for n in nodes}
        for bk_cloud_id, ip in sorted(hosts):
            base_q = dict(
                machine__bk_cloud_id=bk_cloud_id,
                machine__ip=ip,
                bk_biz_id=bk_biz_id,
                cluster_type__in=_MONGO_CLUSTER_TYPES,
                phase=InstancePhase.ONLINE.value,
            )
            storages = StorageInstance.objects.filter(**base_q).prefetch_related("cluster")
            proxies = ProxyInstance.objects.filter(**base_q).prefetch_related("cluster")
            inst_count = storages.count() + proxies.count()
            if inst_count <= 1:
                continue
            cluster_ids_on_host = set()
            for s in storages:
                cluster_ids_on_host.update(c.id for c in s.cluster.all())
            for p in proxies:
                cluster_ids_on_host.update(c.id for c in p.cluster.all())
            missing = cluster_ids_on_host - ticket_cluster_ids
            if missing:
                raise serializers.ValidationError(
                    _(
                        "主机 {ip}（云区域 {bk_cloud_id}）上存在 {n} 个 MongoDB 实例，涉及多个集群；"
                        "升级须在同一工单中一并选择相关集群。当前未包含的集群 id：{missing}；"
                        "本工单已选集群 id：{selected}。"
                    ).format(
                        ip=ip,
                        bk_cloud_id=bk_cloud_id,
                        n=inst_count,
                        missing=sorted(missing),
                        selected=sorted(ticket_cluster_ids),
                    )
                )

    @staticmethod
    def _version_major_minor(version: str) -> str:
        v = version.removeprefix("mongodb-")
        parts = v.split(".", 2)
        return ".".join(parts[:2]) if len(parts) >= 2 else v

    @staticmethod
    def _resolve_effective_upgrade_versions(cluster: MongoDBCluster, info: Dict) -> Tuple[str, str]:
        """Align ticket versions with live cluster metadata for retry / partial multi-hop progress."""
        ticket_current = info["current_version"]
        ticket_dest = info["dest_version"]
        live_version = (
            get_cluster_live_instance_version(cluster) or getattr(cluster, "major_version", None) or ticket_current
        )

        try:
            if compare_mongodb_versions(live_version, ticket_dest) >= 0:
                raise serializers.ValidationError(
                    _("集群 {} 已达目标版本 {}（当前 {}）").format(cluster.name, ticket_dest, live_version)
                )
        except ValueError as err:
            logger.warning(
                "cluster %s skip dest check: live=%s dest=%s: %s",
                cluster.name,
                live_version,
                ticket_dest,
                err,
            )

        effective_current = ticket_current
        try:
            if (
                compare_mongodb_versions(live_version, ticket_current) > 0
                and compare_mongodb_versions(live_version, ticket_dest) < 0
            ):
                effective_current = live_version
        except ValueError as err:
            logger.warning(
                "cluster %s skip live version realignment: live=%s ticket_current=%s dest=%s: %s",
                cluster.name,
                live_version,
                ticket_current,
                ticket_dest,
                err,
            )
        return effective_current, ticket_dest

    @staticmethod
    def _expand_upgrade_hops(
        current_version_mm: str,
        dest_version_mm: str,
        *,
        current_full: str,
        dest_full: str,
    ) -> List[Tuple[str, str]]:
        if current_version_mm not in _UPGRADE_CHAIN_INDEX:
            raise serializers.ValidationError(_("不支持的当前版本：{}").format(current_version_mm))
        if dest_version_mm not in _UPGRADE_CHAIN_INDEX:
            raise serializers.ValidationError(_("不支持的目标版本：{}").format(dest_version_mm))

        if current_version_mm == dest_version_mm:
            try:
                cmp_result = compare_mongodb_versions(current_full, dest_full)
            except ValueError as err:
                raise serializers.ValidationError(str(err)) from err
            if cmp_result >= 0:
                raise serializers.ValidationError(_("目标版本必须高于当前版本：{} -> {}").format(current_full, dest_full))
            return [(current_version_mm, dest_version_mm)]

        current_idx = _UPGRADE_CHAIN_INDEX[current_version_mm]
        dest_idx = _UPGRADE_CHAIN_INDEX[dest_version_mm]
        if dest_idx <= current_idx:
            raise serializers.ValidationError(_("目标版本必须高于当前版本：{} -> {}").format(current_version_mm, dest_version_mm))
        chain = MONGODB_MAJOR_MINOR_UPGRADE_CHAIN[current_idx : dest_idx + 1]
        return [(chain[i], chain[i + 1]) for i in range(len(chain) - 1)]

    @classmethod
    def _get_target_package_for_dest(cls, dest_full: str) -> Package:
        if is_mongodb_major_minor_only(dest_full):
            return cls._get_target_package(cls._version_major_minor(dest_full))

        package = lookup_mongodb_package(dest_full)
        if package:
            return package
        return cls._get_target_package(cls._version_major_minor(dest_full))

    @classmethod
    def _get_target_package(cls, dest_version_mm: str) -> Package:
        candidate_versions = [
            dest_version_mm,
            f"{dest_version_mm}.0",
            f"mongodb-{dest_version_mm}",
            f"mongodb-{dest_version_mm}.0",
        ]
        for version in candidate_versions:
            package = lookup_mongodb_package(version)
            if package:
                return package
        # Fallback: pick latest package whose version starts with major.minor (e.g. 3.6 -> 3.6.0/3.6.18)
        package = (
            Package.objects.filter(
                Q(version__startswith=f"{dest_version_mm}.")
                | Q(version__iexact=dest_version_mm)
                | Q(version__istartswith=f"mongodb-{dest_version_mm}")
                | Q(name__icontains=f"mongodb-{dest_version_mm}")
                | Q(name__icontains=f"mongo-{dest_version_mm}"),
                pkg_type=MediumEnum.MongoDB,
                db_type=DBType.MongoDB,
                enable=True,
            )
            .order_by("-update_at")
            .first()
        )
        if package:
            return package
        raise serializers.ValidationError(_("未找到目标版本 {} 的可用介质包").format(dest_version_mm))

    def _build_exec_groups(self, cluster: MongoDBCluster) -> Dict:
        # backup member must be the first one, then numbered members.
        def rs_members(rs: ReplicaSet) -> List[MongoNode]:
            return [n for n in [rs.get_backup_node(), *rs.get_not_backup_nodes()] if n]

        def rs_group(name: str, rs: ReplicaSet) -> Dict:
            # not_backup 为数据承载成员（其中运行期恰有一个 primary），用于升级阶段2只升 primary。
            return {"name": name, "members": rs_members(rs), "not_backup": list(rs.get_not_backup_nodes())}

        groups = {"replicasets": [], "mongos": []}
        if cluster.cluster_type == ClusterType.MongoReplicaSet:
            groups["replicasets"].append(rs_group(cluster.name, cluster.get_shards()[0]))
        elif cluster.cluster_type == ClusterType.MongoShardedCluster:
            for shard in cluster.get_shards(with_config=True, sort_by_set_name=True):
                groups["replicasets"].append(rs_group(shard.set_name, shard))
            groups["mongos"] = sorted(cluster.get_mongos(), key=lambda n: (n.ip, n.port))
        else:
            raise Exception(_("unsupported cluster type {}".format(cluster.cluster_type)))
        return groups

    def start(self):
        pipeline = Builder(root_id=self.root_id, data=self.payload)
        actuator_workdir = MongoUtil().get_mongodb_os_conf()["file_path"]
        file_set = set()
        host_set = set()
        get_file_list = GetFileList(db_type=DBType.MongoDB)
        for item in self.cluster_infos:
            cluster = item["cluster"]
            for hop_plan in item["hop_plans"]:
                for pkg in get_file_list.mongodb_pkg(db_version=hop_plan["pkg_version"]):
                    for ip in cluster.get_iplist():
                        file_set.add(pkg)
                        host_set.add((cluster.get_bk_cloud_id(), ip))

        if file_set and host_set:
            send_media_act = SendMedia.act(
                act_name=_("MongoDB-升级介质下发"),
                file_list=list(file_set),
                bk_host_list=[{"ip": ip, "bk_cloud_id": bk_cloud_id} for bk_cloud_id, ip in sorted(host_set)],
                file_target_path=actuator_workdir,
            )
            pipeline.add_parallel_acts([send_media_act])
        if self._unique_ticket_nodes:
            pre_upgrade_check_sf = self._build_pre_upgrade_check_sub_flow(file_path=actuator_workdir)
            if pre_upgrade_check_sf:
                pipeline.add_sub_pipeline(pre_upgrade_check_sf)
        for hop in self.global_hops:
            pipeline.add_sub_pipeline(self._build_hop_stage_sub_flow(hop=hop, file_path=actuator_workdir))
        pipeline.run_pipeline()

    @staticmethod
    def _collect_all_nodes(exec_groups: Dict) -> List[MongoNode]:
        nodes = []
        for rs_group in exec_groups["replicasets"]:
            nodes.extend(rs_group["members"])
        nodes.extend(exec_groups.get("mongos", []))
        return nodes

    @staticmethod
    def _one_representative_node_per_host(nodes: List[MongoNode]) -> List[MongoNode]:
        """Each (bk_cloud_id, ip) keeps the instance with the smallest port (stable representative for disk precheck)."""
        groups: Dict[Tuple[int, str], List[MongoNode]] = {}
        for n in nodes:
            key = (n.bk_cloud_id, n.ip)
            groups.setdefault(key, []).append(n)
        reps = [min(members, key=lambda x: x.port) for members in groups.values()]
        return sorted(reps, key=lambda n: (n.bk_cloud_id, n.ip))

    def _build_pre_upgrade_check_sub_flow(self, file_path: str):
        # mongos 不做升级前磁盘检查（无与 mongod 同级的数据目录备份诉求）
        nodes_for_disk = [n for n in self._unique_ticket_nodes if n.role != MongoDBClusterRole.Mongos.value]
        reps = self._one_representative_node_per_host(nodes_for_disk)
        if not reps:
            return None
        sb = SubBuilder(root_id=self.root_id, data=self.payload)
        sb.add_parallel_acts(
            acts_list=[
                MongoUpgradeVersionSubTask.precheck_disk_upgrade_act(
                    file_path=file_path, exec_node=node, act_label=node.ip
                )
                for node in reps
            ]
        )
        return sb.build_sub_process(_("升级前检查"))

    def _build_hop_barrier_stage_sub_flow(self, hop: Tuple[str, str], file_path: str):
        """
        Barrier：各集群先各自 SubBuilder（内并行实例级 precheck），再外层 SubBuilder 并行挂接，
        与原先「全工单节点一层并行」执行语义等价，便于流水线按集群展示阶段检查。
        """
        from_mm, to_mm = hop
        is_last_hop = bool(self.global_hops) and hop == self.global_hops[-1]
        barrier_act_prefix = _("最终检查") if is_last_hop else _("阶段检查")

        cluster_barrier_pipes = []
        for item in self.cluster_infos:
            nodes = self._collect_all_nodes(item["exec_groups"])
            if not nodes:
                continue
            cb_sb = SubBuilder(root_id=self.root_id, data=self.payload)
            barrier_acts = [
                MongoUpgradeVersionSubTask.precheck_upgrade_act(
                    file_path=file_path,
                    exec_node=node,
                    current_version=to_mm,
                    act_prefix=barrier_act_prefix,
                )
                for node in nodes
            ]
            cb_sb.add_parallel_acts(acts_list=barrier_acts)
            cluster_barrier_pipes.append(
                cb_sb.build_sub_process(_("{}-{}").format(barrier_act_prefix, item["cluster"].name))
            )

        if not cluster_barrier_pipes:
            return None

        barrier_sb = SubBuilder(root_id=self.root_id, data=self.payload)
        barrier_sb.add_parallel_sub_pipeline(cluster_barrier_pipes)
        return barrier_sb.build_sub_process(barrier_act_prefix)

    def _build_cluster_sub_flow(
        self,
        cluster: MongoDBCluster,
        exec_groups: Dict,
        file_path: str,
        current_version: str,
        dest_version: str,
        target_pkg: Package,
        sub_process_name: Optional[str] = None,
        *,
        include_backup: bool = True,
    ):
        cluster_sb = SubBuilder(root_id=self.root_id, data=self.payload)

        if self._protocol_upgrade_needed(current_version, dest_version):
            protocol_acts = self._build_upgrade_rs_protocol_acts(exec_groups=exec_groups, file_path=file_path)
            if protocol_acts:
                cluster_sb.add_parallel_acts(acts_list=protocol_acts)

        # --- precheck_upgrade_cluster: all nodes; actuator skips FCV on mongos (buildInfo only) ---
        precheck_nodes = self._collect_all_nodes(exec_groups)
        if precheck_nodes:
            precheck_acts = [
                MongoUpgradeVersionSubTask.precheck_upgrade_act(
                    file_path=file_path, exec_node=node, current_version=current_version
                )
                for node in precheck_nodes
            ]
            cluster_sb.add_parallel_acts(acts_list=precheck_acts)

        # --- upgrade_cluster: parallel replicaset upgrades ---
        # 每个 RS 顺序两阶段，使每个 hop 仅发生一次 stepDown：
        #   阶段1(phase=secondary)：顺序升级全部成员，运行期为 PRIMARY 的节点由 actuator 守卫自动跳过（升 backup/secondary）。
        #   阶段2(phase=primary)：顺序升级数据承载成员，运行期非 PRIMARY 的节点自动跳过，仅旧 primary 真正执行（唯一一次 stepDown）。
        rs_parallel_pipes = []
        for rs_group in exec_groups["replicasets"]:
            rs_sb = SubBuilder(root_id=self.root_id, data=self.payload)
            for node in rs_group["members"]:
                rs_sb.add_sub_pipeline(
                    sub_flow=self._build_member_sub_flow(
                        node=node,
                        file_path=file_path,
                        instance_type="mongod",
                        current_version=current_version,
                        dest_version=dest_version,
                        target_pkg=target_pkg,
                        include_backup=include_backup,
                        upgrade_phase="secondary",
                    )
                )
            for node in rs_group.get("not_backup", []):
                rs_sb.add_sub_pipeline(
                    sub_flow=self._build_member_sub_flow(
                        node=node,
                        file_path=file_path,
                        instance_type="mongod",
                        current_version=current_version,
                        dest_version=dest_version,
                        target_pkg=target_pkg,
                        include_backup=include_backup,
                        upgrade_phase="primary",
                    )
                )
            rs_parallel_pipes.append(rs_sb.build_sub_process(_("replicaset-{}".format(rs_group["name"]))))
        if rs_parallel_pipes:
            cluster_sb.add_parallel_sub_pipeline(rs_parallel_pipes)

        # upgrade mongos after config/shard groups in one enclosed stage.
        mongos_stage = self._build_mongos_stage_sub_flow(
            exec_groups=exec_groups,
            file_path=file_path,
            current_version=current_version,
            dest_version=dest_version,
            target_pkg=target_pkg,
            include_backup=include_backup,
        )
        if mongos_stage:
            cluster_sb.add_sub_pipeline(sub_flow=mongos_stage)

        # --- postcheck_upgrade_cluster: set FCV to dest version ---
        postcheck_act = self._build_postcheck_set_fcv_act(
            exec_groups=exec_groups,
            file_path=file_path,
            current_version=current_version,
            dest_version=dest_version,
        )
        if postcheck_act:
            cluster_sb.add_act(**postcheck_act)
        # 注意：版本元数据回写不在此处，统一挪到 hop barrier 之后（_build_hop_stage_sub_flow），
        # 确保 barrier 验证全部成员就位再持久化，避免 barrier 失败但元数据已被改动。

        process_name = sub_process_name if sub_process_name else _("mongo_upgrade_cluster_{}".format(cluster.name))
        return cluster_sb.build_sub_process(process_name)

    def _build_hop_stage_sub_flow(self, hop: Tuple[str, str], file_path: str):
        """
        单 hop：并行升级本工单内各集群，再执行 barrier 子流程（外层「阶段检查/最终检查」，
        内层按集群 SubBuilder 并行实例级 precheck），确保同机多实例均完成当前 hop 后再进入下一 hop。
        """
        from_mm, to_mm = hop
        hop_sb = SubBuilder(root_id=self.root_id, data=self.payload)
        is_first_hop = bool(self.global_hops) and hop == self.global_hops[0]
        cluster_pipes = []
        for item in self.cluster_infos:
            plan = item["hop_plan_map"][hop]
            cluster_pipes.append(
                self._build_cluster_sub_flow(
                    cluster=item["cluster"],
                    exec_groups=item["exec_groups"],
                    file_path=file_path,
                    current_version=plan["current_version"],
                    dest_version=plan["dest_version"],
                    target_pkg=plan["target_pkg"],
                    sub_process_name=_(
                        "mongo_upgrade_cluster_{}_{}->{}".format(
                            item["cluster"].name, plan["current_version"], plan["dest_version"]
                        )
                    ),
                    include_backup=is_first_hop,
                )
            )
        if cluster_pipes:
            hop_sb.add_parallel_sub_pipeline(cluster_pipes)
        barrier_sf = self._build_hop_barrier_stage_sub_flow(hop=hop, file_path=file_path)
        if barrier_sf:
            hop_sb.add_sub_pipeline(sub_flow=barrier_sf)
        # barrier 通过后再回写版本元数据，避免成员漏升时元数据被提前更新到目标版本。
        persist_acts = [
            self._build_persist_meta_version_act(
                cluster=item["cluster"],
                target_version=self._resolve_persist_version(
                    target_pkg=item["hop_plan_map"][hop]["target_pkg"],
                    dest_version=item["hop_plan_map"][hop]["dest_version"],
                ),
            )
            for item in self.cluster_infos
        ]
        if persist_acts:
            hop_sb.add_parallel_acts(acts_list=persist_acts)
        return hop_sb.build_sub_process(_("mongo_upgrade_hop_{}->{}".format(from_mm, to_mm)))

    def _build_member_sub_flow(
        self,
        node: MongoNode,
        file_path: str,
        instance_type: str,
        current_version: str,
        dest_version: str,
        target_pkg: Package,
        *,
        include_backup: bool = True,
        upgrade_phase: Optional[str] = None,
    ):
        member_sb = SubBuilder(root_id=self.root_id, data=self.payload)
        self._append_node_upgrade_acts(
            sb=member_sb,
            node=node,
            file_path=file_path,
            instance_type=instance_type,
            current_version=current_version,
            dest_version=dest_version,
            target_pkg=target_pkg,
            include_backup=include_backup,
            upgrade_phase=upgrade_phase,
        )
        phase_label = {"secondary": _("升从"), "primary": _("升主")}.get(upgrade_phase, "")
        if phase_label:
            name = _("member-{}-{}:{}").format(phase_label, node.ip, node.port)
        else:
            name = _("member-{}:{}").format(node.ip, node.port)
        return member_sb.build_sub_process(name)

    def _build_mongos_stage_sub_flow(
        self,
        exec_groups: Dict,
        file_path: str,
        current_version: str,
        dest_version: str,
        target_pkg: Package,
        *,
        include_backup: bool = True,
    ):
        mongos = exec_groups.get("mongos", [])
        if not mongos:
            return None

        mongos_sb = SubBuilder(root_id=self.root_id, data=self.payload)
        for node in mongos:
            mongos_sb.add_sub_pipeline(
                sub_flow=self._build_member_sub_flow(
                    node=node,
                    file_path=file_path,
                    instance_type="mongos",
                    current_version=current_version,
                    dest_version=dest_version,
                    target_pkg=target_pkg,
                    include_backup=include_backup,
                )
            )
        return mongos_sb.build_sub_process(_("mongos-stage"))

    @staticmethod
    def _protocol_upgrade_needed(current_version: str, dest_version: str) -> bool:
        """MongoDB 4.0 不再支持 replication protocolVersion 0，3.6->4.0 hop 前需先升到 1。"""
        return (
            MongoUpgradeVersionFlow._version_major_minor(current_version) == "3.6"
            and MongoUpgradeVersionFlow._version_major_minor(dest_version) == "4.0"
        )

    @staticmethod
    def _build_upgrade_rs_protocol_acts(exec_groups: Dict, file_path: str) -> List[Dict]:
        acts = []
        for rs_group in exec_groups.get("replicasets", []):
            members = rs_group.get("members") or []
            if not members:
                continue
            acts.append(
                MongoUpgradeVersionSubTask.upgrade_rs_protocol_act(
                    file_path=file_path,
                    exec_node=members[0],
                    rs_name=rs_group.get("name"),
                )
            )
        return acts

    @staticmethod
    def _build_postcheck_set_fcv_act(exec_groups: Dict, file_path: str, current_version: str, dest_version: str):
        mongos = exec_groups.get("mongos", [])
        if mongos:
            target_node = mongos[0]
            instance_type = "mongos"
        else:
            rs_groups = exec_groups.get("replicasets", [])
            if not rs_groups or not rs_groups[0]["members"]:
                return None
            members = rs_groups[0]["members"]
            # Any replica-set member is fine: dbactuator mongo_set_fcv resolves primary via AuthGetPrimaryInfo for mongod.
            target_node = members[0]
            instance_type = "mongod"
        return MongoUpgradeVersionSubTask.postcheck_set_fcv_act(
            file_path=file_path,
            exec_node=target_node,
            instance_type=instance_type,
            current_version=current_version,
            dest_version=dest_version,
        )

    @staticmethod
    def _resolve_persist_version(target_pkg: Optional[Package], dest_version: str) -> str:
        try:
            return resolve_mongodb_persist_version(dest_version, package=target_pkg)
        except ValueError as err:
            logger.warning(
                "failed to resolve persist version for dest [%s] pkg [%s]: %s",
                dest_version,
                getattr(target_pkg, "version", None),
                err,
            )
            if target_pkg is not None:
                try:
                    return _resolve_package_full_version(target_pkg)
                except ValueError:
                    pass
                pkg_version = getattr(target_pkg, "version", None)
                # Do not synthesize M.m.0 from V2 series-only Package.version
                if pkg_version and not is_mongodb_major_minor_only(pkg_version):
                    return normalize_mongodb_full_version(pkg_version)
            raise serializers.ValidationError(_("无法解析目标版本 {} 的持久化版本").format(dest_version)) from err

    @staticmethod
    def _build_persist_meta_version_act(cluster: MongoDBCluster, target_version: str) -> Dict:
        return {
            "act_name": _("MongoDB-回写版本元数据-{}".format(cluster.name)),
            "act_component_code": MongoUpdateVersionComponent.code,
            "kwargs": {
                "cluster": {
                    "cluster_id_list": [cluster.cluster_id],
                    "bk_biz_id": cluster.bk_biz_id,
                    "target_version": target_version,
                }
            },
        }

    @staticmethod
    def _append_node_upgrade_acts(
        sb: SubBuilder,
        node: MongoNode,
        file_path: str,
        instance_type: str,
        current_version: str,
        dest_version: str,
        target_pkg: Package,
        *,
        include_backup: bool = True,
        upgrade_phase: Optional[str] = None,
    ):
        # upgrade_phase 透传给所有原子步骤：shield_dbmon 在 mongod 在线时判定并持久化跳过决策，
        # 其余步骤据该决策 no-op；upgrade_phase 为空（如 mongos）时不启用守卫。
        # 注意：meta status 变更不走 upgrade_phase 守卫；若原子 stop/start 被 no-op，status 仍会先 UPGRADING 再 RUNNING。
        instance_kind = "proxy" if instance_type == MongoDBClusterRole.Mongos.value else "storage"
        sb.add_act(
            **MongoUpgradeVersionSubTask.shield_dbmon_act(
                file_path=file_path,
                exec_node=node,
                upgrade_phase=upgrade_phase,
                dest_version=dest_version,
                instance_type=instance_type,
            )
        )
        sb.add_act(**MongoUpgradeVersionSubTask.mark_upgrading_act(exec_node=node, instance_kind=instance_kind))
        sb.add_act(
            **MongoUpgradeVersionSubTask.stop_act(
                file_path=file_path, exec_node=node, upgrade_phase=upgrade_phase, dest_version=dest_version
            )
        )
        if include_backup:
            sb.add_act(
                **MongoUpgradeVersionSubTask.backup_data_act(
                    file_path=file_path,
                    exec_node=node,
                    old_full_version=normalize_mongodb_full_version(current_version),
                    upgrade_phase=upgrade_phase,
                    dest_version=dest_version,
                )
            )
        sb.add_act(
            **MongoUpgradeVersionSubTask.upgrade_binary_act(
                file_path=file_path,
                exec_node=node,
                current_version=current_version,
                dest_version=dest_version,
                instance_type=instance_type,
                pkg=os.path.basename(target_pkg.path),
                pkg_md5=target_pkg.md5,
                upgrade_phase=upgrade_phase,
            )
        )
        sb.add_act(
            **MongoUpgradeVersionSubTask.start_act(
                file_path=file_path, exec_node=node, upgrade_phase=upgrade_phase, dest_version=dest_version
            )
        )
        sb.add_act(**MongoUpgradeVersionSubTask.mark_running_act(exec_node=node, instance_kind=instance_kind))
        sb.add_act(
            **MongoUpgradeVersionSubTask.unblock_dbmon_act(
                file_path=file_path, exec_node=node, upgrade_phase=upgrade_phase, dest_version=dest_version
            )
        )
        sb.add_act(
            **MongoUpgradeVersionSubTask.service_check_act(
                file_path=file_path, exec_node=node, upgrade_phase=upgrade_phase, dest_version=dest_version
            )
        )
