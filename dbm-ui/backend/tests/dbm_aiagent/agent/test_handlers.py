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

import importlib
import sys
from contextlib import contextmanager, nullcontext
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.http import StreamingHttpResponse

from backend.dbm_aiagent.agent.constants import DBMAgentCode

AI_RESPONSE = {"choices": [{"delta": {"content": "回复正文"}}]}
TRACE_ID = "07d731498ddf6c7ce81684efcd328d8f"
_HANDLER_MOD = "backend.dbm_aiagent.agent.handlers"
_MODELS_MOD = "aidev_bkplugin.models"
_FAKE_MODEL_NAMES = ("Checkpoint", "Write", "EventSubscription", "EventDelivery")


def _ensure_aidev_models_importable():
    """aidev 未进 INSTALLED_APPS 时，Checkpoint 等模型类无法创建。先放入假模块，真实 handlers 才能导入。"""
    if _MODELS_MOD in sys.modules:
        return False
    try:
        importlib.import_module(_MODELS_MOD)
        return False
    except RuntimeError:
        sys.modules.pop(_MODELS_MOD, None)
        fake = ModuleType(_MODELS_MOD)
        for name in _FAKE_MODEL_NAMES:
            setattr(fake, name, MagicMock(name=name))
        sys.modules[_MODELS_MOD] = fake
        return True


@pytest.fixture(scope="module")
def agent_handler():
    """CI 默认 ENABLE_DBM_AI=false，conftest 会把 handlers 换成只有 AgentHandler 的桩。

    桩上没有 build_resource_manager，直接 patch 会 AttributeError。
    这里临时换回真实模块，测完再把桩装回去，避免影响其他用例。
    """
    saved = sys.modules.get(_HANDLER_MOD)
    is_stub = bool(getattr(saved, "_dbm_test_stub", False))
    installed_fake_models = False
    if is_stub:
        del sys.modules[_HANDLER_MOD]
        try:
            installed_fake_models = _ensure_aidev_models_importable()
            module = importlib.import_module(_HANDLER_MOD)
        except Exception:
            sys.modules[_HANDLER_MOD] = saved
            raise
    else:
        module = saved if saved is not None else importlib.import_module(_HANDLER_MOD)
    try:
        yield module.AgentHandler
    finally:
        if is_stub and saved is not None:
            sys.modules[_HANDLER_MOD] = saved
            parent_name, _, child = _HANDLER_MOD.rpartition(".")
            parent = sys.modules.get(parent_name)
            if parent is not None:
                setattr(parent, child, saved)
        if installed_fake_models:
            sys.modules.pop(_MODELS_MOD, None)


@contextmanager
def mock_agent_runtime(execute_result=AI_RESPONSE, trace_id=TRACE_ID):
    """屏蔽平台调用和 Celery 投递，暴露 dispatcher / client 供断言"""
    dispatcher = MagicMock()
    dispatcher.execute.return_value = execute_result
    resource_manager = MagicMock()
    resource_manager.get_agent_code.return_value = "ai-dbm"
    resource_manager.tenant_id = ""
    client = MagicMock()
    client.api.create_chat_session_content.return_value = {"data": {"id": 1}}
    with patch("backend.dbm_aiagent.agent.handlers.build_resource_manager", return_value=resource_manager), patch(
        "backend.dbm_aiagent.agent.handlers.dispatch_chat",
        side_effect=lambda spec, execute_kwargs: dispatcher.execute(execute_kwargs),
    ), patch("backend.dbm_aiagent.agent.handlers.prepare_chat_dispatch"), patch(
        "backend.dbm_aiagent.agent.handlers.AgentHelper.get_client", return_value=client
    ), patch(
        "backend.dbm_aiagent.agent.handlers.get_current_trace_id", return_value=trace_id
    ):
        yield dispatcher, client


class TestCreateChatCompletion:
    def test_non_stream_returns_raw_execute_result(self, agent_handler):
        """后台调用方直接取 choices[0].delta.content，Celery 回包结构不能被改写"""
        with mock_agent_runtime():
            result = agent_handler.create_chat_completion(
                agent_code=DBMAgentCode.DBM, session_code="s-1", session_content_id=1
            )
        assert result == AI_RESPONSE

    def test_execute_kwargs_carries_caller_context(self, agent_handler):
        with mock_agent_runtime() as (dispatcher, _):
            agent_handler.create_chat_completion(
                agent_code=DBMAgentCode.DBM, session_code="s-1", session_content_id=1, username="tester"
            )
        execute_kwargs = dispatcher.execute.call_args.args[0]
        assert execute_kwargs.session_code == "s-1"
        assert execute_kwargs.executor == "tester"
        assert execute_kwargs.caller_executor == "tester"
        assert execute_kwargs.caller_bk_app_code == settings.APP_CODE


