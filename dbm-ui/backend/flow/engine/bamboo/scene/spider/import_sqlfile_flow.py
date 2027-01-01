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

import itertools
import logging.config
import os
from dataclasses import asdict
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.core import consts
from backend.db_meta.enums import TenDBClusterSpiderRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.enums.instance_role import InstanceRole
from backend.db_meta.enums.instance_status import InstanceStatus
from backend.db_meta.models import Cluster, ProxyInstance, StorageInstance
from backend.db_services.mysql.sql_import.constants import BKREPO_SQLFILE_PATH
from backend.flow.consts import LONG_JOB_TIMEOUT
from backend.flow.engine.bamboo.scene.common.builder import Builder, SubBuilder
from backend.flow.engine.bamboo.scene.common.download_file import (
    add_db_actuator_download_act,
    add_db_actuator_download_to_pipeline,
)
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.common.create_ticket import CreateTicketComponent
from backend.flow.plugins.components.collections.common.display_semantic_check_info import (
    DisplaySemanticCheckInfoComponent,
)
from backend.flow.plugins.components.collections.mysql.check_sqlfile_md5 import build_md5_check_acts
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.exec_actuator_script_with_bk_job_record import (
    ExecuteDBActuatorScriptWithBkJobRecordComponent,
)
from backend.flow.plugins.components.collections.mysql.semantic_check import SemanticCheckComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.plugins.components.collections.spider.check_remote_master_var_consistency import (
    CheckRemoteMasterVarConsistencyComponent,
)
from backend.flow.plugins.components.collections.spider.check_rocksdb_ghost_collation import (
    CheckRocksDBGhostCollationComponent,
)
from backend.flow.utils.mysql.act_payload.mysql.semantic_dump_schema import SemanticDumpSchemaPayload
from backend.flow.utils.mysql.mysql_act_dataclass import DownloadMediaKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.mysql.mysql_bk_config import get_cluster_config, get_engine_from_bk_mysql_config
from backend.flow.utils.mysql.mysql_commom_query import (
    extract_spider_semantic_configs,
    extract_storage_semantic_configs,
    extract_tdbctl_semantic_configs,
    merge_resp_to_cluster,
    parse_db_from_sqlfile,
    query_mysql_variables,
)
from backend.flow.utils.spider.spider_bk_config import get_spider_version_and_charset
from backend.ticket.constants import TicketType

logger = logging.getLogger("flow")

SEMANTIC_VAR_CHECK_BATCH_SIZE = 5


