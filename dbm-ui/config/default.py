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

from pathlib import Path
from typing import Dict

import os
import pymysql
import urllib3  # noqa: E402
from bkcrypto import constants
from bkcrypto.asymmetric.options import RSAAsymmetricOptions, SM2AsymmetricOptions
from bkcrypto.symmetric.options import AESSymmetricOptions, SM4SymmetricOptions
from blueapps.conf.default_settings import *  # pylint: disable=wildcard-import
from blueapps.core.celery.celery import app
from django.db.backends.mysql.features import DatabaseFeatures

from backend import env
from backend.core.encrypt.interceptors import SymmetricInterceptor
from blueking.mysql_patch import PatchFeatures
from blueking.plugin_framework_patch import patch_bk_plugin_framework

# 全局patch
DatabaseFeatures.minimum_database_version = PatchFeatures.minimum_database_version
patch_bk_plugin_framework()

# 关闭独立 urllib3 包的 InsecureRequestWarning
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# 加载开发框架默认settings
if env.RUN_VER == "open":
    from blueapps.patch.settings_open_saas import *  # pylint: disable=wildcard-import

    # 社区版额外加上bkoauth的配置
    OAUTH_COOKIES_PARAMS = {"bk_token": "bk_token"}
    INSTALLED_APPS += ("bkoauth",)
else:
    from blueapps.patch.settings_paas_services import *  # pylint: disable=wildcard-import

# django 3.2 默认的 default_auto_field 是 BigAutoField，django_celery_beat 在 2.2.1 版本已处理此问题
# 受限于 celery 和 bamboo 的版本，这里暂时这样手动设置 default_auto_field 来处理此问题
from django_celery_beat.apps import AppConfig

AppConfig.default_auto_field = "django.db.models.AutoField"

pymysql.install_as_MySQLdb()

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

APP_CODE = env.APP_CODE
SECRET_KEY = env.SECRET_KEY
BKPAAS_ENVIRONMENT = ENVIRONMENT = env.ENVIRONMENT

CONF_PATH = os.path.abspath(__file__)
PROJECT_ROOT = os.path.dirname(os.path.dirname(CONF_PATH))

# 敏感参数,记录请求参数时需剔除
SENSITIVE_PARAMS = ["app_code", "app_secret", "bk_app_code", "bk_app_secret"]

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = False

# cookies will be allowed to be included in cross-site HTTP requests
CORS_ALLOW_CREDENTIALS = True

# 跨域允许的header
CORS_ALLOW_HEADERS = (
    "referer",
    "accept",
    "authorization",
    "content-type",
    "user-agent",
    "x-requested-with",
    "x-csrftoken",
    "HTTP_X_REQUESTED_WITH",
    "time-zone",
    "traceparent"
)

ALLOWED_HOSTS = ["*"]

# 安装的APPS
INSTALLED_APPS += (
    "django_celery_beat",
    "whitenoise.runserver_nostatic",
    "rest_framework",
    "channels",
    "django_comment_migrate",
    "django_extensions",
    "drf_yasg",
    "crispy_forms",
    "django_filters",
    "corsheaders",
    "debug_toolbar",
    # version log
    "backend.version_log",
    # bk_notice
    "bk_notice_sdk",
    # bkvison
    "blueking.bkvision",
    # pipeline
    "pipeline.component_framework",
    "pipeline.eri",
    # bk-iam
    "backend.iam_app",
    "iam.contrib.iam_migration",
    # bk-audit
    "bk_audit.contrib.bk_audit",
    # apm
    "blueapps.opentelemetry.instrument_app",
    # apigw
    "apigw_manager.apigw",
    "apigw_manager.drf",
    # DB重连
    "backend.django_dbconn_retry",
    # 动态 raw-id
    "dynamic_raw_id",
    # backend
    "backend.bk_web",
    "backend.core.storages",
    "backend.core.encrypt",
    "backend.core.translation",
    "backend.db_services.mysql",
    "backend.configuration",
    "backend.ticket",
    "backend.db_package",
    "backend.flow",
    "backend.flow.plugins",
    "backend.db_meta.apps.DBMeta",
    "backend.db_services.dbpermission.db_authorize",
    "backend.db_services.mysql.permission.clone",
    "backend.db_services.mysql.open_area",
    "backend.db_services.ipchooser",
    "backend.db_services.risk_memo",
    "backend.db_services.dns_domain",
    "backend.dbm_tools",
    "backend.db_proxy",
    "backend.db_monitor",
    "backend.db_services.redis.redis_dts",
    "backend.db_services.redis.rollback",
    "backend.db_services.redis.autofix",
    "backend.db_services.redis.maxmemory_set",
    "backend.db_services.redis.capacity_evaluate_service",
    "backend.db_dirty",
    "backend.exec_host",
    "backend.db_periodic_task",
    "backend.db_report",
    "backend.db_services.redis.slots_migrate",
    "backend.db_services.redis.redis_modules",
    "backend.db_services.redis.hot_key_analysis",
    "backend.db_services.redis.redis_keystat_report",
    "backend.db_services.mysql.dumper",
    "backend.db_services.dbresource",
    "backend.dbm_init",
    "backend.db_services.mongodb.password",
    "backend.db_services.mongodb.autofix",
)

