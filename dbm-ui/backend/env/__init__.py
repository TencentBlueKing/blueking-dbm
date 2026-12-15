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
from urllib.parse import quote

from bkcrypto.constants import AsymmetricCipherType, SymmetricCipherType

from .apigw_domains import *  # pylint: disable=wildcard-import
from .apm import *  # pylint: disable=wildcard-import
from .bklog import *  # pylint: disable=wildcard-import
from .bkrepo import *  # pylint: disable=wildcard-import
from .dev import *  # pylint: disable=wildcard-import
from .nameservice import *  # pylint: disable=wildcard-import
from .sync_meta import *  # pylint: disable=wildcard-import
from .tools import *  # pylint: disable=wildcard-import

APP_CODE = get_type_env(key="APP_ID", default="bk-dbm", _type=str)
SECRET_KEY = get_type_env(key="APP_TOKEN", default="xxxx", _type=str)
# 租户配置（前置以便 BK_ADMIN_USERNAME 按是否开启租户决定默认值）
ENABLE_MULTI_TENANT_MODE = get_type_env(key="ENABLE_MULTI_TENANT_MODE", _type=bool, default=False)
BK_TENANT_ID = get_type_env(key="BK_TENANT_ID", _type=str, default="")
# 蓝鲸平台默认管理员登录名（内部配置，禁止业务代码直接引用；请统一通过 get_admin_user() 获取真实管理员用户名）：
# - 无租户环境（BK_TENANT_ID 为空）等同于实际 bk_username，默认 admin
# - 开启租户环境（BK_TENANT_ID 不为空）为管理员 login_name，需经用户管理接口换取真实 user_id，默认 bk_admin
# - 同时兼容开发者中心 PaaS 注入的 BKPAAS_ADMIN_USERNAME
_BK_ADMIN_LOGIN_NAME = (
    get_type_env(key="BK_ADMIN_USERNAME", default="", _type=str)
    or get_type_env(key="BKPAAS_ADMIN_USERNAME", default="", _type=str)
    or ("bk_admin" if BK_TENANT_ID else "admin")
)
# 环境允许跨域的域名
CORS_ALLOWED_ORIGINS = get_type_env(key="CORS_ALLOWED_ORIGINS", default=[], _type=list)

RUN_VER = get_type_env(key="RUN_VER", default="open", _type=str)
RIO_TOKEN = get_type_env(key="RIO_TOKEN", default="", _type=str)


# ================ Redis 配置 ========================================================================================
def build_redis_url(db: int) -> str:
    # 密码需 URL 编码，否则含 @ / : 等字符时连接串解析错误；redis-py 与 kombu 解析时会解码
    auth = f":{quote(REDIS_PASSWORD, safe='')}@" if REDIS_PASSWORD else ""
    return f"redis://{auth}{REDIS_HOST}:{REDIS_PORT}/{db}"


def get_redis_url_env(key: str, db: int) -> str:
    """显式配置优先；未配置或配置为空字符串时由 REDIS_* 拼接"""
    return get_type_env(key=key, default="", _type=str) or build_redis_url(db)


REDIS_HOST = get_type_env(key="REDIS_HOST", _type=str, default="localhost")
REDIS_PORT = get_type_env(key="REDIS_PORT", _type=int, default=6379)
REDIS_PASSWORD = get_type_env(key="REDIS_PASSWORD", _type=str, default="")
# 未显式配置 BROKER_URL / CACHE_URL 时，按以下 db 编号拼接
BROKER_REDIS_DB = get_type_env(key="BROKER_REDIS_DB", _type=int, default=0)
CACHE_REDIS_DB = get_type_env(key="CACHE_REDIS_DB", _type=int, default=1)
# Redis 开发最佳实践文档地址(内网iwiki),开源环境默认留空,内网环境通过环境变量 REDIS_DEV_BEST_PRACTICE_URL 配置
REDIS_DEV_BEST_PRACTICE_URL = get_type_env(key="REDIS_DEV_BEST_PRACTICE_URL", _type=str, default="")
BROKER_URL = get_redis_url_env("BROKER_URL", BROKER_REDIS_DB)
CACHE_URL = get_redis_url_env("CACHE_URL", CACHE_REDIS_DB)
# aidev redis缓存配置
MESSAGE_REDIS_URL = get_type_env(key="MESSAGE_REDIS_URL", _type=str, default="")
# Dispatch 队列 Redis 池：逗号分隔的 URL 列表；未配置则回落 CACHE_URL
# 例：DISPATCH_REDIS_URLS=redis://:pwd@a:6379/0,redis://:pwd@b:6379/0
# 密码含逗号需 URL 编码为 %2C；default Redis 仅保留 dispatch:registered
DISPATCH_REDIS_URLS = get_type_env(key="DISPATCH_REDIS_URLS", default=[], _type=list)
DISPATCH_REDIS_URL_LIST = [url for url in DISPATCH_REDIS_URLS if url] or [CACHE_URL]
# ==================================================================================================================

