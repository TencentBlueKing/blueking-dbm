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
from dataclasses import asdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta.enums import ClusterType
from backend.db_services.redis.util import is_redis_instance_type, is_tendisssd_instance_type
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.redis.redis_version_update.plan import ClusterMeta
from backend.flow.plugins.components.collections.common.add_alarm_shield import AddAlarmShieldComponent
from backend.flow.plugins.components.collections.common.disable_alarm_shield import DisableAlarmShieldComponent
from backend.flow.plugins.components.collections.redis import redis_version_update_precheck as _precheck_mod
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.get_redis_payload import GetRedisActPayloadComponent
from backend.flow.plugins.components.collections.redis.redis_config import RedisConfigComponent
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.redis_update_version import RedisUpdateVersionComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, CommonContext
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_package_resolver import RedisUpgradeTarget
from backend.flow.utils.redis.redis_util import get_redis_engine_family, version_parse

# 共享唯一实现 (供外部与测试兼容引用)
_parse_positive_int = _precheck_mod.parse_positive_int

# 版本升级期间进程重启/主从切换会产生预期内告警, 屏蔽窗口略宽于单次 act, 结束后再解除.
_VERSION_UPDATE_ALARM_SHIELD_SECONDS = 4 * 3600

# RedisCluster / Predixy* / Tendisplus 走自身 failover 协议或不需要 flush.
# cache 已经改成"空载起进程 + 升级即建同步", 只剩 TendisSSD 仍走"升级后 flush + 全备重建"的老路.
_FLUSH_AFTER_UPGRADE_SUPPORTED_CLUSTER_TYPES = {ClusterType.TwemproxyTendisSSDInstance.value}

# 空载起进程后要等主库把数据整份传回来, 大实例可能远超 actuator 默认的 30 分钟
_SYNC_WAIT_TIMEOUT_SECONDS = 6 * 3600

# 后端在线版本升级显式支持的存储集群架构白名单(与 dbactuator 侧保持对齐).
_SUPPORTED_BACKEND_UPGRADE_CLUSTER_TYPES = {
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TendisRedisInstance.value,
    ClusterType.TwemproxyTendisSSDInstance.value,
    ClusterType.TendisPredixyRedisCluster.value,
    ClusterType.RedisCluster.value,
    ClusterType.TendisPredixyTendisplusCluster.value,
    ClusterType.TendisPredixyTendisplusInstance.value,
}


class MetaUpdateOption:
    """Redis cluster metadata update options"""

    UPDATE_PROXY = "update_proxy"
    UPDATE_STORAGE = "update_storage"
    UPDATE_ALL = "update_all"

    @classmethod
    def get_valid_options(cls) -> List[str]:
        return [cls.UPDATE_PROXY, cls.UPDATE_STORAGE, cls.UPDATE_ALL]


class PackageFileCache:
    """Memoizes GetFileList lookups once per flow build across all clusters/pairs."""

    def __init__(self, file_list_getter: Optional[GetFileList] = None):
        self._file_list_getter = file_list_getter
        self._cache: Dict[Tuple[str, str, Optional[int]], List[str]] = {}

    def _get_or_load(
        self, kind: str, selector: str, upgrade_target: Optional[RedisUpgradeTarget], loader
    ) -> List[str]:
        key = (kind, selector, upgrade_target.db_version_id if upgrade_target else None)
        if key not in self._cache:
            if self._file_list_getter is None:
                self._file_list_getter = GetFileList(db_type=DBType.Redis)
            self._cache[key] = list(loader(self._file_list_getter))
        return list(self._cache[key])

    def backend_files(
        self, target_major_version: str, upgrade_target: Optional[RedisUpgradeTarget] = None
    ) -> List[str]:
        return self._get_or_load(
            "backend",
            target_major_version,
            upgrade_target,
            lambda g: g.redis_cluster_version_update(target_major_version, upgrade_target=upgrade_target),
        )

    def proxy_files(self, cluster_type: str, upgrade_target: Optional[RedisUpgradeTarget] = None) -> List[str]:
        return self._get_or_load(
            "proxy",
            cluster_type,
            upgrade_target,
            lambda g: g.redis_cluster_apply_proxy(cluster_type, upgrade_target=upgrade_target),
        )


def make_act_kwargs(bk_cloud_id: Optional[int] = None) -> ActKwargs:
    """Construct a fresh ActKwargs bound to CommonContext with trans_data merging enabled."""
    kw = ActKwargs()
    kw.set_trans_data_dataclass = CommonContext.__name__
    kw.is_update_trans_data = True
    if bk_cloud_id is not None:
        kw.bk_cloud_id = bk_cloud_id
    return kw