if env.ENABLE_DBM_AI:
    INSTALLED_APPS += (
        # aidev：使用 Safe AppConfig，避免 AIDEV 不可用时拖垮 DBM 启动
        "backend.dbm_aiagent.apps.SafeAidevBkpluginConfig",
        "backend.dbm_aiagent.apps.DbmAiagentConfig",
    )
    # checkpoint / write 两张表的 schema 由 SDK 侧的 migration 维护，dbm 不生成也不修改其迁移文件。
    # MIGRATION_MODULES = {"aidev_bkplugin": None}

# 中间件
MIDDLEWARE = (
    # 跨域中间件
    "corsheaders.middleware.CorsMiddleware",
    # 接口耗时调试工具
    "pyinstrument.middleware.ProfilerMiddleware",
    # 外部代理中间件
    "backend.bk_web.middleware.ExternalProxyMiddleware",
    # JWT认证，透传的应用信息，透传的用户信息
    "apigw_manager.apigw.authentication.ApiGatewayJWTGenericMiddleware",
    "apigw_manager.apigw.authentication.ApiGatewayJWTAppMiddleware",
    "apigw_manager.apigw.authentication.ApiGatewayJWTUserMiddleware",
    # request instance provider
    "blueapps.middleware.request_provider.RequestProvider",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "backend.bk_web.middleware.CsrfCookieRefreshMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # 跨域检测中间件， 默认关闭
    # 'django.middleware.clickjacking.XFrameOptionsMiddleware',
    "django.middleware.security.SecurityMiddleware",
    # 蓝鲸静态资源服务
    "backend.bk_web.whitenoise.WhiteNoiseMiddleware",
    # Auth middleware
    "blueapps.account.middlewares.RioLoginRequiredMiddleware",
    "blueapps.account.middlewares.WeixinLoginRequiredMiddleware",
    # dbm登录中间件
    # "blueapps.account.middlewares.LoginRequiredMiddleware",
    "backend.bk_web.middleware.DBMLoginRequiredMiddleware",
    # exception middleware
    "blueapps.core.exceptions.middleware.AppExceptionMiddleware",
    # django国际化中间件
    "django.middleware.locale.LocaleMiddleware",
    "backend.bk_web.middleware.RequestProviderMiddleware",
)

if DEBUG and env.DEBUG_TOOL_BAR:
    MIDDLEWARE += ("debug_toolbar.middleware.DebugToolbarMiddleware",)

# 认证后端
AUTHENTICATION_BACKENDS = [
    *AUTHENTICATION_BACKENDS,
    "backend.bk_web.middleware.JWTUserModelBackend",
]

RIO_TOKEN = env.RIO_TOKEN

