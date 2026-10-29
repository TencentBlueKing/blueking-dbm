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

from backend import env

# 智能体配置
BK_APIGW_MCP_TIMEOUT = 300
AIDEV_AGENT = "aidev_agent.services.common_agent.CommonQAAgent"
AIDEV_RESOURCE_MANAGER = "backend.dbm_aiagent.agent.configs.manager.DBMAgentResourceManager"
AGENT_APP_CODE = env.BK_AIDEV_AGENT_APP_CODE or env.APP_CODE
AGENT_APP_SECRET = env.BK_AIDEV_AGENT_APP_SECRET or env.SECRET_KEY
BK_AIDEV_APIGW_ENDPOINT = env.BK_AIDEV_APIGW_ENDPOINT

# 对话投递配置，环境变量名与 aidev_bkplugin.settings 一致；SDK 只从 Django settings 读取
# 未配置 MESSAGE_REDIS_URL 时 SDK 只有进程内存队列，无法投递 Celery，默认在当前进程执行
BKAI_CHAT_USE_CELERY = os.environ.get("BKAPP_CHAT_USE_CELERY", "1" if env.MESSAGE_REDIS_URL else "0") == "1"
BKAI_CHAT_QUEUE_TIMEOUT = int(os.environ.get("BKAPP_CHAT_QUEUE_TIMEOUT", "300"))
BKAI_CHAT_WAIT_TIMEOUT = int(os.environ.get("BKAPP_CHAT_WAIT_TIMEOUT", "1800"))

# 智能体客服渠道
CHAT_GROUP_ENABLED = os.environ.get("CHAT_GROUP_ENABLED") == "1"
CHAT_GROUP_STAFF = os.environ.get("CHAT_GROUP_STAFF")
CHAT_GROUP_STAFF = [i.strip() for i in CHAT_GROUP_STAFF.split(",")] if CHAT_GROUP_STAFF else []
CHAT_GROUP_TYPE = os.environ.get("CHAT_GROUP_TYPE", "qyweixin_chat_group")

