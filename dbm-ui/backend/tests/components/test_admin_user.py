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
from unittest.mock import MagicMock, patch

import pytest
import requests

from backend import env
from backend.components.base import DataAPI
from backend.components.bk import BKAuth
from backend.components.utils.handlers import (
    clear_user_id_local_cache,
    get_admin_user,
    get_user_id_by_login_name,
    is_admin_user,
    resolve_admin_usernames,
)
from backend.core.notify.handlers import CmsiHandler
from backend.dbm_aiagent.tasks.invoker import AgentInvoker, AgentRequest
from backend.dbm_init.management.commands.sync_saas_apigw import Command as SyncSaasApigwCommand
from backend.exceptions import ValidationError
from backend.iam_app import tasks as iam_tasks


@pytest.fixture(autouse=True)
def reset_local_cache():
    clear_user_id_local_cache()
    yield
    clear_user_id_local_cache()


def _mock_user_manage_response(payload):
    resp = MagicMock()
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


class TestGetUserIdByLoginName:
    """测试无租户与单租户环境下 login_name -> user_id 的解析与二级永久缓存逻辑"""

    def test_no_tenant_returns_login_name_directly(self):
        """无租户环境（BK_TENANT_ID 为空）直接返回 login_name，不查 Redis 也不请求用户管理接口"""
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.cache.get") as mock_cache_get,
            patch("backend.components.utils.handlers.requests.get") as mock_get,
        ):
            assert get_user_id_by_login_name("admin") == "admin"
            assert get_user_id_by_login_name("bk_admin_sg01") == "bk_admin_sg01"
            mock_cache_get.assert_not_called()
            mock_get.assert_not_called()

    def test_single_tenant_fetches_and_uses_two_level_permanent_cache(self):
        """单租户环境（BK_TENANT_ID 非空）通过用户管理翻译为 user_id，并命中 L1 内存 + L2 Redis 永久缓存"""
        mock_resp = _mock_user_manage_response(
            {"data": [{"bk_username": "uid-tenant-001", "login_name": "bk_admin_rand"}]}
        )

        redis_store = {}

        def fake_cache_get(key, default=""):
            return redis_store.get(key, default)

        def fake_cache_set(key, value, timeout=None):
            redis_store[key] = value

        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env.APP_CODE", "bk_dbm"),
            patch("backend.components.utils.handlers.env.SECRET_KEY", "secret"),
            patch("backend.components.utils.handlers.USER_MANAGE_APIGW_DOMAIN", "https://bkapi.example.com/bk-user/"),
            patch("backend.components.utils.handlers.cache.get", side_effect=fake_cache_get) as mock_cache_get,
            patch("backend.components.utils.handlers.cache.set", side_effect=fake_cache_set) as mock_cache_set,
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp) as mock_get,
        ):
            # 第一次调用：L1/L2 未命中 -> 调用户管理接口 -> 写 Redis(timeout=None) 与 L1 内存
            assert get_user_id_by_login_name("bk_admin_rand") == "uid-tenant-001"
            mock_get.assert_called_once()
            args, kwargs = mock_get.call_args
            assert args[0] == "https://bkapi.example.com/bk-user/tenant/virtual-users/-/lookup/"
            assert kwargs["params"] == {"lookup_field": "login_name", "lookups": "bk_admin_rand"}
            assert kwargs["headers"]["X-Bk-Tenant-Id"] == "default"
            assert json.loads(kwargs["headers"]["X-Bkapi-Authorization"]) == {
                "bk_app_code": "bk_dbm",
                "bk_app_secret": "secret",
            }
            assert kwargs["timeout"] == 10
            mock_cache_set.assert_called_once_with(
                "dbm:tenant_user_id:default:bk_admin_rand", "uid-tenant-001", timeout=None
            )

            # 第二次调用：命中 L1 进程内缓存，不查 Redis 也不发 HTTP 请求
            assert get_user_id_by_login_name("bk_admin_rand") == "uid-tenant-001"
            assert mock_get.call_count == 1
            assert mock_cache_get.call_count == 1

            # 清空 L1 缓存后（模拟新 Pod/管理命令冷启动）：命中 L2 Redis，不发 HTTP 请求
            clear_user_id_local_cache()
            assert get_user_id_by_login_name("bk_admin_rand") == "uid-tenant-001"
            assert mock_get.call_count == 1
            assert mock_cache_get.call_count == 2

    def test_single_tenant_supports_dict_response_and_username_field(self):
        """响应 data 为 dict 且字段名为 username 时也能正确解析"""
        mock_resp = _mock_user_manage_response({"data": {"username": "uid-dict-002"}})

        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
        ):
            assert get_user_id_by_login_name("bk_admin_x") == "uid-dict-002"

    def test_single_tenant_raises_validation_error_on_empty_or_http_error(self):
        """响应缺少用户名或 HTTP 异常时抛出 ValidationError 且不污染缓存"""
        empty_resp = _mock_user_manage_response({"data": []})

        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set") as mock_cache_set,
            patch("backend.components.utils.handlers.requests.get", return_value=empty_resp),
        ):
            with pytest.raises(ValidationError):
                get_user_id_by_login_name("bk_admin_missing")
            mock_cache_set.assert_not_called()

        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set") as mock_cache_set,
            patch(
                "backend.components.utils.handlers.requests.get",
                side_effect=requests.RequestException("network error"),
            ),
        ):
            with pytest.raises(ValidationError):
                get_user_id_by_login_name("bk_admin_err")
            mock_cache_set.assert_not_called()