ROOT_URLCONF = "backend.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "static", BASE_DIR / "staticfiles"],
        "APP_DIRS": True,
        "OPTIONS": {
            "string_if_invalid": "{{%s}}",
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "wsgi.application"
ASGI_APPLICATION = "backend.asgi.application"

# Database
# https://docs.djangoproject.com/en/3.2/ref/settings/#databases
MAX_DBCONN_RETRY_TIMES = 3

DATABASES = {
    "default": {
        "ENGINE": "dj_db_conn_pool.backends.mysql",
        "NAME": os.environ.get("DB_NAME", APP_CODE),
        "USER": os.environ.get("DB_USER", "root"),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", "3306"),
        "OPTIONS": {"init_command": "SET default_storage_engine=INNODB", "charset": "utf8mb4"},
        "TEST": {
            "CHARSET": "utf8",
            "COLLATION": "utf8_general_ci",
        },
        "POOL_OPTIONS": {
            "POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", 5)),
            "MAX_OVERFLOW": int(os.environ.get("DB_POOL_MAX_OVERFLOW", 10)),
            "RECYCLE": 60 * 60,
        },
    },
    "report_db": {
        "ENGINE": "dj_db_conn_pool.backends.mysql",
        "NAME": os.environ.get("REPORT_DB_NAME", APP_CODE),
        "USER": os.environ.get("REPORT_DB_USER", "root"),
        "PASSWORD": os.environ.get("REPORT_DB_PASSWORD", ""),
        "HOST": os.environ.get("REPORT_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("REPORT_DB_PORT", "3306"),
        "OPTIONS": {"init_command": """SET default_storage_engine=INNODB,time_zone='+00:00'""", "charset": "utf8mb4"},
        "TEST": {
            "CHARSET": "utf8",
            "COLLATION": "utf8_general_ci",
        },
        "POOL_OPTIONS": {
            "POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", 5)),
            "MAX_OVERFLOW": int(os.environ.get("DB_POOL_MAX_OVERFLOW", 10)),
            "RECYCLE": 60 * 60,
        },
    },
    "stats_db": {
        "ENGINE": "dj_db_conn_pool.backends.mysql",
        "NAME": os.environ.get("STATS_DB_NAME", APP_CODE),
        "USER": os.environ.get("STATS_DB_USER", "root"),
        "PASSWORD": os.environ.get("STATS_DB_PASSWORD", ""),
        "HOST": os.environ.get("STATS_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("STATS_DB_PORT", "3306"),
        "OPTIONS": {"init_command": """SET default_storage_engine=INNODB,time_zone='+00:00'""", "charset": "utf8mb4"},
        "TEST": {
            "CHARSET": "utf8",
            "COLLATION": "utf8_general_ci",
        },
        "POOL_OPTIONS": {
            "POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", 5)),
            "MAX_OVERFLOW": int(os.environ.get("DB_POOL_MAX_OVERFLOW", 10)),
            "RECYCLE": 60 * 60,
        },
    },
    "doris": {
        'ENGINE': 'django.db.backends.mysql',
        'HOST': os.environ.get("DORIS_HOST", "127.0.0.1"),
        'PORT': os.environ.get("DORIS_PORT", 9030),
        'USER': os.environ.get("DORIS_USER", "root"),
        'PASSWORD': os.environ.get("DORIS_PASSWORD", ""),
        'NAME': os.environ.get("DORIS_DB_NAME", APP_CODE),
        'TEST': {
            'MIRROR': 'default'
        }
    },
    "dbmeta-readonly": {
        "ENGINE": "dj_db_conn_pool.backends.mysql",
        "NAME": os.environ.get("DB_NAME", APP_CODE),
        "USER": os.environ.get("DB_META_READONLY_USER", os.environ.get("DB_USER", "root")),
        "PASSWORD": os.environ.get("DB_META_READONLY_USER_PASSWORD", os.environ.get("DB_PASSWORD", "")),
        "HOST": os.environ.get("DR_HOST", os.environ.get("DB_HOST", "127.0.0.1")),
        "PORT": os.environ.get("DR_PORT", os.environ.get("DB_PORT", "3306")),
        "OPTIONS": {"init_command": "SET default_storage_engine=INNODB", "charset": "utf8mb4"},
        "TEST": {
            "CHARSET": "utf8",
            "COLLATION": "utf8_general_ci",
        },
        "POOL_OPTIONS": {
            "POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", 5)),
            "MAX_OVERFLOW": int(os.environ.get("DB_POOL_MAX_OVERFLOW", 10)),
            "RECYCLE": 60 * 60,
        },
    },
}

if env.ENABLE_DBM_AI:
    DATABASES.update({
        "mysql-mcp": {
            "ENGINE": "dj_db_conn_pool.backends.mysql",
            "NAME": os.environ.get("DB_NAME", APP_CODE),
            "USER": os.environ.get("MYSQL_MCP_USER", os.environ.get("DB_USER", "root")),
            "PASSWORD": os.environ.get("MYSQL_MCP_PASSWORD", os.environ.get("DB_PASSWORD", "")),
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "3306"),
            "OPTIONS": {"init_command": "SET default_storage_engine=INNODB", "charset": "utf8mb4"},
            "TEST": {
                "CHARSET": "utf8",
                "COLLATION": "utf8_general_ci",
            },
            "POOL_OPTIONS": {
                "POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", 5)),
                "MAX_OVERFLOW": int(os.environ.get("DB_POOL_MAX_OVERFLOW", 10)),
                "RECYCLE": 60 * 60,
            },
        },
        "mysql-mcp-readonly": {
            "ENGINE": "dj_db_conn_pool.backends.mysql",
            "NAME": os.environ.get("DB_NAME", APP_CODE),
            "USER": os.environ.get("MYSQL_MCP_READONLY_USER", os.environ.get("DB_USER", "root")),
            "PASSWORD": os.environ.get("MYSQL_MCP_READONLY_PASSWORD", os.environ.get("DB_PASSWORD", "")),
            "HOST": os.environ.get("DR_HOST", os.environ.get("DB_HOST", "127.0.0.1")),
            "PORT": os.environ.get("DR_PORT", os.environ.get("DB_PORT", "3306")),
            "OPTIONS": {"init_command": "SET default_storage_engine=INNODB", "charset": "utf8mb4"},
            "TEST": {
                "CHARSET": "utf8",
                "COLLATION": "utf8_general_ci",
            },
            "POOL_OPTIONS": {
                "POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", 5)),
                "MAX_OVERFLOW": int(os.environ.get("DB_POOL_MAX_OVERFLOW", 10)),
                "RECYCLE": 60 * 60,
            },
        },
    })

