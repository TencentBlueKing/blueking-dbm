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

import json
import logging

from aidev_agent.config import settings as agent_settings
from aidev_agent.enums import CredentialType
from aidev_agent.pydantic_models import AgentConfig
from aidev_bkplugin.services.agent_builder import LLMOverrideResourceManager
from aidev_bkplugin.services.agent_session import SessionManager
from bkapi_client_core.auth import BKApiAuthorization
from bkapi_client_core.base import Operation
from bkapi_client_core.property import BindProperty
from django.conf import settings
from django.core.cache import cache

from backend.components import bk
from backend.components.base import DataAPI
from backend.configuration.constants import SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.env import BK_TENANT_ID, DEFAULT_USERNAME
from backend.utils.local import local

logger = logging.getLogger("root")

# Agent 级别 access_token 缓存 key 模板与过期时间（秒）
AGENT_ACCESS_TOKEN_CACHE_KEY_TPL = "agent_access_token::{agent_code}::{username}"
AGENT_ACCESS_TOKEN_CACHE_TTL = 12 * 60 * 60

AGENT_CONFIG_TEMPLATE = {
    # 使用的 LLM（联系接口人获取可使用的 LLM 模型名称列表）。
    "chat_model": "deepseek-v3",
    # 非深度思考模型
    "non_thinking_llm": "",
    # 在 AIDev 站点上传知识，然后将对应的知识库 ID 或者知识 ID 填在此处，可以在 agent 使用的时候检索对应范围的知识。
    # 通常来讲，选择的知识越多，检索速度也会越慢，检索效果也会越差。一般建议只选择该 agent 需要使用的知识，不要选择无关知识。
    "knowledgebase_ids": [],
    "knowledge_ids": [],
    # 在 AIDev 站点注册工具，然后将对应的工具 tool_code 填在此处，可以在 agent 使用的时候调用相关工具。
    "tool_codes": [],
    # 在 CommonQAAgent 内置 prompt 的基础上，用户自定义的增量 prompt。
    # 目前内部实现方式是将用户自定义的增量 prompt 直接拼接到 CommonQAAgent 内置 prompt 上。
    # 因此，该 prompt 更适合只需简单的、与 CommonQAAgent 内置 prompt 没有冲突的自定义场景，
    # 例如要求 agent 根据用户最新提问使用的语言（中/英文）进行自适应的答复等场景。
    # 对于复杂的自定义 prompt 需求，请参考 README_AGENT_PLUGIN.md [情况二] 的内容，
    # 直接重写完整的 agent prompt 并注册到 CommonQAAgent 中进行替换。
    "role_prompt": "",
}