class TestGetAdminUserAndIsAdminUser:
    """测试 get_admin_user / is_admin_user 及 env 防误用约束"""

    def test_env_does_not_expose_public_admin_username_constants(self):
        """backend.env 不再对外暴露 DEFAULT_USERNAME / BK_ADMIN_USERNAME，防止业务绕过 get_admin_user 直接误用"""
        assert not hasattr(env, "DEFAULT_USERNAME")
        assert not hasattr(env, "BK_ADMIN_USERNAME")
        assert hasattr(env, "_BK_ADMIN_LOGIN_NAME")

    def test_get_admin_user_no_tenant_matches_legacy_semantics(self):
        """无租户环境下 get_admin_user 与改造前行为一致：默认返回 admin，配置自定义登录名时原样返回"""
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch("backend.components.utils.handlers.requests.get") as mock_get,
        ):
            assert get_admin_user() == "admin"
            mock_get.assert_not_called()

        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "ops_admin"),
            patch("backend.components.utils.handlers.requests.get") as mock_get,
        ):
            assert get_admin_user() == "ops_admin"
            mock_get.assert_not_called()

    def test_get_admin_user_single_tenant_translates_login_name_to_user_id(self):
        """单租户环境下 get_admin_user 将 _BK_ADMIN_LOGIN_NAME 翻译为真实 user_id"""
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-bk-admin-999"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_rand99"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp) as mock_get,
        ):
            assert get_admin_user() == "uid-bk-admin-999"
            assert mock_get.call_args.kwargs["params"] == {
                "lookup_field": "login_name",
                "lookups": "bk_admin_rand99",
            }

    def test_is_admin_user_no_tenant_vs_single_tenant(self):
        """无租户与单租户下 is_admin_user 的匹配语义校验"""
        # 无租户环境：行为与改造前仅判断 "admin" 一致
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
        ):
            assert is_admin_user("admin") is True
            assert is_admin_user("alice") is False
            assert is_admin_user("") is False
            assert is_admin_user(None) is False

        # 单租户环境：同时识别历史 "admin"、配置的 login_name 与翻译后的真实 user_id
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-bk-admin-999"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_rand99"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
        ):
            assert is_admin_user("admin") is True
            assert is_admin_user("bk_admin_rand99") is True
            assert is_admin_user("uid-bk-admin-999") is True
            assert is_admin_user("alice") is False
            assert is_admin_user("") is False
            assert is_admin_user(None) is False