DATABASE_ROUTERS = [
    "backend.db_report.database_router.ReportRouter",
    "backend.db_report.database_router.StatsRouter",
    "backend.db_report.database_router.SkipMigrateRouter",
]


def _redis_cache(location: str) -> dict:
    """Shared Django cache backend options for one Redis URL."""
    return {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": location,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "REDIS_CLIENT_CLASS": "redis.client.StrictRedis",
            "REDIS_CLIENT_KWARGS": {"decode_responses": True},
            # redis连接超时/命令超时时间
            "SOCKET_CONNECT_TIMEOUT": 1,
            "SOCKET_TIMEOUT": 10,
            # 复用连接前若空闲超过该秒数则先ping探活，避免拿到被网关RST掉的死连接
            "CONNECTION_POOL_KWARGS": {"health_check_interval": 30},
            # redis不可用时降级为缓存未命中，避免异常直接冒泡成请求失败
            "IGNORE_EXCEPTIONS": True,
            "SERIALIZER": "backend.utils.redis.JSONSerializer",
            "MAX_ENTRIES": 100000,
            "CULL_FREQUENCY": 10,
        },
    }


# Cache - 缓存后端采用redis
# https://docs.djangoproject.com/en/3.2/ref/settings/#cache
CACHES = {
    "default": _redis_cache(env.CACHE_URL),
    "login_db": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "account_cache"},
}

# Dispatch pool aliases are derived in the same loop that creates the cache
# entries, so ``DISPATCH_REDIS_ALIASES`` can never drift from the aliases
# ``get_redis_connection`` actually accepts. 0-based to match dispatch_0.
# IMPORTANT: ``DISPATCH_REDIS_URL_LIST`` order is persistent routing identity:
# never reorder or remove an existing entry in place, because route rows store
# aliases such as ``dispatch_0``. Append new Redis URLs, and remap namespaces
# before retiring the corresponding entry.
DISPATCH_REDIS_ALIASES = []
for _dispatch_index, _dispatch_url in enumerate(env.DISPATCH_REDIS_URL_LIST):
    _dispatch_alias = f"dispatch_{_dispatch_index}"
    CACHES[_dispatch_alias] = _redis_cache(_dispatch_url)
    DISPATCH_REDIS_ALIASES.append(_dispatch_alias)

# blueapps
BK_COMPONENT_API_URL = env.BK_COMPONENT_API_URL
BK_SAAS_HOST = env.BK_SAAS_HOST
BK_SAAS_BACKEND_HOST = env.BK_SAAS_BACKEND_HOST
IS_AJAX_PLAIN_MODE = True

# dbm虚拟用户配置
DBM_APP_USER = env.DBM_APP_USER
DBM_APP_ACCESS_TOKEN = env.DBM_APP_ACCESS_TOKEN

# init admin list
INIT_SUPERUSER = ["admin"]

DJANGO_REDIS_CONNECTION_FACTORY = "backend.utils.redis.ConnectionFactory"
# IGNORE_EXCEPTIONS 会吞掉缓存异常，打日志避免redis故障被静默
DJANGO_REDIS_LOG_IGNORED_EXCEPTIONS = True

RUN_VER = env.RUN_VER
BK_PAAS_HOST = os.getenv("BK_PAAS_HOST", "")