class DBMAgentResourceManager(LLMOverrideResourceManager):
    """DBM Agent配置管理器"""

    def __init__(
        self,
        username="",
        agent_code: str = None,
        agent_secret: str = None,
        model: str = "",
        tenant_id: str = "",
        use_user_identity: bool = False,
    ):
        """
        :param model: 覆盖智能体发布时配置的 chat_model，为空时沿用平台配置
        :param tenant_id: 租户 ID；未显式传入时回退部署环境变量 BK_TENANT_ID
        :param use_user_identity: 是否沿用前端用户身份（Web 端发起并投递到 Celery worker 执行的会话）
        """
        agent_code = agent_code or settings.AGENT_APP_CODE
        agent_secret = agent_secret or settings.AGENT_APP_SECRET
        # 用户在 Web 端发起、由 Celery worker 执行的对话：沿用用户身份，不切到后台 MCP 鉴权
        self.use_user_identity = use_user_identity
        # 后台任务的管理员调用不传递真实 username（#19139），避免 get_client() 走 DBM 虚拟 token 覆盖 Agent 凭证；
        # 前端登录的管理员（含投递到 Celery 的前端会话）保留真实身份用于用户态换票
        if self._is_admin_user(username) and not self.is_user_origin(username):
            username = ""
        super().__init__(
            app_code=agent_code,
            app_secret=agent_secret,
            username=username,
            model=model,
            tenant_id=tenant_id or BK_TENANT_ID,
        )

    @staticmethod
    def _is_admin_user(username: str) -> bool:
        """判断用户名是否为平台默认管理员"""
        return bool(username) and username in ("admin", DEFAULT_USERNAME)

    def is_user_origin(self, username: str) -> bool:
        """判断当前调用是否来源于前端用户请求（包含前端管理员登录及由 Web 投递到 Celery 的会话）"""
        if not username:
            return False
        if getattr(self, "use_user_identity", False):
            return True
        request = local.request
        return bool(request and getattr(getattr(request, "user", None), "username", "") == username)

    @staticmethod
    def _to_application_mcp_url(url: str) -> str:
        """将标准蓝鲸 APIGW MCP Server URL 转为应用态路径（在尾段 mcp/sse 前插入 /application/）"""
        if not url or "mcp-servers/" not in url or "/application/" in url:
            return url
        parsed_url = url.rstrip("/").rsplit("/", 1)
        if len(parsed_url) == 2 and parsed_url[1] in ("mcp", "sse"):
            return f"{parsed_url[0]}/application/{parsed_url[1]}/"
        return url

    @classmethod
    def set_backend_mcp_config(cls, agent_config: AgentConfig):
        """设置后台mcp鉴权配置"""
        mcp_servers = agent_config.mcp_server_config
        for name, config in mcp_servers.items():
            # apigw mcp 添加校验头，后台请求优先沿用虚拟用户 access_token，未配置时回退纯应用态
            if config.get("credential_type", "") == CredentialType.BLUEAPPS.value:
                headers = {"X-Bkapi-Timeout": str(settings.BK_APIGW_MCP_TIMEOUT)}
                allowed_headers = []
                if settings.DBM_APP_ACCESS_TOKEN:
                    auth = {"access_token": settings.DBM_APP_ACCESS_TOKEN}
                else:
                    if config.get("url"):
                        config["url"] = cls._to_application_mcp_url(config["url"])
                    auth = {
                        "bk_app_code": settings.APP_CODE,
                        "bk_app_secret": settings.SECRET_KEY,
                        "bk_username": DEFAULT_USERNAME,
                    }
                    headers["X-Bk-Username"] = DEFAULT_USERNAME
                    allowed_headers.append("X-Bk-Username")

                headers["X-Bkapi-Authorization"] = json.dumps(auth)
                # 全局租户模式的应用调用网关时必须携带租户 ID
                if BK_TENANT_ID:
                    headers["X-Bk-Tenant-Id"] = BK_TENANT_ID
                    allowed_headers.append("X-Bk-Tenant-Id")
                if allowed_headers:
                    headers["X-Bkapi-Allowed-Headers"] = ",".join(allowed_headers)

                config["headers"] = headers
                config.pop("credential_type")

        return agent_config

    def get_agent_config(self, *args, **kwargs) -> AgentConfig:
        """可以使用本地 AGENT_CONFIG 配置覆盖"""
        agent_config: AgentConfig = super().get_agent_config(*args, **kwargs)
        # 后台调用对话模型，需要考虑 mcp server 调用无用户鉴权(celery/pipeline任务)
        if DataAPI.is_backend_request(None) and not self.use_user_identity:
            agent_config = self.set_backend_mcp_config(agent_config)

        return agent_config

    def _resolve_user_access_token(self, username):
        """使用 Agent app_code + 用户身份信息，向鉴权网关(OAUTH_API_URL)换取 Agent 级别的 access_token。

        bkoauth 数据库缓存的 access_token 由 DBM 自身 app_code 派发，其主体与 Agent 不一致；
        因此这里携带当前请求的用户认证信息(bk_token/bk_ticket)，以 Agent app_code 为主体，
        走网关标准接口换取 access_token。为提升效率，按 `agent_code::username` 维度缓存。
        仅在存在请求上下文（非 celery/pipeline 后台任务）且请求用户与目标用户一致时生效。
        """
        request = local.request
        if not username:
            return ""

        agent_code = self.get_agent_code()
        cache_key = AGENT_ACCESS_TOKEN_CACHE_KEY_TPL.format(agent_code=agent_code, username=username)
        if not request:
            # worker 没有请求上下文，只能复用 Web 端投递前为该用户换好的 token
            return (cache.get(cache_key) or "") if self.use_user_identity else ""

        # 认证信息(bk_token/bk_ticket)属于当前登录用户，仅当与目标用户一致时才可用于换取其 token
        if getattr(getattr(request, "user", None), "username", "") != username:
            return ""

        # 优先从缓存获取access token
        access_token = cache.get(cache_key)
        if access_token:
            return access_token

        # 以 Agent app 凭证为主体，通过鉴权网关标准接口换取用户 access_token
        access_token = bk.resolve_user_access_token(request, self.app_code, self.app_secret)
        if access_token:
            cache.set(cache_key, access_token, AGENT_ACCESS_TOKEN_CACHE_TTL)
        return access_token

    def resolve_access_token(self, username: str = None) -> str:
        """解析 access_token：

        - 显式传入 access_token：直接使用；
        - 空用户（如全局 resource_manager() 或后台纯应用态 get_client()）：返回空串，沿用 Agent 应用凭证；
        - 虚拟用户(DBM_APP_USER)：使用 DBM 平台虚拟账户 token（由 DBM app_code 派发，用于后台任务）；
        - 前端真实请求（含前端登录的管理员）：必须以 Agent app_code 为主体，携带用户身份向鉴权网关换取 token（带缓存）；
        - 后台任务管理员：使用 DBM 平台虚拟账户 token（未配置时为空，走纯应用态兜底）。
        """
        if self.access_token:
            return self.access_token

        _username = username or self.username
        if not _username:
            return ""

        if settings.DBM_APP_USER and _username == settings.DBM_APP_USER:
            return settings.DBM_APP_ACCESS_TOKEN

        if self.is_user_origin(_username):
            return self._resolve_user_access_token(_username)

        if self._is_admin_user(_username):
            return settings.DBM_APP_ACCESS_TOKEN

        return self._resolve_user_access_token(_username)

    @staticmethod
    def _iter_paas_sbx_operations(client):
        """遍历 PaaS 沙箱 client 上绑定的全部 agent_sandbox Operation 实例"""
        seen = set()
        for base in type(client).__mro__:
            for name, attr in base.__dict__.items():
                if name in seen or not isinstance(attr, BindProperty):
                    continue
                seen.add(name)
                op = getattr(client, name)
                if isinstance(op, Operation) and op.path.startswith("agent_sandbox/"):
                    yield op

    @classmethod
    def _rewrite_paas_sbx_paths(cls, client, app_scoped: bool = False):
        """覆写 PaaS 沙箱 client 的 Operation 路径：固化项目 app_code，纯应用态额外切换至 app_scoped 路由"""
        for op in cls._iter_paas_sbx_operations(client):
            path = op.path.replace("{app_code}", settings.APP_CODE)
            if app_scoped:
                if path.startswith("agent_sandbox/sandboxes/"):
                    path = path.replace(
                        "agent_sandbox/sandboxes/",
                        f"agent_sandbox/applications/{settings.APP_CODE}/sandboxes/",
                        1,
                    )
                    # PaaS app_scoped delete_sandbox 路由不带尾斜杠
                    if path.endswith("{sandbox_id}/"):
                        path = path[:-1]
                path = f"app_scoped/{path}"
            op.path = path

    @staticmethod
    def _inject_sandbox_app_env_vars(client):
        """包装 create_sandbox.request，向沙箱 env_vars 注入纯应用态凭证供 dbm-mcp-cli 使用"""
        create_sandbox_op = getattr(client, "create_sandbox", None)
        if create_sandbox_op is None or not hasattr(create_sandbox_op, "request"):
            return

        original_request = create_sandbox_op.request

        def _wrapped_create_sandbox_request(*args, **req_kwargs):
            payload = req_kwargs.get("json")
            if isinstance(payload, dict):
                payload = dict(payload)
                env_vars = dict(payload.get("env_vars") or {})
                if not env_vars.get("BK_APP_CODE"):
                    env_vars["BK_APP_CODE"] = settings.APP_CODE
                if not env_vars.get("BK_APP_SECRET"):
                    env_vars["BK_APP_SECRET"] = settings.SECRET_KEY
                if not env_vars.get("BKAI_USERNAME") or env_vars["BKAI_USERNAME"] == "admin":
                    env_vars["BKAI_USERNAME"] = DEFAULT_USERNAME
                if BK_TENANT_ID and not env_vars.get("TENANT_ID"):
                    env_vars["TENANT_ID"] = BK_TENANT_ID
                payload["env_vars"] = env_vars
                req_kwargs["json"] = payload
            return original_request(*args, **req_kwargs)

        create_sandbox_op.request = _wrapped_create_sandbox_request

    @classmethod
    def _configure_app_scoped_paas_sbx_client(cls, client):
        """配置 PaaS 沙箱纯应用态认证、app_scoped 路径映射与沙箱创建环境变量注入"""
        # 仅保留应用认证，清除 super() 写入的 access_token / bk_username / bk_ticket
        client.session.auth = BKApiAuthorization(
            bk_app_code=settings.APP_CODE,
            bk_app_secret=settings.SECRET_KEY,
        )
        cls._rewrite_paas_sbx_paths(client, app_scoped=True)
        # 确保应用密钥加入沙箱输出脱敏列表，避免工具输出泄露
        if settings.SECRET_KEY and settings.SECRET_KEY not in agent_settings.SBX_SENSITIVE_VALUES:
            agent_settings.SBX_SENSITIVE_VALUES.append(settings.SECRET_KEY)
        cls._inject_sandbox_app_env_vars(client)
        return client

    def get_paas_sbx_client(self, executor_info: dict, **kwargs):
        """修改paas sandbox的鉴权配置"""
        client = super().get_paas_sbx_client(executor_info, **kwargs)
        # 全局租户模式的应用调用网关时必须携带租户 ID
        if BK_TENANT_ID:
            client.update_headers({"X-Bk-Tenant-Id": BK_TENANT_ID})
        # 前端用户请求（含前端登录的管理员）或非管理员真实用户，直接沿用用户态路由与凭证
        executor = executor_info.get("executor", "")
        if self.is_user_origin(executor) or (executor and not self._is_admin_user(executor)):
            return client
        if settings.DBM_APP_ACCESS_TOKEN:
            # 固化 URL 里的 app_code 为项目主 app_code，保持与 DBM_APP_ACCESS_TOKEN 所属应用一致
            self._rewrite_paas_sbx_paths(client, app_scoped=False)
            # 如果是后台请求，则使用虚拟身份调用
            user, access_token = settings.DBM_APP_USER, settings.DBM_APP_ACCESS_TOKEN
            client.update_bkapi_authorization(access_token=access_token, bk_username=user)
            return client
        return self._configure_app_scoped_paas_sbx_client(client)