SESSION_COOKIE_DOMAIN = get_type_env(key="SESSION_COOKIE_DOMAIN", default="", _type=str)

ENABLE_BKBASE_METRICS_REPORT = get_type_env(key="ENABLE_BKBASE_METRICS_REPORT", _type=bool, default=False)
ENABLE_BKBASE_INTERNAL_METRICS = get_type_env(key="ENABLE_BKBASE_INTERNAL_METRICS", _type=bool, default=False)
# 多租户服务域名模板，用于构建租户服务地址
MULTI_TENANT_SERVICE_DOMAIN_TEMPLATE = get_type_env(
    key="MULTI_TENANT_SERVICE_DOMAIN_TEMPLATE", _type=str, default="http://bk-dbm.{tenant_id}"
)

# CC业务模型中的英文业务简称
BK_APP_ABBR = get_type_env(key="BK_APP_ABBR", _type=str, default="")

# SQLServer actuator runtime_account（含 sa_pwd / drs_pwd 等敏感字段）下发前是否做 AES-GCM 整段加密。
# 开启后 Python 侧会将 general.runtime_account 字段**原地覆盖**为密文 string（key_seed=node_id），
# Go 端 dbactuator 的 decryptRuntimeAccountIfNeeded 按"该字段为 string 则解密"的约定处理，双端严格对齐。
# 默认 True：Go 端 26 个 action 已全量接入解密；关闭该开关会回退到明文 dict 下发（应急用）。
ENABLE_SQLSERVER_RUNTIME_ACCOUNT_ENCRYPT = get_type_env(
    key="ENABLE_SQLSERVER_RUNTIME_ACCOUNT_ENCRYPT", _type=bool, default=True
)

# CMDB 监控相关字段
CMDB_HOST_STATE_ATTR = get_type_env(key="CMDB_HOST_STATE_ATTR", _type=str, default="bk_state")
CMDB_NO_MONITOR_STATUS = get_type_env(key="CMDB_NO_MONITOR_STATUS", _type=str, default="运营中[无告警]")
CMDB_NEED_MONITOR_STATUS = get_type_env(key="CMDB_NEED_MONITOR_STATUS", _type=str, default="运营中[需告警]")

# 蓝鲸全业务业务ID
JOB_BLUEKING_BIZ_ID = get_type_env(key="JOB_BLUEKING_BIZ_ID", _type=int, default=9991001)

# DBM 系统在 CMDB 中的业务ID
DBA_APP_BK_BIZ_ID = get_type_env(key="DBA_APP_BK_BIZ_ID", _type=int)

# esb 访问地址
BK_COMPONENT_API_URL = get_type_env(key="BK_COMPONENT_API_URL", _type=str, default="https://bk-component.example.com")

# 开启外部路由，供外部环境使用(DBConsole)
ENABLE_EXTERNAL_PROXY = get_type_env(key="ENABLE_EXTERNAL_PROXY", _type=bool, default=False)
# 开启所有路由，不屏蔽。！！这里只用在合作伙伴环境！！
ENABLE_OPEN_EXTERNAL_PROXY = get_type_env(key="ENABLE_OPEN_EXTERNAL_PROXY", _type=bool, default=False)
# 域名服务只在内部上云环境开放。其他环境接口返回 404，由页面跳回数据库管理。
DNS_DOMAIN_SERVICE_ENABLED = get_type_env(key="DNS_DOMAIN_SERVICE_ENABLED", _type=bool, default=False)

# ITSM 服务ID
BK_ITSM_PROJECT_KEY = get_type_env(key="BK_ITSM_PROJECT_KEY", _type=str, default="0")
ITSM_API_VERSION = get_type_env(key="ITSM_API_VERSION", _type=str, default="v3")