def build_act(
    act_name: str,
    act_component_code: str,
    *,
    bk_cloud_id: Optional[int] = None,
    exec_ip=None,
    cluster: Optional[Dict] = None,
    file_list: Optional[List[str]] = None,
    payload_func: Optional[str] = None,
    extra_kwargs: Optional[Dict] = None,
) -> Dict:
    """Construct a standard Bamboo activity dict backed by ActKwargs."""
    act_kwargs = make_act_kwargs(bk_cloud_id=bk_cloud_id)
    if exec_ip is not None:
        act_kwargs.exec_ip = exec_ip
    if cluster is not None:
        act_kwargs.cluster = cluster
    if file_list is not None:
        act_kwargs.file_list = file_list
    if payload_func is not None:
        act_kwargs.get_redis_payload_func = payload_func
    kwargs = asdict(act_kwargs)
    if extra_kwargs:
        kwargs.update(extra_kwargs)
    return {"act_name": act_name, "act_component_code": act_component_code, "kwargs": kwargs}


def add_built_act(pipeline, act: Optional[Dict]):
    """将 build_*_act 返回的 dict 挂到 pipeline 上 (act 为 None 时忽略)."""
    if act:
        pipeline.add_act(act_name=act["act_name"], act_component_code=act["act_component_code"], kwargs=act["kwargs"])


def add_act(pipeline, act_name: str, act_component_code: str, **kwargs):
    """Shortcut for add_built_act(pipeline, build_act(...))."""
    add_built_act(pipeline, build_act(act_name, act_component_code, **kwargs))


def get_cluster_ids_from_info_item(info_item: Dict) -> List[int]:
    """兼容传入 cluster_id 和 cluster_ids 两种方式."""
    return list(info_item["cluster_ids"]) if info_item.get("cluster_ids") else [info_item["cluster_id"]]


def _apply_empty_start_params(cluster_kwargs: Dict, cluster_type: str):
    """空载起进程: 仅对内存型 cache 生效 (TendisSSD/Tendisplus 不适用)."""
    if is_redis_instance_type(cluster_type):
        cluster_kwargs["discard_local_data_on_restart"] = True
        cluster_kwargs["sync_wait_timeout_seconds"] = _SYNC_WAIT_TIMEOUT_SECONDS


def _apply_upgrade_pkg_params(
    cluster_kwargs: Dict, target_major_version: str, upgrade_target: Optional[RedisUpgradeTarget]
):
    """db_version 走系列(元数据/dbconfig), upgrade_target 钉住用户选中的版本管理V2版本."""
    cluster_kwargs["db_version"] = target_major_version
    if upgrade_target:
        cluster_kwargs["upgrade_target"] = upgrade_target.to_dict()


def _upgrade_owns_replication(cluster_type: str) -> bool:
    """升级原子任务是否自己负责把 old_master 接到 new_master 上 (TendisSSD 仍走 RedisMakeSyncAtomJob)."""
    return not is_tendisssd_instance_type(cluster_type)


def _build_sync_masters(cluster_metas: Sequence[ClusterMeta], ip: str, ports: Sequence[int]) -> Dict[str, str]:
    """构造 port -> "new_master_ip:port": old_master 升级后应该跟随的主库."""
    ins_to_slave_ins: Dict[str, str] = {}
    for cm in cluster_metas:
        ins_to_slave_ins.update(cm.master_ins_to_slave_ins)
    sync_masters = {}
    for port in ports:
        master_ins = f"{ip}{IP_PORT_DIVIDER}{port}"
        new_master = ins_to_slave_ins.get(master_ins)
        if not new_master:
            raise Exception(_("master {} 没有找到对应的 slave 实例, 无法确定升级后应跟随的主库").format(master_ins))
        sync_masters[str(port)] = new_master
    return sync_masters


def _build_conf_redispatch_infos(
    cluster_metas: Sequence[ClusterMeta], ip: str, port_field: str, target_version: str
) -> List[Dict]:
    """构造 actuator 重建配置文件所需的集群维度信息 (不含 databases, 运行期由 trans_data 透传)."""
    infos = []
    for cm in cluster_metas:
        ports = (getattr(cm, port_field) or {}).get(ip, [])
        if ports:
            infos.append(
                {
                    "cluster_id": cm.cluster_id,
                    "immute_domain": cm.immute_domain,
                    "bk_biz_id": cm.bk_biz_id,
                    "cluster_type": cm.cluster_type,
                    "current_version": cm.major_version,
                    "target_version": target_version,
                    "ports": list(ports),
                }
            )
    return infos