class TestResolveAdminUsernames:
    """测试管理员列表（BK_APIGW_MANAGER_MAINTAINERS / BK_IAM_V4_MANAGERS）解析逻辑"""

    def test_no_tenant_keeps_list_unchanged(self):
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch("backend.components.utils.handlers.requests.get") as mock_get,
        ):
            assert resolve_admin_usernames(["admin", "alice"]) == ["admin", "alice"]
            mock_get.assert_not_called()

    def test_single_tenant_resolves_only_configured_admin_login_name(self):
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-xyz"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_xyz"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp) as mock_get,
        ):
            assert resolve_admin_usernames(["bk_admin_xyz", "existing-user-id"]) == ["uid-xyz", "existing-user-id"]
            mock_get.assert_called_once()


class TestAdminUserSemanticsNoTenantVsSingleTenant:
    """端到端验证各调用点：无租户语义与改造前完全一致，单租户正确翻译为 user_id"""

    def test_data_api_headers_no_tenant_vs_single_tenant(self):
        api = DataAPI(method="GET", base="http://test.com", url="/api/test", module="test")
        backend_req = MagicMock(internal_call=True)

        # 无租户环境：use_admin=True 与后台调用均携带 "admin"
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch("backend.components.utils.handlers.requests.get") as mock_get,
        ):
            s1 = requests.session()
            api._set_session_headers(s1, local_request=None, headers={}, params={}, use_admin=True)
            assert json.loads(s1.headers["X-Bkapi-Authorization"])["bk_username"] == "admin"

            s2 = requests.session()
            api._set_session_headers(s2, local_request=backend_req, headers={}, params={}, use_admin=False)
            assert json.loads(s2.headers["X-Bkapi-Authorization"])["bk_username"] == "admin"
            mock_get.assert_not_called()

        # 单租户环境：自动翻译为真实 user_id
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-tenant-001"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_x"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
        ):
            s3 = requests.session()
            api._set_session_headers(s3, local_request=None, headers={}, params={}, use_admin=True)
            assert json.loads(s3.headers["X-Bkapi-Authorization"])["bk_username"] == "uid-tenant-001"

            s4 = requests.session()
            api._set_session_headers(s4, local_request=backend_req, headers={}, params={}, use_admin=False)
            assert json.loads(s4.headers["X-Bkapi-Authorization"])["bk_username"] == "uid-tenant-001"

    def test_bk_auth_no_tenant_vs_single_tenant(self):
        # 无租户
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
        ):
            assert BKAuth().bk_username == "admin"
            assert BKAuth(username="alice").bk_username == "alice"

        # 单租户
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-tenant-001"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_x"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
        ):
            assert BKAuth().bk_username == "uid-tenant-001"
            assert BKAuth(username="alice").bk_username == "alice"

    def test_iam_grant_dba_role_operator_no_tenant_vs_single_tenant(self):
        fake_auth = [{"subject": {"type": "user", "id": "bob"}, "role_id": "r1"}]

        # 无租户：未传 operator 时默认用 "admin"
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch.object(iam_tasks, "_is_grantable", return_value=True),
            patch.object(iam_tasks, "make_dba_authorizations", return_value=fake_auth),
            patch.object(iam_tasks.IAMV4Api, "add_authorization") as mock_add,
        ):
            iam_tasks.grant_dba_role("bob", 1, "mysql")
            assert mock_add.call_args.kwargs["headers"] == {"X-Bkiam-Operator": "admin"}

        # 单租户：未传 operator 时自动翻译为真实 user_id
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-tenant-001"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_x"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
            patch.object(iam_tasks, "_is_grantable", return_value=True),
            patch.object(iam_tasks, "make_dba_authorizations", return_value=fake_auth),
            patch.object(iam_tasks.IAMV4Api, "add_authorization") as mock_add,
        ):
            iam_tasks.grant_dba_role("bob", 1, "mysql")
            assert mock_add.call_args.kwargs["headers"] == {"X-Bkiam-Operator": "uid-tenant-001"}

    def test_cmsi_wecom_robot_receivers_no_tenant_vs_single_tenant(self):
        # 无租户
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch.object(CmsiHandler, "_cmsi_send_msg"),
        ):
            handler = CmsiHandler(title="t", content="c", receiver=["chat_id_1"])
            handler.send_wecom_robot()
            assert handler.receivers == ["admin"]

            handler_md = CmsiHandler(title="t", content="c", receiver=["chat_id_1"])
            handler_md.send_wecom_robot_markdown()
            assert handler_md.receivers == ["admin"]

        # 单租户
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-tenant-001"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_x"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
            patch.object(CmsiHandler, "_cmsi_send_msg"),
        ):
            handler = CmsiHandler(title="t", content="c", receiver=["chat_id_1"])
            handler.send_wecom_robot()
            assert handler.receivers == ["uid-tenant-001"]

            handler_md = CmsiHandler(title="t", content="c", receiver=["chat_id_1"])
            handler_md.send_wecom_robot_markdown()
            assert handler_md.receivers == ["uid-tenant-001"]

    def test_agent_invoker_default_username_no_tenant_vs_single_tenant(self):
        # 无租户：未传 username 时默认使用 "admin"
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch(
                "backend.dbm_aiagent.agent.handlers.AgentHandler.ask_agent_with_content",
                return_value="ok",
            ) as mock_ask,
        ):
            AgentInvoker.invoke(
                task_key="test.task",
                agent_code="ai-x",
                request=AgentRequest(content="hello", username=None),
                execution_timeout_seconds=30,
            )
            assert mock_ask.call_args.kwargs["username"] == "admin"

        # 单租户：未传 username 时翻译为真实 user_id
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-tenant-001"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_x"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
            patch(
                "backend.dbm_aiagent.agent.handlers.AgentHandler.ask_agent_with_content",
                return_value="ok",
            ) as mock_ask,
        ):
            AgentInvoker.invoke(
                task_key="test.task",
                agent_code="ai-x",
                request=AgentRequest(content="hello", username=""),
                execution_timeout_seconds=30,
            )
            assert mock_ask.call_args.kwargs["username"] == "uid-tenant-001"

    def test_sync_apigw_maintainers_no_tenant_vs_single_tenant(self):
        # 无租户：保持 ["admin", "alice"] 原样
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", ""),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "admin"),
            patch(
                "backend.dbm_init.management.commands.sync_saas_apigw.env.BK_APIGW_MANAGER_MAINTAINERS",
                ["admin", "alice"],
            ),
            patch("backend.dbm_init.management.commands.sync_saas_apigw.call_command"),
            patch("backend.dbm_init.management.commands.sync_saas_apigw.settings") as mock_settings,
        ):
            SyncSaasApigwCommand.sync_apigw("bkdbm", "def.yaml", "res.yaml")
            assert mock_settings.BK_APIGW_MANAGER_MAINTAINERS == ["admin", "alice"]

        # 单租户：仅将默认管理员 login_name 翻译为 user_id，保留其他真实用户 ID
        mock_resp = _mock_user_manage_response({"data": [{"bk_username": "uid-tenant-001"}]})
        with (
            patch("backend.components.utils.handlers.env.BK_TENANT_ID", "default"),
            patch("backend.components.utils.handlers.env._BK_ADMIN_LOGIN_NAME", "bk_admin_x"),
            patch("backend.components.utils.handlers.cache.get", return_value=""),
            patch("backend.components.utils.handlers.cache.set"),
            patch("backend.components.utils.handlers.requests.get", return_value=mock_resp),
            patch(
                "backend.dbm_init.management.commands.sync_saas_apigw.env.BK_APIGW_MANAGER_MAINTAINERS",
                ["bk_admin_x", "0194-real-user"],
            ),
            patch("backend.dbm_init.management.commands.sync_saas_apigw.call_command"),
            patch("backend.dbm_init.management.commands.sync_saas_apigw.settings") as mock_settings,
        ):
            SyncSaasApigwCommand.sync_apigw("bkdbm", "def.yaml", "res.yaml")
            assert mock_settings.BK_APIGW_MANAGER_MAINTAINERS == ["uid-tenant-001", "0194-real-user"]