class TestAskAgentWithContent:
    @staticmethod
    def __user_content_params(client):
        return client.api.create_chat_session_content.call_args.kwargs["json"]

    def test_user_content_carries_trace_id(self, agent_handler):
        with mock_agent_runtime() as (_, client):
            agent_handler.ask_agent_with_content(agent_code=DBMAgentCode.DBM, content="hi", session_code="s-1")
        assert self.__user_content_params(client)["property"]["trace_id"] == TRACE_ID

    def test_user_content_skips_property_without_active_span(self, agent_handler):
        with mock_agent_runtime(trace_id=None) as (_, client):
            agent_handler.ask_agent_with_content(agent_code=DBMAgentCode.DBM, content="hi", session_code="s-1")
        assert "property" not in self.__user_content_params(client)

    def test_command_agent_keeps_extra_property(self, agent_handler):
        """子智能体的工时统计字段不能被 trace_id 挤掉"""
        with mock_agent_runtime() as (_, client):
            agent_handler.ask_agent_with_content(
                agent_code=DBMAgentCode.MYSQL_SLOW_LOGS_QUERY, content="hi", session_code="s-1"
            )
        content_property = self.__user_content_params(client)["property"]
        assert content_property["extra"]["command"] == DBMAgentCode.MYSQL_SLOW_LOGS_QUERY
        assert content_property["trace_id"] == TRACE_ID

    def test_non_stream_returns_content_text(self, agent_handler):
        with mock_agent_runtime():
            response = agent_handler.ask_agent_with_content(
                agent_code=DBMAgentCode.DBM, content="hi", session_code="s-1"
            )
        assert response == "回复正文"

    def test_stream_returns_sse_response(self, agent_handler):
        with mock_agent_runtime(execute_result=iter(["data: {}\n\n"])):
            response = agent_handler.ask_agent_with_content(
                agent_code=DBMAgentCode.DBM, content="hi", session_code="s-1", stream=True
            )
        assert isinstance(response, StreamingHttpResponse)
        assert response.headers["content-type"] == "text/event-stream"


class _DictCache:
    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, timeout=None):
        self.data[key] = value


@pytest.fixture
def chat_dispatch(agent_handler):
    """依赖 agent_handler：CI 未开 AI 时由它先装好 aidev 假模型"""
    module = importlib.import_module("backend.dbm_aiagent.agent.configs.chat_dispatch")
    fake_cache = _DictCache()
    with patch.object(module, "cache", fake_cache):
        yield module, fake_cache


class TestChatResourceManagerFactory:
    def test_celery_task_uses_spec_agent_code_and_user_origin(self, chat_dispatch):
        module, cache = chat_dispatch
        cache.set(module.CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code="s-1"), "tester")
        manager = MagicMock(use_user_identity=False)
        with patch.object(
            module, "_current_chat_task_spec", return_value={"agent_code": "ai-tendis-agent", "session_code": "s-1"}
        ), patch.object(module, "build_resource_manager", return_value=manager) as build:
            result = module.build_chat_resource_manager(username="tester", model="m", tenant_id="t")
        build.assert_called_once_with("ai-tendis-agent", "tester", "m")
        assert result.tenant_id == "t"
        assert result.use_user_identity is True

    @pytest.mark.parametrize("origin", [None, "someone-else"])
    def test_backend_or_other_user_keeps_backend_identity(self, chat_dispatch, origin):
        module, cache = chat_dispatch
        if origin is not None:
            cache.set(module.CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code="s-1"), origin)
        with patch.object(
            module, "_current_chat_task_spec", return_value={"agent_code": "ai-dbm", "session_code": "s-1"}
        ), patch.object(module, "build_resource_manager", return_value=MagicMock(use_user_identity=False)):
            result = module.build_chat_resource_manager(username="tester")
        assert result.use_user_identity is False

    def test_inline_dispatch_uses_context_agent_code(self, chat_dispatch):
        module, _ = chat_dispatch
        with patch.object(module, "_current_chat_task_spec", return_value={}), patch.object(
            module, "build_resource_manager", return_value=MagicMock()
        ) as build:
            with module.chat_dispatch_context("ai-tendis-agent", "s-1"):
                module.build_chat_resource_manager(username="tester")
        build.assert_called_once_with("ai-tendis-agent", "tester", "")


class TestPrepareChatDispatch:
    def test_web_request_prewarms_token_and_marks_session(self, chat_dispatch):
        module, cache = chat_dispatch
        rm = MagicMock()
        with patch.object(module.DataAPI, "is_backend_request", return_value=False):
            module.prepare_chat_dispatch(rm, "tester", "s-1")
        rm.resolve_access_token.assert_called_once_with("tester")
        assert cache.get(module.CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code="s-1")) == "tester"

    def test_backend_request_skips_mark(self, chat_dispatch):
        module, cache = chat_dispatch
        rm = MagicMock()
        with patch.object(module.DataAPI, "is_backend_request", return_value=True):
            module.prepare_chat_dispatch(rm, "tester", "s-1")
        rm.resolve_access_token.assert_not_called()
        assert cache.data == {}