# 开启MCP server
BK_APIGW_STAGE_ENABLE_MCP_SERVERS = env.BK_APIGW_STAGE_ENABLE_MCP_SERVERS
BK_APIGW_STAGE_MCP_SERVERS = [
    {
        "name": "dbm-mcp",
        "description": "dbm-mcp",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["dbm"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-query",
        "description": """mysql relate information query, such as
        1. mysql instance status, include run-time variables, status, explain sql and so on
        2. tendbsingle/tendbha/tendbcluster cluster info""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-mysql-slowlog", "ai-mysql-inspect"],
        "labels": ["mysql-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-bill",
        "description": """create mysql bill""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mysql-bill"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-slowlog",
        "description": """query mysql slow logs, include slow logs list and slow log detail""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-mysql-slowlog", "ai-mysql-inspect"],
        "labels": ["mysql-slowlog"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-metrics",
        "description": """query mysql metrics like cpu usage, qps summary,
        slow queries count,connections,threads_running""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-mysql-slowlog", "ai-mysql-inspect"],
        "labels": ["mysql-metrics"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-capacity",
        "description": """query mysql capacity info""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-mysql-inspect"],
        "labels": ["mysql-capacity"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-log",
        "description": """query mysql log info""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mysql-log"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-config",
        "description": """query or update mysql tools's config, like backup, mysql_monitor, checksum,
        and create mysql partition v2 config""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mysql-config"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mysql-backup",
        "description": """query mysql backup""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mysql-backup"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "dbmeta-query",
        "description": """query dbm meta info""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent", "ai-mysql-slowlog", "ai-mysql-inspect"],
        "labels": ["dbmeta-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "sqlserver-query",
        "description": """sqlserver relate information query, such as
        1. query result has slow queries count, query_time, rows_scan,rows_sent
        2. need cluster_domain and instance_role provided
        """,
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["sqlserver-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "sqlserver-bill",
        "description": """create sqlserver bill""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["sqlserver-bill"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "title": "数据库管理-SQL语法检查",
        "name": "sql-syntax-check",
        "description": """SQL syntax check and validation services for TenDBHA/TenDBCluster.
        SQL语法检查与验证服务，适用于TenDBHA/TenDBCluster集群。

        Features / 功能:
        1. Validate SQL syntax across MySQL 5.5/5.6/5.7/8.0 versions - 支持多版本MySQL语法验证
        2. Check DBM platform constraints (banned commands, high-risk operations) - 检查DBM平台约束（禁用命令、高风险操作）
        3. SQL statement/file compatibility checking - SQL语句/文件兼容性检查
        4. Parse SQL file statement types and ALTER/DROP/TRUNCATE tables - 解析SQL文件语句类型与ALTER/DROP/TRUNCATE表

        Use Cases / 使用场景:
        - Validate SQL before execution to prevent syntax errors - 执行前验证SQL防止语法错误
        - Check SQL compatibility across different MySQL versions - 检查SQL在不同MySQL版本的兼容性
        - Detect banned commands (e.g., TRUNCATE) and high-risk operations (e.g., DROP DATABASE) - 检测禁用命令和高风险操作
        """,
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["sql-syntax-check"],
        "category_names": ["Automation"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": True,
        # OAuth2 公开客户端(bk_app_code=public)/个人客户端(bk_app_code=personal)授权
        "oauth2_public_client_enabled": True,
        "oauth2_personal_client_enabled": True,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "ticket-op",
        "description": """dbm 单据通用操作. 提单不在这里""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent", "ai-mysql-inspect"],
        "labels": ["ticket-op"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "resource-query",
        "description": """DB resource management services, including:
        1. Query resource request parameters by bill_id or task_id
        2. Resource allocation and management
        """,
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["resource-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "redis-query-meta",
        "description": """redis meta query. """,
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-query-meta"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "redis-query-status",
        "description": """ redis instance running info.""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-query-status"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "redis-query-log",
        "description": """redis的日志查询服务""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-query-log"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": True,
        # 自动发现并填充该 MCP 服务器对应的工具
        # OAuth2 公开客户端(bk_app_code=public)/个人客户端(bk_app_code=personal)授权
        "oauth2_public_client_enabled": True,
        "oauth2_personal_client_enabled": True,
        "tools": [],
    },
    {
        "name": "redis-query-alarm",
        "description": """redis的告警查询服务""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-query-alarm"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "redis-bill",
        "description": """create redis bill""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-bill"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "redis-capacity",
        "description": """Redis 容量评估（MIP Action 查询/重评、容量分析、集群规格与可支持 QPS）""",
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["redis-capacity"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "redis-job",
        "description": """Redis Job platform operation services""",
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-job"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "redis-metrics",
        "description": """Redis Metrics tools""",
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-metrics"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "redis-reports",
        "description": """Redis reports query tools""",
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent"],
        "labels": ["redis-reports"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "alarm-query",
        "description": """收集DBM集群的告警记录""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-tendis-agent", "ai-mysql-inspect"],
        "labels": ["alarm-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "dbmeta-update",
        "description": """Database metadata update services for DBM platform.
        DBM平台数据库元数据更新服务。
        Constraints / 约束条件:
        - Only business DBA primary can perform update operations - 只有业务 DBA 主负责人可执行更新操作
        """,
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["dbmeta-update"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "kafka-query-meta",
        "description": """Kafka cluster meta information query services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["kafka-query-meta"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "kafka-bill",
        "description": """Kafka bill creation services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["kafka-bill"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "kafka-metrics",
        "description": """Kafka cluster monitoring metrics query services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["kafka-metrics"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "mongodb-mcp",
        "description": """Aggregated MongoDB MCP server: include mongodb-meta/mongodb-log/mongodb-metrics/mongodb-alarm tools""",
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mongodb-mcp"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "mongodb-bill",
        "description": """Create MongoDB cluster apply tickets: replica set and sharded cluster deployment.
        MongoDB 副本集/分片集群部署单据。""",
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mongodb-bill"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "host-decommission-query",
        "description": """Cluster decommission information query services for DBA only.
        根据单个 IP 查询主机所属集群的裁撤相关信息，仅 DBA 可调用。
        """,
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["host-decommission-query"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "host-performance-query",
        "description": """Host hardware and baseline performance query: by IP (DBA) or by cluster/domain
        with optional instance_roles filter. Returns machine summary, host baseline, and per-mount disk baselines.
        主机硬件与基线性能查询：按 IP（DBA）或按集群/域名及可选实例角色过滤，返回主机摘要、机型基线与各挂载点磁盘基线。
        """,
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["host-performance-query"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "taskflow-query",
        "description": """Task flow query services for DBM.

        Features:
        1. Query the last failed node's error logs by task flow root_id
        2. List failed task flow root_ids by date range and ticket type

        Use Cases:
        - Diagnose task flow failures by retrieving error logs of the last failed node
        - Batch query failed task flows within a specified time range for troubleshooting
        """,
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["taskflow-query"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "kafka-toolbox",
        "description": """Kafka toolbox services for executing Kafka CLI commands on broker nodes,
        including topic/consumer-group inspection and topic config management""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["kafka-toolbox"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "title": "数据库管理-公共服务",
        "name": "dbm-public-market",
        "description": """dbm 公共服务""",
        # 仅面向外部 OAuth 客户端（所含工具均已存在于内部 MCP Server 中），不绑定给内部 Agent，避免无用户态后台调用失败
        "target_app_codes": [env.APP_CODE],
        "labels": ["dbm-public-market"],
        "category_names": ["Automation"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": True,
        # OAuth2 公开客户端(bk_app_code=public)/个人客户端(bk_app_code=personal)授权
        "oauth2_public_client_enabled": True,
        "oauth2_personal_client_enabled": True,
        # 强制网关校验用户身份（同步网关时自动克隆 /public/ 独立资源并开启 userVerifiedRequired，不影响内部 server 应用态调用）
        "user_verified_required": True,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "title": "mysql-sensitive",
        "name": "mysql-sensitive",
        "description": """mysql 敏感服务""",
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["mysql-sensitive"],
        "status": 1,
        "is_public": False,
        "tools": [],
    },
    {
        "name": "ai-report",
        "description": """read or write ai report with markdown/html format""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-mysql-slowlog", "ai-mysql-inspect"],
        "labels": ["ai-report"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "resource-pool",
        "description": """resource pool host query and operate """,
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["resource-pool"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "resource-replenish",
        "description": """resource host replenish""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["resource-replenish"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "bkcc-wrap",
        "description": """bkcc api wrap""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["bkcc-wrap"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "bkjob-wrap",
        "description": """bkjob api wrap, include fast execute script and query job result""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm", "ai-mysql-inspect"],
        "labels": ["bkjob-wrap"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "cluster-portrait",
        "description": """集群画像基础mcp工具集合""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["cluster-portrait"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "pulsar-query-meta",
        "description": """Pulsar cluster meta information query services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["pulsar-query-meta"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "pulsar-bill",
        "description": """Pulsar bill creation services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["pulsar-bill"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "pulsar-metrics",
        "description": """Pulsar cluster monitoring metrics query services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["pulsar-metrics"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "pulsar-toolbox",
        "description": """Pulsar toolbox services for executing pulsar-admin CLI commands on broker nodes,
        including tenant/namespace/topic inspection and subscription backlog analysis""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["pulsar-toolbox"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "es-query-meta",
        "description": """Elasticsearch cluster meta information query services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["es-query-meta"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "es-bill",
        "description": """Elasticsearch bill creation services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["es-bill"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "es-metrics",
        "description": """Elasticsearch cluster monitoring metrics query services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["es-metrics"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "es-readonly-api",
        "description": """Elasticsearch readonly API query services via bkjob curl GET""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["es-readonly-api"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "doris-metrics",
        "description": """Doris cluster monitoring metrics query services, covering FE/BE system resources
        and Doris internal metrics such as capacity, JVM heap, query error rate, transaction,
        metadata editlog latency and compaction score""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["doris-metrics"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "doris-query-meta",
        "description": """Doris cluster meta information query services, covering business and cluster
        discovery, cluster overview with per-role node counts and machine specs, and spec search.
        Meta data only, no monitoring metrics: use doris-metrics for usage and capacity""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["doris-query-meta"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "doris-slow-query",
        "description": """Doris slow query analysis services. Query the cluster audit log
        and SHOW CREATE TABLE through a fixed read-only actuator action. Partition
        definitions are clipped. No arbitrary SQL is accepted""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["doris-slow-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "hdfs-metrics",
        "description": """HDFS cluster monitoring metrics query services, covering NameNode/DataNode system
        resources and HDFS internal metrics such as filesystem capacity usage, corrupt and missing blocks,
        uncheckpointed transactions, DataNode last contact, NameNode active/standby state, DataNode JVM heap,
        Xceiver connections and RPC queue time. NameNode specific metrics are pinned to the active NameNode""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["hdfs-metrics"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "hdfs-query-meta",
        "description": """HDFS cluster meta information query services, covering business and cluster
        discovery, cluster overview with per-role node counts across namenode/datanode/journalnode/zookeeper
        and machine specs, per-node details (ip, port, instance_id, bk_host_id, bk_cloud_id) filtered by role
        or ip, and spec search. Meta data only, no monitoring metrics: use hdfs-metrics for usage and capacity""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["hdfs-query-meta"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "hdfs-toolbox",
        "description": """HDFS toolbox for iceberg directory statistics. Runs hdfs commands on a DataNode and
        only covers /data/iceberg/warehouse (database dirs are its children, table dirs are their children).
        Lists database dirs (at most the first 100 by name), lists table dirs of one database (at most the
        first 100 by name), and reports the size of up to 20 named table dirs, including replica disk usage.
        All tools are asynchronous: each submit tool returns a job_instance_id, and hdfs_toolbox_query_result
        returns running, succeeded with the result, or failed. Only one toolbox task per cluster at a time;
        the cluster lock and the job timeout are both 5 minutes""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["hdfs-toolbox"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "kafka-rebalance-control",
        "description": """Kafka rebalance ticket progress query and throttle control services""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["kafka-rebalance-control"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "oracle-query",
        "description": """Oracle database read-only query tools, including:
        1. basic info (instance overview, version, init parameters)
        2. instance status health check
        3. session & activity (active sessions, blocking chain, long running queries)
        4. performance analysis (top SQL by CPU/IO, wait events, SQL plan)
        5. capacity (tablespace, undo, SGA/PGA)
        6. health check (alert log errors)
        7. AWR reports (snapshots list, generate AWR HTML report, gated by ORACLE_ENABLE_AWR)""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["oracle-query"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
    {
        "name": "team2admin-mcp",
        "description": """Team2 DBA admin MCP tools, including:
        1. generic ticket submission for whitelisted ticket types (REDIS_CLUSTER_APPLY, REDIS_SCALE_UPDOWN, REDIS_KEYSTAT)
        2. inspection report queries by db_type (redis/mongodb), supporting platform-wide queries and pagination
        3. cluster tag management (update/add/remove)
        4. redis keystat (memory analysis) report queries (records, details, big-key rank)
        5. redis cluster shard distribution (seg_range, master/slave, machine idc/rack)""",
        # 主动授权 app_code
        "target_app_codes": [env.APP_CODE, "ai-dbm"],
        "labels": ["team2admin-mcp"],
        # 是否启用：1-启用，0-停止
        "status": 1,
        # 是否公开
        "is_public": False,
        # 自动发现并填充该 MCP 服务器对应的工具
        "tools": [],
    },
]

__all__ = [
    "BK_APIGW_MCP_TIMEOUT",
    "BK_APIGW_STAGE_ENABLE_MCP_SERVERS",
    "BK_APIGW_STAGE_MCP_SERVERS",
    "AIDEV_AGENT",
    "AIDEV_RESOURCE_MANAGER",
    "AGENT_APP_CODE",
    "AGENT_APP_SECRET",
    "BK_AIDEV_APIGW_ENDPOINT",
    "BKAI_CHAT_USE_CELERY",
    "BKAI_CHAT_QUEUE_TIMEOUT",
    "BKAI_CHAT_WAIT_TIMEOUT",
    "CHAT_GROUP_ENABLED",
    "CHAT_GROUP_STAFF",
    "CHAT_GROUP_TYPE",
]
