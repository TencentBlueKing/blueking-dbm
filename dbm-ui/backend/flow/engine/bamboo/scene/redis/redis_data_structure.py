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
import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple

from django.utils.translation import gettext as _

from backend import env
from backend.components import DBConfigApi
from backend.components.dbconfig.constants import FormatType, LevelName
from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.db_meta import api
from backend.db_meta.enums import DataStructureStatus, InstanceRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models import Cluster
from backend.db_services.redis.autofix.probe_ctl import is_probe_deploy_biz_enabled
from backend.db_services.redis.rollback.handlers import DataStructureHandler
from backend.db_services.redis.util import (
    is_have_proxy,
    is_predixy_proxy_type,
    is_predixy_standalone_type,
    is_redis_cluster_protocal,
    is_redis_instance_type,
    is_tendisplus_instance_type,
    is_tendisssd_instance_type,
    is_twemproxy_proxy_type,
)
from backend.flow.consts import (
    DEFAULT_DB_MODULE_ID,
    DEFAULT_REDIS_START_PORT,
    DEFAULT_TWEMPROXY_SEG_MIN_NUM,
    DEFAULT_TWEMPROXY_SEG_TOTOL_NUM,
    ConfigTypeEnum,
    RedisSlotNum,
    WriteContextOpType,
)
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.deploy_probe_sub_flow import deploy_probe_with_metadata_sub_flow
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.engine.bamboo.scene.redis.atom_jobs import RedisBatchInstallAtomJob
from backend.flow.engine.bamboo.scene.redis.common.exceptions import TendisGetBinlogFailedException
from backend.flow.engine.bamboo.scene.redis.redis_data_structure_sub import redis_backupfile_download
from backend.flow.plugins.components.collections.common.add_alarm_shield import AddAlarmShieldComponent
from backend.flow.plugins.components.collections.common.disable_alarm_shield import DisableAlarmShieldComponent
from backend.flow.plugins.components.collections.common.download_backup_client import DownloadBackupClientComponent
from backend.flow.plugins.components.collections.common.pause import PauseComponent
from backend.flow.plugins.components.collections.redis.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.redis.exec_data_structure_actuator_script import (
    ExecuteDataStructureActuatorScriptComponent,
)
from backend.flow.plugins.components.collections.redis.exec_shell_script import (
    ExecuteShellScriptComponent,
    RedisDataStructurePrecheckComponent,
)
from backend.flow.plugins.components.collections.redis.get_redis_payload import GetRedisActPayloadComponent
from backend.flow.plugins.components.collections.redis.psuh_data_structure_json_script import (
    PushDataStructureJsonScriptComponent,
)
from backend.flow.plugins.components.collections.redis.redis_db_meta import RedisDBMetaComponent
from backend.flow.plugins.components.collections.redis.trans_flies import TransFileComponent
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.common_act_dataclass import DownloadBackupClientKwargs
from backend.flow.utils.redis.redis_act_playload import RedisActPayload
from backend.flow.utils.redis.redis_cluster_nodes import convert_slot_to_str
from backend.flow.utils.redis.redis_context_dataclass import ActKwargs, RedisDataStructureContext
from backend.flow.utils.redis.redis_db_meta import RedisDBMeta
from backend.flow.utils.redis.redis_probe_metadata import (
    build_proxy_metadata,
    build_storage_metadata,
    collect_ip_metadata_map,
)
from backend.utils.string import format_size
from backend.utils.time import str2datetime

logger = logging.getLogger("flow")

SHARD_VALUE_RANGE_SEPARATOR = re.compile(r"[\s,]+")