# IAM Settings
# https://github.com/TencentBlueKing/iam-python-sdk/blob/master/docs/usage.md
BK_IAM_SKIP = env.BK_IAM_SKIP
BK_IAM_INNER_HOST = env.BK_IAM_INNER_HOST
BK_IAM_SYSTEM_ID = env.BK_IAM_SYSTEM_ID
BK_IAM_USE_APIGATEWAY = env.BK_IAM_USE_APIGATEWAY
BK_IAM_APIGATEWAY_URL = env.BK_IAM_APIGATEWAY
BK_IAM_MIGRATION_APP_NAME = "iam_app"
BK_IAM_MIGRATION_JSON_PATH = "backend/iam_app/migration_json_files"
BK_IAM_RESOURCE_API_HOST = env.BK_IAM_RESOURCE_API_HOST

# BK-AUDIT 审计中心配置，见 https://github.com/TencentBlueKing/bk-audit-python-sdk/tree/master
BK_AUDIT_SETTINGS = {
    "formatter": "bk_audit.contrib.django.formatters.DjangoFormatter",
}

# apm 配置
ENABLE_OTEL_TRACE = env.ENABLE_OTEL_TRACE
BK_APP_OTEL_INSTRUMENT_DB_API = (
    env.BK_APP_OTEL_INSTRUMENT_DB_API
)  # 是否开启 DB 访问 trace（开启后 span 数量会明显增多）

# BAMBOO PIPELINE 配置
AUTO_UPDATE_COMPONENT_MODELS = False
ENABLE_CLEAN_EXPIRED_BAMBOO_TASK = env.ENABLE_CLEAN_EXPIRED_BAMBOO_TASK  # 是否开启清理
ENABLE_CLEAN_EXPIRED_FLOW_INSTANCE = env.ENABLE_CLEAN_EXPIRED_FLOW_INSTANCE  # 是否清理dbm的流程树/流程节点
BAMBOO_TASK_VALIDITY_DAY = env.BAMBOO_TASK_VALIDITY_DAY  # 流程任务合法时间(旧于这个日期的数据会被删除)
BAMBOO_TASK_EXPIRE_ONE_BATCH_NUM = 100  # 一批淘汰的最大任务数。一般来说，此数量级应该>=淘汰时间内产生的任务数

# APIGW 蓝鲸网关配置
BK_APIGW_STATIC_VERSION = env.BK_APIGW_STATIC_VERSION
BK_APIGW_MANAGER_MAINTAINERS = env.BK_APIGW_MANAGER_MAINTAINERS
BK_APIGW_STAGE_NAME = env.BK_APIGW_STAGE_NAME
BK_APIGATEWAY_DOMAIN = env.BK_APIGATEWAY_DOMAIN
BK_API_URL_TMPL = env.BK_API_URL_TMPL
BK_APIGW_NAME = env.BK_APIGW_NAME
BK_APIGW_MCP_NAME = env.BK_APIGW_MCP_NAME
BK_APIGW_GRANT_APPS = env.BK_APIGW_GRANT_APPS
# TODO: apigw文档待补充
BK_APIGW_RESOURCE_DOCS_BASE_DIR = env.BK_APIGW_RESOURCE_DOCS_BASE_DIR
BK_APIGW_STAGE_BACKEND_SUBPATH = ""

BK_NOTICE = {
    "BK_API_URL_TMPL": BK_API_URL_TMPL,
}

BKAPP_BKVISION_APIGW_URL = env.BKAPP_BKVISION_APIGW_URL

# 跨域信任请求源
CSRF_TRUSTED_ORIGINS = env.get_csrf_trusted_origins()
WS_ALLOWED_ORIGINS = CSRF_TRUSTED_ORIGINS

# WebConsole COMMAND 限流：窗口单位为秒，次数按实际放行的命令统计。
# 同一用户的连接共享用户额度；单连接串行执行，防止 DRS 响应错配。
WS_WEBCONSOLE_RATE_WINDOW = env.get_type_env(key="WS_WEBCONSOLE_RATE_WINDOW", _type=int, default=60)
WS_WEBCONSOLE_CONNECTION_RATE = env.get_type_env(key="WS_WEBCONSOLE_CONNECTION_RATE", _type=int, default=10)
WS_WEBCONSOLE_USER_RATE = env.get_type_env(key="WS_WEBCONSOLE_USER_RATE", _type=int, default=30)
WS_WEBCONSOLE_USER_CONCURRENCY = env.get_type_env(key="WS_WEBCONSOLE_USER_CONCURRENCY", _type=int, default=3)
# 转发和脱敏的总等待上限（秒）；租约额外保留一分钟用于清理。
WS_WEBCONSOLE_COMMAND_TIMEOUT = env.get_type_env(key="WS_WEBCONSOLE_COMMAND_TIMEOUT", _type=int, default=21600)

