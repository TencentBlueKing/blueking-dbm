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
import pytest

import backend.dbm_aiagent.mcp_tools.urls  # noqa: F401
from backend import env
from backend.dbm_aiagent.mcp_tools.views import McpToolsViewSet
from backend.iam_app.handlers.drf_perm.base import MoreResourceActionPermission, ResourceActionPermission
from backend.iam_app.handlers.drf_perm.mcp import BaseMcpDetailPermission

# 已录单待修复的存量工具，修复后必须从这里移除
KNOWN_VIOLATIONS = {
    "TicketOperationMcpToolsViewSet.ticket_execute",
    "TicketOperationMcpToolsViewSet.ticket_terminate",
}


def _iter_subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _iter_subclasses(sub)


def _iter_mcp_tools():
    for view_cls in set(_iter_subclasses(McpToolsViewSet)):
        for name in dir(view_cls):
            func = getattr(view_cls, name, None)
            if getattr(func, "is_mcp_tool", False):
                yield view_cls, name, func


def _resolve_permissions(view_cls, name, func):
    if func.mcp_reference_view_class:
        return func.mcp_reference_view_class().get_permission_class_with_action(name)
    if func.mcp_permission_classes is None:
        return view_cls().get_permission_class_with_action(name)
    return func.mcp_permission_classes


def _is_resource_bound_non_mcp(permission):
    """
    非 MCP 专用、又关联了资源的鉴权类：不使用 mcp_auth_parser，取不到资源实例时会放行
    """
    perm_cls = permission if isinstance(permission, type) else type(permission)
    if issubclass(perm_cls, MoreResourceActionPermission):
        return True
    if not issubclass(perm_cls, ResourceActionPermission) or issubclass(perm_cls, BaseMcpDetailPermission):
        return False
    instance = permission() if isinstance(permission, type) else permission
    return instance.resource_meta is not None


def _collect_violations():
    violations = {}
    for view_cls, name, func in _iter_mcp_tools():
        bad = [p for p in _resolve_permissions(view_cls, name, func) or [] if _is_resource_bound_non_mcp(p)]
        if bad:
            violations[f"{view_cls.__name__}.{name}"] = bad
    return violations


skip_if_debug_mcp = pytest.mark.skipif(
    env.DEBUG_MCP, reason="DEBUG_MCP 打开时元类会清空视图的 default_permission_class，无法还原真实鉴权配置"
)


class TestMcpAuthBaseline:
    def test_mcp_tools_collected(self):
        assert len(list(_iter_mcp_tools())) > 200

    @skip_if_debug_mcp
    def test_no_resource_bound_non_mcp_permission(self):
        new_violations = {k: v for k, v in _collect_violations().items() if k not in KNOWN_VIOLATIONS}
        assert not new_violations, (
            "以下 MCP 工具使用了非 MCP 专用、又关联资源的鉴权类（常见原因是没有声明 permission_classes，"
            "继承了视图的 DBManagePermission），请求体取不到资源时会直接放行。"
            "请显式声明 Mcp* 鉴权类和 mcp_auth_parser：{}".format(new_violations)
        )

    @skip_if_debug_mcp
    def test_known_violations_not_stale(self):
        fixed = KNOWN_VIOLATIONS - set(_collect_violations())
        assert not fixed, "以下工具已修复，请从 KNOWN_VIOLATIONS 中移除：{}".format(fixed)