class RedisDataStructureFlow(object):
    """
        ## redis 数据构造
    {
        "bk_biz_id": 3,
        "uid": "2022051612120001",
        "created_by":"admin",
        "ticket_type":"REDIS_DATA_STRUCTURE",
        "infos": [
          {
            "cluster_id": 1,
            "bk_cloud_id": 1,
            "master_instances":[
                "127.0.0.1:30000", "127.0.0.1:30002"
            ],
            "recovery_time_point": "2022-12-12 11:11:11",
            "redis": [
                {"ip": "3.3.3.1", "bk_cloud_id": 0, "bk_host_id": 2},
                {"ip": "3.3.3.2", "bk_cloud_id": 0, "bk_host_id": 2},
            ],
            "resource_spec": {
                "redis": {"id": 1}
            }
          }
        ],
        "skip_mannual_confirm": False,
        "is_rollback_drill": False  # Optional
    }
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递过来的参数列表，是dict格式
        """
        self.root_id = root_id
        self.data = data
        self.cluster_cache = {}

    def redis_data_structure_flow(self):
        redis_pipeline_all = Builder(root_id=self.root_id, data=self.data)
        sub_pipelines_multi_cluster = []
        for info in self.data["infos"]:
            sub_pipelines_multi_cluster.append(self.build_cluster_data_structure(info))
        redis_pipeline_all.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines_multi_cluster)
        return redis_pipeline_all.run_pipeline()

    def build_cluster_data_structure(self, info: dict):
        """Build a SubProcess for a single cluster's data-structure steps.

        Can be embedded into another pipeline (e.g. rollback exercise)
        without spawning a separate FlowTree.
        """
        logger.info("redis_data_structure_flow info:{}".format(info))
        redis_pipeline, act_kwargs, cluster_ticket_data = self.__init_builder(_("REDIS_DATA_STRUCTURE"), info)
        is_drill = cluster_ticket_data.get("is_rollback_drill", False)
        cluster_type = act_kwargs.cluster["cluster_type"]

        temp_host_ips = [host["ip"] for host in info["redis"]]
        if not is_drill:
            # 屏蔽临时主机告警，避免数据构造期间临时实例上报噪声告警
            shield_duration_seconds = int(cluster_ticket_data.get("alarm_shield_duration_seconds", 2 * 3600))
            shield_kwargs = deepcopy(act_kwargs)
            redis_pipeline.add_act(
                act_name=_("屏蔽临时主机告警-{}").format(temp_host_ips),
                act_component_code=AddAlarmShieldComponent.code,
                kwargs={
                    **asdict(shield_kwargs),
                    "description": _("Redis数据构造-屏蔽告警-{}").format(act_kwargs.cluster["domain_name"]),
                    "dimensions": [
                        {"name": "appid", "values": [str(act_kwargs.cluster["bk_biz_id"])]},
                        {"name": "bk_target_ip", "values": temp_host_ips},
                    ],
                    "duration_seconds": shield_duration_seconds,
                },
            )
        # 获取 kvstorecount
        redis_config = self.__get_cluster_config(
            str(act_kwargs.cluster["bk_biz_id"]),
            act_kwargs.cluster["domain_name"],
            act_kwargs.cluster["db_version"],
            ConfigTypeEnum.DBConf,
            cluster_type,
        )

        if is_tendisplus_instance_type(act_kwargs.cluster["cluster_type"]):
            logger.info("redis_data_structure_flow kvstorecount:{}".format(redis_config["kvstorecount"]))
            act_kwargs.cluster["kvstorecount"] = redis_config["kvstorecount"]
        act_kwargs.cluster["ticket_type"] = cluster_ticket_data["ticket_type"]

        cluster_kwargs = deepcopy(act_kwargs)
        # 源节点列表
        logger.info("redis_data_structure_flow  info['master_instances']: {}".format(info["master_instances"]))
        logger.info("redis_master_set:{}".format(cluster_kwargs.cluster["redis_master_set"]))
        is_cluster_all = self.check_all_instances(
            info["master_instances"], cluster_kwargs.cluster["redis_master_set"], cluster_type
        )
        logger.info(_("是否是集群维度：is_cluster_all:{}".format(is_cluster_all)))
        # 如果是tendisplus必须要传入所有节点，也就是需要是集群维度的，除非是回档演练场景
        if is_redis_cluster_protocal(cluster_type) and not is_cluster_all and not is_drill:
            raise Exception(
                _(
                    "tendisplus 需要按集群维度进行数据构造，请检查传入的节点：cluster_type is :{},"
                    "传入节点：master_instances is：{},redis_master_set is :{}".format(
                        cluster_type,
                        info["master_instances"],
                        cluster_kwargs.cluster["redis_master_set"],
                    )
                )
            )

        # sass 层传入部分节点信息,不是集群所有节点
        if not is_cluster_all:
            # 用户选择 构造 "1.1.1.1:30000、1.1.1.1:30001" 部分实例的情况下，
            # 因为 ip 可能变了，shard_value 可能变了，不支持 回档到  "集群容量变更" 以前；
            # 从db_mate 根据传入的master_instance 获取其slave_instance -》 部分节点
            cluster_src_instance = self.get_slave_instance_by_master(info["master_instances"], cluster_kwargs)
            redis_instance_set = cluster_kwargs.cluster["redis_slave_set"]
            logger.info(_("redis_data_structure_flow 从db_meta 查询的备份节点信息"))
        # sass 层传入集群所有节点信息
        else:
            # 用户选择 构造 "all"的情况下， 可以支持 回档到  "集群容量变更" 以前,以及故障替换场景；
            # 从bklog查询备份节点信息
            cluster_src_instance, redis_instance_set = self.get_backup_instance_by_bklog(info, cluster_type, is_drill)
            logger.info(_("redis_data_structure_flow 从bklog查询的备份节点信息"))

        logger.info("redis_data_structure_flow cluster_src_instance: {}".format(cluster_src_instance))
        logger.info(_("这个值和部署proxy有关系 redis_instance_set: {}".format(redis_instance_set)))
        logger.info("redis_data_structure_flow  len(info['redis']): {}".format(len(info["redis"])))

        if len(info["redis"]) > 0:
            # 计算每台主机部署的节点数
            avg = int(len(cluster_src_instance) // len(info["redis"]))
            # 计算整除后多于的节点数
            remainder = int(len(cluster_src_instance) % len(info["redis"]))
            logger.info("redis_data_structure_flow info['redis']: {}".format(info["redis"]))
        else:
            raise ValueError("info['redis'] len <= 0, please check!")
        # ### 部署redis ############################################################
        sub_pipelines_install = []
        cluster_dst_instance = []
        resource_spec = info["resource_spec"]["redis"]
        for index, new_master in enumerate([host["ip"] for host in info["redis"]]):
            # 将整除后多于的节点一个一个地分配给每台主机
            instance_numb = avg + 1 if index < remainder else avg
            sub_builder = RedisBatchInstallAtomJob(
                self.root_id,
                cluster_ticket_data,  # ticket/global data scoped to current cluster
                act_kwargs,  # cluster-based biz id
                {
                    "ip": new_master,
                    "meta_role": InstanceRole.REDIS_MASTER.value,
                    "start_port": DEFAULT_REDIS_START_PORT,
                    "ports": [],
                    "instance_numb": instance_numb,
                    "spec_id": resource_spec["id"],
                    "spec_config": resource_spec,
                },
                to_install_puglins=not is_drill,  # 演练场景跳过安装beat插件
                to_install_dbmon=not is_drill,  # 演练场景跳过dbmon, 销毁时也无需卸载
            )
            sub_pipelines_install.append(sub_builder)

            # 将部署信息存入cluster_dst_instance
            for inst_no in range(0, instance_numb):
                port = DEFAULT_REDIS_START_PORT + inst_no
                cluster_dst_instance.append("{}{}{}".format(new_master, IP_PORT_DIVIDER, port))
        logger.info("redis_data_structure_flow cluster_dst_instance: {}".format(cluster_dst_instance))
        # 检查节点总数是否相等
        if len(info["master_instances"]) != len(cluster_dst_instance):
            raise ValueError(
                "info ins num:{} != cluster dts ins:{}".format(
                    len(info["master_instances"]), len(cluster_dst_instance)
                )
            )

        # 使用zip函数将源集群和临时集群的节点一一对应
        node_pairs = list(zip(cluster_src_instance, cluster_dst_instance))
        logger.info(_("redis_data_structure_flow 源集群和临时集群的节点一一对应关系node_pairs: {}".format(node_pairs)))
        # ### 下发actuator包############################################################
        acts_lists = []
        first_act_kwargs = deepcopy(act_kwargs)
        for index, new_master in enumerate([host["ip"] for host in info["redis"]]):
            trans_files = GetFileList(db_type=DBType.Redis)
            first_act_kwargs.file_list = trans_files.redis_actuator_backend()
            first_act_kwargs.exec_ip = new_master
            acts_lists.append(
                {
                    "act_name": _("Redis-{}-下发actuator包").format(new_master),
                    "act_component_code": TransFileComponent.code,
                    "kwargs": asdict(first_act_kwargs),
                }
            )
        redis_pipeline.add_parallel_acts(acts_list=acts_lists)
        # ### 下发actuator包完成############################################################

        # ###  初始化机器，有时机器混用环境变量没处理，会导致部分目录不存在，会有影响###############
        acts_lists = []
        first_act_kwargs = deepcopy(act_kwargs)
        for index, new_master in enumerate([host["ip"] for host in info["redis"]]):
            first_act_kwargs.exec_ip = new_master
            first_act_kwargs.get_redis_payload_func = RedisActPayload.get_sys_init_payload.__name__
            acts_lists.append(
                {
                    "act_name": _("初始化机器"),
                    "act_component_code": ExecuteDBActuatorScriptComponent.code,
                    "kwargs": asdict(first_act_kwargs),
                }
            )
        redis_pipeline.add_parallel_acts(acts_list=acts_lists)
        # ### 初始化机器完成############################################################

        # ###安装备份环境##########################################################################
        new_master_list = []

        for index, new_master in enumerate([host["ip"] for host in info["redis"]]):
            # 将new_master添加到列表中
            new_master_list.append(new_master)
        redis_pipeline.add_act(
            act_name=_("Redis-安装backup-client工具-{}").format(new_master_list),
            act_component_code=DownloadBackupClientComponent.code,
            kwargs=asdict(
                DownloadBackupClientKwargs(
                    bk_cloud_id=act_kwargs.cluster["bk_cloud_id"],
                    bk_biz_id=int(cluster_ticket_data["bk_biz_id"]),
                    ip_list=new_master_list,
                ),
            ),
        )
        # ###  安装备份环境结束##########################################################################

        # # ### 获取机器磁盘备份目录信息 ##########################################################

        first_act_kwargs = deepcopy(act_kwargs)
        ip_list = [host["ip"] for host in info["redis"]]
        first_act_kwargs.exec_ip = ip_list

        first_act_kwargs.write_op = WriteContextOpType.APPEND.value
        first_act_kwargs.cluster[
            "shell_command"
        ] = """
                REDIS_DATA_DIR_DATA=`df -k $REDIS_DATA_DIR | grep -iv Filesystem`
                REDIS_BACKUP_DIR_DATA=`df -k $REDIS_BACKUP_DIR | grep -iv Filesystem`
                BACKUP_DIR=`echo $REDIS_BACKUP_DIR`
                mkdir -p $BACKUP_DIR/dbbak/recover_redis/
                chown -R  mysql:mysql $BACKUP_DIR/dbbak/recover_redis/
                echo "<ctx>{\\\"redis_data_dir_data\\\":\\\"${REDIS_DATA_DIR_DATA}\\\", \\
                \\\"backup_dir\\\":\\\"${BACKUP_DIR}\\\",\\\"redis_backup_dir_data\\\":\\\"${REDIS_BACKUP_DIR_DATA}\\\"}</ctx>"
                """
        redis_pipeline.add_act(
            act_name=_("获取磁盘使用情况: {}").format(ip_list[:3]),
            act_component_code=ExecuteShellScriptComponent.code,
            kwargs=asdict(first_act_kwargs),
            write_payload_var="disk_used",
        )

        # ### 获取机器磁盘备份目录信息结束############################################################

        # ### 数据构造下发actuator 检查备份文件是否存在，新机器磁盘空间是否够##############################################
        tendis_type = self.get_tendis_type_by_cluster_type(cluster_type)
        # 目录设置为空，根据获取到的机器备份目录来设置
        dest_dir = ""
        # 整理数据构造下发actuator 源节点和临时集群节点之间的对应关系，# 获取备份信息，用于磁盘空间是否足够的前置检查
        acts_list, acts_list_push_json = self.get_prod_temp_instance_pairs(
            act_kwargs, node_pairs, int(info["cluster_id"]), info["recovery_time_point"], tendis_type, dest_dir
        )
        logger.info(_("redis_data_structure_flow acts_list_push_json: {}".format(acts_list_push_json)))

        # ### 检查新机器磁盘空间和内存是否够##############################################
        acts_list_disk_check = self.generate_acts_list_disk_check(
            info["redis"], acts_list, tendis_type, first_act_kwargs
        )
        redis_pipeline.add_parallel_acts(acts_list=acts_list_disk_check)

        # Part2: 备份下载 || (redis 安装 -> CC 模块 -> cluster meet -> proxy -> payload json)
        sub_pipelines_download = []
        for act in acts_list:
            data_params = act["kwargs"]["cluster"]
            sub_builder = redis_backupfile_download(
                self.root_id,
                cluster_ticket_data,
                info,
                {
                    "source_ip": data_params["source_ip"],
                    "new_temp_ip": data_params["new_temp_ip"],
                    "full_file_list": data_params["full_file_list"],
                    "binlog_file_list": data_params["binlog_file_list"],
                    "dest_dir": data_params["dest_dir"],
                    "tendis_type": data_params["tendis_type"],
                },
            )
            sub_pipelines_download.append(sub_builder)

        install_setup_pipeline = SubBuilder(root_id=self.root_id, data=cluster_ticket_data)
        install_setup_pipeline.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines_install)

        cluster_kwargs.cluster["meta_func_name"] = RedisDBMeta.redis_rollback_host_transfer.__name__
        cluster_kwargs.cluster["tendiss"] = []
        for instance in cluster_dst_instance:
            ip, port = instance.split(":")
            cluster_kwargs.cluster["tendiss"].append({"receiver": {"ip": ip, "port": int(port)}})
        install_setup_pipeline.add_act(
            act_name=_("Redis-临时节点加入源集群cc模块"),
            act_component_code=RedisDBMetaComponent.code,
            kwargs=asdict(cluster_kwargs),
        )

        if is_redis_cluster_protocal(cluster_type) and not is_drill:
            self._setup_cluster_meet(cluster_type, act_kwargs, cluster_dst_instance, info, install_setup_pipeline)

        self._deploy_proxy_instance(
            cluster_type,
            act_kwargs,
            info,
            redis_instance_set,
            node_pairs,
            cluster_dst_instance,
            install_setup_pipeline,
            is_drill=is_drill,
        )
        if acts_list_push_json:
            install_setup_pipeline.add_parallel_acts(acts_list=acts_list_push_json)

        part2_parallel_branches = sub_pipelines_download + [
            install_setup_pipeline.build_sub_process(sub_name=_("Redis实例部署及环境准备"))
        ]
        redis_pipeline.add_parallel_sub_pipeline(sub_flow_list=part2_parallel_branches)

        if not cluster_ticket_data.get("skip_mannual_confirm", False):
            redis_pipeline.add_act(act_name=_("人工确认"), act_component_code=PauseComponent.code, kwargs={})

        redis_pipeline.add_parallel_acts(acts_list=acts_list)

        # # ###  # ### 如果是tendisplus,需要重新构建 cluster关系,因为tendisplus数据构造需要reset集群关系  ##############
        if is_redis_cluster_protocal(cluster_type) and not is_drill:
            self._check_cluster_meet(cluster_type, act_kwargs, cluster_dst_instance, info, redis_pipeline)

        # ### 写入构造记录元数据 ######################################################
        act_kwargs.cluster = {
            # 记录元数据
            "domain_name": act_kwargs.cluster["domain_name"],
            "bk_cloud_id": act_kwargs.cluster["bk_cloud_id"],
            "prod_cluster_type": cluster_type,
            "prod_cluster": act_kwargs.cluster["domain_name"],
            "prod_cluster_id": info["cluster_id"],
            "specification": resource_spec,
            "prod_instance_range": cluster_src_instance,
            "temp_cluster_type": cluster_type,
            "temp_instance_range": cluster_dst_instance,
            "temp_cluster_proxy": "{}:{}".format(
                act_kwargs.new_install_proxy_exec_ip, act_kwargs.cluster["proxy_port"]
            ),
            "prod_temp_instance_pairs": node_pairs,
            "host_count": len(info["redis"]),
            "recovery_time_point": info["recovery_time_point"],
            "status": DataStructureStatus.COMPLETED,
            "meta_func_name": RedisDBMeta.data_construction_tasks_operate.__name__,
            "cluster_type": cluster_type,
        }
        redis_pipeline.add_act(
            act_name=_("写入构造记录元数据"), act_component_code=RedisDBMetaComponent.code, kwargs=asdict(act_kwargs)
        )

        if not is_drill:
            # 解除临时主机告警屏蔽
            redis_pipeline.add_act(
                act_name=_("解除临时主机告警屏蔽-{}").format(temp_host_ips),
                act_component_code=DisableAlarmShieldComponent.code,
                kwargs=asdict(act_kwargs),
            )

        return redis_pipeline.build_sub_process(sub_name=_("集群[{}]数据构造").format(act_kwargs.cluster["domain_name"]))

    @staticmethod
    def generate_acts_list_disk_check(
        redis_hosts: List[Dict], acts_list: List[Dict], tendis_type: str, first_act_kwargs: ActKwargs
    ) -> List:
        acts_list_disk_check = []
        include_binlog = tendis_type in [
            ClusterType.TendisplusInstance.value,
            ClusterType.TendisSSDInstance.value,
        ]
        for index, new_master in enumerate([host["ip"] for host in redis_hosts]):
            # 计算待下载的备份文件大小和获取对应机器磁盘大小,这里是单个任务的时候，还有多个任务的时候
            multi_total_size = 0
            host_full_count = 0
            host_binlog_count = 0
            for act in acts_list:
                data_params = act["kwargs"]["cluster"]
                full_size = sum(int(full["size"]) for full in data_params["full_file_list"])
                all_binlog_size = 0
                if include_binlog:
                    all_binlog_size = sum(int(binlog["size"]) for binlog in data_params["binlog_file_list"])
                total_size = full_size + all_binlog_size
                if data_params["new_temp_ip"] == new_master:
                    multi_total_size += total_size
                    host_full_count += len(data_params["full_file_list"])
                    if include_binlog:
                        host_binlog_count += len(data_params["binlog_file_list"])
            logger.debug(
                _("generate_acts_list_disk_check host={} full_files={} binlog_files={} total_size={}").format(
                    new_master, host_full_count, host_binlog_count, format_size(multi_total_size)
                )
            )
            first_act_kwargs.cluster["multi_total_size"] = multi_total_size
            first_act_kwargs.exec_ip = new_master
            acts_list_disk_check.append(
                {
                    "act_name": _("redis 数据构造前置磁盘检查").format(first_act_kwargs.exec_ip),
                    "act_component_code": RedisDataStructurePrecheckComponent.code,
                    "kwargs": asdict(first_act_kwargs),
                    "splice_payload_var": "disk_used",
                }
            )
        return acts_list_disk_check

    @staticmethod
    def get_tendis_type_by_cluster_type(cluster_type: str) -> str:
        if is_redis_instance_type(cluster_type):
            tendis_type = ClusterType.RedisInstance.value
        elif is_tendisplus_instance_type(cluster_type):
            tendis_type = ClusterType.TendisplusInstance.value
        elif is_tendisssd_instance_type(cluster_type):
            tendis_type = ClusterType.TendisSSDInstance.value
        else:
            raise NotImplementedError("Not supported tendis type: %s" % cluster_type)
        logger.info(_("redis_data_structure_flow cluster_type: {}".format(cluster_type)))
        return tendis_type

    @staticmethod
    def get_slave_instance_by_master(master_instances: list, act_kwargs: ActKwargs) -> list:
        # 根据传入的master_instance 获取其slave_instance
        cluster_src_instance = []
        if not master_instances:
            return []
        for master_instance in master_instances:
            if master_instance in act_kwargs.cluster["master_ins_slave_ins_map"]:
                slave_instance = act_kwargs.cluster["master_ins_slave_ins_map"][master_instance]
                cluster_src_instance.append(slave_instance)

        return cluster_src_instance

    @staticmethod
    def check_all_instances(master_instances: List[str], all_master_instances: List[str], cluster_type: str) -> bool:
        """
        "master_instances:['xx.xx.xx.xx:30000', 'xx.xx.xx.xx:30001', 'xx.xx.xx.xx:30002', 'xx.xx.xx.xx:30003']"}
        cahce,ssd :
        "all_master_instances:['xx.xx.xx.xx:30000 0-104999', 'xx.xx.xx.xx:30001 105000-209999',
         'xx.xx.xx.xx:30002 210000-314999', 'xx.xx.xx.xx:30003 315000-419999']"}
         tendisplus:
         'all_master_instances': ['xx.xx.xx.xx:30000', 'xx.xx.xx.xx:30000', 'xx.xx.xx.xx:30000'],

         检验传入的master_instances是否是集群所有节点：
        """
        # 1、如果长度不等，那么就一定不是集群维度的
        if len(master_instances) != len(all_master_instances):
            logger.warning(
                _(
                    "len(master_instances):{} != len(all_master_instances):{}".format(
                        len(master_instances), len(all_master_instances)
                    )
                )
            )
            return False
        # 2、长度相等，再检验是否每个节点都存在
        # ssd、cache 去掉shard信息
        all_master_list = []
        if cluster_type in [
            ClusterType.TendisTwemproxyRedisInstance,
            ClusterType.TwemproxyTendisSSDInstance,
            ClusterType.TendisPredixyTendisplusInstance,
        ]:
            for instance_shard in all_master_instances:
                instance = instance_shard.split(" ")[0]
                all_master_list.append(instance)
            all_master_instances_set = set(all_master_list)
        else:
            all_master_instances_set = set(all_master_instances)

        master_instances_set = set(master_instances)
        diff = all_master_instances_set - master_instances_set
        logger.info(
            _(
                "cluster_type:{}、master_instances_set：{}、all_master_instances_set：{}-> diff:{}".format(
                    cluster_type, master_instances_set, all_master_instances_set, diff
                )
            )
        )
        return len(diff) == 0

    @staticmethod
    def get_backup_instance_by_bklog(info: dict, cluster_type: str, is_drill: bool) -> Tuple[list, list]:
        # 根据传入的集群和时间获取其backup_instance
        rollback_handler = DataStructureHandler(info["cluster_id"])
        cluster_full_instance_backup = rollback_handler.query_donmain_backup_log(
            str2datetime(info["recovery_time_point"])
        )
        logger.info(_("获取的同一批次备份信息_instance_backup: {}".format(cluster_full_instance_backup)))

        instance_shard_dict = {}
        duplicate_instances = []
        missing_ranges = []
        for item in cluster_full_instance_backup:
            source_ip = item["source_ip"]
            server_port = item["server_port"]
            instance = f"{source_ip}{IP_PORT_DIVIDER}{server_port}"
            shard_value = item["shard_value"]

            if cluster_type in [ClusterType.TendisRedisInstance]:
                shard_value = "{}-{}".format(DEFAULT_TWEMPROXY_SEG_MIN_NUM, DEFAULT_TWEMPROXY_SEG_TOTOL_NUM)
            if not shard_value:
                raise Exception(_("备份文件中没有上报shard_value，集群维度的场景需要校验shard_value信息，请检查备份情况！备份文件：{}".format(item)))
            if instance in instance_shard_dict:
                duplicate_instances.append(instance)
            else:
                instance_shard_dict[instance] = shard_value
            for shard_start, shard_end in RedisDataStructureFlow.parse_shard_value_ranges(shard_value):
                missing_ranges.extend(range(shard_start, shard_end + 1))

        logger.info(_("实例 segment 对应关系，instance_shard_dict: {}".format(instance_shard_dict)))
        if duplicate_instances:
            logger.warning(_("重复的instance值，duplicate_instances: {}".format(duplicate_instances)))
        else:
            logger.info(_("没有重复的instance值，cluster_id: {}".format(info["cluster_id"])))
        # ssd、cache、tendisplus(predixy主从)
        if cluster_type in [
            ClusterType.TendisTwemproxyRedisInstance,
            ClusterType.TwemproxyTendisSSDInstance,
            ClusterType.TendisPredixyTendisplusInstance,
        ]:
            missing_ranges = set(range(DEFAULT_TWEMPROXY_SEG_MIN_NUM, DEFAULT_TWEMPROXY_SEG_TOTOL_NUM)) - set(
                missing_ranges
            )
        # tendisplus、rediscluster
        if is_redis_cluster_protocal(cluster_type):
            missing_ranges = (
                set(range(RedisSlotNum.MIN_SLOT, RedisSlotNum.TOTAL_SLOT)) - set(missing_ranges)
                if not is_drill
                else []
            )  # 演练场景下当作单实例对待

        # 单实例
        if cluster_type in [ClusterType.TendisRedisInstance]:
            missing_ranges = []
        if missing_ranges:
            raise Exception(
                _(
                    "cluster_id:{},缺失的shard_value值missing_ranges:{}，可以从instance_shard_dict中看出:{}".format(
                        info["cluster_id"], convert_slot_to_str(list(missing_ranges)), instance_shard_dict
                    )
                )
            )
        else:
            logger.info(_("没有缺失的shard_value值，cluster_id: {}".format(info["cluster_id"])))
        # 转换为db_meta的形式，方便后续统一处理
        # 'xx.xx.xx.xx:30000': '0-104999' -> 'xx.xx.xx.xx:30000 0-104999'
        redis_instance_set = [f"{instance} {segment}" for instance, segment in instance_shard_dict.items()]

        cluster_backup_instance = sorted(list(instance_shard_dict.keys()))
        logger.info(_("cluster_id: {},所有的instance:{}".format(info["cluster_id"], cluster_backup_instance)))
        logger.info(_("cluster_id: {},所有的redis_instance_set:{}".format(info["cluster_id"], redis_instance_set)))
        return cluster_backup_instance, redis_instance_set

    @staticmethod
    def parse_shard_value_ranges(shard_value: str) -> List[Tuple[int, int]]:
        """
        Parse backup-log shard_value into one or more inclusive ranges.

        Redis cluster backups can report non-contiguous slots for a single node,
        e.g. "1365-1637 10651-10923" or "1-2 4 5-6".
        Migrating/importing markers from CLUSTER NODES do not represent owned
        slots in dbmon's decoder, so they are ignored here too.
        """
        shard_value = str(shard_value).strip()
        ranges = []
        for shard_range in SHARD_VALUE_RANGE_SEPARATOR.split(shard_value):
            if not shard_range:
                continue
            if shard_range.startswith("[") and shard_range.endswith("]"):
                continue
            parts = shard_range.split("-")
            if len(parts) == 1:
                shard_start = shard_end = int(parts[0])
            elif len(parts) == 2:
                shard_start, shard_end = map(int, parts)
            else:
                raise ValueError(_("shard_value格式不正确: {}".format(shard_value)))
            if shard_start > shard_end:
                raise ValueError(_("shard_value范围不正确: {}".format(shard_value)))
            ranges.append((shard_start, shard_end))
        if not ranges:
            raise ValueError(_("shard_value为空: {}".format(shard_value)))
        return ranges

    def __get_cluster_info(self, cluster_id: int) -> dict:
        """获取集群现有信息
        1. slave 对应 master 机器
        2. slave 上的端口列表
        3. 实例对应关系：{slave:port : master:port}
        """
        if self.cluster_cache.get(cluster_id):
            return self.cluster_cache[cluster_id]

        cluster = Cluster.objects.get(id=cluster_id)
        slave_master_map = defaultdict()
        slave_ports = defaultdict(list)
        slave_ins_map = defaultdict()
        master_ins_slave_ins_map = defaultdict()
        master_nums = len(cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value))
        for master_obj in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value):
            slave_obj = master_obj.as_ejector.get().receiver
            slave_ports[slave_obj.machine.ip].append(slave_obj.port)
            slave_ins_map["{}{}{}".format(slave_obj.machine.ip, IP_PORT_DIVIDER, slave_obj.port)] = "{}{}{}".format(
                master_obj.machine.ip, IP_PORT_DIVIDER, master_obj.port
            )
            master_ins_slave_ins_map[
                "{}{}{}".format(master_obj.machine.ip, IP_PORT_DIVIDER, master_obj.port)
            ] = "{}{}{}".format(slave_obj.machine.ip, IP_PORT_DIVIDER, slave_obj.port)

            ifmaster = slave_master_map.get(slave_obj.machine.ip)
            if ifmaster and ifmaster != master_obj.machine.ip:
                raise Exception(
                    "unsupport mutil master for cluster {}:{}".format(cluster.immute_domain, slave_obj.machine.ip)
                )

            slave_master_map[slave_obj.machine.ip] = master_obj.machine.ip

        cluster_info = api.cluster.nosqlcomm.get_cluster_detail(cluster_id)[0]
        logger.info("cluster_info:{}".format(cluster_info))
        cluster_name = cluster_info["name"]
        redis_slave_set = cluster_info["redis_slave_set"]
        redis_master_set = cluster_info["redis_master_set"]
        if len(cluster_info["twemproxy_ports"]) != 0:
            proxy_port = cluster_info["twemproxy_ports"][0]
        # 单实例节点。proxy端口就用起始端口
        else:
            proxy_port = DEFAULT_REDIS_START_PORT

        cluster_info = {
            "immute_domain": cluster.immute_domain,
            "bk_biz_id": cluster.bk_biz_id,
            "bk_cloud_id": cluster.bk_cloud_id,
            "cluster_type": cluster.cluster_type,
            "cluster_name": cluster_name,
            "proxy_port": proxy_port,
            "master_nums": master_nums,
            "slave_ports": dict(slave_ports),
            "slave_ins_map": dict(slave_ins_map),
            "slave_master_map": dict(slave_master_map),
            "master_ins_slave_ins_map": dict(master_ins_slave_ins_map),
            "db_version": cluster.major_version,
            "domain_name": cluster_info["clusterentry_set"]["dns"][0]["domain"],
            "redis_slave_set": redis_slave_set,
            "redis_master_set": redis_master_set,
        }

        self.cluster_cache[cluster_id] = cluster_info
        return self.cluster_cache[cluster_id]

    def __init_builder(self, operate_name: str, info: dict):
        cluster_info = self.__get_cluster_info(info["cluster_id"])
        logger.info(_("__init_builder_cluster_info: {}".format(cluster_info)))

        ticket_bk_biz_id = self.data["bk_biz_id"]
        cluster_ticket_data = deepcopy(self.data)
        cluster_ticket_data.update(cluster_info)
        cluster_ticket_data["bk_biz_id"] = ticket_bk_biz_id  # 保留原始业务ID

        redis_pipeline = SubBuilder(root_id=self.root_id, data=cluster_ticket_data)
        trans_files = GetFileList(db_type=DBType.Redis)
        act_kwargs = ActKwargs()
        act_kwargs.set_trans_data_dataclass = RedisDataStructureContext.__name__
        act_kwargs.file_list = trans_files.redis_base()
        act_kwargs.is_update_trans_data = True
        act_kwargs.cluster = {
            **cluster_info,
            "operate": operate_name,
        }
        act_kwargs.bk_cloud_id = cluster_info["bk_cloud_id"]
        logger.info("+===+++++===current tick_data info+++++===++++ :: {}".format(act_kwargs))

        redis_pipeline.add_act(
            act_name=_("初始化配置"), act_component_code=GetRedisActPayloadComponent.code, kwargs=asdict(act_kwargs)
        )
        return redis_pipeline, act_kwargs, cluster_ticket_data

    def __get_cluster_config(
        self, bk_biz_id: str, domain_name: str, db_version: str, conf_type: str, namespace: str
    ) -> Any:
        """
        获取已部署的实例配置
        """
        data = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": bk_biz_id,
                "level_name": LevelName.CLUSTER,
                "level_value": domain_name,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": db_version,
                "conf_type": conf_type,
                "namespace": namespace,
                "format": FormatType.MAP,
            }
        )
        return data["content"]

    def _setup_cluster_meet(self, cluster_type, act_kwargs, cluster_dst_instance, info, redis_pipeline):
        """Setup cluster meet relationship for tendisplus"""
        logger.info("cluster_type is:{} need tendis cluster relation".format(cluster_type))
        act_kwargs.cluster["all_instance"] = cluster_dst_instance
        act_kwargs.get_redis_payload_func = RedisActPayload.rollback_clustermeet_payload.__name__
        act_kwargs.exec_ip = info["redis"][0]["ip"]
        redis_pipeline.add_act(
            act_name=_("建立meet关系"),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    def _add_temp_probe_deploy(self, cluster_type, act_kwargs, cluster_dst_instance, redis_pipeline, is_drill):
        """
        数据构造临时集群的 proxy 是内联安装的，没有经过 ProxyBatchInstallAtomJob，需要补齐探针部署。
        临时 storage 的探针已由 RedisBatchInstallAtomJob 部署，但探针配置是整机整体替换语义，
        且临时实例在下架前不在 db_meta 集群元数据中，这里需把 proxy 所在机器的临时 storage + proxy
        元数据合并后一并下发，避免只下发 proxy 导致同机临时 storage 掉出探针监控。
        """
        if is_drill or not env.ENABLE_DBHA_V2 or not is_probe_deploy_biz_enabled(self.data.get("bk_biz_id")):
            return
        if not is_have_proxy(cluster_type):
            return
        proxy_ip = act_kwargs.new_install_proxy_exec_ip
        domain = act_kwargs.cluster.get("domain_name") or act_kwargs.cluster.get("immute_domain")
        try:
            passwd_ret = PayloadHandler.redis_get_password_by_domain(domain)
        except Exception as e:  # noqa
            logger.warning(
                "skip probe deploy for temp proxy, get cluster password failed, domain: %s, err: %s", domain, e
            )
            return

        storage_ports = sorted(
            int(instance.rsplit(IP_PORT_DIVIDER, 1)[1])
            for instance in cluster_dst_instance
            if instance.rsplit(IP_PORT_DIVIDER, 1)[0] == proxy_ip
        )
        new_metadata = build_storage_metadata(
            cloud_id=int(act_kwargs.cluster["bk_cloud_id"]),
            biz_id=int(act_kwargs.cluster["bk_biz_id"]),
            cluster_type=cluster_type,
            ip=proxy_ip,
            ports=storage_ports,
            instance_role=InstanceRole.REDIS_MASTER.value,
            passwd=passwd_ret.get("redis_password", ""),
        )
        new_metadata.extend(
            build_proxy_metadata(
                cloud_id=int(act_kwargs.cluster["bk_cloud_id"]),
                biz_id=int(act_kwargs.cluster["bk_biz_id"]),
                cluster_type=cluster_type,
                ip=proxy_ip,
                port=int(act_kwargs.cluster["proxy_port"]),
                machine_type="",
                passwd=passwd_ret.get("redis_proxy_password", ""),
            )
        )
        ip_metadata_map = collect_ip_metadata_map([proxy_ip], new_metadata)
        if not ip_metadata_map:
            logger.warning("skip probe deploy for temp proxy, probe metadata is incomplete, ip: %s", proxy_ip)
            return
        redis_pipeline.add_sub_pipeline(
            sub_flow=deploy_probe_with_metadata_sub_flow(
                root_id=self.root_id,
                data=self.data,
                bk_cloud_id=int(act_kwargs.cluster["bk_cloud_id"]),
                ip_metadata_map=ip_metadata_map,
            )
        )

    def _deploy_proxy_instance(
        self,
        cluster_type,
        act_kwargs,
        info,
        redis_instance_set,
        node_pairs,
        cluster_dst_instance,
        redis_pipeline,
        is_drill=False,
    ):
        """Deploy proxy instance"""
        act_kwargs.new_install_proxy_exec_ip = info["redis"][0]["ip"]
        act_kwargs.get_trans_data_ip_var = RedisDataStructureContext.get_proxy_exec_ip_var_name()

        if is_have_proxy(cluster_type):
            trans_files = GetFileList(db_type=DBType.Redis)
            if is_twemproxy_proxy_type(cluster_type):
                act_kwargs.file_list = trans_files.redis_cluster_apply_proxy(cluster_type)
                proxy_payload = RedisActPayload.rollback_twemproxy_payload.__name__
            elif is_predixy_proxy_type(cluster_type):
                act_kwargs.file_list = trans_files.tendisplus_apply_proxy()
                proxy_payload = RedisActPayload.rollback_predixy_payload.__name__
            else:
                raise NotImplementedError("Not supported cluster type: %s" % cluster_type)

            act_kwargs.get_trans_data_ip_var = RedisDataStructureContext.get_proxy_exec_ip_var_name()
            act_kwargs.exec_ip = act_kwargs.new_install_proxy_exec_ip
            redis_pipeline.add_act(
                act_name=_("{}proxy下发介质包").format(act_kwargs.exec_ip),
                act_component_code=TransFileComponent.code,
                kwargs=asdict(act_kwargs),
            )

            if is_twemproxy_proxy_type(cluster_type):
                servers = self.cal_twemproxy_serveres("admin", redis_instance_set, node_pairs)
            elif is_predixy_standalone_type(cluster_type):
                servers = self.cal_predixy_standalone_serveres(redis_instance_set, node_pairs)
            elif is_redis_cluster_protocal(cluster_type):
                servers = cluster_dst_instance
            else:
                raise NotImplementedError("Not supported cluster type: %s" % cluster_type)

            act_kwargs.cluster["servers"] = servers
            logger.info("proxy servers: {}".format(act_kwargs.cluster["servers"]))
            act_kwargs.get_redis_payload_func = proxy_payload
            act_kwargs.exec_ip = act_kwargs.new_install_proxy_exec_ip
            redis_pipeline.add_act(
                act_name=_("{}安装proxy实例").format(act_kwargs.new_install_proxy_exec_ip),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(act_kwargs),
            )
            self._add_temp_probe_deploy(cluster_type, act_kwargs, cluster_dst_instance, redis_pipeline, is_drill)

    def _check_cluster_meet(self, cluster_type, act_kwargs, cluster_dst_instance, info, redis_pipeline):
        """Check cluster meet relationship for tendisplus"""
        logger.info("cluster_type is:{}  cluster  meet and check finish relation".format(cluster_type))
        act_kwargs.cluster["all_instance"] = cluster_dst_instance
        act_kwargs.get_redis_payload_func = RedisActPayload.clustermeet_check_payload.__name__
        act_kwargs.exec_ip = info["redis"][0]["ip"]
        redis_pipeline.add_act(
            act_name=_("meet建立集群关系并检查集群状态"),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(act_kwargs),
        )

    def cal_twemproxy_serveres(self, name, redis_instance_set, node_pairs) -> list:
        """
        计算twemproxy的servers 列表
        - redisip:redisport:1 app beginSeg-endSeg 1
        "servers": ["1.1.1.1:30000  xxx 0-219999 1","1.1.1.1:30001  xxx 220000-419999 1"]
        """
        # actuator 会校验seg_range和是否为420000
        miss_range_instance = "127.0.0.1:6379"
        servers = []
        node_dict = dict(node_pairs)
        for slave in redis_instance_set:
            instance, seg_range = slave.split(" ")
            servers.append("{} {} {} 1".format(node_dict.get(instance, miss_range_instance), name, seg_range))
        return servers

    def cal_predixy_standalone_serveres(self, redis_instance_set, node_pairs) -> list:
        """回档临时实例的 StandaloneServerPool 后端须保留原 master 的 seg_range。"""
        miss_range_instance = "127.0.0.1:6379"
        node_dict = dict(node_pairs)
        servers = []
        for master in redis_instance_set:
            instance, seg_range = master.split(" ")
            servers.append("{} {}".format(node_dict.get(instance, miss_range_instance), seg_range))
        return servers

    def get_prod_temp_instance_pairs(
        self,
        sub_kwargs: ActKwargs,
        node_pairs: list,
        cluster_id: int,
        recovery_time_point: str,
        tendis_type: str,
        dest_dir: str,
    ) -> Tuple[list, list]:
        # ### 整理 数据构造源节点和临时集群节点之间的对应关系 ######################################################
        """
        1、有一对多：1台源主机对应多台临时主机->加快数据构造进度
        2、有多对一：多台源主机对应一台临时主机->节省成本
        下发actuator 格式：
        {
            "source_ip":"127.0.0.1",
            "source_ports":[30000,30001,30002],
            "new_temp_ip":"127.0.0.2",
            "new_temp_ports":[13000,13001,13002],
            "recovery_time_point":"2023-05-09 22:44:53"
        }
        即，源主机只能有一个(备份系统按主机查询的，而且咱们的部署方式也是主机维度的)，临时的IP，即下发actuator的IP也只能有一个（这个决定了后面节点下发对应关系）
        todo 源主机可以是多台，传入形式改为ip:port ?
        """

        """
        新增 2、找对应关系时就决定了，那些ip需要下发那些文件：
            2.1 还是按照ip+port 的方式查询
            {
                "source_ip":"127.0.0.1",
                "source_ports":[
                    30000,
                    30001,
                    30002
                ],
                "new_temp_ip":"127.0.0.2",
                "new_temp_ports":[
                    13000,
                    13001,
                    13002
                ],
                "recovery_time_point":"2023-12-15 04:15:55.860498+00:00" # 时间戳格式,
                "tendis_type":"RedisInstance",
                "dest_dir":"$REDIS_BACKUP_DIR/dbbak/recover_redis",
                "full_file_list":[
                    {
                        "file_tag":"REDIS_FULL",
                        "status":"success",
                        "uptime":"2023-08-24 01:46:53",
                        "file_last_mtime":"2023-08-24 01:43:30",
                        "size":178635,
                        "source_ip":"xxxx",
                        "task_id":"1692870412566863699-0514017472-22072-0",
                        "file_name":"3-redis-slave-xxx-xxx-20230824-174325.aof.zst",
                        "shard_value": "0-5461"
                    }
                ],
                "binlog_file_list":[
                    {
                        "file_tag":"REDIS_BINLOG",
                        "status":"to_backup_system_success",
                        "uptime":"2023-10-07 05:58:47",
                        "file_last_mtime":"2023-10-07 05:37:51",
                        "size":5734,
                        "source_ip":"xxxx",
                        "task_id":"1696629732091541786-0160215607-30893-0",
                        "file_name":"binlog-xxxx-30000-0004173-20231007053751.log.zst",
                         "shard_value": "5462-10923"
                    }
                ]
            }
        """

        # 并发执行redis数据构造
        act_kwargs = deepcopy(sub_kwargs)
        acts_list = []
        acts_list_push_json = []

        rollback_time = recovery_time_point
        logger.info(_("get_prod_temp_instance_pairs rollback_time: {}".format(rollback_time)))
        kvstorecount = None
        if tendis_type == ClusterType.TendisplusInstance.value:
            kvstorecount = act_kwargs.cluster["kvstorecount"]

        # 预处理：产出 [(source_ip,dts_ip)] = [dts_ports] and [source_ports]
        pari_dest_ports = defaultdict(list)
        pari_source_ports = defaultdict(list)
        for pair in node_pairs:
            source_ip, source_port = pair[0].split(IP_PORT_DIVIDER)
            dest_ip, dest_port = pair[1].split(IP_PORT_DIVIDER)
            # 如果是dts_ip的任务，则统计处理
            pari_source_ports[(source_ip, dest_ip)].append(int(source_port))
            pari_dest_ports[(source_ip, dest_ip)].append(int(dest_port))

        # 遍历。 按照ip组合构成下发任务
        for pari_ip, source_ports in pari_source_ports.items():
            dest_ports = pari_dest_ports[pari_ip]
            source_ip, dest_ip = pari_ip[0], pari_ip[1]
            full_backup_info, binlog_backup_info = [], []

            # 遍历端口，查询出备份
            logger.info(
                _(
                    "source_ip: {},source_ports: {},dest_ip: {},dest_ports: {}".format(
                        source_ip, source_ports, dest_ip, dest_ports
                    )
                )
            )
            for source_port in source_ports:
                instance_full_backup, instance_binlog_backup = self.get_backupfile(
                    cluster_id, rollback_time, source_ip, source_port, tendis_type, kvstorecount
                )
                full_backup_info.append(instance_full_backup)
                binlog_backup_info.extend(instance_binlog_backup)
            acts_list_new_ip, acts_list_push_json_new_ip = self.get_acts_list(
                source_ip,
                source_ports,
                dest_ip,
                dest_ports,
                recovery_time_point,
                tendis_type,
                dest_dir,
                full_backup_info,
                binlog_backup_info,
                act_kwargs,
            )
            acts_list.append(acts_list_new_ip)
            acts_list_push_json.append(acts_list_push_json_new_ip)
            logger.info(_("redis_data_structure_flow_full_backupinfo: {}".format(full_backup_info)))
            logger.info(_("redis_data_structure_flow_binlog_backupinfo: {}".format(binlog_backup_info)))
        return acts_list, acts_list_push_json

    @staticmethod
    def get_backupfile(
        cluster_id, rollback_time, source_ip, source_port, tendis_type, kvstorecount
    ) -> Tuple[dict, dict]:
        rollback_handler = DataStructureHandler(cluster_id)
        instance_binlog_backup = []
        instance_full_backup = rollback_handler.query_latest_backup_log(
            str2datetime(rollback_time), source_ip, source_port
        )
        if instance_full_backup is None:
            raise TendisGetBinlogFailedException(message=_("获取实例 {}:{} 的binlog备份信息失败".format(source_ip, source_port)))
        # 全备份的开始时间
        # TODO: Timestamp改造，这一块后续采集项会改成时区时间，待验证
        backup_time = instance_full_backup["file_last_mtime"]
        # ssd 和tendisplus才有binlog
        if tendis_type in [ClusterType.TendisplusInstance.value, ClusterType.TendisSSDInstance.value]:
            # 查询binlog
            instance_binlog_backup = rollback_handler.query_binlog_from_bklog(
                start_time=str2datetime(backup_time),
                end_time=str2datetime(rollback_time),
                minute_range=120,
                host_ip=source_ip,
                port=source_port,
                kvstorecount=kvstorecount,
                tendis_type=tendis_type,
            )

            if instance_binlog_backup is None:
                raise TendisGetBinlogFailedException(
                    message=_("获取实例 {}:{} 的binlog备份信息失败".format(source_ip, source_port))
                )

        return instance_full_backup, instance_binlog_backup

    @staticmethod
    def get_acts_list(
        source_ip,
        source_ports,
        new_temp_ip,
        new_temp_ports,
        recovery_time_point,
        tendis_type,
        dest_dir,
        full_backupinfo,
        binlog_backupinfo,
        act_kwargs,
    ) -> Tuple[dict, dict]:
        act_kwargs.cluster["source_ip"] = source_ip
        act_kwargs.cluster["source_ports"] = source_ports
        act_kwargs.cluster["new_temp_ip"] = new_temp_ip
        act_kwargs.cluster["new_temp_ports"] = new_temp_ports
        act_kwargs.cluster["recovery_time_point"] = recovery_time_point
        act_kwargs.cluster["tendis_type"] = tendis_type
        act_kwargs.cluster["dest_dir"] = dest_dir
        act_kwargs.cluster["full_file_list"] = full_backupinfo
        act_kwargs.cluster["binlog_file_list"] = binlog_backupinfo

        act_kwargs.exec_ip = new_temp_ip
        act_kwargs.get_redis_payload_func = RedisActPayload.redis_data_structure.__name__
        act_kwargs.act_name = _("源{}构造到临时机{}").format(source_ip, act_kwargs.exec_ip)
        node_acts_list_push_json = {
            "act_name": _("源{}payload json下发到临时机{}").format(source_ip, act_kwargs.exec_ip),
            "act_component_code": PushDataStructureJsonScriptComponent.code,
            "kwargs": asdict(act_kwargs),
        }
        node_acts_list = {
            "act_name": act_kwargs.act_name,
            "act_component_code": ExecuteDataStructureActuatorScriptComponent.code,
            "kwargs": asdict(act_kwargs),
        }

        return node_acts_list, node_acts_list_push_json