# IAM 相关配置
BK_IAM_SYSTEM_ID = "bk_dbm"  # BK_IAM_SYSTEM_ID固定为bk_dbm，不可更改
BK_IAM_SKIP = get_type_env(key="BK_IAM_SKIP", _type=bool, default=False)
BK_IAM_SYSTEM_NAME = get_type_env(key="BK_IAM_SYSTEM_NAME", _type=str, default="数据库管理")
BK_IAM_INNER_HOST = get_type_env(key="BK_IAM_V3_INNER_HOST", _type=str, default="https://iam-inner.example.com")
BK_IAM_USE_APIGATEWAY = True
BK_IAM_APIGATEWAY = get_type_env(key="BK_IAM_APIGATEWAY", _type=str, default="https://iam-apigw.example.com")
BK_IAM_API_VERSION = get_type_env(key="BK_IAM_API_VERSION", _type=str, default="v1")
IAM_APP_URL = get_type_env(key="IAM_APP_URL", _type=str, default="https://iam.example.com")
BK_IAM_RESOURCE_API_HOST = get_type_env(key="BK_IAM_RESOURCE_API_HOST", _type=str, default="https://bkdbm.example.com")
BK_IAM_GRADE_MANAGER_ID = get_type_env(key="BK_IAM_GRADE_MANAGER_ID", _type=int, default=0)

# IAM V4 相关配置
# IAM版本开关，控制权限模型、鉴权、资源回调路由等所有IAM能力走V3还是V4
BK_IAM_VERSION = get_type_env(key="BK_IAM_VERSION", _type=str, default="v3")
ENABLE_IAM_V4 = BK_IAM_VERSION == "v4"
BK_IAM_V4_APIGATEWAY = get_type_env(key="BK_IAM_V4_APIGATEWAY", _type=str, default="https://bkiam-apigw.example.com")
# V4 系统的客户端列表，即允许调用本系统鉴权接口的app_code
BK_IAM_V4_CLIENTS = get_type_env(key="BK_IAM_V4_CLIENTS", _type=list, default=["bk_dbm", "bk-dbm"])
# V4 系统的管理员列表，用于IAM产品上管理本系统的模型与审批配置
BK_IAM_V4_MANAGERS = get_type_env(key="BK_IAM_V4_MANAGERS", _type=list, default=[_BK_ADMIN_LOGIN_NAME])
# V4 资源实例回调路径，与 BK_IAM_RESOURCE_API_HOST 拼接成 System.callback_url
BK_IAM_V4_CALLBACK_PATH = get_type_env(key="BK_IAM_V4_CALLBACK_PATH", _type=str, default="/apis/iam/v4/resource/")

# IAM V4 影子校验：V3 真实鉴权模式下后台异步比对 V4 结果，仅打日志、不参与鉴权
IAM_V4_SHADOW_ENABLE = get_type_env(key="IAM_V4_SHADOW_ENABLE", _type=bool, default=False)

# APIGW 相关配置
BK_APIGW_NAME = get_type_env(key="BK_APIGW_NAME", _type=str, default="bkdbm")
BK_APIGW_MCP_NAME = get_type_env(key="BK_APIGW_MCP_NAME", _type=str, default="bkdbm-mcp")
BK_APIGATEWAY_DOMAIN = get_type_env(key="BK_APIGATEWAY_DOMAIN", _type=str, default=BK_COMPONENT_API_URL)
BK_API_URL_TMPL = get_type_env(key="BK_API_URL_TMPL", _type=str, default=f"{BK_APIGATEWAY_DOMAIN}/api/{{api_name}}/")
BK_APIGW_STATIC_VERSION = get_type_env(key="BK_APIGW_STATIC_VERSION", _type=str, default="1.0.0")
BK_APIGW_MANAGER_MAINTAINERS = get_type_env(
    key="BK_APIGW_MANAGER_MAINTAINERS", _type=list, default=[_BK_ADMIN_LOGIN_NAME]
)
BK_APIGW_STAGE_NAME = get_type_env(key="BK_APIGW_STAGE_NAME", _type=str, default="prod")
BK_APIGW_GRANT_APPS = get_type_env(key="BK_APIGW_GRANT_APPS", _type=list, default=[])
BK_APIGW_RESOURCE_DOCS_BASE_DIR = get_type_env(
    key="BK_APIGW_RESOURCE_DOCS_BASE_DIR", _type=str, default="backend/docs/apigw"
)
APIGW_PUBLIC_KEY = get_type_env(key="APIGW_PUBLIC_KEY", _type=str, default="")
BK_APIGW_STAGE_ENABLE_MCP_SERVERS = get_type_env(key="BK_APIGW_STAGE_ENABLE_MCP_SERVERS", _type=bool, default=True)
BK_APIGW_STAGE_ENABLE_SERVERS = get_type_env(key="BK_APIGW_STAGE_ENABLE_SERVERS", _type=bool, default=True)

