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
import json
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
        manager = MagicMock(use_user_identity=True)
        with patch.object(
            module, "_current_chat_task_spec", return_value={"agent_code": "ai-tendis-agent", "session_code": "s-1"}
        ), patch.object(module, "build_resource_manager", return_value=manager) as build:
            result = module.build_chat_resource_manager(username="tester", model="m", tenant_id="t")
        build.assert_called_once_with("ai-tendis-agent", "tester", "m", tenant_id="t", use_user_identity=True)
        assert result is manager

    @pytest.mark.parametrize("origin", [None, "someone-else"])
    def test_backend_or_other_user_keeps_backend_identity(self, chat_dispatch, origin):
        module, cache = chat_dispatch
        if origin is not None:
            cache.set(module.CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code="s-1"), origin)
        with patch.object(
            module, "_current_chat_task_spec", return_value={"agent_code": "ai-dbm", "session_code": "s-1"}
        ), patch.object(module, "build_resource_manager", return_value=MagicMock(use_user_identity=False)) as build:
            result = module.build_chat_resource_manager(username="tester")
        build.assert_called_once_with("ai-dbm", "tester", "", tenant_id="", use_user_identity=False)
        assert result.use_user_identity is False

    def test_inline_dispatch_uses_context_agent_code(self, chat_dispatch):
        module, _ = chat_dispatch
        with patch.object(module, "_current_chat_task_spec", return_value={}), patch.object(
            module, "build_resource_manager", return_value=MagicMock()
        ) as build:
            with module.chat_dispatch_context("ai-tendis-agent", "s-1"):
                module.build_chat_resource_manager(username="tester")
        build.assert_called_once_with("ai-tendis-agent", "tester", "", tenant_id="", use_user_identity=False)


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

    def test_record_chat_task_failure_persists_structured_fields(self, chat_dispatch):
        module, cache = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        class _RateLimitInner(Exception):
            status_code = 429
            body = {"code": 1642903, "code_name": "RATE_LIMIT_RESTRICTION"}

        outer = RuntimeError("Error executing agent: Error code: 429")
        outer.__cause__ = _RateLimitInner("rate limited")

        module.record_chat_task_failure(
            sender=sender,
            exception=outer,
            kwargs={"spec": {"session_code": "s-429"}},
        )
        saved = cache.get(module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-429"))
        assert saved["detail"].startswith("RuntimeError: Error executing agent: Error code: 429")
        assert saved["exc_type"] == "RuntimeError"
        assert saved["status_code"] == 429
        assert saved["code"] == 1642903
        assert saved["code_name"] == "RATE_LIMIT_RESTRICTION"
        assert saved["is_timeout"] is False

    def test_record_chat_task_failure_is_fail_open_on_uncooperative_exception(self, chat_dispatch):
        module, cache = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        class _HostileException(Exception):
            @property
            def status_code(self):
                raise RuntimeError("boom on getattr")

        module.record_chat_task_failure(
            sender=sender,
            exception=_HostileException("still recorded"),
            kwargs={"spec": {"session_code": "s-hostile"}},
        )
        saved = cache.get(module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-hostile"))
        assert saved["detail"] == "_HostileException: still recorded"
        assert "at" in saved

    def test_worker_429_agent_exception_reconstructed_and_detected(self, chat_dispatch):
        from aidev_agent.exceptions import AgentException

        from backend.dbm_aiagent.tasks.invoker import is_http_rate_limit_error

        module, _ = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        class _RateLimitInner(Exception):
            status_code = 429
            body = {"code": 1642903, "code_name": "RATE_LIMIT_RESTRICTION"}

        def fail(*_):
            wrapped = AgentException(message="Error executing agent: Error code: 429 - rate limit")
            wrapped.__cause__ = _RateLimitInner("rate limited")
            module.record_chat_task_failure(
                sender=sender,
                exception=wrapped,
                kwargs={"spec": {"session_code": "s-429-agent"}},
            )
            raise RuntimeError("AgentException")

        spec = MagicMock(agent_code="ai-dbm", session_code="s-429-agent")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail
            with pytest.raises(AgentException) as exc_info:
                module.dispatch_chat(spec, "kwargs")

        exc = exc_info.value
        assert exc.status_code == 429
        assert exc.code == 1642903
        assert exc.code_name == "RATE_LIMIT_RESTRICTION"
        assert is_http_rate_limit_error(exc) is True

    def test_worker_message_with_429_text_only_is_not_rate_limit(self, chat_dispatch):
        from backend.dbm_aiagent.tasks.invoker import is_http_rate_limit_error

        module, _ = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        def fail(*_):
            module.record_chat_task_failure(
                sender=sender,
                exception=ValueError("connect 1.1.1.1:429 failed"),
                kwargs={"spec": {"session_code": "s-text-429"}},
            )
            raise RuntimeError("ValueError")

        spec = MagicMock(agent_code="ai-dbm", session_code="s-text-429")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail
            with pytest.raises(RuntimeError, match="1.1.1.1:429") as exc_info:
                module.dispatch_chat(spec, "kwargs")

        assert is_http_rate_limit_error(exc_info.value) is False

    def test_worker_timeout_reconstructed_as_timeout_error(self, chat_dispatch):
        module, _ = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        def fail(*_):
            wrapped = RuntimeError("Error executing agent: deadline exceeded")
            wrapped.__cause__ = TimeoutError("agent timed out")
            module.record_chat_task_failure(
                sender=sender,
                exception=wrapped,
                kwargs={"spec": {"session_code": "s-timeout"}},
            )
            raise RuntimeError("AgentException")

        spec = MagicMock(agent_code="ai-dbm", session_code="s-timeout")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail
            with pytest.raises(TimeoutError, match="deadline exceeded") as exc_info:
                module.dispatch_chat(spec, "kwargs")

        assert isinstance(exc_info.value, module.ChatWorkerTimeoutError)

    def test_legacy_and_corrupt_cache_payloads_degrade_safely(self, chat_dispatch):
        import time as _time

        module, cache = chat_dispatch
        spec = MagicMock(agent_code="ai-dbm", session_code="s-legacy")

        def fail_legacy(*_):
            cache.set(
                module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-legacy"),
                {"detail": "LegacyError: old worker", "at": _time.time()},
            )
            raise RuntimeError("LegacyError")

        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail_legacy
            with pytest.raises(RuntimeError, match="LegacyError: old worker"):
                module.dispatch_chat(spec, "kwargs")

        spec_corrupt = MagicMock(agent_code="ai-dbm", session_code="s-corrupt")

        def fail_corrupt(*_):
            cache.set(
                module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-corrupt"),
                {
                    "detail": "AgentException: corrupt fields",
                    "at": _time.time(),
                    "exc_type": 12345,
                    "status_code": "not-an-int",
                    "code": {"nested": "bad"},
                    "code_name": ["bad"],
                    "is_timeout": "yes",
                },
            )
            raise RuntimeError("AgentException")

        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail_corrupt
            with pytest.raises(module.ChatWorkerError, match="corrupt fields") as exc_info:
                module.dispatch_chat(spec_corrupt, "kwargs")
        assert exc_info.value.status_code is None
        assert exc_info.value.code is None
        assert exc_info.value.code_name is None

    def test_sdk_import_or_constructor_breaking_change_falls_back_to_chat_worker_error(self, chat_dispatch):
        import builtins

        from backend.dbm_aiagent.tasks.invoker import is_http_rate_limit_error

        module, _ = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        class _FakeAgentException(Exception):
            status_code = 429
            code = 1642903
            code_name = "RATE_LIMIT_RESTRICTION"

        _FakeAgentException.__name__ = "AgentException"

        def fail_with_session(session_code):
            def _fail(*_):
                module.record_chat_task_failure(
                    sender=sender,
                    exception=_FakeAgentException("rate limited"),
                    kwargs={"spec": {"session_code": session_code}},
                )
                raise RuntimeError("AgentException")

            return _fail

        # 1) Simulate ImportError when importing aidev_agent.exceptions
        real_import = builtins.__import__

        def _broken_import(name, *args, **kwargs):
            if name == "aidev_agent.exceptions":
                raise ImportError("simulated sdk removal")
            return real_import(name, *args, **kwargs)

        spec_import = MagicMock(agent_code="ai-dbm", session_code="s-sdk-import")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls, patch("builtins.__import__", side_effect=_broken_import):
            celery_cls.return_value.execute.side_effect = fail_with_session("s-sdk-import")
            with pytest.raises(module.ChatWorkerError) as exc_info:
                module.dispatch_chat(spec_import, "kwargs")

        assert exc_info.value.status_code == 429
        assert exc_info.value.code_name == "RATE_LIMIT_RESTRICTION"
        assert is_http_rate_limit_error(exc_info.value) is True

        # 2) Simulate TypeError when AgentException.__init__ signature changes
        class _IncompatibleAgentException(Exception):
            def __init__(self, only_positional):
                super().__init__(only_positional)

        spec_ctor = MagicMock(agent_code="ai-dbm", session_code="s-sdk-ctor")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls, patch("aidev_agent.exceptions.AgentException", _IncompatibleAgentException):
            celery_cls.return_value.execute.side_effect = fail_with_session("s-sdk-ctor")
            with pytest.raises(module.ChatWorkerError) as exc_info:
                module.dispatch_chat(spec_ctor, "kwargs")

        assert exc_info.value.status_code == 429
        assert exc_info.value.code_name == "RATE_LIMIT_RESTRICTION"
        assert is_http_rate_limit_error(exc_info.value) is True

        # 3) Simulate SDK constructor succeeding but silently dropping ``code`` attribute
        class _DroppingCodeAgentException(Exception):
            def __init__(self, message=None, status_code=None, code=None, code_name=None):
                super().__init__(message)
                self.status_code = status_code
                self.code = None
                self.code_name = code_name

        spec_drop = MagicMock(agent_code="ai-dbm", session_code="s-sdk-drop-code")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls, patch("aidev_agent.exceptions.AgentException", _DroppingCodeAgentException):
            celery_cls.return_value.execute.side_effect = fail_with_session("s-sdk-drop-code")
            with pytest.raises(module.ChatWorkerError) as exc_info:
                module.dispatch_chat(spec_drop, "kwargs")

        assert exc_info.value.status_code == 429
        assert exc_info.value.code == 1642903
        assert exc_info.value.code_name == "RATE_LIMIT_RESTRICTION"
        assert is_http_rate_limit_error(exc_info.value) is True

    def test_worker_429_and_timeout_coexisting_chain_preserves_rate_limit(self, chat_dispatch):
        from backend.dbm_aiagent.exceptions import is_http_rate_limit_error

        module, _ = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        class _RateLimitInner(Exception):
            status_code = 429
            body = {"code": 1642903, "code_name": "RATE_LIMIT_RESTRICTION"}

        def fail(*_):
            outer = RuntimeError("Error executing agent: 429")
            outer.__cause__ = _RateLimitInner("rate limited")
            outer.__context__ = TimeoutError("earlier timeout")
            module.record_chat_task_failure(
                sender=sender,
                exception=outer,
                kwargs={"spec": {"session_code": "s-429-timeout"}},
            )
            raise RuntimeError("RuntimeError")

        spec = MagicMock(agent_code="ai-dbm", session_code="s-429-timeout")
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls:
            celery_cls.return_value.execute.side_effect = fail
            with pytest.raises(module.ChatWorkerError) as exc_info:
                module.dispatch_chat(spec, "kwargs")

        assert not isinstance(exc_info.value, TimeoutError)
        assert is_http_rate_limit_error(exc_info.value) is True

    def test_record_chat_task_failure_handles_broken_str(self, chat_dispatch):
        module, cache = chat_dispatch
        sender = MagicMock()
        sender.name = module.CHAT_TASK_NAME

        class _BrokenStrException(Exception):
            def __str__(self):
                raise RuntimeError("str failed")

        module.record_chat_task_failure(
            sender=sender,
            exception=_BrokenStrException(),
            kwargs={"spec": {"session_code": "s-broken-str"}},
        )
        saved = cache.get(module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-broken-str"))
        assert saved["detail"] == "_BrokenStrException"
        assert "at" in saved

    def test_chat_dispatch_context_reraises_on_missing_or_invalid_cache_and_builder_error(self, chat_dispatch):
        import time as _time

        module, cache = chat_dispatch
        spec = MagicMock(agent_code="ai-dbm", session_code="s-missing")
        cache.set(
            module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-missing"),
            {"detail": "Ignored", "at": True},
        )
        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "CHAT_FAILURE_WAIT_SECONDS", 0
        ), patch.object(module, "ChatDispatcher") as celery_cls:
            celery_cls.return_value.execute.side_effect = RuntimeError("OriginalOnly")
            with pytest.raises(RuntimeError, match="^OriginalOnly$"):
                module.dispatch_chat(spec, "kwargs")

        spec_fallback = MagicMock(agent_code="ai-dbm", session_code="s-builder-boom")

        def fail_with_cache(*_):
            cache.set(
                module.CHAT_FAILURE_CACHE_KEY_TPL.format(session_code="s-builder-boom"),
                {"detail": "FallbackDetail: boom", "at": _time.time()},
            )
            raise RuntimeError("Raw")

        with patch.object(module, "use_celery_chat", return_value=True), patch.object(
            module, "ChatDispatcher"
        ) as celery_cls, patch.object(module, "_build_worker_exception", side_effect=TypeError("builder failed")):
            celery_cls.return_value.execute.side_effect = fail_with_cache
            with pytest.raises(RuntimeError, match="FallbackDetail: boom"):
                module.dispatch_chat(spec_fallback, "kwargs")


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


class TestDBMResourceManagerAppMode:
    """后台无虚拟用户 access_token 时的纯应用态兼容测试"""

    @pytest.fixture
    def manager_module(self, agent_handler):
        return importlib.import_module("backend.dbm_aiagent.agent.configs.manager")

    @pytest.mark.parametrize(
        "bk_tenant_id, expected_allowed", [("", "X-Bk-Username"), ("system", "X-Bk-Username,X-Bk-Tenant-Id")]
    )
    def test_set_backend_mcp_config_app_mode(self, manager_module, settings, bk_tenant_id, expected_allowed):
        settings.DBM_APP_ACCESS_TOKEN = ""
        settings.APP_CODE = "bk-dbm"
        settings.SECRET_KEY = "test-app-secret"
        settings.BK_APIGW_MCP_TIMEOUT = 120

        agent_config = MagicMock()
        agent_config.mcp_server_config = {
            "mysql-query": {
                "url": "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/",
                "credential_type": manager_module.CredentialType.BLUEAPPS.value,
            },
            "sse-server": {
                "url": "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-sse/sse/",
                "credential_type": manager_module.CredentialType.BLUEAPPS.value,
            },
            "already-app": {
                "url": "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-x/application/mcp/",
                "credential_type": manager_module.CredentialType.BLUEAPPS.value,
            },
            "bkmemory": {
                "url": "https://bkmemory.example.com/prod/mcp/",
                "credential_type": manager_module.CredentialType.BLUEAPPS.value,
            },
            "custom-suffix": {
                "url": "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-x/custom/",
                "credential_type": manager_module.CredentialType.BLUEAPPS.value,
            },
            "external": {
                "url": "https://other.example.com/mcp/",
                "credential_type": "other",
                "headers": {"X-Custom": "1"},
            },
        }

        with patch.object(manager_module, "BK_TENANT_ID", bk_tenant_id), patch.object(
            manager_module, "get_admin_user", return_value="tenant-admin"
        ):
            manager_module.DBMAgentResourceManager.set_backend_mcp_config(agent_config)

        mysql_cfg = agent_config.mcp_server_config["mysql-query"]
        assert (
            mysql_cfg["url"]
            == "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/application/mcp/"
        )
        assert "credential_type" not in mysql_cfg
        assert json.loads(mysql_cfg["headers"]["X-Bkapi-Authorization"]) == {
            "bk_app_code": "bk-dbm",
            "bk_app_secret": "test-app-secret",
            "bk_username": "tenant-admin",
        }
        assert mysql_cfg["headers"]["X-Bk-Username"] == "tenant-admin"
        assert mysql_cfg["headers"]["X-Bkapi-Allowed-Headers"] == expected_allowed
        assert mysql_cfg["headers"]["X-Bkapi-Timeout"] == "120"
        if bk_tenant_id:
            assert mysql_cfg["headers"]["X-Bk-Tenant-Id"] == bk_tenant_id
        else:
            assert "X-Bk-Tenant-Id" not in mysql_cfg["headers"]

        assert (
            agent_config.mcp_server_config["sse-server"]["url"]
            == "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-sse/application/sse/"
        )
        assert (
            agent_config.mcp_server_config["already-app"]["url"]
            == "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-x/application/mcp/"
        )
        assert agent_config.mcp_server_config["bkmemory"]["url"] == "https://bkmemory.example.com/prod/mcp/"
        assert (
            agent_config.mcp_server_config["custom-suffix"]["url"]
            == "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-x/custom/"
        )
        assert agent_config.mcp_server_config["external"]["headers"] == {"X-Custom": "1"}

    def test_set_backend_mcp_config_legacy_token_mode(self, manager_module, settings):
        settings.DBM_APP_ACCESS_TOKEN = "virtual-token-123"
        settings.BK_APIGW_MCP_TIMEOUT = 90

        agent_config = MagicMock()
        agent_config.mcp_server_config = {
            "mysql-query": {
                "url": "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/",
                "credential_type": manager_module.CredentialType.BLUEAPPS.value,
            }
        }

        with patch.object(manager_module, "BK_TENANT_ID", "tenant-1"):
            manager_module.DBMAgentResourceManager.set_backend_mcp_config(agent_config)

        cfg = agent_config.mcp_server_config["mysql-query"]
        assert cfg["url"] == "https://bkapi.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/"
        assert json.loads(cfg["headers"]["X-Bkapi-Authorization"]) == {"access_token": "virtual-token-123"}
        assert cfg["headers"]["X-Bk-Tenant-Id"] == "tenant-1"
        assert cfg["headers"]["X-Bkapi-Allowed-Headers"] == "X-Bk-Tenant-Id"
        assert "X-Bk-Username" not in cfg["headers"]

    def _build_real_paas_client(self):
        from aidev_agent.api.paas_client import Client as PaasSandboxClient

        client = PaasSandboxClient(endpoint="https://bkapi.example.com/api/bkpaas3/prod")
        client.update_bkapi_authorization(
            bk_app_code="agent-code",
            bk_app_secret="agent-secret",
            bk_username="admin",
            access_token="stale-token",
        )
        return client

    def test_get_paas_sbx_client_real_user_unchanged_without_app_token(self, manager_module, settings):
        settings.DBM_APP_ACCESS_TOKEN = ""
        settings.APP_CODE = "bk-dbm"
        settings.SECRET_KEY = "test-app-secret"

        rm = object.__new__(manager_module.DBMAgentResourceManager)
        base_client = self._build_real_paas_client()

        with patch.object(manager_module.LLMOverrideResourceManager, "get_paas_sbx_client", return_value=base_client):
            client = rm.get_paas_sbx_client({"executor": "real_user"})

        assert client.create_sandbox.path == "agent_sandbox/applications/{app_code}/sandboxes/"
        assert client.delete_sandbox.path == "agent_sandbox/sandboxes/{sandbox_id}/"
        assert client.session.auth.auth["access_token"] == "stale-token"

    @pytest.mark.parametrize("executor", ["", "admin"])
    def test_get_paas_sbx_client_background_app_scoped_mode(self, manager_module, settings, executor):
        settings.DBM_APP_ACCESS_TOKEN = ""
        settings.APP_CODE = "bk-dbm"
        settings.SECRET_KEY = "secret-for-sbx-test"

        rm = object.__new__(manager_module.DBMAgentResourceManager)
        base_client = self._build_real_paas_client()
        captured = {}

        def fake_create_request(*args, **kwargs):
            captured["kwargs"] = kwargs
            return MagicMock()

        base_client.create_sandbox.request = fake_create_request
        orig_sensitive = list(manager_module.agent_settings.SBX_SENSITIVE_VALUES)
        try:
            with patch.object(
                manager_module.LLMOverrideResourceManager, "get_paas_sbx_client", return_value=base_client
            ), patch.object(manager_module, "BK_TENANT_ID", "system"), patch.object(
                manager_module, "get_admin_user", return_value="tenant-admin"
            ), patch.object(
                manager_module, "is_admin_user", side_effect=lambda u: u in {"admin", "tenant-admin"}
            ):
                client = rm.get_paas_sbx_client({"executor": executor})

                # 1) 验证 X-Bkapi-Authorization 仅含纯应用态凭证（无 access_token / bk_username）
                req = MagicMock(headers={})
                client.session.auth(req)
                assert json.loads(req.headers["X-Bkapi-Authorization"]) == {
                    "bk_app_code": "bk-dbm",
                    "bk_app_secret": "secret-for-sbx-test",
                }
                assert client.session.headers["X-Bk-Tenant-Id"] == "system"

                # 2) 验证全部 13 个接口路径均已动态改写为 app_scoped 且固化 APP_CODE
                expected_app_scoped_paths = {
                    "create_sandbox": "app_scoped/agent_sandbox/applications/bk-dbm/sandboxes/",
                    "delete_sandbox": "app_scoped/agent_sandbox/applications/bk-dbm/sandboxes/{sandbox_id}",
                    "exec_command": (
                        "app_scoped/agent_sandbox/applications/bk-dbm/sandboxes/{sandbox_id}/processes/exec"
                    ),
                    "upload_file": "app_scoped/agent_sandbox/applications/bk-dbm/sandboxes/{sandbox_id}/files/upload",
                    "download_file": (
                        "app_scoped/agent_sandbox/applications/bk-dbm/sandboxes/{sandbox_id}/files/download"
                    ),
                    "list_agent_sandbox_volumes": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/",
                    "create_agent_sandbox_volume": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/",
                    "delete_agent_sandbox_volume": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/{volume_id}",
                    "list_files": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/{volume_id}/files",
                    "delete_file": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/{volume_id}/files",
                    "stat_file": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/{volume_id}/files/stat",
                    "preview_file": "app_scoped/agent_sandbox/applications/bk-dbm/volumes/{volume_id}/files/preview",
                    "get_download_url": (
                        "app_scoped/agent_sandbox/applications/bk-dbm/volumes/{volume_id}/files/download_url"
                    ),
                }
                for op_name, expected_path in expected_app_scoped_paths.items():
                    assert getattr(client, op_name).path == expected_path
                assert not client.delete_sandbox.path.endswith("/")

                # 3) 验证密钥已加入脱敏列表且不会重复追加
                assert "secret-for-sbx-test" in manager_module.agent_settings.SBX_SENSITIVE_VALUES
                count_before = manager_module.agent_settings.SBX_SENSITIVE_VALUES.count("secret-for-sbx-test")
                assert count_before == 1

                # 4) 验证 create_sandbox.request 注入 BK_APP_CODE / BK_APP_SECRET / BKAI_USERNAME 兜底 / TENANT_ID
                client.create_sandbox.request(
                    json={"name": "sbx-1", "env_vars": {"BKAI_USERNAME": "admin", "FOO": "bar"}},
                    path_params={"app_code": "agent-code"},
                )
                env_vars = captured["kwargs"]["json"]["env_vars"]
                assert env_vars["BK_APP_CODE"] == "bk-dbm"
                assert env_vars["BK_APP_SECRET"] == "secret-for-sbx-test"
                assert env_vars["BKAI_USERNAME"] == "tenant-admin"
                assert env_vars["TENANT_ID"] == "system"
                assert env_vars["FOO"] == "bar"

                # 非 admin 的 BKAI_USERNAME 保持不变
                client.create_sandbox.request(json={"env_vars": {"BKAI_USERNAME": "dbm_bot"}})
                assert captured["kwargs"]["json"]["env_vars"]["BKAI_USERNAME"] == "dbm_bot"
        finally:
            manager_module.agent_settings.SBX_SENSITIVE_VALUES[:] = orig_sensitive

    def test_get_paas_sbx_client_background_legacy_token_mode(self, manager_module, settings):
        settings.DBM_APP_ACCESS_TOKEN = "legacy-virtual-token"
        settings.DBM_APP_USER = "dbm_virtual"
        settings.APP_CODE = "bk-dbm"

        rm = object.__new__(manager_module.DBMAgentResourceManager)
        base_client = self._build_real_paas_client()

        with patch.object(manager_module.LLMOverrideResourceManager, "get_paas_sbx_client", return_value=base_client):
            client = rm.get_paas_sbx_client({"executor": "admin"})

        assert client.create_sandbox.path == "agent_sandbox/applications/bk-dbm/sandboxes/"
        assert client.list_files.path == "agent_sandbox/applications/bk-dbm/volumes/{volume_id}/files"
        assert client.delete_sandbox.path == "agent_sandbox/sandboxes/{sandbox_id}/"
        assert client.session.auth.auth["access_token"] == "legacy-virtual-token"
        assert client.session.auth.auth["bk_username"] == "dbm_virtual"


class TestDBMResourceManagerTenantId:
    """测试多租户下 DBMAgentResourceManager 与视图层 tenant_id 透传及兜底"""

    @pytest.fixture
    def manager_module(self, agent_handler):
        return importlib.import_module("backend.dbm_aiagent.agent.configs.manager")

    def test_resource_manager_falls_back_to_bk_tenant_id(self, manager_module, settings, monkeypatch):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        monkeypatch.setenv("BKPAAS_APP_TENANT_ID", "")

        with patch.object(manager_module, "BK_TENANT_ID", "system"):
            rm = manager_module.DBMAgentResourceManager(username="tester")
        assert rm.tenant_id == "system"

    def test_resource_manager_explicit_tenant_id_takes_precedence(self, manager_module, settings, monkeypatch):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        monkeypatch.setenv("BKPAAS_APP_TENANT_ID", "")

        with patch.object(manager_module, "BK_TENANT_ID", "system"):
            rm = manager_module.DBMAgentResourceManager(username="tester", tenant_id="tenant-a")
        assert rm.tenant_id == "tenant-a"

    def test_resource_manager_single_tenant_uses_sdk_default(self, manager_module, settings, monkeypatch):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        monkeypatch.delenv("BKPAAS_APP_TENANT_ID", raising=False)

        with patch.object(manager_module, "BK_TENANT_ID", ""):
            rm = manager_module.DBMAgentResourceManager(username="tester")
        assert rm.tenant_id == "default"

    def test_get_client_injects_tenant_header(self, manager_module, settings, monkeypatch):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        monkeypatch.setenv("BKPAAS_APP_TENANT_ID", "")

        with patch.object(manager_module, "BK_TENANT_ID", "system"):
            rm = manager_module.DBMAgentResourceManager(username="tester")
            with patch.object(rm, "resolve_access_token", return_value=""):
                client = rm.get_client()
        assert client.session.headers["X-Bk-Tenant-Id"] == "system"

    def test_build_resource_manager_forwards_tenant_id(self, manager_module, settings):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"

        with patch.object(
            manager_module.SystemSettings, "get_setting_value", return_value={"ai-sub": "sub-secret"}
        ), patch.object(manager_module, "BK_TENANT_ID", ""):
            main_rm = manager_module.build_resource_manager("ai-dbm", "tester", tenant_id="system")
            sub_rm = manager_module.build_resource_manager("ai-sub", "tester", tenant_id="system")
        assert main_rm.tenant_id == "system"
        assert sub_rm.app_code == "ai-sub"
        assert sub_rm.tenant_id == "system"

    def test_mixin_get_resource_manager_forwards_request_tenant_id(self):
        from backend.dbm_aiagent.agent.builtin import AgentCodeResourceManagerMixin

        class DummyView(AgentCodeResourceManagerMixin):
            def __init__(self, request):
                self.request = request

            def get_username(self):
                return "tester"

        request = MagicMock()
        request.query_params = {"agent_code": "ai-dbm"}
        request.data = {}
        request.user = MagicMock(tenant_id="system")

        with patch("backend.dbm_aiagent.agent.builtin.build_resource_manager") as mock_build:
            DummyView(request).get_resource_manager()

        mock_build.assert_called_once_with("ai-dbm", username="tester", tenant_id="system")

    def test_mixin_get_resource_manager_always_uses_dbm_manager_when_agent_code_empty(self):
        from backend.dbm_aiagent.agent.builtin import AgentCodeResourceManagerMixin

        class DummyView(AgentCodeResourceManagerMixin):
            def __init__(self, request):
                self.request = request

            def get_username(self):
                return "admin"

        request = MagicMock()
        request.query_params = {}
        request.data = {}
        request.user = MagicMock(tenant_id="system")

        with patch("backend.dbm_aiagent.agent.builtin.env.BK_AIDEV_AGENT_APP_CODE", ""), patch(
            "backend.dbm_aiagent.agent.builtin.build_resource_manager"
        ) as mock_build:
            DummyView(request).get_resource_manager()

        mock_build.assert_called_once_with("", username="admin", tenant_id="system")


class TestAdminWebAccessToken:
    """前端管理员换票、后台兜底及 Sandbox 凭证放行测试"""

    @pytest.fixture
    def manager_module(self, agent_handler):
        return importlib.import_module("backend.dbm_aiagent.agent.configs.manager")

    def test_web_admin_resolves_user_access_token_instead_of_empty_app_token(self, manager_module, settings):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        settings.DBM_APP_USER = ""
        settings.DBM_APP_ACCESS_TOKEN = ""

        fake_request = MagicMock(user=MagicMock(username="admin"))
        fake_cache = _DictCache()
        with patch.object(manager_module, "local", MagicMock(request=fake_request)), patch.object(
            manager_module, "cache", fake_cache
        ), patch.object(
            manager_module.bk, "resolve_user_access_token", return_value="admin-ssm-token"
        ) as mock_resolve:
            rm = manager_module.DBMAgentResourceManager(username="admin")
            assert rm.username == "admin"
            assert rm.resolve_access_token("admin") == "admin-ssm-token"
            # 第二次命中缓存不再重复换票
            assert rm.resolve_access_token() == "admin-ssm-token"

        mock_resolve.assert_called_once_with(fake_request, "ai-dbm", "ai-dbm-secret")

    def test_web_user_does_not_fall_back_to_app_token_when_exchange_fails(self, manager_module, settings):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        settings.DBM_APP_USER = "bk_dbm_paas"
        settings.DBM_APP_ACCESS_TOKEN = "virtual-fallback-token"

        admin_req = MagicMock(user=MagicMock(username="admin"))
        user_req = MagicMock(user=MagicMock(username="alice"))
        fake_cache = _DictCache()

        with patch.object(manager_module, "cache", fake_cache), patch.object(
            manager_module.bk, "resolve_user_access_token", return_value=""
        ):
            with patch.object(manager_module, "local", MagicMock(request=admin_req)):
                admin_rm = manager_module.DBMAgentResourceManager(username="admin")
                assert admin_rm.resolve_access_token("admin") == ""

            with patch.object(manager_module, "local", MagicMock(request=user_req)):
                user_rm = manager_module.DBMAgentResourceManager(username="alice")
                assert user_rm.resolve_access_token("alice") == ""

    def test_backend_admin_and_virtual_user_use_app_token_without_exchange(self, manager_module, settings):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        settings.DBM_APP_USER = "bk_dbm_paas"
        settings.DBM_APP_ACCESS_TOKEN = "virtual-token"

        with patch.object(manager_module, "local", MagicMock(request=None)), patch.object(
            manager_module.bk, "resolve_user_access_token"
        ) as mock_resolve:
            rm = manager_module.DBMAgentResourceManager(username="admin")
            assert rm.username == ""
            assert rm.resolve_access_token("admin") == "virtual-token"
            assert rm.resolve_access_token("bk_dbm_paas") == "virtual-token"
            # 空用户名（如全局 resource_manager() 或后台 get_client()）必须返回空串，走 Agent 纯应用态
            assert rm.resolve_access_token("") == ""
            assert rm.resolve_access_token() == ""

        mock_resolve.assert_not_called()

    def test_global_singleton_get_client_uses_agent_app_auth_without_virtual_token(self, manager_module, settings):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        settings.DBM_APP_USER = "bk_dbm_paas"
        settings.DBM_APP_ACCESS_TOKEN = "bk-dbm-virtual-token"

        with patch.object(manager_module, "local", MagicMock(request=None)):
            rm = manager_module.DBMAgentResourceManager()
            client = rm.get_client()

        assert rm.username == ""
        assert client.session.auth.auth.get("access_token") is None
        assert client.session.auth.auth["bk_app_code"] == "ai-dbm"
        assert client.session.auth.auth["bk_app_secret"] == "ai-dbm-secret"

    def test_prepare_chat_dispatch_skips_mark_when_web_user_differs_from_target_admin(
        self, chat_dispatch, manager_module, settings
    ):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        settings.DBM_APP_USER = "bk_dbm_paas"
        settings.DBM_APP_ACCESS_TOKEN = "virtual-token"

        dispatch_mod, dispatch_cache = chat_dispatch
        web_req = MagicMock(user=MagicMock(username="alice"))
        with patch.object(manager_module, "local", MagicMock(request=web_req)), patch.object(
            dispatch_mod.DataAPI, "is_backend_request", return_value=False
        ):
            rm = manager_module.DBMAgentResourceManager(username="admin")
            dispatch_mod.prepare_chat_dispatch(rm, "admin", "s-backend-summary")

        assert rm.username == ""
        assert dispatch_cache.data == {}

    def test_worker_restores_web_admin_username_and_reads_prewarmed_token(
        self, chat_dispatch, manager_module, settings
    ):
        settings.AGENT_APP_CODE = "ai-dbm"
        settings.AGENT_APP_SECRET = "ai-dbm-secret"
        settings.DBM_APP_USER = ""
        settings.DBM_APP_ACCESS_TOKEN = ""

        dispatch_mod, dispatch_cache = chat_dispatch
        dispatch_cache.set(dispatch_mod.CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code="s-admin"), "admin")
        token_cache = _DictCache()
        token_cache.set(
            manager_module.AGENT_ACCESS_TOKEN_CACHE_KEY_TPL.format(agent_code="ai-dbm", username="admin"),
            "prewarmed-admin-token",
        )

        with patch.object(
            dispatch_mod, "_current_chat_task_spec", return_value={"agent_code": "ai-dbm", "session_code": "s-admin"}
        ), patch.object(manager_module.SystemSettings, "get_setting_value", return_value={}), patch.object(
            manager_module, "local", MagicMock(request=None)
        ), patch.object(
            manager_module, "cache", token_cache
        ):
            rm = dispatch_mod.build_chat_resource_manager(username="admin")
            assert rm.use_user_identity is True
            assert rm.username == "admin"
            assert rm.resolve_access_token("admin") == "prewarmed-admin-token"

    @pytest.mark.parametrize("via_worker", [False, True])
    def test_get_paas_sbx_client_keeps_user_mode_for_web_admin(self, manager_module, settings, via_worker):
        from aidev_agent.api.paas_client import Client as PaasSandboxClient

        settings.DBM_APP_ACCESS_TOKEN = ""
        settings.APP_CODE = "bk-dbm"
        settings.SECRET_KEY = "test-app-secret"

        rm = object.__new__(manager_module.DBMAgentResourceManager)
        rm.use_user_identity = via_worker
        fake_req = None if via_worker else MagicMock(user=MagicMock(username="admin"))
        base_client = PaasSandboxClient(endpoint="https://bkapi.example.com/api/bkpaas3/prod")

        with patch.object(manager_module, "local", MagicMock(request=fake_req)), patch.object(
            manager_module.LLMOverrideResourceManager, "get_paas_sbx_client", return_value=base_client
        ):
            client = rm.get_paas_sbx_client({"executor": "admin"})

        assert client.create_sandbox.path == "agent_sandbox/applications/{app_code}/sandboxes/"
        assert client.delete_sandbox.path == "agent_sandbox/sandboxes/{sandbox_id}/"

    def test_get_paas_sbx_client_backend_admin_with_virtual_token_still_rewrites_path(self, manager_module, settings):
        from aidev_agent.api.paas_client import Client as PaasSandboxClient

        settings.DBM_APP_USER = "bk_dbm_paas"
        settings.DBM_APP_ACCESS_TOKEN = "virtual-token"
        settings.APP_CODE = "bk-dbm"

        rm = object.__new__(manager_module.DBMAgentResourceManager)
        rm.use_user_identity = False
        base_client = PaasSandboxClient(endpoint="https://bkapi.example.com/api/bkpaas3/prod")

        with patch.object(manager_module, "local", MagicMock(request=None)), patch.object(
            manager_module.LLMOverrideResourceManager, "get_paas_sbx_client", return_value=base_client
        ):
            client = rm.get_paas_sbx_client({"executor": "admin", "access_token": "virtual-token"})

        assert client.create_sandbox.path == "agent_sandbox/applications/bk-dbm/sandboxes/"
        assert client.session.auth.auth["bk_username"] == "bk_dbm_paas"
        assert client.session.auth.auth["access_token"] == "virtual-token"


if __name__ == "__main__":
    pytest.main([__file__])
