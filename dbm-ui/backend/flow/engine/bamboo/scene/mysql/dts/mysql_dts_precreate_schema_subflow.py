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
import os
import posixpath
from dataclasses import asdict

from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.constants import IP_PORT_DIVIDER
from backend.core import consts
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.flow.consts import LONG_JOB_TIMEOUT
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.download_file import add_db_actuator_download_act
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.dts.migrate_plan import DtsMigratePlan, DtsTaskSpec
from backend.flow.utils.mysql.mysql_act_dataclass import DownloadMediaKwargs, ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload
from backend.flow.utils.spider.spider_bk_config import get_spider_version_and_charset
from backend.ticket.constants import TicketType

# import-sql-file 的执行入口库：平台 tdbctl 实例必然存在 test 库，
# 且系统库过滤（GetGcsSystemDatabasesIgnoreTest）保留 test 可匹配
EXEC_ENTRY_DB = "test"


def mysql_dts_precreate_schema_subflow(
    *,
    root_id: str,
    bk_biz_id: int,
    ticket_id: int,
    task_spec: DtsTaskSpec,
    migrate_plan: DtsMigratePlan,
    creator: str = "",
) -> SubBuilder:
    """预建表子流程：把编辑后的表结构文件下发到目标集群 ctl primary，整文件执行一遍建表。

    import-sql-file 会把文件对 dbnames 匹配到的每个库各执行一遍，因此只给 test
    库一个入口保证整文件恰好执行一遍；文件自带的 CREATE DATABASE IF NOT EXISTS
    与 USE 完成建库和库级路由，无需额外预建库。
    """
    schema_file_path = task_spec.dts_task_config.schema_file_path
    cluster = Cluster.objects.get(id=task_spec.target_cluster_id)
    if cluster.cluster_type != ClusterType.TenDBCluster:
        raise ValueError(_("schema_file_path 预建表仅支持目标集群为 TenDBCluster，实际为 {}").format(cluster.cluster_type))
    ctl_ip, ctl_port = cluster.tendbcluster_ctl_primary_address().split(IP_PORT_DIVIDER)
    bk_cloud_id = cluster.bk_cloud_id

    # 目标集群字符集，作为 mysql client 执行文件的会话字符集
    charset, spider_version = get_spider_version_and_charset(bk_biz_id, cluster.db_module_id)
    file_path_suffix = "dts_precreate_{}".format(root_id)
    sql_path = os.path.join(consts.BK_PKG_INSTALL_PATH, file_path_suffix) + "/"

    # TransFile 的文件列表直接取 bkrepo 原始文件（目录 + 文件名）
    file_dir, file_name = posixpath.split(schema_file_path)

    sub = SubBuilder(
        root_id=root_id,
        data={
            "bk_biz_id": bk_biz_id,
            "ticket_id": ticket_id,
            "uid": ticket_id,
            "creator": creator,
            "created_by": creator,
            "root_id": root_id,
            # 复用 TENDBCLUSTER_IMPORT_SQLFILE 规则，仅对目标集群 tdbctl primary 创建/回收 J_{root_id} 临时账号
            "ticket_type": TicketType.TENDBCLUSTER_IMPORT_SQLFILE.value,
            # 以下键供 get_import_sqlfile_payload 从 global_data(ticket_data) 读取
            "sql_path": sql_path,
            "file_path_suffix": file_path_suffix,
            "file_base_dir": consts.BK_PKG_INSTALL_PATH,
            "charset": charset,
            # 单入口整文件执行一遍：test 仅作 -D 默认库，USE 语句会覆盖路由到目标库
            "execute_objects": [
                {
                    "line_id": 1,
                    "sql_files": [file_name],
                    "ignore_dbnames": [],
                    "dbnames": [EXEC_ENTRY_DB],
                }
            ],
        },
        need_random_pass_cluster_ids=[cluster.id],
    )

    # 下发 dbactuator + 表结构文件到 ctl primary
    act_list = []
    add_db_actuator_download_act(act_list, bk_cloud_id, [ctl_ip])
    act_list.append(
        {
            "act_name": _("下发表结构文件"),
            "act_component_code": TransFileComponent.code,
            "kwargs": asdict(
                DownloadMediaKwargs(
                    bk_cloud_id=bk_cloud_id,
                    exec_ip=[ctl_ip],
                    file_target_path=sql_path,
                    file_list=GetFileList(db_type=DBType.MySQL).mysql_import_sqlfile(
                        path=file_dir, filelist=[file_name]
                    ),
                )
            ),
        }
    )
    sub.add_parallel_acts(acts_list=act_list)

    # 经 ctl primary 执行建表，DDL 由 tdbctl 广播到 spider/remote，分片键在 DDL 注释中生效
    sub.add_act(
        act_name=_("执行预建表"),
        act_component_code=ExecuteDBActuatorScriptComponent.code,
        retryable=False,
        kwargs=asdict(
            ExecActuatorKwargs(
                job_timeout=LONG_JOB_TIMEOUT,
                exec_ip=ctl_ip,
                bk_cloud_id=bk_cloud_id,
                cluster={"cluster_id": cluster.id, "port": int(ctl_port)},
                get_mysql_payload_func=MysqlActPayload.get_import_sqlfile_payload.__name__,
            )
        ),
    )
    # 预建表完成后立即回收 tdbctl primary 上的临时作业账号，避免高权限账号在长周期迁移期间滞留
    sub.reduce_random_pass_act()
    return sub