# 虚拟用户
DBM_APP_USER = get_type_env(key="DBM_APP_USER", _type=str, default="")
DBM_APP_ACCESS_TOKEN = get_type_env(key="DBM_APP_ACCESS_TOKEN", _type=str, default="")

# 监控数据源 token
BKM_DBM_TOKEN = get_type_env(key="BKM_DBM_TOKEN", _type=str, default="")

# bkoauth 相关配置（兼容 PaaS 注入的 BKPAAS_SSM_API_URL 及 aidev 约定的 BKAPP_OAUTH_API_URL）
OAUTH_API_URL = (
    get_type_env(key="OAUTH_API_URL", _type=str, default="")
    or get_type_env(key="BKAPP_OAUTH_API_URL", _type=str, default="")
    or get_type_env(key="BKPAAS_SSM_API_URL", _type=str, default="")
)

# AIDEV 相关配置
BK_AIDEV_APIGW_ENDPOINT = get_type_env(key="BK_AIDEV_APIGW_ENDPOINT", _type=str, default="https://aidev.example.com")
BK_AIDEV_AGENT_APP_CODE = get_type_env(key="BK_AIDEV_AGENT_APP_CODE", _type=str, default="")
BK_AIDEV_AGENT_APP_SECRET = get_type_env(key="BK_AIDEV_AGENT_APP_SECRET", _type=str, default="")
# 是否开启DBM AI功能
ENABLE_DBM_AI = get_type_env(key="ENABLE_DBM_AI", _type=bool, default=False)
# 是否允许在东八区周末(周六、周日)执行告警 AI 分析，默认不允许
ENABLE_AI_ANALYSIS_ON_WEEKEND = get_type_env(key="ENABLE_AI_ANALYSIS_ON_WEEKEND", _type=bool, default=False)

# BKVision 相关配置
BKAPP_BKVISION_APIGW_URL = get_type_env(key="BKAPP_BKVISION_APIGW_URL", _type=str, default="")

ENVIRONMENT = get_type_env(key="BKPAAS_ENVIRONMENT", default="prod", _type=str)

# 跨域信任请求源
CSRF_TRUSTED_ORIGINS = get_type_env(key="CSRF_TRUSTED_ORIGINS", _type=list, default=[])

# SaaS访问地址，用于用户访问/第三方应用跳转/Iframe/Grafana 等场景
BK_SAAS_HOST = get_type_env(key="BK_SAAS_HOST", _type=str, default="http://bk-dbm.example.com")
BK_SAAS_BACKEND_HOST = get_type_env(key="BK_SAAS_BACKEND_HOST", _type=str, default=BK_SAAS_HOST)
# BK_SAAS_CALLBACK_URL 用于 接口回调/权限中心访问 等场景
# 通常因证书问题，这里需要使用 http
BK_SAAS_CALLBACK_URL = get_type_env(key="BK_SAAS_CALLBACK_URL", _type=str, default="") or BK_SAAS_HOST.replace(
    "https", "http"
)
# DBM网关地址
BK_DBM_APIGATEWAY = get_type_env(key="BK_DBM_APIGATEWAY", _type=str, default="http://bk-dbm")

# 其他系统访问地址
BK_DOMAIN = get_type_env(key="BK_DOMAIN", _type=str, default=".example.com")
BK_PAAS_URL = get_type_env(key="BK_PAAS_URL", _type=str, default="http://paas.example.com")
# 平台共享资源地址，由 Helm values bkSharedResUrl 注入，供前端加载 title/footer/logo/favicon
BKPAAS_SHARED_RES_URL = get_type_env(key="BKPAAS_SHARED_RES_URL", _type=str, default="")
BK_CMDB_URL = get_type_env(key="BK_CMDB_URL", _type=str, default=BK_PAAS_URL.replace("paas", "cmdb"))
BK_JOB_URL = get_type_env(key="BK_JOB_HOST", _type=str, default=None)
BK_NODEMAN_URL = get_type_env(key="BK_NODEMAN_URL", _type=str, default="http://apps.example.com/bk--nodeman")
BK_NODEMGR_URL = get_type_env(key="BK_NODEMGR_URL", _type=str, default="http://apps.example.com/bk--nodemgr")