# 需将 bkapi.example.com 替换为真实的云 API 域名，在 PaaS 3.0 部署的应用，可从环境变量中获取 BK_API_URL_TMPL

# Password validation
# https://docs.djangoproject.com/en/3.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# Internationalization
# https://docs.djangoproject.com/en/3.2/topics/i18n/

# 国际化相关配置
LANGUAGE_CODE = "zh-cn"
USE_I18N = True
USE_L10N = True
LOCALURL_USE_ACCEPT_LANGUAGE = True
LANGUAGE_COOKIE_NAME = "blueking_language"
LANGUAGE_SESSION_KEY = "blueking_language"

# 设定使用根目录的locale
LOCALE_PATHS = (os.path.join(PROJECT_ROOT, "locale"),)

TIME_ZONE = "Etc/GMT-8"

USE_TZ = True

# 改为支持子路径前缀
BK_SUBPATH_PREFIX = os.getenv("BK_SUBPATH_PREFIX", "")
SITE_URL = BK_SUBPATH_PREFIX if BK_SUBPATH_PREFIX else "/"
FORCE_SCRIPT_NAME = os.getenv("FORCE_SCRIPT_NAME", "") or None
# Static storages (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/3.2/howto/static-files/
SECURE_CONTENT_TYPE_NOSNIFF = False

# STATIC_URL 包含子路径前缀，确保 {% static %} 标签生成 /bkdbm/static/... 的完整 URL
STATIC_URL = f"{BK_SUBPATH_PREFIX}/static/" if BK_SUBPATH_PREFIX else "/static/"

# Static storages (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/3.2/howto/static-files/
SECURE_CONTENT_TYPE_NOSNIFF = False

STATIC_ROOT = BASE_DIR / "static"

# STATICFILES_DIRS = [os.path.join(BASE_DIR / "staticfiles")]

STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# Default primary key field type
# https://docs.djangoproject.com/en/3.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# session 配置
SESSION_COOKIE_NAME = "dbm_sessionid"
CSRF_COOKIE_NAME = "dbm_csrftoken"

SESSION_COOKIE_DOMAIN = env.SESSION_COOKIE_DOMAIN
CSRF_COOKIE_DOMAIN = SESSION_COOKIE_DOMAIN

# request_id 的头
REQUEST_ID_HEADER = "HTTP_X_REQUEST_ID"

APIGW_PUBLIC_KEY = env.APIGW_PUBLIC_KEY

OAUTH_API_URL = env.OAUTH_API_URL

# DRF 配置
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        # "backend.bk_web.authentication.BKTicketAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["backend.iam_app.handlers.drf_perm.base.IsAuthenticatedPermission"],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_RENDERER_CLASSES": [
        "backend.bk_web.renderers.BKAPIRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 10,
    "DATETIME_FORMAT": None,
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
    "EXCEPTION_HANDLER": "backend.bk_web.handlers.drf_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# 请求体大小上限（字节）。Django 默认 2.5MB，AI 报告（ai_report_write_report）等接口会把
# 完整 markdown/html 报告内联在 JSON body 里，超限会抛 RequestDataTooBig，
# 该异常不经过 DRF exception handler，最终被 blueapps 兜底成 code=50000「系统异常」，排查成本高。
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

SPECTACULAR_SETTINGS = {"COMPONENT_SPLIT_REQUEST": True}

# DJANGO CELERY BEAT
CELERYBEAT_SCHEDULER = "django_celery_beat.schedulers.DatabaseScheduler"
# CELERY 配置，申明任务的文件路径，即包含有 @task 装饰器的函数文件
CELERY_IMPORTS = (
    "backend.db_periodic_task.local_tasks",
    # TODO: 等celery service服务正式启动后，开启remote_tasks的注册
    # "backend.db_periodic_task.remote_tasks",
)
# AI 对话由 aidev 投递到 bkai_agent_task，worker 必须加载 aidev_bkplugin.tasks 才能消费。
if env.ENABLE_DBM_AI:
    CELERY_IMPORTS += ("aidev_bkplugin.tasks",)

# celery 配置
app.conf.enable_utc = False
app.conf.timezone = "Asia/Shanghai"
app.conf.broker_url = env.BROKER_URL
app.conf.broker_connection_retry_on_startup = True
app.conf.worker_log_format = "[%(asctime)s: %(levelname)s/%(processName)s] %(name)s %(message)s"
app.conf.worker_task_log_format = "[%(asctime)s: %(levelname)s/%(processName)s] %(name)s %(message)s"

# 版本日志
VERSION_LOG = {"MD_FILES_DIR": os.path.join(PROJECT_ROOT, "release")}