def build_storage_upgrade_act(
    *,
    act_name: str,
    cluster_metas: Sequence[ClusterMeta],
    ip: str,
    ports: Sequence[int],
    role: str,
    port_field: str,
    target_major_version: str,
    upgrade_target: Optional[RedisUpgradeTarget],
    include_sync_masters: bool = False,
    include_flush_after_upgrade: bool = False,
    force_sync_wait_timeout: bool = False,
) -> Dict:
    """构造统一的存储层 slave / old_master 在线升级 actuator 活动节点."""
    anchor = cluster_metas[0]
    cluster_type = anchor.cluster_type
    cluster_kw: Dict = {
        "ip": ip,
        "ports": list(ports),
        "role": role,
        "cluster_type": cluster_type,
        "conf_redispatch_infos": _build_conf_redispatch_infos(cluster_metas, ip, port_field, target_major_version),
    }
    if include_flush_after_upgrade:
        cluster_kw["flush_after_upgrade"] = cluster_type in _FLUSH_AFTER_UPGRADE_SUPPORTED_CLUSTER_TYPES
    _apply_upgrade_pkg_params(cluster_kw, target_major_version, upgrade_target)
    if include_sync_masters:
        cluster_kw["sync_masters"] = _build_sync_masters(cluster_metas, ip, ports)
    _apply_empty_start_params(cluster_kw, cluster_type)
    if force_sync_wait_timeout:
        cluster_kw["sync_wait_timeout_seconds"] = _SYNC_WAIT_TIMEOUT_SECONDS
    return build_act(
        act_name=act_name,
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        bk_cloud_id=anchor.bk_cloud_id,
        exec_ip=ip,
        cluster=cluster_kw,
        payload_func=RedisActPayload.redis_cluster_version_update_online_payload.__name__,
    )


def major_version_rank(version: str) -> Tuple[int, int, int]:
    """主版本序: 数字优先, 同数字时 Valkey 高于 Redis."""
    base, sub, err = version_parse(version or "")
    if err:
        base, sub = 0, 0
    return base, sub, 1 if get_redis_engine_family(version) == "valkey" else 0


def is_major_version_ge(candidate: str, current: str) -> bool:
    return major_version_rank(candidate) >= major_version_rank(current)


def get_newest_version(current_version: str, target_versions: Sequence[str]) -> str:
    """从当前版本和本次目标版本中取最大主版本."""
    newest = current_version
    for target_version in target_versions:
        if is_major_version_ge(target_version, newest):
            newest = target_version
    return newest


def build_payload_init_act(cluster_meta: ClusterMeta) -> Dict:
    """构造精简的 payload 初始化节点 (仅含最小元数据, 无明文密码或全量拓扑)."""
    return build_act(
        act_name=_("初始化配置"),
        act_component_code=GetRedisActPayloadComponent.code,
        bk_cloud_id=cluster_meta.bk_cloud_id,
        cluster=cluster_meta.to_init_payload_dict(),
    )


def build_alarm_shield_act(
    bk_cloud_id: int,
    ips: Iterable[str],
    cluster_meta: ClusterMeta,
    fallback_bk_biz_id: Optional[int] = None,
    cluster_ids: Optional[Sequence[int]] = None,
) -> Optional[Dict]:
    """构造屏蔽告警 act dict (同时兼容 ClusterProxysUpgradeAtomJob 的 alarm_shield spec); 无 IP 时返回 None."""
    ip_list = sorted({ip for ip in ips if ip})
    if not ip_list:
        return None
    immute_domain = cluster_meta.immute_domain
    dimensions = [
        {"name": "appid", "values": [cluster_meta.bk_biz_id or fallback_bk_biz_id]},
        {"name": "bk_target_ip", "values": ip_list},
    ]
    if immute_domain and not (cluster_ids and len(cluster_ids) > 1):
        dimensions.insert(1, {"name": "cluster_domain", "values": [immute_domain]})
    return build_act(
        act_name=_("屏蔽集群告警-{}").format(immute_domain or ",".join(ip_list)),
        act_component_code=AddAlarmShieldComponent.code,
        bk_cloud_id=bk_cloud_id,
        extra_kwargs={
            "description": _("Redis版本升级-屏蔽告警-{}").format(immute_domain or ""),
            "dimensions": dimensions,
            "duration_seconds": _VERSION_UPDATE_ALARM_SHIELD_SECONDS,
        },
    )


def build_disable_alarm_shield_act(bk_cloud_id: int, cluster_meta: ClusterMeta) -> Dict:
    """构造解除告警屏蔽 act dict (同时兼容 ClusterProxysUpgradeAtomJob 的 disable_alarm_shield spec)."""
    return build_act(
        act_name=_("解除集群告警屏蔽-{}").format(cluster_meta.immute_domain or ""),
        act_component_code=DisableAlarmShieldComponent.code,
        bk_cloud_id=bk_cloud_id,
    )