# 节点管理 API 版本，可选 v2/v3
BKNODEMAN_API_VERSION = get_type_env(key="BKNODEMAN_API_VERSION", _type=str, default="v2")
BK_SCR_URL = get_type_env(key="BK_SCR_URL", _type=str, default="http://scr.example.com")
BK_HCM_URL = get_type_env(key="BK_HCM_URL", _type=str, default="")
BK_SOPS_URL = get_type_env(key="BK_SOPS_HOST", _type=str, default=None)
BK_HELPER_URL = get_type_env(key="BK_HELPER_URL", _type=str, default=None)
BK_AIDEV_URL = get_type_env(key="BK_AIDEV_URL", _type=str, default=None)
BK_AIDEV_LOG_ANALYSIS_URL = get_type_env(key="BK_AIDEV_LOG_ANALYSIS_URL", _type=str, default=None)
BK_IAM_URL = get_type_env(key="BK_IAM_URL", _type=str, default="") or IAM_APP_URL
BK_USER_MANAGE_URL = get_type_env(key="BK_USER_MANAGE_URL", _type=str, default="")

# 北极星服务
POLARIS_URL = get_type_env(key="POLARIS_URL", _type=str, default="http://polaris.example.com")

# 仅在容器中暴露service，提供内部服务调用，不暴露ingress
SERVICE_ONLY = get_type_env(key="SERVICE_ONLY", _type=str, default=False)

# 当前进程是否提供 backend-api 专属接口。这类接口只凭来源IP鉴权，应只暴露在仅允许云区域nginx访问的入口上。
# 目前仅覆盖反向查询接口 /apis/proxypass/reverse_api/，proxypass 下的其他接口有 token 鉴权，不受此开关影响。
# 默认开启以兼容存量部署；已部署独立 backend-api 入口、且云区域nginx已指向该入口的环境，应在 saas-api 上关闭
ENABLE_BACKEND_API = get_type_env(key="ENABLE_BACKEND_API", _type=bool, default=True)

ADMIN_USERS = [
    u.strip() for u in get_type_env(key="ADMIN_USERS", default=_BK_ADMIN_LOGIN_NAME, _type=str).split(",") if u
]

# 标准运维
# 标准运维SA 空闲检查任务模版ID
SA_CHECK_TEMPLATE_ID = get_type_env(key="SA_CHECK_TEMPLATE_ID", _type=int)
# 主机回收空闲检查任务模版ID 更严格
SA_RECYCLE_IDLE_CHECK_TEMPLATE_ID = get_type_env(key="SA_RECYCLE_IDLE_CHECK_TEMPLATE_ID", _type=int)
# 标准运维SA 初始化任务模版ID
SA_INIT_TEMPLATE_ID = get_type_env(key="SA_INIT_TEMPLATE_ID", _type=int)
# 标准运维SA 安装L5Agent的模板ID
SA_L5_AGENT_TEMPLATE_ID = get_type_env(key="SA_L5_AGENT_TEMPLATE_ID", _type=int)
# 标准运维项目 ID
BK_SOPS_PROJECT_ID = get_type_env(key="BK_SOPS_PROJECT_ID", _type=int, default=1)
# 标准运维更新window机器的模板ID
UPDATE_WINDOW_GSE_CONFIG = get_type_env(key="UPDATE_WINDOW_GSE_CONFIG", _type=int)
# window系统添加udns模版ID
UPDATE_WINDOW_UDNS_CONFIG = get_type_env(key="UPDATE_WINDOW_UDNS_CONFIG", _type=int)

# Bamboo
ENABLE_CLEAN_EXPIRED_BAMBOO_TASK = get_type_env(key="ENABLE_CLEAN_EXPIRED_BAMBOO_TASK", _type=bool, default=False)
ENABLE_CLEAN_EXPIRED_FLOW_INSTANCE = get_type_env(key="ENABLE_CLEAN_EXPIRED_FLOW_INSTANCE", _type=bool, default=False)
BAMBOO_TASK_VALIDITY_DAY = get_type_env(key="BAMBOO_TASK_VALIDITY_DAY", _type=int, default=360)

