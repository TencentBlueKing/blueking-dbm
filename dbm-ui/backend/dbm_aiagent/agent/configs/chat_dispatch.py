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
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional, Union

from aidev_bkplugin.services.chat_tasks_inline import ChatInlineDispatcher
from aidev_bkplugin.services.producer_dispatch import CHAT_TASK_NAME, ChatDispatcher, ChatExecutionSpec
from django.conf import settings
from django.core.cache import cache

from backend.components.base import DataAPI
from backend.dbm_aiagent.agent.configs.manager import DBMAgentResourceManager, build_resource_manager
from backend.dbm_aiagent.exceptions import RATE_LIMIT_CODE_NAMES, extract_exception_error_info

logger = logging.getLogger("root")

# Web 端发起的对话按会话打标，worker 据此沿用用户身份
CHAT_USER_ORIGIN_CACHE_KEY_TPL = "agent_chat_user_origin::{session_code}"
# worker 内 Chat 任务的失败详情；SDK 回给 Web 端的只有异常类型名
CHAT_FAILURE_CACHE_KEY_TPL = "agent_chat_failure::{session_code}"
CHAT_FAILURE_CACHE_TTL = 5 * 60
CHAT_FAILURE_WAIT_SECONDS = 2
CHAT_FAILURE_MAX_LENGTH = 2000

# 当前进程执行（BKAI_CHAT_USE_CELERY=0）时没有任务 spec，由投递方写入目标智能体
_dispatching_agent_code: ContextVar[str] = ContextVar("dbm_chat_agent_code", default="")


class ChatWorkerError(RuntimeError):
    """Celery Chat worker 失败的结构化异常（兼容 RuntimeError 并保留状态码/错误码）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        code: Union[int, str, None] = None,
        code_name: Optional[str] = None,
        original_type: Optional[str] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.code_name = code_name
        self.original_type = original_type


class ChatWorkerTimeoutError(TimeoutError):
    """Celery Chat worker 超时失败的结构化异常（兼容 TimeoutError）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        code: Union[int, str, None] = None,
        code_name: Optional[str] = None,
        original_type: Optional[str] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.code_name = code_name
        self.original_type = original_type


def use_celery_chat() -> bool:
    return getattr(settings, "BKAI_CHAT_USE_CELERY", True)


def _current_chat_task_spec() -> dict:
    try:
        from celery import current_task

        if getattr(current_task, "name", None) != CHAT_TASK_NAME:
            return {}
        spec = (getattr(current_task.request, "kwargs", None) or {}).get("spec")
        return spec if isinstance(spec, dict) else {}
    except Exception:
        logger.exception("[dbm_aiagent] 读取 Chat 任务 spec 失败")
        return {}


def build_chat_resource_manager(username: str = "", model: str = "", tenant_id: str = "") -> DBMAgentResourceManager:
    """``BKAI_CHAT_RESOURCE_MANAGER_FACTORY``：执行 Chat 时重建本轮 resource manager。

    SDK 只把 username / model / tenant_id 传进工厂。目标智能体在 Celery 里取自任务 spec.agent_code，
    在当前进程执行时取自投递方写入的上下文。
    """
    spec = _current_chat_task_spec()
    agent_code = spec.get("agent_code") or _dispatching_agent_code.get()
    session_code = spec.get("session_code")
    use_user_identity = False
    if session_code:
        origin = cache.get(CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code=session_code))
        use_user_identity = origin is not None and origin == (username or "")
    return build_resource_manager(
        agent_code,
        username or "",
        model or "",
        tenant_id=tenant_id,
        use_user_identity=use_user_identity,
    )


def prepare_chat_dispatch(resource_manager, username: str, session_code: str) -> None:
    """投递前调用。非后台发起且为当前登录用户本人请求时预热用户 token，并标记该会话按用户身份执行。"""
    if not session_code or DataAPI.is_backend_request(None):
        return
    if isinstance(resource_manager, DBMAgentResourceManager) and not resource_manager.is_user_origin(username):
        return
    resource_manager.resolve_access_token(username)
    ttl = getattr(settings, "BKAI_CHAT_QUEUE_TIMEOUT", 300) + 60
    cache.set(CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code=session_code), username or "", ttl)


def record_chat_task_failure(sender=None, exception=None, kwargs=None, **_):
    """Celery ``task_failure`` 信号：在 worker 记下 Chat 任务的失败详情及结构化元数据。"""
    if getattr(sender, "name", None) != CHAT_TASK_NAME:
        return
    spec = (kwargs or {}).get("spec") or {}
    session_code = spec.get("session_code") if isinstance(spec, dict) else None
    if not session_code:
        return
    exc_type = type(exception).__name__
    try:
        message = str(exception)[:CHAT_FAILURE_MAX_LENGTH]
    except Exception:
        message = ""
    detail = f"{exc_type}: {message}"[:CHAT_FAILURE_MAX_LENGTH] if message else exc_type[:CHAT_FAILURE_MAX_LENGTH]
    payload = {
        "detail": detail,
        "at": time.time(),
    }
    if isinstance(exception, BaseException):
        try:
            info = extract_exception_error_info(exception)
            payload.update(
                {
                    "exc_type": exc_type,
                    "message": message,
                    "status_code": info.status_code,
                    "code": info.code,
                    "code_name": info.code_name,
                    "is_timeout": info.is_timeout,
                }
            )
        except Exception as exc:
            logger.debug("[dbm_aiagent] failed to extract structured chat failure fields: %s", exc)
    cache.set(
        CHAT_FAILURE_CACHE_KEY_TPL.format(session_code=session_code),
        payload,
        CHAT_FAILURE_CACHE_TTL,
    )