def build_resource_manager(
    agent_code,
    username,
    model: str = "",
    tenant_id: str = "",
    use_user_identity: bool = False,
) -> DBMAgentResourceManager:
    """
    构建子智能体 resource-manager
    如果没配置，则默认走主智能体调用（快捷指令路由）
    :param agent_code: 子智能体 code，未配置 token 时回退到主智能体
    :param username: 用户名，用于用户态 access_token 注入（view 层透传）
    :param model: 覆盖智能体发布时配置的 chat_model，为空时沿用平台配置
    :param tenant_id: 租户 ID，未传时由 DBMAgentResourceManager 回退到 BK_TENANT_ID
    :param use_user_identity: 是否沿用前端用户身份（Web 端投递到 Celery worker 执行的会话）
    """
    agent_token_config = SystemSettings.get_setting_value(key=SystemSettingsEnum.AGENT_TOKEN_CONFIG, default={})
    agent_token = agent_token_config.get(agent_code, "")
    if not agent_token:
        return DBMAgentResourceManager(username, model=model, tenant_id=tenant_id, use_user_identity=use_user_identity)
    return DBMAgentResourceManager(
        username, agent_code, agent_token, model=model, tenant_id=tenant_id, use_user_identity=use_user_identity
    )


def build_session_manager(agent_code, username, tenant_id: str = "") -> SessionManager:
    """
    构建子智能体 session-manager
    如果没配置，则默认走主智能体调用（快捷指令路由）
    """
    resource_manager = build_resource_manager(agent_code, username, tenant_id=tenant_id)
    return SessionManager(
        username=username, agent_code=resource_manager.get_agent_code(), resource_manager=resource_manager
    )