# 主机回收流程观察时间天数，默认3天
HOST_RECYCLE_RETENTION_DAYS = get_type_env(key="HOST_RECYCLE_RETENTION_DAYS", _type=int, default=3)

# 是否在部署 MySQL 的时候安装 PERL
YUM_INSTALL_PERL = get_type_env(key="YUM_INSTALL_PERL", _type=bool, default=False)

# 内嵌grafana地址
GRAFANA_URL = get_type_env(key="GRAFANA_URL", _type=str, default="")

# grafana监控数据源地址
BKMONITOR_URL = get_type_env(key="BKMONITOR_URL", _type=str, default="")

# 监控处理套餐 Bearer Token
BKMONITOR_BEARER_TOKEN = get_type_env(key="BKMONITOR_BEARER_TOKEN", _type=str, default=SECRET_KEY[:16])

# 可观测配置
# 是否启用自定义上报
BKAPP_MONITOR_REPORTER_ENABLE = get_type_env(key="BKAPP_MONITOR_REPORTER_ENABLE", default=False, _type=bool)
# 监控 Data ID
BKAPP_MONITOR_REPORTER_DATA_ID = get_type_env(key="BKAPP_MONITOR_REPORTER_DATA_ID", default=0, _type=int)
# 自定义上报 Token
BKAPP_MONITOR_REPORTER_ACCESS_TOKEN = get_type_env(key="BKAPP_MONITOR_REPORTER_ACCESS_TOKEN", default="", _type=str)
# 上报唯一标志符
BKAPP_MONITOR_REPORTER_TARGET = get_type_env(key="BKAPP_MONITOR_REPORTER_TARGET", default="prod", _type=str)
# 上报地址
BKAPP_MONITOR_REPORTER_URL = get_type_env(key="BKAPP_MONITOR_REPORTER_URL", default="", _type=str)
# 上报间隔
BKAPP_MONITOR_REPORTER_REPORT_INTERVAL = get_type_env(
    key="BKAPP_MONITOR_REPORTER_REPORT_INTERVAL", default=30, _type=int
)
# 块大小
BKAPP_MONITOR_REPORTER_CHUNK_SIZE = get_type_env(key="BKAPP_MONITOR_REPORTER_CHUNK_SIZE", default=200, _type=int)

# 前端 RUM（真实用户监控）配置
RUM_ENABLED = get_type_env(key="RUM_ENABLED", _type=bool, default=False)
RUM_APP_NAME = get_type_env(key="RUM_APP_NAME", _type=str, default="")
RUM_TOKEN = get_type_env(key="RUM_TOKEN", _type=str, default="")

# mysql-crond 相关
MYSQL_CROND_BEAT_PATH = get_type_env(
    key="MYSQL_CROND_BEAT_PATH", _type=str, default="/usr/local/gse_bkte/plugins/bin/bkmonitorbeat"
)
MYSQL_CROND_AGENT_ADDRESS = get_type_env(
    key="MYSQL_CROND_AGENT_ADDRESS", _type=str, default="/usr/local/gse_bkte/agent/data/ipc.state.report"
)

# 云区域服务部署
DRS_PORT = get_type_env(key="DRS_PORT", _type=int, default=8888)
DBM_PORT = get_type_env(key="DBM_PORT", _type=int, default=80)
MANAGE_PORT = get_type_env(key="MANAGE_PORT", _type=int, default=8080)
# nginx转发dbm的地址(如果没有则取BK_SAAS_HOST)
DBM_EXTERNAL_ADDRESS = get_type_env(key="DBM_EXTERNAL_ADDRESS", _type=str, default=BK_SAAS_BACKEND_HOST)
# 云区域容器化开关
CLOUD_CONTAINER_ENABLE = get_type_env(key="CLOUD_CONTAINER_ENABLE", _type=bool, default=False)

# 版本号
APP_VERSION = get_type_env(key="APP_VERSION", _type=str, default="")
CHART_VERSION = get_type_env(key="CHART_VERSION", _type=str, default="")

# 后端加密算法
ASYMMETRIC_CIPHER_TYPE = get_type_env(key="ASYMMETRIC_CIPHER_TYPE", _type=str, default=AsymmetricCipherType.RSA.value)
SYMMETRIC_CIPHER_TYPE = get_type_env(key="SYMMETRIC_CIPHER_TYPE", _type=str, default=SymmetricCipherType.AES.value)

