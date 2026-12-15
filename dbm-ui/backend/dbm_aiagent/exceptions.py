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
from dataclasses import dataclass
from typing import Iterator, Optional, Tuple, Type, Union

# Built-in TimeoutError plus requests timeouts (not subclasses of TimeoutError).
_TIMEOUT_EXC_TYPES: Tuple[Type[BaseException], ...] = (TimeoutError,)
try:
    from requests.exceptions import Timeout as _RequestsTimeout

    _TIMEOUT_EXC_TYPES = (TimeoutError, _RequestsTimeout)
except ImportError:  # pragma: no cover - requests is a hard dependency in practice
    pass

# aidev ``AgentException`` wraps the original SDK error as
# ``Error executing agent: Error code: 429 - {body}`` without ``raise ... from``.
# The HTTP 429 lives on ``__context__`` (OpenAI ``RateLimitError.status_code``).
_HTTP_STATUS_MIN = 100
_HTTP_STATUS_MAX = 599
# BlueKing AI gateway body: ``{'code_name': 'RATE_LIMIT_RESTRICTION', 'code': 1111111}``.
# ``1111111`` is a business code (module + HTTP + seq), not an HTTP status.
RATE_LIMIT_CODE_NAMES = frozenset({"RATE_LIMIT_RESTRICTION"})
_MAX_CODE_LEN = 128


@dataclass(frozen=True)
class ExceptionErrorInfo:
    """Normalized, JSON-safe metadata extracted from an exception chain."""

    status_code: Optional[int] = None
    code: Union[int, str, None] = None
    code_name: Optional[str] = None
    is_timeout: bool = False

    @property
    def is_rate_limit(self) -> bool:
        return self.status_code == 429 or self.code_name in RATE_LIMIT_CODE_NAMES


def _as_http_status(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        status = value
    elif isinstance(value, str) and value.isdigit():
        status = int(value)
    else:
        return None
    if _HTTP_STATUS_MIN <= status <= _HTTP_STATUS_MAX:
        return status
    return None


def _as_scalar_code(value) -> Union[int, str, None]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        return text[:_MAX_CODE_LEN] if text else None
    return None


def _as_code_name(value) -> Optional[str]:
    if isinstance(value, str):
        text = value.strip()
        return text[:_MAX_CODE_LEN] if text else None
    return None


def _iter_exception_chain(exc: BaseException) -> Iterator[BaseException]:
    stack = [exc]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        cause = getattr(current, "__cause__", None)
        if cause is not None:
            stack.append(cause)
        context = getattr(current, "__context__", None)
        if context is not None:
            stack.append(context)
        nested = getattr(current, "exceptions", None)
        if isinstance(nested, (list, tuple)):
            for item in reversed(nested):
                if item is not None:
                    stack.append(item)


def _http_status_from_exc(exc: BaseException) -> Optional[int]:
    """Extract an HTTP status from one exception object (no chain walk)."""
    for attr in ("status_code", "status"):
        status = _as_http_status(getattr(exc, attr, None))
        if status is not None:
            return status
    response = getattr(exc, "response", None)
    if response is not None:
        status = _as_http_status(getattr(response, "status_code", None))
        if status is not None:
            return status
    # ApiResultError / AppBaseException may stash the HTTP status in ``code``.
    # Reject business codes such as 1111111 — they are not HTTP statuses.
    return _as_http_status(getattr(exc, "code", None))


def _code_fields_from_exc(exc: BaseException) -> Tuple[Union[int, str, None], Optional[str]]:
    """Extract scalar ``(code, code_name)`` from one exception or its ``body``."""
    code: Union[int, str, None] = None
    code_name: Optional[str] = None
    for source in (exc, getattr(exc, "body", None)):
        if source is None:
            continue
        if isinstance(source, dict):
            raw_code = source.get("code")
            raw_code_name = source.get("code_name")
        else:
            raw_code = getattr(source, "code", None)
            raw_code_name = getattr(source, "code_name", None)
        if code is None:
            code = _as_scalar_code(raw_code)
        candidate_name = _as_code_name(raw_code_name)
        if candidate_name is not None and (code_name is None or candidate_name in RATE_LIMIT_CODE_NAMES):
            code_name = candidate_name
    return code, code_name


def extract_exception_error_info(exc: BaseException) -> ExceptionErrorInfo:
    """Extract normalized HTTP/gateway/timeout metadata from an exception chain.

    Pure-Python inspection over ``__cause__``, ``__context__``, and exception-group
    ``exceptions`` with zero third-party SDK imports. Never performs free-text
    sniffing on exception messages.
    """
    status_code: Optional[int] = None
    code: Union[int, str, None] = None
    code_name: Optional[str] = None
    is_timeout = False

    for current in _iter_exception_chain(exc):
        if isinstance(current, _TIMEOUT_EXC_TYPES):
            is_timeout = True
        current_status = _http_status_from_exc(current)
        if current_status is not None and (status_code is None or current_status == 429):
            status_code = current_status
        current_code, current_code_name = _code_fields_from_exc(current)
        if code is None and current_code is not None:
            code = current_code
        if current_code_name is not None and (code_name is None or current_code_name in RATE_LIMIT_CODE_NAMES):
            code_name = current_code_name

    return ExceptionErrorInfo(
        status_code=status_code,
        code=code,
        code_name=code_name,
        is_timeout=is_timeout,
    )


def is_http_rate_limit_error(exc: Exception) -> bool:
    """判定异常是否为 HTTP 429 / 网关限频（绝不做 free-text 嗅探）。

    设计要点 / 怎么做：
      - 沿 ``__cause__`` / ``__context__`` 追溯包装链（aidev 会把 OpenAI
        ``RateLimitError`` 包成只有 message 的 ``AgentException``）
      - HTTP 状态取自 ``status_code`` / ``status`` / ``response.status_code`` /
        ``code``（仅接受 100-599；``code=1111111`` 这类业务码不算状态码）
      - 结构化 ``code_name=RATE_LIMIT_RESTRICTION``（异常自身或 ``body`` dict）
        也视为限频
      - 作为项目公开 API 供跨模块复用（例如 :mod:`db_report.portrait.generator.base`
        侧的 :meth:`ClusterPortraitGenerator.run` 需要就地判定 429 后回滚占位记录并
        抛 :class:`PortraitRateLimitException`）

    :param exc: 任意异常实例（通常是 AI 网关 / requests / httpx SDK 抛出的异常）
    :return: True 表示 HTTP 429 / 网关限速；False 表示其他类型异常
    边界：
        - 找不到可识别的状态码或 ``code_name`` -> 返回 False（安全默认）
        - message 里偶然出现 ``429``（端口号等）不触发
    """
    return extract_exception_error_info(exc).is_rate_limit


__all__ = (
    "ExceptionErrorInfo",
    "RATE_LIMIT_CODE_NAMES",
    "extract_exception_error_info",
    "is_http_rate_limit_error",
)