def get_logging_config(log_dir: str, log_level: str = "ERROR") -> Dict:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "verbose": {
                "format": "%(levelname)s [%(asctime)s] [%(request_id)s] %(name)s %(pathname)s %(lineno)d %(funcName)s "
                          "%(process)d %(thread)d \n \t %(message)s \n",
                # noqa
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
            "simple": {"format": "%(levelname)s [%(asctime)s] [%(filename)s:%(lineno)d] %(message)s"},
            "json": {"class": "backend.flow.engine.logger.jsonfmt.JSONFormatter"},
        },
        "filters": {
            "request_id": {"()": "backend.utils.log.RequestIdFilter"},
        },
        "handlers": {
            "null": {
                "level": "DEBUG",
                "class": "logging.NullHandler",
            },
            "console": {
                "level": "DEBUG",
                "class": "logging.StreamHandler",
                "formatter": "verbose",
                "filters": ["request_id"],
            },
            "flow": {
                "level": "DEBUG",
                "class": "logging.StreamHandler",
                "formatter": "json",
                # 'filters': ['node_id'],
            },
            "app": {
                # "class": "logging.handlers.RotatingFileHandler",
                "class": "logging.StreamHandler",
                "level": log_level,
                "formatter": "verbose",
                # "filename": os.path.join(log_dir, f"{APP_CODE}.log"),
                "filters": ["request_id"],
                # "maxBytes": log_max_bytes,
                # "backupCount": log_backup_count,
            },
        },
        "loggers": {
            "root": {"level": "DEBUG", "handlers": ["console"], "propagate": False},
            "flow": {"level": "DEBUG", "handlers": ["flow"], "propagate": False},
            # shell窗口的调试信息是parso库输出的，屏蔽DEBUG类型日志
            "parso": {"level": "INFO", "handlers": ["flow"], "propagate": False},
            # IAM V4 影子校验日志：独立 level，便于单独控制（只想看不一致时调成 WARNING）
            "iam_v4_shadow": {"level": "INFO", "handlers": ["console"], "propagate": False},
        },
    }


LOG_LEVEL = "ERROR"

BK_LOG_DIR = os.getenv("BK_LOG_DIR", "/data/apps/logs/")

# ==============================================================================
# 文件存储
# ==============================================================================
# 用于控制默认的文件存储类型
STORAGE_TYPE = env.STORAGE_TYPE
# 是否覆盖同名文件
FILE_OVERWRITE = env.FILE_OVERWRITE
BKREPO_USERNAME = env.BKREPO_USERNAME
BKREPO_PASSWORD = env.BKREPO_PASSWORD
BKREPO_PROJECT = env.BKREPO_PROJECT
# 默认文件存放仓库
BKREPO_BUCKET = env.BKREPO_BUCKET
# 对象存储平台域名
BKREPO_ENDPOINT_URL = env.BKREPO_ENDPOINT_URL
BKREPO_SSL_PATH = env.BKREPO_SSL_PATH

# 存储类型 - storage class 映射关系
STORAGE_TYPE_IMPORT_PATH_MAP = {
    "FILE_SYSTEM": "backend.core.storages.storage.AdminFileSystemStorage",
    "BLUEKING_ARTIFACTORY": "backend.core.storages.storage.CustomBKRepoStorage",
}

# 对称/非对称加密算法
BKCRYPTO = {
    # 声明项目所使用的非对称加密算法
    "ASYMMETRIC_CIPHER_TYPE": env.ASYMMETRIC_CIPHER_TYPE,
    # 声明项目所使用的对称加密算法
    "SYMMETRIC_CIPHER_TYPE": env.SYMMETRIC_CIPHER_TYPE,
    "SYMMETRIC_CIPHERS": {
        # default - 所配置的对称加密实例，根据项目需要可以配置多个
        "default": {
            # 可选，用于在 settings 没法直接获取 key 的情况
            # "get_key_config": "apps.utils.encrypt.key.get_key_config",
            # 可选，用于 ModelField，加密时携带该前缀入库，解密时分析该前缀并选择相应的解密算法
            # ⚠️ 前缀和 cipher type 必须一一对应，且不能有前缀匹配关系
            # "db_prefix_map": {
            #     SymmetricCipherType.AES.value: "aes_str:::",
            #     SymmetricCipherType.SM4.value: "sm4_str:::"
            # },
            # 公共参数配置，不同 cipher 初始化时共用这部分参数
            # bkcrypto>=4 要求 AES key 长度与 key_size 严格一致（旧版本自动截断），取前 16 位保持与历史密文一致
            "common": {"key": env.SECRET_KEY[:16]},
            "cipher_options": {
                # ⚠️这里的配置项为了兼容以前AES的加密模式，如果是新部署的环境可自行修改
                constants.SymmetricCipherType.AES.value: AESSymmetricOptions(
                    key_size=16,
                    iv=env.SECRET_KEY[:16].encode("utf-8"),
                    mode=constants.SymmetricMode.CBC,
                    interceptor=SymmetricInterceptor,
                ),
                # 蓝鲸推荐配置
                constants.SymmetricCipherType.SM4.value: SM4SymmetricOptions(
                    mode=constants.SymmetricMode.CTR, key=env.SECRET_KEY
                ),
            },
        },
    },
    "ASYMMETRIC_CIPHERS": {
        # 配置同 SYMMETRIC_CIPHERS
        "default": {
            "cipher_options": {
                constants.AsymmetricCipherType.RSA.value: RSAAsymmetricOptions(
                    padding=constants.RSACipherPadding.PKCS1_v1_5
                ),
                constants.AsymmetricCipherType.SM2.value: SM2AsymmetricOptions(),
            },
        },
    },
}