# 数据平台应用 token。敏感文本分类已改走插件网关，不再读取该 token
BKDATA_DATA_TOKEN = get_type_env(key="BKDATA_DATA_TOKEN", _type=str, default="")
# 敏感文本分类插件网关，形如 http://xxx.apigw.example.com/prod/
BKDATA_SENSI_TEXT_APIGW_DOMAIN = get_type_env(key="BKDATA_SENSI_TEXT_APIGW_DOMAIN", _type=str, default="")
# 敏感信息检测 agent 网关地址，形如 https://xxx.apigw.example.com/stag/，配置后走 V2 检测
BKDATA_SENSI_AGENT_URL = get_type_env(key="BKDATA_SENSI_AGENT_URL", _type=str, default="")
# 敏感信息检测模式：ai(大模型语义检测，2-5s) / regex(正则规则检测，<100ms)
BKDATA_SENSI_DETECT_MODE = get_type_env(key="BKDATA_SENSI_DETECT_MODE", _type=str, default="regex")
# 数据平台前端数据上报地址
BKDATA_FRONTEND_DATA_ID = get_type_env(key="BKDATA_FRONTEND_DATA_ID", _type=str, default="")

# gcs/scr平台
GCS_SCR_OPERATOR = get_type_env(key="GCS_SCR_OPERATOR", _type=str, default="scr-system")

# HCM/Uwork/Xwork
XWORK_CALLER_USER = get_type_env(key="XWORK_CALLER_USER", _type=str, default="")
XWORK_CALLER_KEY = get_type_env(key="XWORK_CALLER_KEY", _type=str, default="")

# 是否启动mysql-dbbackup程序的版本逻辑选择，不启动默认统一安装社区版本
MYSQL_BACKUP_PKG_MAP_ENABLE = get_type_env(key="MYSQL_BACKUP_PKG_MAP_ENABLE", _type=bool, default=False)

# bkdbm 通知机器人的key
WECOM_ROBOT = get_type_env(key="WECOM_ROBOT", _type=str, default="")
MYSQL_CHATID = get_type_env(key="MYSQL_CHATID", _type=str, default="")

# django DebugToolbar是否开启。开启后会对接口进行SQL分析和统计，将大幅度降低接口效率
# 需要开启DEBUG_TOOL_BAR和DEBUG模式，DebugToolbar才会生效
DEBUG_TOOL_BAR = get_type_env(key="DEBUG_TOOL_BAR", _type=bool, default=False)

# window ssh服务远程端口
WINDOW_SSH_PORT = get_type_env(key="WINDOW_SSH_PORT", _type=int, default=22)
# dbha ssh服务远程端口
DBHA_SSH_PORT = get_type_env(key="DBHA_SSH_PORT", _type=int, default=36000)
# 本地测试人员优先使用的版本
REPO_VERSION_FOR_DEV = get_type_env(key="REPO_VERSION_FOR_DEV", _type=str, default="")
# 机器主动下载文件
INITIATIVE_DOWNLOAD = get_type_env(key="INITIATIVE_DOWNLOAD", _type=bool, default=False)

# 反向查询接口禁用安全检查
DEBUG_REVERSE_API = get_type_env(key="DEBUG_REVERSE_API", _type=bool, default=False)

# 反向上报接口工作模式
# 默认为kafka, 某些环境可以配置成 DIRECT
REVERSE_REPORT_MODE = get_type_env(key="REVERSE_REPORT_MODE", _type=str, default="KAFKA")
# 反向上报接口 kafka 参数，统一为 k=v,k=v 连接串（bootstrap_servers 支持逗号分隔多地址）
# export REVERSE_REPORT_KAFKA_OPTIONS=bootstrap_servers=kafka1:9092,kafka2:9092, \
# sasl_mechanism=SCRAM-SHA-512,security_protocol=SASL_PLAINTEXT, \
# sasl_plain_username=kafka_user,sasl_plain_password=kafka_pass
REVERSE_REPORT_KAFKA_OPTIONS = get_reverse_report_kafka_options()
# mysql备份恢复演习业务
MYSQL_BACKUPRECOVER_BIZ_ID = get_type_env(key="MYSQL_BACKUPRECOVER_BIZ_ID", _type=int, default=20)
# 演习业务获取资源的标签ID
MYSQL_BACKUPRECOVER_MCH_LABELS_ID = get_type_env(key="MYSQL_BACKUPRECOVER_MCH_LABELS_ID", _type=str, default="10")

