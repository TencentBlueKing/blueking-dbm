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

import copy
import os
from unittest.mock import patch

import yaml
from django.template import Context, Template
from rest_framework import serializers

from backend.dbm_aiagent import config as aiagent_config
from backend.dbm_aiagent import views as aiagent_views
from backend.dbm_aiagent.mcp_tools import decorators
from backend.dbm_aiagent.mcp_tools.constants import DBMMcpTools
from backend.dbm_init.management.commands import sync_saas_apigw as sync_saas_apigw_module
from backend.dbm_init.management.commands.sync_saas_apigw import Command as SyncSaasApigwCommand


class _DummyInputSerializer(serializers.Serializer):
    cluster_domain = serializers.CharField()


class _DummyOutputSerializer(serializers.Serializer):
    result = serializers.CharField()


def _sample_mcp_spec():
    return {
        "openapi": "3.0.3",
        "info": {"title": "", "version": "0.0.0"},
        "paths": {
            "/apis/ai/mcp_tools/mysql/query/show_processlist/": {
                "post": {
                    "operationId": "mcp_mysql_query_show_processlist",
                    "description": "查看进程列表",
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"type": "object", "properties": {"cluster_domain": {"type": "string"}}}
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "content": {"application/json": {"schema": {"type": "object"}}},
                            "description": "",
                        }
                    },
                    "x-bk-apigateway-resource": {
                        "isPublic": False,
                        "backend": {
                            "name": "default",
                            "method": "post",
                            "path": "/apis/ai/mcp_tools/mysql/query/show_processlist/",
                        },
                        "authConfig": {
                            "userVerifiedRequired": False,
                            "appVerifiedRequired": True,
                            "resourcePermissionRequired": True,
                        },
                    },
                }
            },
            "/apis/ai/mcp_tools/mysql/query/internal_only/": {
                "post": {
                    "operationId": "mcp_mysql_query_internal_only",
                    "description": "仅内部调用工具",
                    "requestBody": {
                        "content": {
                            "application/json": {"schema": {"type": "object"}},
                        }
                    },
                    "responses": {
                        "200": {
                            "content": {"application/json": {"schema": {"type": "object"}}},
                            "description": "",
                        }
                    },
                    "x-bk-apigateway-resource": {
                        "isPublic": False,
                        "backend": {
                            "name": "default",
                            "method": "post",
                            "path": "/apis/ai/mcp_tools/mysql/query/internal_only/",
                        },
                        "authConfig": {
                            "userVerifiedRequired": False,
                            "appVerifiedRequired": True,
                            "resourcePermissionRequired": True,
                        },
                    },
                }
            },
        },
    }