class ImportSQLFlow(object):
    """
    执行SQL导入
    支持多云区域合并操作
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        """
        @param root_id : 任务流程定义的root_id
        @param data : 单据传递参数
        """
        self.root_id = root_id
        self.data = data
        self.data["uid"] = self.data.get("uid") or self.root_id
        self.uid = self.data["uid"]

        # 定义好每次语义检测的库表备份文件名称
        self.semantic_dump_schema_file_name_suffix = "_semantic_dump_schema"
        self.semantic_dump_schema_file_name = f"{self.root_id}{self.semantic_dump_schema_file_name_suffix}.sql"
        # 定义SQL文件的下发位置
        # 定义SQL文件的下发位置
        self.sql_path_suffix = "sqlfile_"
        self.data["file_path_suffix"] = self.sql_path_suffix
        self.data["file_base_dir"] = consts.BK_PKG_INSTALL_PATH
        self.sql_path = os.path.join(consts.BK_PKG_INSTALL_PATH, f"{self.sql_path_suffix}{self.uid}") + "/"
        self.data["sql_path"] = self.sql_path

    def import_sqlfile_flow(self):
        """
        执行SQL文件的流程编排定义
        增加单据临时ADMIN账号的添加和删除逻辑
        """
        p = Builder(
            root_id=self.root_id, data=self.data, need_random_pass_cluster_ids=list(set(self.data["cluster_ids"]))
        )
        sub_pipelines = []
        base_path = self.data["path"]
        sql_files = self.__get_sql_file_name_list()

        clusters = Cluster.objects.filter(id__in=self.data["cluster_ids"])

        # 合并下发需要变更的文件，不同的bk_cloud_id需要分组处理
        act_lists = []
        targets_by_cloud = {}
        cluster_bk_cloud_id_map_list = {}
        for cluster in clusters:
            master_ctl_addr = cluster.tendbcluster_ctl_primary_address()
            cluster_bk_cloud_id_map_list.setdefault(cluster.bk_cloud_id, []).append(
                master_ctl_addr.split(IP_PORT_DIVIDER)[0]
            )

        for bk_cloud_id, ip_list in cluster_bk_cloud_id_map_list.items():
            # 使用通用方法添加db-actuator下载动作
            # Remove duplicate IPs and filter out None values
            dest_ip_list = list(filter(None, set(ip_list)))
            targets_by_cloud[bk_cloud_id] = dest_ip_list
            add_db_actuator_download_act(act_lists, bk_cloud_id, dest_ip_list)
            act_lists.append(
                {
                    "act_name": _("下发SQL文件[云区域ID:{}]".format(bk_cloud_id)),
                    "act_component_code": TransFileComponent.code,
                    "kwargs": asdict(
                        DownloadMediaKwargs(
                            bk_cloud_id=bk_cloud_id,
                            exec_ip=dest_ip_list,
                            file_target_path=self.sql_path,
                            file_list=GetFileList(db_type=DBType.MySQL).mysql_import_sqlfile(
                                path=base_path, filelist=sql_files
                            ),
                        )
                    ),
                }
            )

        p.add_parallel_acts(acts_list=act_lists)
        md5_check_acts = build_md5_check_acts(
            sql_files_md5=self.data.get("sql_files_md5"),
            ticket_type=self.data.get("ticket_type"),
            sql_path=self.sql_path,
            targets_by_cloud=targets_by_cloud,
            repo_path=self.data["path"],
        )
        if md5_check_acts:
            p.add_parallel_acts(acts_list=md5_check_acts)

        for cluster_id in self.data["cluster_ids"]:
            # 这样获取顺便可以验证是否传入非法的集群id
            cluster = clusters.get(id=cluster_id)
            master_ctl_addr = cluster.tendbcluster_ctl_primary_address()
            cluster_config = get_cluster_config(
                cluster.immute_domain,
                cluster.major_version,
                cluster.db_module_id,
                cluster.cluster_type,
                cluster.bk_biz_id,
            )
            mnt_spiders = cluster.proxyinstance_set.filter(
                tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MNT.value
            )
            tdbctl_port = int(master_ctl_addr.split(IP_PORT_DIVIDER)[1])
            engine = get_engine_from_bk_mysql_config(cluster_config)
            sub_pipeline = SubBuilder(self.root_id, self.data)
            sub_pipeline.add_act(
                act_name=_("检查可能阻塞DDL变更的活跃查询"),
                act_component_code=ExecuteDBActuatorScriptComponent.code,
                kwargs=asdict(
                    ExecActuatorKwargs(
                        job_timeout=LONG_JOB_TIMEOUT,
                        exec_ip=master_ctl_addr.split(IP_PORT_DIVIDER)[0],
                        bk_cloud_id=cluster.bk_cloud_id,
                        cluster={
                            "port": tdbctl_port,
                            "just_check_ddl_block": True,
                            "mnt_spider_instance": {
                                tdbctl_port: [
                                    {"host": spider.machine.ip, "port": spider.port} for spider in mnt_spiders
                                ]
                            },
                        },
                        get_mysql_payload_func=MysqlActPayload.get_check_ddl_blocking_payload.__name__,
                    )
                ),
            )
            if engine.lower() == "rocksdb":
                sub_pipeline.add_act(
                    act_name=_("检查 RocksDB gh-ost collation 配置"),
                    act_component_code=CheckRocksDBGhostCollationComponent.code,
                    kwargs={"cluster_id": cluster.id},
                )
                sub_pipeline.add_act(
                    act_name=_("使用工具在线变更DDL"),
                    act_component_code=ExecuteDBActuatorScriptComponent.code,
                    retryable=False,
                    kwargs=asdict(
                        ExecActuatorKwargs(
                            job_timeout=LONG_JOB_TIMEOUT,
                            exec_ip=master_ctl_addr.split(IP_PORT_DIVIDER)[0],
                            bk_cloud_id=cluster.bk_cloud_id,
                            cluster={"port": int(master_ctl_addr.split(IP_PORT_DIVIDER)[1]), "engine": "rocksdb"},
                            get_mysql_payload_func=MysqlActPayload.get_tendbcluster_online_ddl_payload.__name__,
                        )
                    ),
                )
            else:
                sub_pipeline.add_act(
                    act_name=_("执行SQL导入"),
                    act_component_code=ExecuteDBActuatorScriptWithBkJobRecordComponent.code,
                    retryable=False,
                    kwargs=asdict(
                        ExecActuatorKwargs(
                            job_timeout=LONG_JOB_TIMEOUT,
                            exec_ip=master_ctl_addr.split(IP_PORT_DIVIDER)[0],
                            bk_cloud_id=cluster.bk_cloud_id,
                            cluster={"cluster_id": cluster.id, "port": int(master_ctl_addr.split(IP_PORT_DIVIDER)[1])},
                            get_mysql_payload_func=MysqlActPayload.get_import_sqlfile_payload.__name__,
                        )
                    ),
                )
            sub_pipelines.append(
                sub_pipeline.build_sub_process(sub_name=_("[{}]执行SQL变更".format(cluster.immute_domain)))
            )

        p.add_parallel_sub_pipeline(sub_flow_list=sub_pipelines)
        p.run_pipeline(is_drop_random_user=True)

    def sql_semantic_check_flow(self):
        """
        SQL语义检测流程编排，如果是个多集群执行SQL导入，默认拿集群列表第一位的库表结构来检验，加速输出校验结果
        todo 这块涉及到调用bcs来创建临时实例，这块需要怎么考虑兼容跨云管理
        增加单据临时ADMIN账号的添加和删除逻辑
        """

        semantic_check_pipeline = Builder(
            root_id=self.root_id, data=self.data, need_random_pass_cluster_ids=[self.data["cluster_ids"][0]]
        )
        cluster_id = self.data["cluster_ids"][0]
        cluster = self.__get_master_ctl_info(cluster_id)
        remotedb_version, remotedb_ip, remotedb_port = self.__get_remotedb_version_and_instance(cluster_id)

        # 获取 spider 字符集配置
        spider_charset = self.data["charset"]
        spider_module_charset, unused_spider_module_version = get_spider_version_and_charset(
            bk_biz_id=cluster["bk_biz_id"], db_module_id=cluster["db_module_id"]
        )
        if self.data["charset"] == "default":
            spider_charset = spider_module_charset

        # 获取集群中所有不同版本的 Spider Master 及其配置
        spider_versions = self.__get_distinct_spider_versions_with_config(cluster_id, cluster["bk_cloud_id"])

        # 获取 remotedb 的 MySQL 变量配置，用于模拟执行
        start_mysqld_configs = self.__get_storage_start_config(
            ip=remotedb_ip, port=remotedb_port, bk_cloud_id=cluster["bk_cloud_id"]
        )
        # 获取 tdbctl 启动配置：存储层策略 + tc_* 语义白名单（不含 tc_admin）
        tdbctl_start_configs = self.__get_tdbctl_start_config(
            ip=cluster["master_ctl_ip"], port=cluster["port"], bk_cloud_id=cluster["bk_cloud_id"]
        )
        # 添加单据信息回显节点
        semantic_check_pipeline.add_act(
            act_name=_("回显SQL语义检测单据信息"),
            act_component_code=DisplaySemanticCheckInfoComponent.code,
            kwargs={
                "cluster_ids": self.data["cluster_ids"],
                "execute_objects": self.data["execute_objects"],
                "path": self.data["path"],
                "bk_biz_id": self.data["bk_biz_id"],
                "charset": self.data["charset"],
            },
        )
        self._add_semantic_var_consistency_checks(semantic_check_pipeline)
        # Add db-actuator download action to pipeline
        add_db_actuator_download_to_pipeline(
            pipeline=semantic_check_pipeline, bk_cloud_id=cluster["bk_cloud_id"], exec_ip=cluster["master_ctl_ip"]
        )
        # parse db from sqlfile
        sqlfile_list = itertools.chain(*[set(obj["sql_files"]) for obj in self.data["execute_objects"]])
        path = self.data["path"]
        resp = parse_db_from_sqlfile(path=path, files=list(sqlfile_list))
        if resp is None:
            logger.warning("root id:[{}]parse db from sqlfile resp is None,set dump_all to True.".format(self.root_id))
        else:
            cluster.update(merge_resp_to_cluster(resp))
        cluster["execute_objects"] = self.data["execute_objects"]
        cluster["semantic_dump_schema_file_name_suffix"] = self.semantic_dump_schema_file_name_suffix
        semantic_check_pipeline.add_act(
            act_name=_("备份测试库表结构"),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(
                ExecActuatorKwargs(
                    bk_cloud_id=cluster["bk_cloud_id"],
                    exec_ip=cluster["master_ctl_ip"],
                    cluster=cluster,
                    payload_class=SemanticDumpSchemaPayload.payload_class_path(),
                    get_mysql_payload_func=SemanticDumpSchemaPayload.get_semantic_dump_schema_payload.__name__,
                    job_timeout=LONG_JOB_TIMEOUT,
                )
            ),
        )

        semantic_check_pipeline.add_act(
            act_name=_("对SQL文件进行语义测试"),
            act_component_code=SemanticCheckComponent.code,
            kwargs={
                "cluster_type": ClusterType.TenDBCluster,
                "payload": {
                    "uid": self.data["uid"],
                    "mysql_version": remotedb_version,
                    "mysql_charset": spider_charset,
                    "spider_versions": spider_versions,
                    "path": BKREPO_SQLFILE_PATH.format(biz=self.data["bk_biz_id"]),
                    "task_id": self.root_id,
                    "schema_sql_file": self.semantic_dump_schema_file_name,
                    "execute_objects": self.data["execute_objects"],
                    "mysql_start_config": start_mysqld_configs,
                    "tdbctl_start_configs": tdbctl_start_configs,
                },
            },
        )

        semantic_check_pipeline.add_act(
            act_name=_("创建SQL执行单据"),
            act_component_code=CreateTicketComponent.code,
            kwargs={
                "ticket_data": {
                    "is_auto_commit": self.data["is_auto_commit"],
                    "remark": "",
                    "ticket_type": TicketType.TENDBCLUSTER_IMPORT_SQLFILE,
                    "details": {"root_id": self.root_id},
                }
            },
        )

        semantic_check_pipeline.run_pipeline()

    def _add_semantic_var_consistency_checks(self, pipeline) -> None:
        check_acts = []
        for cluster_id in self.data["cluster_ids"]:
            cluster = Cluster.objects.get(id=cluster_id)
            check_acts.append(
                {
                    "act_name": _("检查可能影响变更的参数一致性检查[{}]").format(cluster.immute_domain),
                    "act_component_code": CheckRemoteMasterVarConsistencyComponent.code,
                    "kwargs": {"cluster_id": cluster_id},
                }
            )
        for offset in range(0, len(check_acts), SEMANTIC_VAR_CHECK_BATCH_SIZE):
            wave = check_acts[offset : offset + SEMANTIC_VAR_CHECK_BATCH_SIZE]
            if len(wave) == 1:
                act = wave[0]
                pipeline.add_act(
                    act_name=act["act_name"],
                    act_component_code=act["act_component_code"],
                    kwargs=act["kwargs"],
                )
            else:
                pipeline.add_parallel_acts(acts_list=wave)

    def __get_master_ctl_info(self, cluster_id: int) -> dict:
        cluster = Cluster.objects.get(id=cluster_id)
        logger.info("get master ctl info: {}".format(cluster))
        master_ctl_addr = cluster.tendbcluster_ctl_primary_address()
        master_ctl_ip = master_ctl_addr.split(IP_PORT_DIVIDER)[0]
        master_ctl_port = master_ctl_addr.split(IP_PORT_DIVIDER)[1]
        return {
            "id": cluster_id,
            "bk_biz_id": cluster.bk_biz_id,
            "db_module_id": cluster.db_module_id,
            "bk_cloud_id": cluster.bk_cloud_id,
            "name": cluster.name,
            "port": int(master_ctl_port),
            "master_ctl_ip": master_ctl_ip,
            "semantic_dump_schema_file_name": self.semantic_dump_schema_file_name,
        }

    def __get_remotedb_version_and_instance(self, cluster_id: int) -> tuple:
        """
        获取 remotedb 版本和实例信息

        @param cluster_id: 集群ID
        @return: (version, ip, port) 元组
        """
        cluster = Cluster.objects.get(id=cluster_id)
        remotedb_list = StorageInstance.objects.filter(
            cluster=cluster,
            instance_role__in=[InstanceRole.REMOTE_MASTER],
            status=InstanceStatus.RUNNING,
        ).all()
        if not remotedb_list:
            raise Exception(_("查询remotedb version 失败"))
        logger.info(_("get backend info: {}").format(remotedb_list))
        version = set()
        first_remotedb = None
        for remotedb in remotedb_list:
            # 清理 version 字符串：去除首尾空格和末尾的点号等非法字符
            cleaned_version = remotedb.version.strip().rstrip(".")
            if cleaned_version:
                version.add(cleaned_version)
            if first_remotedb is None:
                first_remotedb = remotedb
        if len(version) > 1:
            raise Exception(_("backend remote 存在多个版本:{}").format(version))

        # 返回第一个 remotedb 的 IP 和端口用于查询变量
        return version.pop(), first_remotedb.machine.ip, first_remotedb.port

    def __get_sql_file_name_list(self) -> list:
        file_list = []
        for obj in self.data["execute_objects"]:
            file_list.extend(obj["sql_files"])
        return file_list

    def __get_storage_start_config(self, ip: str, port: int, bk_cloud_id: int) -> dict:
        """
        获取存储层（Remote）模拟执行启动配置

        @param ip: 实例IP
        @param port: 实例端口
        @param bk_cloud_id: 云区域ID
        @return: 启动配置字典
        """
        origin_var_map = query_mysql_variables(host=ip, port=port, bk_cloud_id=bk_cloud_id)
        return extract_storage_semantic_configs(origin_var_map)

    def __get_tdbctl_start_config(self, ip: str, port: int, bk_cloud_id: int) -> dict:
        """
        获取 Tdbctl 模拟执行启动配置（存储策略 + tc_* 语义白名单，不含 tc_admin）

        @param ip: 实例IP
        @param port: 实例端口
        @param bk_cloud_id: 云区域ID
        @return: 启动配置字典
        """
        origin_var_map = query_mysql_variables(host=ip, port=port, bk_cloud_id=bk_cloud_id)
        return extract_tdbctl_semantic_configs(origin_var_map)

    def __get_spider_start_config(self, ip: str, port: int, bk_cloud_id: int) -> dict:
        """
        获取 Spider 模拟执行启动配置（公共参数 + Spider 专用白名单）

        @param ip: 实例IP
        @param port: 实例端口
        @param bk_cloud_id: 云区域ID
        @return: 启动配置字典
        """
        origin_var_map = query_mysql_variables(host=ip, port=port, bk_cloud_id=bk_cloud_id)
        return extract_spider_semantic_configs(origin_var_map)

    def __get_distinct_spider_versions_with_config(self, cluster_id: int, bk_cloud_id: int) -> list:
        """
        获取集群中所有不同版本的 Spider Master 及其配置

        @param cluster_id: 集群ID
        @param bk_cloud_id: 云区域ID
        @return: [{"version": "3.6.20", "start_config": {...}}, ...]
        """
        cluster = Cluster.objects.get(id=cluster_id)
        # 查询所有 Spider Master 实例
        spider_masters = ProxyInstance.objects.filter(
            cluster=cluster,
            tendbclusterspiderext__spider_role=TenDBClusterSpiderRole.SPIDER_MASTER,
            status=InstanceStatus.RUNNING,
        ).all()

        if not spider_masters:
            raise Exception(_("查询 Spider Master 实例失败"))

        # 按 version 分组，选择每个版本的第一个实例作为参考
        version_instance_map = {}
        for spider in spider_masters:
            cleaned_version = spider.version.strip().rstrip(".") if spider.version else ""
            if cleaned_version and cleaned_version not in version_instance_map:
                version_instance_map[cleaned_version] = spider

        logger.info(_("集群 {} 的 Spider Master 版本列表: {}").format(cluster_id, list(version_instance_map.keys())))

        # 对每个版本获取配置
        spider_versions = []
        for version, spider_instance in version_instance_map.items():
            start_config = self.__get_spider_start_config(
                ip=spider_instance.machine.ip,
                port=spider_instance.port,
                bk_cloud_id=bk_cloud_id,
            )
            spider_versions.append(
                {
                    "version": version,
                    "start_config": start_config,
                }
            )

        return spider_versions