# 大数据使用的腾讯云账号ID
BIGDATA_CLOUD_ACCOUNT_ID = get_type_env(key="BIGDATA_CLOUD_ACCOUNT_ID", _type=str, default="")
# 管理存储桶资源使用的海垒账号ID
HCM_COS_ACCOUNT_ID = get_type_env(key="HCM_COS_ACCOUNT_ID", _type=str, default="")

# COS内网访问域名模板
COS_INTERNAL_ENDPOINT_TMPL = get_type_env(key="COS_INTERNAL_ENDPOINT_TMPL", _type=str, default="")
# COS 服务域名
COS_SERVICE_DOMAIN = get_type_env(key="COS_SERVICE_DOMAIN", _type=str, default="")
# DBM Stats DB
DBM_STATSDB_USER = get_type_env(key="DBM_STATSDB_USER", _type=str, default="")
DBM_STATSDB_PASSWORD = get_type_env(key="DBM_STATSDB_PASSWORD", _type=str, default="")
DBM_STATSDB_URL = get_type_env(key="DBM_STATSDB_URL", _type=str, default="")
DBM_STATSDB_NAME = get_type_env(key="DBM_STATSDB_NAME", _type=str, default="")

# 本地调试 MCP 用于跳过鉴权
DEBUG_MCP = get_type_env(key="DEBUG_MCP", _type=bool, default=False)
DEBUG_MCP_USERNAME = get_type_env(key="DEBUG_MCP_USERNAME", _type=str, default="admin")

MYSQL_SLOW_LOG_INDEX_SET_ID = get_type_env(key="MYSQL_SLOW_LOG_INDEX_SET_ID", _type=int, default=0)

# 用户管理前端APIGW域名
USER_MANAGE_FRONTEND_APIGW_DOMAIN = get_type_env(key="USER_MANAGE_FRONTEND_APIGW_DOMAIN", _type=str, default="")

# dbha-v2 探针总开关，默认关闭
ENABLE_DBHA_V2 = get_type_env(key="ENABLE_DBHA_V2", _type=bool, default=False)

# dbha-v2 切换日志接口开关，默认关闭
ENABLE_DBHA_V2_SWITCH_LOG = get_type_env(key="ENABLE_DBHA_V2_SWITCH_LOG", _type=bool, default=False)

# DB 机器 OS 时区重置目标值：控制"机器退回资源池"等收尾流程中，OS 时区要被重置到哪个基线
# 语义（字符串开关，二合一——是否开启 + 目标值）：
#   - 空串 ""（默认）  -> 视为"未设置"，流程完全跳过时区重置段，不生成任何相关 act，保持存量行为
#   - 非空 "±HH:00"    -> 视为"已开启"，流程按 bk_cloud_id 并行下发 OS 时区重置，目标即本值
# 取值约束：非空时必须匹配 ``±HH:00`` 整点偏移格式，范围 ``-12:00 ~ +12:00``，
#          否则会在下游 OsTimeZoneInitBase._resolve_offset 阶段抛异常（快速失败，不做静默兼容）。
# 示例：ENABLE_DB_MACHINE_TIMEZONE_RESET="+08:00" -> 归还机器前统一还原为东八区
ENABLE_DB_MACHINE_TIMEZONE_RESET = get_type_env(key="ENABLE_DB_MACHINE_TIMEZONE_RESET", _type=str, default="")

TEST_DTS_MASTER_SPEC_ID = get_type_env(key="TEST_DTS_MASTER_SPEC_ID", _type=int, default=0)

# ==========================================
# 子路径配置
# ==========================================
BK_SUBPATH_ENABLED = get_type_env(key="BK_SUBPATH_ENABLED", _type=bool, default=False)
BK_SUBPATH_PREFIX = get_type_env(key="BK_SUBPATH_PREFIX", _type=str, default="")

# 蓝鲸主域名（子路径模式下为 bk.example.com）
BK_PAAS_DOMAIN = get_type_env(key="BK_PAAS_DOMAIN", _type=str, default="")

# 外部系统 baseUrl（子路径适配）
BK_MONITOR_URL = get_type_env(key="BK_MONITOR_URL", _type=str, default="")
