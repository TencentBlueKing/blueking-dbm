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
import logging.config
from copy import deepcopy
from dataclasses import asdict
from typing import Dict

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType, InstanceRole
from backend.db_meta.models import AppCache
from backend.db_services.redis.util import is_redis_cluster_protocal
from backend.flow.consts import SyncType
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.redis_trans_files import RedisBackupFileTransComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs

logger = logging.getLogger("flow")


def _need_clean_before_replicate(act_kwargs: ActKwargs) -> bool:
    """是否需要在建立主从关系前先对 slave 清档

    tendisplus 标准版(TendisPredixyTendisplusInstance) 为 standalone 模式(cluster-enabled=no),
    新实例安装后以 master 角色启动, 安装监控(bk-dbmon)后心跳任务会立即向其写入心跳 key,
    或复用机残留旧数据; 而 standalone TendisPlus 执行 SLAVEOF 要求所有 RocksDB store 为空,
    否则返回 `ERR:4,msg:store not empty`。
    因此该架构下所有走 RedisMakeSyncAtomJob 的单据(整机替换、重建从库、自愈、扩缩容、迁移等)
    建立主从前均需下发 is_clean=True 先清档(actuator 侧已有 dbsize>20 保护且已停 dbmon)。
    其余架构保持原行为, 不下发 is_clean。
    """
    return act_kwargs.cluster.get("cluster_type") == ClusterType.TendisPredixyTendisplusInstance.value


