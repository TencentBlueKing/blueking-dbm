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

from aidev_bkplugin.services.chat_tasks_inline import ChatInlineDispatcher
from aidev_bkplugin.services.producer_dispatch import CHAT_TASK_NAME, ChatDispatcher, ChatExecutionSpec
from django.conf import settings
from django.core.cache import cache

from backend.components.base import DataAPI
from backend.dbm_aiagent.agent.configs.manager import DBMAgentResourceManager, build_resource_manager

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
    manager = build_resource_manager(agent_code, username or "", model or "")
    if tenant_id:
        manager.tenant_id = tenant_id
    session_code = spec.get("session_code")
    if session_code:
        origin = cache.get(CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code=session_code))
        manager.use_user_identity = origin is not None and origin == (username or "")
    return manager


def prepare_chat_dispatch(resource_manager, username: str, session_code: str) -> None:
    """投递前调用。非后台发起时预热用户 token，并标记该会话按用户身份执行。"""
    if not session_code or DataAPI.is_backend_request(None):
        return
    resource_manager.resolve_access_token(username)
    ttl = getattr(settings, "BKAI_CHAT_QUEUE_TIMEOUT", 300) + 60
    cache.set(CHAT_USER_ORIGIN_CACHE_KEY_TPL.format(session_code=session_code), username or "", ttl)


def record_chat_task_failure(sender=None, exception=None, kwargs=None, **_):
    """Celery ``task_failure`` 信号：在 worker 记下 Chat 任务的失败详情。"""
    if getattr(sender, "name", None) != CHAT_TASK_NAME:
        return
    spec = (kwargs or {}).get("spec") or {}
    session_code = spec.get("session_code") if isinstance(spec, dict) else None
    if not session_code:
        return
    detail = f"{type(exception).__name__}: {exception}"[:CHAT_FAILURE_MAX_LENGTH]
    cache.set(
        CHAT_FAILURE_CACHE_KEY_TPL.format(session_code=session_code),
        {"detail": detail, "at": time.time()},
        CHAT_FAILURE_CACHE_TTL,
    )


def _wait_chat_failure_detail(session_code: str, since: float) -> str:
    # SDK 先回错误再抛出异常，task_failure 晚于 Web 端收到错误回执
    key = CHAT_FAILURE_CACHE_KEY_TPL.format(session_code=session_code)
    deadline = time.monotonic() + CHAT_FAILURE_WAIT_SECONDS
    while True:
        failure = cache.get(key)
        if isinstance(failure, dict) and failure.get("at", 0) >= since:
            return failure.get("detail", "")
        if time.monotonic() >= deadline:
            return ""
        time.sleep(0.1)


@contextmanager
def chat_dispatch_context(agent_code: str, session_code: str):
    """包住一次 Chat 投递：向工厂提供目标智能体，并把 worker 的失败详情补进异常。"""
    token = _dispatching_agent_code.set(agent_code or "")
    started_at = time.time()
    try:
        yield
    except RuntimeError as err:
        detail = _wait_chat_failure_detail(session_code, started_at) if session_code and use_celery_chat() else ""
        if not detail:
            raise
        raise RuntimeError(detail) from err
    finally:
        _dispatching_agent_code.reset(token)


def dispatch_chat(spec: ChatExecutionSpec, execute_kwargs):
    """按 ``BKAI_CHAT_USE_CELERY`` 选择投递 Celery 或在当前进程执行，与 SDK 前端视图保持一致。"""
    dispatcher_cls = ChatDispatcher if use_celery_chat() else ChatInlineDispatcher
    with chat_dispatch_context(spec.agent_code, spec.session_code):
        return dispatcher_cls(spec).execute(execute_kwargs)