class TestPublicMcpResourceSplit:
    def test_decorator_keeps_original_resource_user_verified_false_for_public_market(self):
        # 构造临时装饰函数，确认挂在 DBM_PUBLIC_MARKET 上不再强改原资源的 userVerifiedRequired
        orig_registry = copy.deepcopy(decorators.MCP_TOOLS_REGISTRY)
        try:
            with patch.object(
                decorators, "_extract_agent_type_and_mcp_type", return_value=("mysql", "query")
            ), patch.object(
                decorators,
                "gen_apigateway_resource_config",
                wraps=decorators.gen_apigateway_resource_config,
            ) as mock_gen_cfg:

                @decorators.mcp_tools_api_decorator(
                    description="test tool",
                    request_slz=_DummyInputSerializer,
                    response_slz=_DummyOutputSerializer,
                    tags=["read"],
                    mcp=[DBMMcpTools.MYSQL_QUERY, DBMMcpTools.DBM_PUBLIC_MARKET],
                )
                def dummy_tool(self, request):
                    return {}

            assert mock_gen_cfg.call_count == 1
            assert mock_gen_cfg.call_args.kwargs["user_verified_required"] is False
        finally:
            decorators.MCP_TOOLS_REGISTRY.clear()
            decorators.MCP_TOOLS_REGISTRY.update(orig_registry)

    def test_is_user_verified_mcp_server_only_matches_explicit_flag(self):
        assert SyncSaasApigwCommand._is_user_verified_mcp_server(
            {
                "name": "dbm-public-market",
                "is_public": True,
                "oauth2_public_client_enabled": True,
                "user_verified_required": True,
            }
        )
        # sql-syntax-check / redis-query-log 仍有后台应用态调用，未标记 user_verified_required 时不拆分
        assert not SyncSaasApigwCommand._is_user_verified_mcp_server(
            {"name": "sql-syntax-check", "is_public": True, "oauth2_public_client_enabled": True}
        )
        assert not SyncSaasApigwCommand._is_user_verified_mcp_server(
            {"name": "redis-query-log", "is_public": True, "oauth2_public_client_enabled": True}
        )
        assert not SyncSaasApigwCommand._is_user_verified_mcp_server({"name": "mysql-query", "is_public": False})

    def test_sync_mcp_apigw_clones_public_resources_and_renders_tool_names(self, tmp_path, settings):
        resources_rel = "backend/dbm_init/apigw/mcp_resources.yaml"
        resources_abs = tmp_path / resources_rel
        resources_abs.parent.mkdir(parents=True, exist_ok=True)
        generated_abs = tmp_path / "resources.yaml"

        fake_servers = [
            {
                "name": "mysql-query",
                "title": "MySQL Query",
                "description": "internal",
                "is_public": False,
                "status": 1,
            },
            {
                "name": "redis-query-log",
                "title": "Redis Query Log",
                "description": "shared with backend app calls",
                "is_public": True,
                "oauth2_public_client_enabled": True,
                "status": 1,
            },
            {
                "name": "dbm-public-market",
                "title": "DBM Public Market",
                "description": "oauth public",
                "is_public": True,
                "oauth2_public_client_enabled": True,
                "oauth2_personal_client_enabled": True,
                "user_verified_required": True,
                "status": 1,
            },
        ]
        fake_registry = {
            "mysql-query": ["mcp_mysql_query_show_processlist", "mcp_mysql_query_internal_only"],
            "redis-query-log": ["mcp_mysql_query_internal_only"],
            "dbm-public-market": ["mcp_mysql_query_show_processlist"],
        }

        def fake_call_command(cmd_name, *args, **kwargs):
            assert cmd_name == "generate_resources_yaml"
            with open(generated_abs, "w", encoding="utf-8") as f:
                yaml.safe_dump(_sample_mcp_spec(), f, allow_unicode=True, sort_keys=False)

        settings.BASE_DIR = str(tmp_path)
        settings.BK_APIGW_STAGE_ENABLE_MCP_SERVERS = True
        settings.BK_APIGW_STAGE_MCP_SERVERS = fake_servers
        settings.BK_APIGW_STATIC_VERSION = "1.0.0"
        settings.BK_APIGW_MANAGER_MAINTAINERS = ["admin"]
        settings.BK_APIGW_STAGE_NAME = "prod"
        settings.BK_APIGW_STAGE_DESCRIPTION = "prod"
        settings.BK_SAAS_HOST = "https://dbm.example.com"
        settings.BK_APIGW_GRANT_APPS = ["bk-dbm"]
        settings.BK_APIGW_RESOURCE_DOCS_BASE_DIR = ""

        cmd = SyncSaasApigwCommand()
        with patch(
            "backend.dbm_init.management.commands.sync_saas_apigw.call_command", side_effect=fake_call_command
        ), patch.object(sync_saas_apigw_module, "decorators", decorators, create=True), patch.object(
            decorators, "MCP_TOOLS_REGISTRY", fake_registry
        ):
            # 连续执行两次，验证幂等性
            cmd.sync_mcp_apigw(only_mcp_resource=True)
            cmd.sync_mcp_apigw(only_mcp_resource=True)

        with open(resources_abs, "r", encoding="utf-8") as f:
            spec = yaml.safe_load(f)

        paths = spec["paths"]
        # 原路径保持 userVerifiedRequired=False
        orig_op = paths["/apis/ai/mcp_tools/mysql/query/show_processlist/"]["post"]
        assert orig_op["operationId"] == "mcp_mysql_query_show_processlist"
        assert orig_op["x-bk-apigateway-resource"]["authConfig"]["userVerifiedRequired"] is False

        # OAuth 公共市场工具已克隆 /public/ 路径，开启 userVerifiedRequired=True，后端路径不变
        public_path = "/public/apis/ai/mcp_tools/mysql/query/show_processlist/"
        assert public_path in paths
        public_op = paths[public_path]["post"]
        assert public_op["operationId"] == "public_mcp_mysql_query_show_processlist"
        assert public_op["x-bk-apigateway-resource"]["authConfig"]["userVerifiedRequired"] is True
        assert (
            public_op["x-bk-apigateway-resource"]["backend"]["path"]
            == "/apis/ai/mcp_tools/mysql/query/show_processlist/"
        )

        # 未挂在 OAuth 公共 server 的工具（包括仅 is_public=True 的 redis-query-log）不被克隆
        assert "/public/apis/ai/mcp_tools/mysql/query/internal_only/" not in paths
        # 幂等性：不产生双重 /public/public/
        assert f"/public{public_path}" not in paths

        # 验证 server 的 tools / tool_names 配置及 mcp_definition.yaml 模板渲染
        server_map = {s["name"]: s for s in settings.BK_APIGW_STAGE_MCP_SERVERS}
        assert server_map["mysql-query"]["tools"] == [
            "mcp_mysql_query_show_processlist",
            "mcp_mysql_query_internal_only",
        ]
        assert server_map["mysql-query"]["tool_names"] == []
        assert server_map["dbm-public-market"]["tools"] == ["public_mcp_mysql_query_show_processlist"]
        assert server_map["dbm-public-market"]["tool_names"] == ["mcp_mysql_query_show_processlist"]

        real_def_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))),
            "dbm_init",
            "apigw",
            "mcp_definition.yaml",
        )
        with open(real_def_path, "r", encoding="utf-8") as f:
            rendered = Template(f.read()).render(Context({"settings": settings}))
        parsed_def = yaml.safe_load(rendered)
        rendered_servers = {s["name"]: s for s in parsed_def["stages"][0]["mcp_servers"]}

        assert rendered_servers["mysql-query"]["resource_names"] == [
            "mcp_mysql_query_show_processlist",
            "mcp_mysql_query_internal_only",
        ]
        assert "tool_names" not in rendered_servers["mysql-query"]
        assert rendered_servers["dbm-public-market"]["resource_names"] == ["public_mcp_mysql_query_show_processlist"]
        assert rendered_servers["dbm-public-market"]["tool_names"] == ["mcp_mysql_query_show_processlist"]

    def test_mcp_discovery_skips_public_cloned_paths(self, tmp_path, settings):
        resources_rel = "backend/dbm_init/apigw/mcp_resources.yaml"
        resources_abs = tmp_path / resources_rel
        resources_abs.parent.mkdir(parents=True, exist_ok=True)

        spec = _sample_mcp_spec()
        spec["paths"]["/public/apis/ai/mcp_tools/mysql/query/show_processlist/"] = copy.deepcopy(
            spec["paths"]["/apis/ai/mcp_tools/mysql/query/show_processlist/"]
        )
        spec["paths"]["/public/apis/ai/mcp_tools/mysql/query/show_processlist/"]["post"][
            "operationId"
        ] = "public_mcp_mysql_query_show_processlist"

        with open(resources_abs, "w", encoding="utf-8") as f:
            yaml.safe_dump(spec, f, allow_unicode=True, sort_keys=False)

        settings.BASE_DIR = str(tmp_path)
        discovered = getattr(aiagent_views, "__mcp_discovery")()
        paths = [item["path"] for item in discovered]
        assert paths == [
            "/apis/ai/mcp_tools/mysql/query/show_processlist/",
            "/apis/ai/mcp_tools/mysql/query/internal_only/",
        ]
        assert all(not p.startswith("/public/") for p in paths)

    def test_user_verified_mcp_servers_not_bound_to_internal_agents(self):
        agents_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))),
            "dbm_aiagent",
            "bkai-resources",
            "agents",
        )
        agent_codes = set()
        for fname in os.listdir(agents_dir):
            if fname.endswith((".yaml", ".yml")):
                with open(os.path.join(agents_dir, fname), "r", encoding="utf-8") as f:
                    agent_codes.add(yaml.safe_load(f)["metadata"]["code"])
        assert agent_codes

        for server in aiagent_config.BK_APIGW_STAGE_MCP_SERVERS:
            if SyncSaasApigwCommand._is_user_verified_mcp_server(server):
                bound = set(server.get("target_app_codes") or []) & agent_codes
                assert not bound, f"user_verified_required MCP server {server['name']} 不应绑定内部 Agent: {bound}"