def RedisMakeSyncAtomJob(root_id, ticket_data, sub_kwargs: ActKwargs, params: Dict) -> SubBuilder:
    """### SubBuilder: Redis建Sync关系
    #### 支持多种同步关系建立 包含 MMS,MS,SMS
    params (Dict): {
        "sync_type": (ms,mms,sms)
        "origin_1": "x.12.1.2",   # old_master
        "origin_2": "x.12.1.2", # old_slave
        "sync_dst1":"1.1.1.x",    # new_master
        "sync_dst2":"2.2.x.1",    # new_slave
        "ins_link":[{"origin_1":"port","origin_2":"port","sync_dst1":"port","sync_dst2":"port"}],
        "server_shards":{},
        "cache_backup_mode":"",
        # 可选：单机多实例、多集群场景下，按集群拆分的 params 列表
        # 每一项结构同 params，额外包含 cluster_id / immute_domain
        "sync_params_split": [
            {
                "cluster_id": 1,
                "immute_domain": "xxx.example.com",
                "sync_type": ...,
                "origin_1": ..., "origin_2": ..., "sync_dst1": ..., "sync_dst2": ...,
                "ins_link": [...],
                ...
            },
            ...
        ],
    }
    """
    act_kwargs = deepcopy(sub_kwargs)
    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    ins_sync_type = params["sync_type"]
    app = AppCache.get_app_attr(act_kwargs.cluster["bk_biz_id"], "db_app_abbr")
    app_name = AppCache.get_app_attr(act_kwargs.cluster["bk_biz_id"], "bk_biz_name")

    # 单机多实例、多集群场景下按集群拆分执行；未传时走原路径，向后兼容
    sync_params_split = params.get("sync_params_split") or [params]

    # 下发介质包
    exec_ip = [params["origin_1"], params["sync_dst1"]]
    if ins_sync_type in [SyncType.SYNC_MMS, SyncType.SYNC_SMS] and not is_redis_cluster_protocal(
        act_kwargs.cluster["cluster_type"]
    ):
        exec_ip.append(params["sync_dst2"])
    act_kwargs.exec_ip = exec_ip
    act_kwargs.file_list = GetFileList(db_type=DBType.Redis).redis_actuator()
    sub_pipeline.add_act(
        act_name=_("下发介质包-{}").format(exec_ip),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 停dbmon
    exec_ip = [params["sync_dst1"]]
    if ins_sync_type in [SyncType.SYNC_MMS, SyncType.SYNC_SMS]:
        exec_ip.append(params["sync_dst2"])
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["servers"] = [
        {
            "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
            "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
            "server_ports": [],
            "server_shards": {},
            "cluster_domain": act_kwargs.cluster["immute_domain"],
        }
    ]
    act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
    sub_pipeline.add_act(
        act_name=_("卸载dbmon-{}").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 建立Sync关系 按集群维度分别执行，避免单机多实例、多集群场景下密码错误
    # 下游 RedisCacheMakeSyncAtomJob / RedisSSDMakeSyncAtomJob / RedisClusterMakeSyncAtomJob
    # 内部对 sync_type、ins_link、origin_1/2、sync_dst1/2 等字段均为硬取，缺失会直接 KeyError。
    # 在循环入口对每个 split_params 做一次统一 fallback：未显式指定时继承顶层 params 的值，
    # 让未来新增调用方只需关心"差异字段"（如 cluster_id、immute_domain、ins_link），
    # 避免忘记塞公共字段时炸在下游、难定位。
    _fallback_keys = (
        "sync_type",
        "ins_link",
        "origin_1",
        "origin_2",
        "sync_dst1",
        "sync_dst2",
        "server_shards",
        "cache_backup_mode",
    )
    # tendisplus标准版: 建立主从关系前需要先清档, 通过 is_clean 下发给 actuator
    need_clean = _need_clean_before_replicate(act_kwargs)
    for split_params in sync_params_split:
        for _k in _fallback_keys:
            if _k not in split_params and _k in params:
                split_params[_k] = params[_k]
        split_params.setdefault("is_clean", need_clean)
        # sync_type 是下游必需字段，仍做一次显式校验，及早暴露问题
        if "sync_type" not in split_params:
            raise Exception(
                "sync_params_split element missing 'sync_type', cluster_id={}, immute_domain={}".format(
                    split_params.get("cluster_id"), split_params.get("immute_domain")
                )
            )

        # 每个集群使用独立的 act_kwargs 副本，确保 immute_domain/cluster_id 独立生效
        group_kwargs = deepcopy(act_kwargs)
        if split_params.get("immute_domain"):
            group_kwargs.cluster["immute_domain"] = split_params["immute_domain"]
            group_kwargs.cluster["domain_name"] = split_params["immute_domain"]
        if split_params.get("cluster_id"):
            group_kwargs.cluster["cluster_id"] = split_params["cluster_id"]

        # 建立Sync关系
        if group_kwargs.cluster["cluster_type"] in [
            ClusterType.TendisTwemproxyRedisInstance,
            ClusterType.TendisRedisInstance,
            # tendisplus 主从版(predixy)同样基于slaveof建立同步关系，与cache一致
            ClusterType.TendisPredixyTendisplusInstance,
        ]:
            RedisCacheMakeSyncAtomJob(sub_pipeline=sub_pipeline, act_kwargs=group_kwargs, params=split_params)
        elif group_kwargs.cluster["cluster_type"] == ClusterType.TwemproxyTendisSSDInstance:
            # 备份这里act需要的是string, cluster里的参数会覆盖掉playload里的。所以这里需要转一下
            group_kwargs.cluster["bk_biz_id"] = str(group_kwargs.cluster["bk_biz_id"])
            RedisSSDMakeSyncAtomJob(
                root_id, ticket_data, sub_pipeline=sub_pipeline, act_kwargs=group_kwargs, params=split_params
            )
            group_kwargs.cluster["bk_biz_id"] = int(group_kwargs.cluster["bk_biz_id"])
        elif is_redis_cluster_protocal(group_kwargs.cluster["cluster_type"]):
            RedisClusterMakeSyncAtomJob(sub_pipeline=sub_pipeline, sub_kwargs=group_kwargs, params=split_params)
        else:
            raise Exception("unsupport cluster type 4 make sync {}".format(split_params.get("cluster_type")))

    # 拉起dbmon（dbmon 自身不依赖实例密码，作为公共步骤一次性执行即可）
    exec_ip, server_ports = [params["sync_dst1"]], []
    for sync_link in params["ins_link"]:
        server_ports.append(int(sync_link["sync_dst1"]))
    act_kwargs.exec_ip = exec_ip
    act_kwargs.cluster["servers"] = [
        {
            "app": app,
            "app_name": app_name,
            "bk_biz_id": str(act_kwargs.cluster["bk_biz_id"]),
            "bk_cloud_id": int(act_kwargs.cluster["bk_cloud_id"]),
            "meta_role": InstanceRole.REDIS_SLAVE.value,  # 可能是master/slave 角色
            "server_ip": params["sync_dst1"],
            "server_ports": server_ports,
            "server_shards": params.get("server_shards", {}),
            "cache_backup_mode": params.get("cache_backup_mode", ""),
            "cluster_name": act_kwargs.cluster["cluster_name"],
            "cluster_type": act_kwargs.cluster["cluster_type"],
            "cluster_domain": act_kwargs.cluster["immute_domain"],
        }
    ]

    if ins_sync_type in [SyncType.SYNC_MMS, SyncType.SYNC_SMS]:
        act_kwargs.cluster["servers"][0]["meta_role"] = InstanceRole.REDIS_MASTER.value
    act_kwargs.get_redis_payload_func = RedisActPayload.bkdbmon_install.__name__
    sub_pipeline.add_act(
        act_name=_("拉起dbmon-{}").format(exec_ip),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 通常是slave 角色
    if ins_sync_type in [SyncType.SYNC_MMS, SyncType.SYNC_SMS]:
        exec_ip, server_ports = [params["sync_dst2"]], []
        act_kwargs.exec_ip = exec_ip
        for sync_link in params["ins_link"]:
            server_ports.append(int(sync_link["sync_dst2"]))
        act_kwargs.cluster["servers"][0]["meta_role"] = InstanceRole.REDIS_SLAVE.value
        act_kwargs.cluster["servers"][0]["server_ip"] = params["sync_dst2"]
        act_kwargs.cluster["servers"][0]["server_ports"] = server_ports
        sub_pipeline.add_act(
            act_name=_("拉起dbmon-{}").format(exec_ip),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    return sub_pipeline.build_sub_process(sub_name=_("Redis-{}-创建同步关系原子任务").format(exec_ip))


def RedisCacheMakeSyncAtomJob(sub_pipeline: SubBuilder, act_kwargs: ActKwargs, params: Dict) -> SubBuilder:
    """
    ## 支持直接 内核层解决数据传输 方式做数据同步
    """
    # 建立主从关系
    act_kwargs.cluster["ms_link"] = []
    data_to = params["sync_dst1"]
    data_from = "origin_1"  # 重建热备
    is_clean = bool(params.get("is_clean", False))
    if params["sync_type"] == SyncType.SYNC_SMS.value:
        data_from = "origin_2"  # 替换Master
    for sync_direct in params["ins_link"]:
        act_kwargs.cluster["ms_link"].append(
            {
                "master_ip": params[data_from],
                "master_port": sync_direct[data_from],
                "slave_ip": data_to,
                "slave_port": sync_direct["sync_dst1"],
                "is_clean": is_clean,
            }
        )
    act_kwargs.exec_ip = data_to
    act_kwargs.get_redis_payload_func = RedisActPayload.get_redis_batch_replicate.__name__
    sub_pipeline.add_act(
        act_name=_("建立主从关系-{}".format(data_to)),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    if params["sync_type"] in [SyncType.SYNC_MMS, SyncType.SYNC_SMS]:
        act_kwargs.cluster["ms_link"] = []
        data_to = params["sync_dst2"]
        for sync_direct in params["ins_link"]:
            act_kwargs.cluster["ms_link"].append(
                {
                    "master_ip": params["sync_dst1"],
                    "master_port": sync_direct["sync_dst1"],
                    "slave_ip": data_to,
                    "slave_port": sync_direct["sync_dst2"],
                    "is_clean": is_clean,
                }
            )
        act_kwargs.exec_ip = data_to
        act_kwargs.get_redis_payload_func = RedisActPayload.get_redis_batch_replicate.__name__
        sub_pipeline.add_act(
            act_name=_("建立主从关系-{}".format(data_to)),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )
    return sub_pipeline


def RedisSSDMakeSyncAtomJob(
    root_id, ticket_data, sub_pipeline: SubBuilder, act_kwargs: ActKwargs, params: Dict
) -> SubBuilder:
    """
    ## 支持需要使用 全备数据+增量数据的方式做同步
    SubBuilder: RedisSSD建Sync关系
    dbs/bk-dbactuator-redis/blob/master/example/redis_backup.example.md
    dbs/bk-dbactuator-redis/blob/master/example/tendisssd_dr_restore.examle.md

    M->S
    M->M2->S2 (M2,S2:实际上没有主从关系,最后需要写入主从关系)
    2. Actor: Master上 发起备份 ;这里需要解析输出结果
    3. 调用GSE 远程传输文件 (from master to slave)
    4. Actor: restore dr 任务
    """
    # 创建同步关系
    backup_and_restore_serial(root_id, ticket_data, sub_pipeline, act_kwargs, params)

    # if params["sync_type"] in [SyncType.SYNC_MMS, SyncType.SYNC_SMS]:
    #     sub_kwargs = deepcopy(act_kwargs)
    #     data_from = "sync_dst1"
    #     data_to = "sync_dst2"
    #     backup_and_restore_serial(sub_pipeline, sub_kwargs, params, data_from, data_to)

    return sub_pipeline


def backup_and_restore(
    sub_pipeline: SubBuilder, act_kwargs: ActKwargs, params: Dict, data_from: str, data_to: str
) -> SubBuilder:
    """### 封装 备份、远程传输文件、以及恢复实例 TODO"""
    #     params (Dict): {
    #     "sync_type": (ms,mms,sms)
    #     "origin_1": "x.12.1.2",   # old_master
    #     "origin_2": "x.12.1.2", # old_slave
    #     "sync_dst1":"1.1.1.x",    # new_master
    #     "sync_dst2":"2.2.x.1",    # new_slave
    #     "ins_link":[{"origin_1":"port","origin_2":"port","sync_dst1":"port","sync_dst2":"port"}],
    # }
    logger.info("need do make sync for ssd type from {} 2 {}".format(params[data_from], params[data_to]))

    # 发起备份
    act_kwargs.exec_ip = params[data_from]
    act_kwargs.cluster["backup_host"] = params[data_from]
    act_kwargs.cluster["backup_instances"] = []
    act_kwargs.cluster["ssd_log_count"] = {
        "log-count": 76789000,  # 让master 多保留点日志 2k/s 的写入保留10.6个小时 （备份+传输）
        "log-keep-count": 90000000,
        "slave-log-keep-count": 76789000,
    }
    act_kwargs.cluster["domain_name"] = act_kwargs.cluster["immute_domain"]
    for sync_direct in params["ins_link"]:
        act_kwargs.cluster["backup_instances"].append(int(sync_direct[data_from]))
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_cluster_backup_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("发起备份-{}").format(params[data_from]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
        write_payload_var="tendis_backup_info",
    )

    # 远程传输文件
    act_kwargs.cluster["soruce_ip"] = params[data_from]
    act_kwargs.cluster["target_ip"] = params[data_to]
    act_kwargs.exec_ip = params[data_to]
    sub_pipeline.add_act(
        act_name=_("发送备份文件-{}==>>{}").format(params[data_from], params[data_to]),
        act_component_code=RedisBackupFileTransComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 恢复备份
    act_kwargs.cluster["master_ip"] = params[data_from]
    act_kwargs.cluster["slave_ip"] = params[data_to]
    act_kwargs.cluster["slave_ports"] = [int(sync_direct[data_to]) for sync_direct in params["ins_link"]]
    act_kwargs.cluster["master_ports"] = [int(sync_direct[data_from]) for sync_direct in params["ins_link"]]
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_tendisssd_dr_restore_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("恢复备份-{}").format(params[data_to]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    return sub_pipeline


# 串行-备份、远程传输文件、恢复实例
def backup_and_restore_serial(
    root_id, ticket_data, sub_pipeline: SubBuilder, act_kwargs: ActKwargs, params: Dict
) -> SubBuilder:
    #     params (Dict): {
    #     "sync_type": (ms,mms,sms)
    #     "origin_1": "x.12.1.2",   # old_master
    #     "origin_2": "x.12.1.2", # old_slave
    #     "sync_dst1":"1.1.1.x",    # new_master
    #     "sync_dst2":"2.2.x.1",    # new_slave
    #     "ins_link":[{"origin_1":"port","origin_2":"port","sync_dst1":"port","sync_dst2":"port"}],
    # }
    data_from = "origin_1"
    data_to = "sync_dst1"
    logger.info("need do make sync for ssd type from {} 2 {} serial".format(params[data_from], params[data_to]))

    # 只有同步类型是mms/sms，并且link len 至少为2 这个优化才有意义
    link_len = len(params["ins_link"])
    if params["sync_type"] in [SyncType.SYNC_MMS, SyncType.SYNC_SMS]:
        data_from_new = "sync_dst1"
        data_to_new = "sync_dst2"
        logger.info(
            "need do make sync for ssd type from {} 2 {} serial".format(params[data_from_new], params[data_to_new])
        )

        # 先是一个new master节点流程
        ins_sub_pipeline = backup_and_restore_ins(root_id, ticket_data, act_kwargs, params, data_from, data_to, 0)
        sub_pipeline.add_sub_pipeline(ins_sub_pipeline)

        # 从第二个元素开始遍历
        for index, sync_direct in enumerate(params["ins_link"][1:], start=1):
            # 这里会有两个子流程:new master流程、new slave流程
            ins_sub_pipeline_list = [
                backup_and_restore_ins(root_id, ticket_data, act_kwargs, params, data_from, data_to, index),
                backup_and_restore_ins(
                    root_id, ticket_data, act_kwargs, params, data_from_new, data_to_new, index - 1
                ),
            ]
            sub_pipeline.add_parallel_sub_pipeline(sub_flow_list=ins_sub_pipeline_list)

        # 最后一个new slave节点流程
        ins_sub_pipeline = backup_and_restore_ins(
            root_id, ticket_data, act_kwargs, params, data_from_new, data_to_new, link_len - 1
        )
        sub_pipeline.add_sub_pipeline(ins_sub_pipeline)
    # 老方式顺序执行，改成子流程方式
    else:
        for index, sync_direct in enumerate(params["ins_link"]):
            ins_sub_pipeline = backup_and_restore_ins(
                root_id, ticket_data, act_kwargs, params, data_from, data_to, index
            )
            sub_pipeline.add_sub_pipeline(ins_sub_pipeline)

    return sub_pipeline


# 获取一个实例备份->传输->恢复的子流程
def backup_and_restore_ins(
    root_id, ticket_data, act_kwargs: ActKwargs, params: Dict, data_from: str, data_to: str, index: int
) -> SubBuilder:
    act_kwargs.cluster["backup_host"] = params[data_from]
    act_kwargs.cluster["backup_instances"] = []
    act_kwargs.cluster["ssd_log_count"] = {
        "log-count": 76789000,  # 让master 多保留点日志 2k/s 的写入保留10.6个小时 （备份+传输）
        "log-keep-count": 90000000,
        "slave-log-keep-count": 76789000,
    }
    act_kwargs.cluster["domain_name"] = act_kwargs.cluster["immute_domain"]

    sub_pipeline = SubBuilder(root_id=root_id, data=ticket_data)
    sync_direct = params["ins_link"][index]
    act_kwargs.exec_ip = params[data_from]
    act_kwargs.cluster["backup_instances"] = [int(sync_direct[data_from])]

    act_kwargs.get_redis_payload_func = RedisActPayload.redis_cluster_backup_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("发起备份-{}-{}").format(params[data_from], sync_direct[data_from]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
        write_payload_var="tendis_backup_info",
    )

    # 远程传输文件
    act_kwargs.cluster["soruce_ip"] = params[data_from]
    act_kwargs.cluster["target_ip"] = params[data_to]
    act_kwargs.exec_ip = params[data_to]
    sub_pipeline.add_act(
        act_name=_("发送备份文件-{}==>>{}").format(params[data_from], params[data_to]),
        act_component_code=RedisBackupFileTransComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 恢复备份
    act_kwargs.cluster["master_ip"] = params[data_from]
    act_kwargs.cluster["slave_ip"] = params[data_to]
    act_kwargs.cluster["slave_ports"] = [int(sync_direct[data_to])]
    act_kwargs.cluster["master_ports"] = [int(sync_direct[data_from])]
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_tendisssd_dr_restore_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("恢复备份-{}-{}").format(params[data_to], act_kwargs.cluster["slave_ports"]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )
    sub_name = _("重做slave流程:{}:{}->{}:{}").format(
        params[data_from], int(sync_direct[data_from]), params[data_to], int(sync_direct[data_to])
    )
    return sub_pipeline.build_sub_process(sub_name=sub_name)


def RedisClusterMakeSyncAtomJob(sub_pipeline: SubBuilder, sub_kwargs: ActKwargs, params: Dict) -> SubBuilder:
    """
    1. cluster meet
    2. cluster replicateat
        params (Dict): {
        "sync_type": (ms,mms,sms)
        "origin_1": "x.12.1.2",   # old_master
        "sync_dst1":"1.1.1.x",    # new_master
        "ins_link":[{"origin_1":"port","origin_2":"port","sync_dst1":"port","sync_dst2":"port"}],
    }
    """
    act_kwargs = deepcopy(sub_kwargs)
    data_from = "origin_1"
    data_to = "sync_dst1"

    # 第一步 新节点加入集群
    act_kwargs.exec_ip = params[data_to]
    act_kwargs.cluster["meet_instances"] = [
        {"master_ip": params[data_to], "master_port": int(portlink[data_to])} for portlink in params["ins_link"]
    ]
    act_kwargs.get_redis_payload_func = RedisActPayload.redis_cluster_meet_4_scene.__name__
    sub_pipeline.add_act(
        act_name=_("加入集群-{}").format(params[data_to]),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    # 第二步 指定新节点的master
    act_kwargs.cluster["ms_link"] = []
    for sync_direct in params["ins_link"]:
        act_kwargs.cluster["ms_link"].append(
            {
                "master_ip": params[data_from],
                "master_port": int(sync_direct[data_from]),
                "slave_ip": params[data_to],
                "slave_port": int(sync_direct[data_to]),
            }
        )
    act_kwargs.get_redis_payload_func = RedisActPayload.get_redis_batch_replicate.__name__
    sub_pipeline.add_act(
        act_name=_("同步数据-{}".format(params[data_to])),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        kwargs=asdict(act_kwargs),
    )

    return sub_pipeline