def add_host_dbmon_acts(pipeline, bk_cloud_id: int, ips: Iterable[str]):
    """按 IP 并行重装 bkdbmon."""
    acts_list = [
        build_act(
            act_name=_("{}-重装bkdbmon").format(ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            bk_cloud_id=bk_cloud_id,
            exec_ip=ip,
            cluster={"ip": ip, "is_stop": False},
            payload_func=RedisActPayload.bkdbmon_install_list_new.__name__,
        )
        for ip in sorted(set(ips))
    ]
    if acts_list:
        pipeline.add_parallel_acts(acts_list=acts_list)


def add_tail_sub_pipeline(
    root_id: str,
    data: Dict,
    pipeline,
    stages: Sequence[Tuple[bool, Optional[List[Optional[Dict]]]]],
    sub_name: str,
):
    """按 stage=(is_parallel, acts) 顺序把数据更新收尾节点收口到单个子流程中."""
    non_empty = [(is_parallel, [a for a in (acts or []) if a]) for is_parallel, acts in stages]
    non_empty = [(is_parallel, acts) for is_parallel, acts in non_empty if acts]
    if not non_empty:
        return
    tail = SubBuilder(root_id=root_id, data=data)
    for is_parallel, acts in non_empty:
        if is_parallel and len(acts) > 1:
            tail.add_parallel_acts(acts_list=acts)
        else:
            for act in acts:
                add_built_act(tail, act)
    pipeline.add_sub_pipeline(tail.build_sub_process(sub_name))


def build_cluster_major_version_act(cluster_meta: ClusterMeta, cluster_ids: Sequence[int], db_version: str) -> Dict:
    """构造集群 major_version 刷新 act."""
    return build_act(
        act_name=_("刷新集群元数据的版本信息"),
        act_component_code=RedisDBMetaComponent.code,
        cluster={
            "bk_biz_id": cluster_meta.bk_biz_id,
            "bk_cloud_id": cluster_meta.bk_cloud_id,
            "cluster_ids": list(cluster_ids),
            "db_version": db_version,
            "meta_func_name": RedisDBMeta.redis_cluster_version_update.__name__,
        },
    )


def build_dbconfig_version_act(
    target: Union[ClusterMeta, Sequence[ClusterMeta]], target_version: str
) -> Optional[Dict]:
    """构造单集群或 pair 级批量 dbconfig 版本迁移动作; 无版本变化时返回 None."""
    is_single = isinstance(target, ClusterMeta)
    changed = [m for m in ([target] if is_single else target) if m.major_version != target_version]
    if not changed:
        return None
    entries = [
        {
            "bk_biz_id": m.bk_biz_id,
            "cluster_domain": m.immute_domain,
            "current_version": m.major_version,
            "target_version": target_version,
            "cluster_type": m.cluster_type,
        }
        for m in changed
    ]
    if is_single:
        return build_act(
            act_name=_("{}-dbconfig更新版本").format(changed[0].immute_domain),
            act_component_code=RedisConfigComponent.code,
            cluster=entries[0],
            payload_func=RedisActPayload.redis_cluster_version_update_dbconfig.__name__,
        )
    act_name = (
        _("{}-dbconfig更新版本").format(changed[0].immute_domain)
        if len(changed) == 1
        else _("dbconfig批量更新版本({}个集群)").format(len(changed))
    )
    return build_act(
        act_name=act_name,
        act_component_code=RedisConfigComponent.code,
        cluster={"clusters": entries},
        payload_func=RedisActPayload.redis_clusters_version_update_dbconfig.__name__,
    )


def build_redis_instance_role_meta_act(cluster_ids: Sequence[int]) -> Dict:
    """构造 RedisInstance 主从角色元数据翻转 act."""
    return build_act(
        act_name=_("刷新集群元数据的主从信息"),
        act_component_code=RedisDBMetaComponent.code,
        cluster={
            "cluster_ids": list(cluster_ids),
            "meta_func_name": RedisDBMeta.update_meta_for_redis_instance_version_upgrade.__name__,
        },
    )


def build_refresh_version_act(target: Union[ClusterMeta, Sequence[ClusterMeta]], switch: str) -> Optional[Dict]:
    """构造单集群 (cluster_id) 或多集群批量 (cluster_ids) 实例版本元数据刷新 act."""
    valid_options = MetaUpdateOption.get_valid_options()
    if switch not in valid_options:
        raise Exception(_("未知的版本元数据更新对象: {} 可选的值: {}").format(switch, ", ".join(valid_options)))
    if isinstance(target, ClusterMeta):
        cluster_kw = {"cluster_id": target.cluster_id, "bk_biz_id": target.bk_biz_id, switch: True}
    else:
        if not target:
            return None
        cluster_kw = {"cluster_ids": [m.cluster_id for m in target], "bk_biz_id": target[0].bk_biz_id, switch: True}
    return build_act(
        act_name=_("刷新实例元数据版本信息({})").format(switch),
        act_component_code=RedisUpdateVersionComponent.code,
        cluster=cluster_kw,
    )