def _wait_chat_failure(session_code: str, since: float) -> Optional[dict]:
    # SDK 先回错误再抛出异常，task_failure 晚于 Web 端收到错误回执
    key = CHAT_FAILURE_CACHE_KEY_TPL.format(session_code=session_code)
    deadline = time.monotonic() + CHAT_FAILURE_WAIT_SECONDS
    while True:
        failure = cache.get(key)
        if isinstance(failure, dict):
            recorded_at = failure.get("at")
            if isinstance(recorded_at, (int, float)) and not isinstance(recorded_at, bool) and recorded_at >= since:
                return failure
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def _try_build_agent_exception(
    message: str,
    *,
    status_code: Optional[int],
    code: Union[int, str, None],
    code_name: Optional[str],
) -> Optional[Exception]:
    """惰性构造 SDK AgentException；SDK 变更或签名不兼容时静默返回 None 由调用方降级。"""
    try:
        from aidev_agent.exceptions import AgentException

        exc = AgentException(
            message=message,
            status_code=status_code,
            code=code,
            code_name=code_name,
        )
        if (
            isinstance(exc, Exception)
            and getattr(exc, "status_code", None) == status_code
            and getattr(exc, "code", None) == code
            and getattr(exc, "code_name", None) == code_name
        ):
            return exc
    except Exception as exc:
        logger.debug("[dbm_aiagent] failed to reconstruct AgentException, falling back to ChatWorkerError: %s", exc)
    return None


def _build_worker_exception(failure: dict) -> Exception:
    detail = str(failure.get("detail") or "")
    raw_message = failure.get("message")
    message = raw_message if isinstance(raw_message, str) and raw_message else detail

    raw_status = failure.get("status_code")
    status_code = (
        raw_status
        if isinstance(raw_status, int) and not isinstance(raw_status, bool) and 100 <= raw_status <= 599
        else None
    )
    raw_code = failure.get("code")
    code = raw_code if isinstance(raw_code, (int, str)) and not isinstance(raw_code, bool) else None
    raw_code_name = failure.get("code_name")
    code_name = raw_code_name.strip() if isinstance(raw_code_name, str) and raw_code_name.strip() else None
    raw_exc_type = failure.get("exc_type")
    exc_type = raw_exc_type.strip() if isinstance(raw_exc_type, str) and raw_exc_type.strip() else None
    is_timeout = failure.get("is_timeout") is True
    is_rate_limit = status_code == 429 or code_name in RATE_LIMIT_CODE_NAMES

    if is_timeout and not is_rate_limit:
        return ChatWorkerTimeoutError(
            detail,
            status_code=status_code,
            code=code,
            code_name=code_name,
            original_type=exc_type,
        )
    if exc_type == "AgentException":
        rebuilt_agent_exc = _try_build_agent_exception(
            message,
            status_code=status_code,
            code=code,
            code_name=code_name,
        )
        if rebuilt_agent_exc is not None:
            return rebuilt_agent_exc
    return ChatWorkerError(
        detail,
        status_code=status_code,
        code=code,
        code_name=code_name,
        original_type=exc_type,
    )


@contextmanager
def chat_dispatch_context(agent_code: str, session_code: str):
    """包住一次 Chat 投递：向工厂提供目标智能体，并把 worker 的失败详情与结构化元数据还原到异常。"""
    token = _dispatching_agent_code.set(agent_code or "")
    started_at = time.time()
    try:
        yield
    except RuntimeError as err:
        failure = _wait_chat_failure(session_code, started_at) if session_code and use_celery_chat() else None
        if not failure or not failure.get("detail"):
            raise
        try:
            rebuilt = _build_worker_exception(failure)
        except Exception:
            rebuilt = RuntimeError(str(failure["detail"]))
        raise rebuilt from err
    finally:
        _dispatching_agent_code.reset(token)


def dispatch_chat(spec: ChatExecutionSpec, execute_kwargs):
    """按 ``BKAI_CHAT_USE_CELERY`` 选择投递 Celery 或在当前进程执行，与 SDK 前端视图保持一致。"""
    dispatcher_cls = ChatDispatcher if use_celery_chat() else ChatInlineDispatcher
    with chat_dispatch_context(spec.agent_code, spec.session_code):
        return dispatcher_cls(spec).execute(execute_kwargs)
