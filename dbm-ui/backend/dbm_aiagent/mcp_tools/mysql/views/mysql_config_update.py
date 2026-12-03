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

from django.utils.translation import gettext_lazy as _
from rest_framework.response import Response

from backend.dbm_aiagent.mcp_tools.common.auth_parser.base import auth_parse_clusters
from backend.dbm_aiagent.mcp_tools.constants import DBMMCPTags, DBMMcpTools
from backend.dbm_aiagent.mcp_tools.decorators import mcp_tools_api_decorator
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpUsernameNotFoundException
from backend.dbm_aiagent.mcp_tools.mysql.auth_parser.partition import auth_parse_partition_configs
from backend.dbm_aiagent.mcp_tools.mysql.impl.create_table_partition_conf import create_table_partition_conf_batch
from backend.dbm_aiagent.mcp_tools.mysql.impl.mysql_config_update import update_mysql_config
from backend.dbm_aiagent.mcp_tools.mysql.serializers.create_table_partition_conf import (
    PARTITION_TYPE_HELP,
    CreateTablePartitionConfBatchInputSerializer,
    CreateTablePartitionConfBatchOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.mysql.serializers.mysql_config_update import (
    UpdateMysqlConfigInputSerializer,
    UpdateMysqlConfigOutputSerializer,
)
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import RejectPermission
from backend.iam_app.handlers.drf_perm.mcp import McpClusterOperatePermission, McpIsDbaPermission


class MySQLConfigUpdateMcpToolsViewSet(McpToolsViewSet):
    default_permission_class = [RejectPermission()]

    @mcp_tools_api_decorator(
        description=str(
            _(
                """修改 MySQL 集群周边工具的配置
支持修改的配置类型（conf_type):
- backup: 备份配置，conf_file 可选值为 binlog_rotate.yaml / dbbackup.ini / dbbackup.options
  - 修改备份开始时间: conf_file=dbbackup.options, conf_name=CrontabTime, conf_value="3 5 * * *"
  - 修改备份类型: conf_file=dbbackup.ini, conf_name=Public.BackupType, conf_value=logical (physical)
- mysql_monitor: 监控配置，conf_file 固定为 items-config.yaml
- checksum: 校验配置，conf_file 固定为 checksum.yaml
  - 关闭数据校验: conf_file=checksum.yaml, conf_name=enable, conf_value=false
仅支持修改集群级别（cluster）的配置
"""
            )
        ),
        request_slz=UpdateMysqlConfigInputSerializer,
        response_slz=UpdateMysqlConfigOutputSerializer,
        permission_classes=[McpClusterOperatePermission, McpIsDbaPermission],
        mcp_auth_parser=auth_parse_clusters,
        tags=[DBMMCPTags.WRITE],
        mcp=[DBMMcpTools.MYSQL_CONFIG],
        name_prefix="mysql_config",
    )
    def update_mysql_config(self, request, *args, **kwargs):
        bk_biz_id = self.get_param("bk_biz_id")
        cluster_domain = self.get_param("cluster_domain")
        conf_type = self.get_param("conf_type")
        conf_file = self.get_param("conf_file")
        conf_name = self.get_param("conf_name")
        conf_value = self.get_param("conf_value")

        return Response(
            update_mysql_config(
                bk_biz_id=bk_biz_id,
                cluster_domain=cluster_domain,
                conf_type=conf_type,
                conf_file=conf_file,
                conf_name=conf_name,
                conf_value=conf_value,
            )
        )

    @mcp_tools_api_decorator(
        description=str(
            _(
                "创建 MySQL 分区 v2 配置（tendbsingle / tendbha / tendbcluster），"
                "写入分区服务 /partition/v2/mcp_create_conf。"
                "configs 是完整分区配置数组，每条独立校验和写入；一条失败不影响已经成功的条目。"
                "默认只创建配置。execute=true 时该条创建成功后立即发起执行单据："
                "tendbsingle、tendbha 为 MYSQL_PARTITION_V2，tendbcluster 为 TENDBCLUSTER_PARTITION_V2。"
                "tendbcluster 的 db_name 填逻辑库名，不要带分片后缀；执行时会按分片拼成 库名_分片号。"
                "partition_column_type 可不传，不传则按实例字段 data_type 补齐；传入则必须与实例 data_type 一致。"
                "{partition_type_help}"
            ).format(partition_type_help=PARTITION_TYPE_HELP)
        ),
        request_slz=CreateTablePartitionConfBatchInputSerializer,
        response_slz=CreateTablePartitionConfBatchOutputSerializer,
        permission_classes=[McpClusterOperatePermission],
        mcp_auth_parser=auth_parse_partition_configs,
        tags=[DBMMCPTags.WRITE],
        mcp=[DBMMcpTools.MYSQL_CONFIG],
        name_prefix="mysql_config",
    )
    def create_table_partition_conf(self, request, *args, **kwargs):
        username = request.user.username
        if not username:
            raise DBMMcpUsernameNotFoundException()

        return Response(create_table_partition_conf_batch(self.get_param("configs"), username))
