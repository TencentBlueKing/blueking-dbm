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
from dataclasses import asdict
from typing import Dict, Optional

from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.flow.consts import LONG_JOB_TIMEOUT
from backend.flow.engine.bamboo.scene.common.builder import Builder
from backend.flow.engine.bamboo.scene.common.download_file import add_db_actuator_download_act
from backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator import expand_scope_tables
from backend.flow.plugins.components.collections.mysql.dts.rewrite_schema import MysqlDtsRewriteSchemaComponent
from backend.flow.plugins.components.collections.mysql.exec_actuator_script import ExecuteDBActuatorScriptComponent
from backend.flow.utils.mysql.common.mysql_cluster_info import get_version_and_charset
from backend.flow.utils.mysql.dts.migrate_helper import resolve_cluster_master_endpoint
from backend.flow.utils.mysql.dts.migrate_plan import _parse_sync_scope
from backend.flow.utils.mysql.dts.schema_file import dts_schema_bkrepo_dir, is_valid_sql_file_name
from backend.flow.utils.mysql.mysql_act_dataclass import ExecActuatorKwargs
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload

logger = logging.getLogger("flow")


class MysqlDtsExportSchemaFlow:
    """导出迁移表结构 Flow：按同步范围从源 TenDBHA / TenDBSingle 集群导出表结构 DDL，经模拟执行改写分片键后上传 bkrepo。

    scene 测试接口直接触发（不挂迁移流程），ticket_data 需透传以下调用参数：
    - bk_biz_id / cluster_id：业务 ID 与源 TenDBHA / TenDBSingle 集群 ID；
    - sync_scope：库表范围，构建期展开为精确库表，避免运行期再做 DRS 查询；
    - ticket_type：Builder 推导 db_type 及随机账号所需，必填；
    - created_by：Builder 写入 pipeline 的创建人；
    - file_name：可选，缺省为 {root_id}_schema.sql；
    - ticket_id：可选，未传时 uid 回退为 root_id。
    job_root_id 由 Builder 按 root_id 补齐；随机账号由 Builder 按 need_random_pass_cluster_ids 创建并回收。
    导出阶段先上传原始文件 {stem}_raw.sql，再调用模拟执行 rewrite 接口改写并上传最终产物 {file_name}，
    既保持上游固定路径契约不变，又保证改写节点重试幂等，便于「导出 → 页面编辑 → 写回 → 迁移预建表」闭环。
    """

    def __init__(self, root_id: str, data: Optional[Dict]):
        self.root_id = root_id
        self.data = data

    def run_flow(self):
        self.data.setdefault("uid", self.data.get("ticket_id") or self.root_id)
        bk_biz_id = int(self.data["bk_biz_id"])
        cluster = Cluster.objects.filter(id=self.data["cluster_id"]).first()
        # 场景测试接口和业务接口都会进到这里。必须按业务归属拒绝，避免跨业务在源主库建临时账号并导出表结构。
        if not cluster or cluster.bk_biz_id != bk_biz_id:
            raise ValueError(_("集群 {} 不存在或不属于业务 {}").format(self.data["cluster_id"], bk_biz_id))
        if cluster.cluster_type not in (ClusterType.TenDBHA, ClusterType.TenDBSingle):
            raise ValueError(_("导出表结构仅支持 TenDBHA/TenDBSingle 源集群，实际为 {}").format(cluster.cluster_type))
        bk_cloud_id = cluster.bk_cloud_id
        master_ip, master_port = resolve_cluster_master_endpoint(cluster)

        # 构建期把同步范围展开为精确库表（与迁移单据校验同源），避免运行期再做一次 DRS 交互
        sync_scope = _parse_sync_scope(self.data["sync_scope"])
        db_tables = expand_scope_tables(cluster.id, sync_scope, bk_biz_id)
        # 注意：special_tbls 空 tbls 在 Go 侧语义为「导出整库」，这里必须过滤掉无匹配表的库
        special_tbls = [{"db_name": db, "tbls": tables} for db, tables in db_tables.items() if tables]
        if not special_tbls:
            raise ValueError(_("同步范围未展开到任何库表，请检查范围配置"))

        file_name = self.data.get("file_name") or f"{self.root_id}_schema.sql"
        if not is_valid_sql_file_name(file_name):
            raise ValueError(_("文件名 {} 非法：仅允许字母、数字、点、下划线、横线，且必须以 .sql 结尾").format(file_name))
        # 中间文件按 root_id 隔离，避免同名 file_name 的并发导出互相覆盖
        raw_file_name = f"{self.root_id}_raw.sql"
        upload_path = dts_schema_bkrepo_dir(bk_biz_id)
        # 源集群字符集与版本，供 mysqldump 导出与表结构改写语法解析使用
        charset, db_version = get_version_and_charset(bk_biz_id, cluster.db_module_id, cluster.cluster_type)
        # 优先使用集群元数据主版本，缺失时回退到模块配置版本
        mysql_version = (getattr(cluster, "major_version", "") or "").strip() or (db_version or "").strip()

        # dbactuator 用 J_{root_id} 临时账号连源库，需由 Builder 创建并授权、结束后回收
        pipeline = Builder(root_id=self.root_id, data=self.data, need_random_pass_cluster_ids=[cluster.id])
        # 下发 dbactuator 到源 Master
        act_list = []
        add_db_actuator_download_act(act_list, bk_cloud_id, [master_ip])
        pipeline.add_parallel_acts(acts_list=act_list)

        pipeline.add_act(
            act_name=_("导出表结构并上传 bkrepo"),
            act_component_code=ExecuteDBActuatorScriptComponent.code,
            kwargs=asdict(
                ExecActuatorKwargs(
                    job_timeout=LONG_JOB_TIMEOUT,
                    exec_ip=master_ip,
                    bk_cloud_id=bk_cloud_id,
                    cluster={
                        "port": master_port,
                        "charset": charset,
                        "dump_dbs": list(db_tables),
                        "special_tbls": special_tbls,
                        "backup_file_name": raw_file_name,
                        "upload_path": upload_path,
                    },
                    get_mysql_payload_func=MysqlActPayload.get_dts_export_schema_payload.__name__,
                )
            ),
        )
        pipeline.add_act(
            act_name=_("改写表结构并上传 bkrepo"),
            act_component_code=MysqlDtsRewriteSchemaComponent.code,
            kwargs={
                "bk_repo_base_path": upload_path,
                "sql_file": raw_file_name,
                "upload_path": upload_path,
                "upload_file_name": file_name,
                "version": mysql_version,
            },
        )
        pipeline.run_pipeline(is_drop_random_user=True)
        logger.info(
            "dts export schema pipeline started, root_id=%s, raw_file=%s/%s, file=%s/%s",
            self.root_id,
            upload_path,
            raw_file_name,
            upload_path,
            file_name,
        )