class TestChatViewDispatch:
    @pytest.mark.parametrize("thread_id, expect_thread_session", [("t-1", True), ("", False)])
    def test_marks_final_session_code(self, chat_dispatch, thread_id, expect_thread_session):
        builtin = importlib.import_module("backend.dbm_aiagent.agent.builtin")
        resources = MagicMock(app_code="ai-tendis-agent")
        resources.get_agent_code.return_value = "ai-tendis-agent"
        data = {"thread_id": thread_id, "execute_kwargs": MagicMock(stream_mode="")}
        with patch.object(builtin, "prepare_chat_dispatch") as prepare, patch.object(
            builtin, "chat_dispatch_context", return_value=nullcontext()
        ) as ctx, patch.object(builtin.ChatCompletionViewSet, "_dispatch_chat", return_value="ok") as super_dispatch:
            assert builtin.AIChatCompletionViewSet()._dispatch_chat(data, "tester", resources, "s-1", "") == "ok"
        dispatched = super_dispatch.call_args.args[2]
        assert dispatched.app_code == (builtin.agent_settings.APP_CODE or "")
        assert dispatched.get_agent_code() == "ai-tendis-agent"
        expected = (
            builtin.SessionManager.generate_session_code("tester", "ai-tendis-agent", "t-1")
            if expect_thread_session
            else "s-1"
        )
        prepare.assert_called_once_with(resources, "tester", expected)
        ctx.assert_called_once_with("ai-tendis-agent", expected)


class TestDispatchChat:
    @pytest.mark.parametrize(
        "use_celery, dispatcher_name", [(True, "ChatDispatcher"), (False, "ChatInlineDispatcher")]
    )
    def test_follows_use_celery_switch(self, chat_dispatch, use_celery, dispatcher_name):
        module, _ = chat_dispatch
        spec = MagicMock(agent_code="ai-dbm", session_code="s-1")
        with patch.object(module, "use_celery_chat", return_value=use_celery), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls, patch.object(module, "ChatInlineDispatcher") as inline_cls:
            module.dispatch_chat(spec, "kwargs")
        chosen = celery_cls if dispatcher_name == "ChatDispatcher" else inline_cls
        chosen.return_value.execute.assert_called_once_with("kwargs")

    def test_worker_failure_detail_replaces_type_name(self, chat_dispatch):
        module, _ = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        def fail(*_):
            module.record_chat_task_failure(
                sender=sender, exception=ValueError("Table doesn't exist"), kwargs={"spec": {"session_code": "s-1"}}
            )
            raise RuntimeError("ValueError")

        spec = MagicMock(agent_code="ai-dbm", session_code="s-1")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail
            with pytest.raises(RuntimeError, match="ValueError: Table doesn't exist"):
                module.dispatch_chat(spec, "kwargs")


class TestDBMResourceManagerIdentity:
    @pytest.fixture
    def manager_module(self, agent_handler):
        return importlib.import_module("backend.dbm_aiagent.agent.configs.manager")

    @pytest.mark.parametrize("use_user_identity, expect_backend", [(False, True), (True, False)])
    def test_backend_mcp_config_only_without_user_identity(self, manager_module, use_user_identity, expect_backend):
        rm = object.__new__(manager_module.DBMAgentResourceManager)
        rm.use_user_identity = use_user_identity
        with patch.object(
            manager_module.LLMOverrideResourceManager, "get_agent_config", return_value="cfg"
        ), patch.object(manager_module.DataAPI, "is_backend_request", return_value=True), patch.object(
            manager_module.DBMAgentResourceManager, "set_backend_mcp_config"
        ) as set_backend:
            rm.get_agent_config("ai-dbm")
        assert set_backend.called is expect_backend

    @pytest.mark.parametrize("use_user_identity, expected", [(True, "user-token"), (False, "")])
    def test_worker_reads_prewarmed_token_only_for_user_origin(self, manager_module, use_user_identity, expected):
        rm = object.__new__(manager_module.DBMAgentResourceManager)
        rm.use_user_identity = use_user_identity
        fake_cache = _DictCache()
        fake_cache.set(
            manager_module.AGENT_ACCESS_TOKEN_CACHE_KEY_TPL.format(agent_code="ai-dbm", username="tester"),
            "user-token",
        )
        with patch.object(manager_module, "local", MagicMock(request=None)), patch.object(
            manager_module, "cache", fake_cache
        ), patch.object(manager_module.DBMAgentResourceManager, "get_agent_code", return_value="ai-dbm"):
            assert rm._resolve_user_access_token("tester") == expected


if __name__ == "__main__":
    pytest.main([__file__])