# 默认的file storage
DEFAULT_FILE_STORAGE = STORAGE_TYPE_IMPORT_PATH_MAP[STORAGE_TYPE]

# 并发数
CONCURRENT_NUMBER = 10

# grafana代理配置
BACKEND_DIR = os.path.join(BASE_DIR, "backend/bk_dataview")
GRAFANA = {
    "HOST": env.GRAFANA_URL,
    "PREFIX": "/grafana",
    "ADMIN": ("admin", "admin"),
    "AUTHENTICATION_CLASSES": [
        "backend.bk_dataview.grafana.authentication.SessionAuthentication",
        # "backend.bk_web.authentication.BKTicketAuthentication",
    ],
    "PERMISSION_CLASSES": ["backend.bk_dataview.grafana.permissions.IsAuthenticated"],
    "PROVISIONING_CLASSES": ["backend.bk_dataview.grafana.provisioning.SimpleProvisioning"],
    "PROVISIONING_PATH": os.path.join(BASE_DIR, "backend/bk_dataview"),
    "CODE_INJECTIONS": {
        "<head>": """<head>
            <style>
                .page-toolbar>div:nth-child(-n+1) { display: none }
                nav.page-toolbar > div:last-child { display: none }
                .sidemenu {
                    display: none !important;
                }
                .navbar-page-btn .gicon-dashboard {
                    display: none !important;
                }
                .navbar .navbar-buttons--tv {
                    display: none !important;
                }
            </style>
        """
    },
    "BACKEND_CLASS": "backend.bk_dataview.grafana.backends.api.APIHandler",
}

# 自定义上报监控配置
if env.BKAPP_MONITOR_REPORTER_ENABLE:
    from backend.bk_dataview.prometheus import config

    config.monitor_celery_report_config()
    config.monitor_web_report_config()

# 接入告警屏蔽的延迟秒, 默认 10s 无延迟，最小 10s
DISABLE_ALARM_SHIELD_DELAY = max(int(os.getenv("DISABLE_ALARM_SHIELD_DELAY", 10)), 10)

# 全局启用 pyinstrument，或者在url后面加上?profile=1
# PYINSTRUMENT_PROFILE_DIR = os.path.join(STATIC_ROOT, 'assets/perf')

# 开启DEBUG_TOOL_BAR，需要内联IP
if env.DEBUG_TOOL_BAR:
    INTERNAL_IPS = ["127.0.0.1", "localhost"]

# ================================ DBM AIDEV 配置 =========================================
# 基础的Agent配置
AGENT_APP_CODE = env.BK_AIDEV_AGENT_APP_CODE or env.APP_CODE
AGENT_APP_SECRET = env.BK_AIDEV_AGENT_APP_SECRET or env.SECRET_KEY
BK_AIDEV_APIGW_ENDPOINT = env.BK_AIDEV_APIGW_ENDPOINT
BK_AIDEV_ENGINE_REGION = env.RUN_VER
# 默认关闭 AIDEV MCP server
BK_APIGW_STAGE_ENABLE_MCP_SERVERS = False
BK_APIGW_STAGE_MCP_SERVERS = []
# ENABLE_DBM_AI 时才加载完整配置
if env.ENABLE_DBM_AI:
    from backend.dbm_aiagent.config import *  # noqa: F401,F403  # pylint: disable=wildcard-import,unused-wildcard-import
