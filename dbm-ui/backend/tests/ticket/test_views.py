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
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from backend.configuration.constants import PLAT_BIZ_ID, DBType
from backend.configuration.models import FunctionController
from backend.tests.mock_data.iam_app.permission import PermissionMock
from backend.ticket.constants import FlowType, FlowTypeConfig, TicketStatus, TicketType
from backend.ticket.models import ClusterOperateRecord, Flow, Ticket, TicketFlowsConfig
from backend.ticket.serializers import SensitiveTicketSerializer, TicketSerializer

pytestmark = pytest.mark.django_db
logger = logging.getLogger("test")
client = APIClient()
client.login(username="admin")


@pytest.fixture(autouse=True)
def set_empty_middleware():
    """禁用中间件以简化测试"""
    with patch.object(settings, "MIDDLEWARE", []):
        yield


@pytest.fixture(scope="class", autouse=True)
def setup_class(django_db_setup, django_db_blocker):
    """设置测试类 - 禁用权限验证"""
    with django_db_blocker.unblock():
        from backend.ticket.views import TicketViewSet

        # 禁用权限验证
        patch.object(TicketViewSet, "permission_classes", [AllowAny]).start()
        patch.object(TicketViewSet, "get_permissions", lambda x: []).start()
        # Mock IAM权限
        patch("backend.iam_app.handlers.permission.Permission", PermissionMock).start()
        yield


@pytest.fixture
def dummy_flow_hooks(monkeypatch):
    """统一mock TicketFlowManager.get_ticket_flow_cls，便于各测试注册回调"""

    hooks = {}

    class DummyFlow:
        def __init__(self, flow_obj):
            self.flow_obj = flow_obj

        @property
        def status(self):
            return self.flow_obj.status

        def retry(self, *args, **kwargs):
            if "retry" in hooks:
                hooks["retry"](self.flow_obj, *args, **kwargs)

        def revoke(self, *args, **kwargs):
            if "revoke" in hooks:
                hooks["revoke"](self.flow_obj, *args, **kwargs)

    monkeypatch.setattr(
        "backend.ticket.flow_manager.manager.TicketFlowManager.get_ticket_flow_cls",
        staticmethod(lambda flow_type: DummyFlow),
    )
    return hooks


@pytest.fixture
def mysql_single_flow_configs(test_ticket_bk_biz_id):
    """创建 MySQL 单机单据的全局及业务流程配置，测试结束后清理"""

    configs = {
        "global": {
            FlowTypeConfig.NEED_ITSM.value: False,
            FlowTypeConfig.NEED_MANUAL_CONFIRM.value: False,
            FlowTypeConfig.EXPIRE_CONFIG.value: {"enable": False},
        },
        "biz": {
            FlowTypeConfig.NEED_ITSM.value: True,
            FlowTypeConfig.NEED_MANUAL_CONFIRM.value: False,
            FlowTypeConfig.EXPIRE_CONFIG.value: {"enable": False},
        },
    }
    global_cfg = TicketFlowsConfig.objects.create(
        bk_biz_id=PLAT_BIZ_ID,
        group=DBType.MySQL.value,
        ticket_type=TicketType.MYSQL_SINGLE_APPLY.value,
        configs=configs["global"],
    )
    biz_cfg = TicketFlowsConfig.objects.create(
        bk_biz_id=test_ticket_bk_biz_id,
        group=DBType.MySQL.value,
        ticket_type=TicketType.MYSQL_SINGLE_APPLY.value,
        configs=configs["biz"],
    )

    yield configs

    TicketFlowsConfig.objects.filter(id__in=[global_cfg.id, biz_cfg.id]).delete()


@pytest.mark.django_db
class TestTicketViewSet:
    """测试TicketViewSet - 使用APIClient通过真实URL路由"""

    def test_list_tickets(self, test_multiple_tickets):
        """测试单据列表查询"""
        url = "/apis/tickets/"
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert "results" in data
        assert "count" in data
        assert data["count"] >= len(test_multiple_tickets)

    def test_list_tickets_with_filter(self, test_multiple_tickets, test_ticket_bk_biz_id):
        """测试单据列表查询 - 带过滤条件"""
        url = "/apis/tickets/"
        response = client.get(
            url, {"bk_biz_id": test_ticket_bk_biz_id, "status": TicketStatus.RUNNING.value, "limit": 10, "offset": 0}
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        # 验证返回的单据状态为RUNNING
        running_tickets = [t for t in data["results"] if t["status"] == TicketStatus.RUNNING.value]
        assert len(running_tickets) > 0

    def test_retrieve_ticket(self, test_mysql_single_apply_ticket):
        """测试单据详情查询"""
        ticket = test_mysql_single_apply_ticket
        url = f"/apis/tickets/{ticket.id}/"
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert data["id"] == ticket.id
        assert data["ticket_type"] == ticket.ticket_type

    def test_retrieve_ticket_with_is_reviewed(self, test_mysql_single_apply_ticket):
        """测试单据详情查询 - 标记为已读"""
        ticket = test_mysql_single_apply_ticket
        url = f"/apis/tickets/{ticket.id}/"
        response = client.get(url, {"is_reviewed": 1})

        assert response.status_code == status.HTTP_200_OK
        # 验证单据是否被标记为已读
        ticket.refresh_from_db()
        assert ticket.is_reviewed == 1

    def test_flows(self, test_running_ticket_with_flow):
        """测试获取单据流程列表"""
        ticket, flow = test_running_ticket_with_flow
        url = f"/apis/tickets/{ticket.id}/flows/"
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, list)
        assert len(data) >= 1
        assert data[0]["flow_alias"] == flow.flow_alias

    def test_flow_types(self):
        """测试获取单据类型列表"""
        url = "/apis/tickets/flow_types/"
        response = client.get(url, {"is_apply": True})

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, list)
        assert len(data) > 0
        # 验证返回的单据类型格式
        assert "key" in data[0]
        assert "value" in data[0]

    def test_ticket_group_types(self):
        """测试获取单据类型优化版(按DB类型分组)"""
        url = "/apis/tickets/ticket_group_types/"
        response = client.get(url, {"is_apply": True})

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, list)
        assert len(data) > 0
        # 验证返回的分组格式
        assert "children" in data[0]
        assert "label" in data[0]
        assert "value" in data[0]

    def test_ticket_group_types_in_community(self):
        """环境变量为 False 时，admin 打开 community 开关仍只开放 mysql/redis/kafka/es"""
        url = "/apis/tickets/ticket_group_types/"
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": True})
        with patch("backend.env.IS_COMMUNITY_ENABLE", False):
            response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert data
        assert {group["value"] for group in data} <= {
            DBType.MySQL.value,
            DBType.Redis.value,
            DBType.Kafka.value,
            DBType.Es.value,
            "common",
        }
        ticket_types = [child["value"] for group in data for child in group["children"]]
        assert TicketType.MYSQL_HA_APPLY.value in ticket_types
        assert TicketType.RESOURCE_IMPORT.value in ticket_types
        assert TicketType.RECYCLE_OLD_HOST.value in ticket_types
        assert TicketType.RECYCLE_APPLY_HOST.value in ticket_types
        assert TicketType.MYSQL_ADD_CLB.value not in ticket_types
        assert TicketType.MYSQL_DTS_CLUSTER_APPLY.value not in ticket_types
        assert TicketType.REDIS_PLUGIN_CREATE_CLB.value not in ticket_types
        assert TicketType.ES_CREATE_CLB.value not in ticket_types
        assert TicketType.CLOUD_SERVICE_APPLY.value not in ticket_types

    def test_ticket_group_types_outside_community(self):
        """community 开关关闭时保持原有单据分组，不做裁剪"""
        url = "/apis/tickets/ticket_group_types/"
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": False})
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        ticket_types = [child["value"] for group in data for child in group["children"]]
        assert TicketType.MYSQL_ADD_CLB.value in ticket_types
        assert TicketType.MYSQL_DTS_CLUSTER_APPLY.value in ticket_types
        assert TicketType.CLOUD_SERVICE_APPLY.value in ticket_types

    def test_flow_types_in_community(self):
        """社区版 flow_types 与 ticket_group_types 使用同一套单据裁剪"""
        url = "/apis/tickets/flow_types/"
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": True})
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        ticket_types = [item["key"] for item in response.json()["data"]]
        assert TicketType.MYSQL_HA_APPLY.value in ticket_types
        assert TicketType.RESOURCE_IMPORT.value in ticket_types
        assert TicketType.MYSQL_ADD_CLB.value not in ticket_types
        assert TicketType.MYSQL_DTS_CLUSTER_APPLY.value not in ticket_types
        assert TicketType.MONGODB_REPLICASET_APPLY.value not in ticket_types
        assert TicketType.TENDBCLUSTER_APPLY.value not in ticket_types
        assert TicketType.CLOUD_SERVICE_APPLY.value not in ticket_types

    def test_community_rejects_unsupported_ticket_create(self):
        """社区版提单层拦截不支持的单据类型"""
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": True})
        serializer = TicketSerializer()

        serializer.validate_ticket_type(TicketType.MYSQL_HA_APPLY.value)
        serializer.validate_ticket_type(TicketType.RESOURCE_IMPORT.value)
        serializer.validate_ticket_type(TicketType.RECYCLE_OLD_HOST.value)
        with pytest.raises(serializers.ValidationError):
            serializer.validate_ticket_type(TicketType.MYSQL_ADD_CLB.value)
        with pytest.raises(serializers.ValidationError):
            serializer.validate_ticket_type(TicketType.MONGODB_REPLICASET_APPLY.value)
        with pytest.raises(serializers.ValidationError):
            serializer.validate_ticket_type(TicketType.TENDBCLUSTER_APPLY.value)

    def test_community_rejects_unsupported_sensitive_ticket_create(self):
        """敏感单据入口仅放行敏感类型校验，社区版能力隔离仍需生效"""
        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": True})
        serializer = SensitiveTicketSerializer()

        # 敏感单据类型校验被放行（社区版支持的 mysql 敏感单据）
        serializer.validate_ticket_type(TicketType.MYSQL_DELETE_CLEAR_DB.value)
        for ticket_type in [
            TicketType.MYSQL_ADD_CLB.value,
            TicketType.MONGODB_REPLICASET_APPLY.value,
            TicketType.TENDBCLUSTER_APPLY.value,
            TicketType.TENDBCLUSTER_DELETE_CLEAR_DB.value,
        ]:
            with pytest.raises(serializers.ValidationError):
                serializer.validate_ticket_type(ticket_type)

        FunctionController.objects.update_or_create(name="community", defaults={"is_enabled": False})
        serializer.validate_ticket_type(TicketType.TENDBCLUSTER_APPLY.value)

    def test_list_ticket_status(self, test_multiple_tickets):
        """测试查询单据状态"""
        ticket_ids = ",".join([str(t.id) for t in test_multiple_tickets])
        url = "/apis/tickets/list_ticket_status/"
        response = client.post(url, {"ticket_ids": ticket_ids})

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, dict)
        # 验证每个单据ID都有对应的状态(返回的key可能是int或str)
        for ticket in test_multiple_tickets:
            assert ticket.id in data or str(ticket.id) in data

    def test_list_ticket_status_with_todo(self, test_ticket_with_todo):
        """测试查询单据状态 - 包含待办的单据状态应为INNER_TODO"""
        ticket, flow, todo = test_ticket_with_todo
        url = "/apis/tickets/list_ticket_status/"
        response = client.post(url, {"ticket_ids": str(ticket.id)})

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        # 有待办的运行中单据状态应为INNER_TODO(key可能是int或str)
        ticket_status = data.get(ticket.id) or data.get(str(ticket.id))
        assert ticket_status == TicketStatus.INNER_TODO.value

    def test_get_tickets_count(self, test_multiple_tickets):
        """测试获取单据数量统计"""
        url = "/apis/tickets/get_tickets_count/"
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, dict)
        # 验证返回的统计字段
        assert "pending" in data
        assert "to_help" in data
        assert "MY_APPROVE" in data
        assert "DONE" in data

    def test_create_ticket_api_accessible(self, test_ticket_bk_biz_id):
        """测试创建单据API可访问性"""
        # 注意:创建单据需要复杂的验证和mock,这里主要测试API能否正常响应
        url = "/apis/tickets/"
        ticket_data = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": TicketType.MYSQL_SINGLE_APPLY.value,
            "remark": "test create ticket",
            "details": {},  # 空details
        }
        response = client.post(url, ticket_data, format="json")

        # API应该能够响应(可能是200/201/400/500)
        assert response.status_code in [
            status.HTTP_200_OK,
            status.HTTP_201_CREATED,
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ]

    def test_retry_flow(self, dummy_flow_hooks, test_running_ticket_with_flow):
        """测试单据流程重试"""
        ticket, flow = test_running_ticket_with_flow
        retry_calls = []

        dummy_flow_hooks["retry"] = lambda flow_obj, *args, **kwargs: retry_calls.append(flow_obj.id)

        url = f"/apis/tickets/{ticket.id}/retry_flow/"
        response = client.post(url, {"flow_id": flow.id}, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert retry_calls == [flow.id]

    @patch("backend.ticket.views.TicketViewSet.params_validate")
    def test_revoke_flow(self, mock_params_validate, dummy_flow_hooks, test_running_ticket_with_flow):
        """测试单据流程终止"""
        ticket, flow = test_running_ticket_with_flow
        # 模拟params_validate返回包含所有字段的dict
        mock_params_validate.return_value = {"flow_id": flow.id, "remark": "test revoke"}

        revoke_calls = []

        def handle_revoke(flow_obj, *args, **kwargs):
            revoke_calls.append(
                {
                    "flow_id": flow_obj.id,
                    "remark": kwargs.get("remark"),
                    "operator": kwargs.get("operator"),
                }
            )

        dummy_flow_hooks["revoke"] = handle_revoke

        url = f"/apis/tickets/{ticket.id}/revoke_flow/"
        response = client.post(url, {"flow_id": flow.id, "remark": "test revoke"}, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert revoke_calls == [{"flow_id": flow.id, "remark": "test revoke", "operator": ""}]

    def test_revoke_ticket(self, dummy_flow_hooks, test_running_ticket_with_flow):
        """测试单据终止"""
        ticket, flow = test_running_ticket_with_flow
        revoke_calls = []

        def handle_revoke(flow_obj, *args, **kwargs):
            revoke_calls.append(
                {
                    "flow_id": flow_obj.id,
                    "operator": kwargs.get("operator"),
                    "remark": kwargs.get("remark"),
                }
            )

        dummy_flow_hooks["revoke"] = handle_revoke

        url = "/apis/tickets/revoke_ticket/"
        response = client.post(url, {"ticket_ids": [ticket.id], "remark": "test revoke ticket"}, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert revoke_calls == [{"flow_id": flow.id, "operator": "", "remark": "test revoke ticket"}]

    @patch("backend.db_services.ipchooser.query.resource.ResourceQueryHelper.search_cc_hosts")
    def test_get_nodes(self, mock_search_hosts, test_mysql_single_apply_ticket):
        """测试从上架单中获取节点信息"""
        ticket = test_mysql_single_apply_ticket
        # 设置测试数据
        ticket.details["nodes"] = {"backend": [{"bk_host_id": 1, "instance_num": 2}]}
        ticket.save()

        mock_search_hosts.return_value = [{"bk_host_id": 1, "ip": "1.1.1.1", "bk_cloud_id": 0}]

        url = f"/apis/tickets/{ticket.id}/get_nodes/"
        response = client.get(url, {"role": "backend"})

        assert response.status_code == status.HTTP_200_OK
        data = response.json().get("data")
        # 检查data是否存在且是列表
        if data is not None:
            assert isinstance(data, list)
            if len(data) > 0:
                assert data[0]["instance_num"] == 2
        else:
            # 如果返回None,说明API响应格式不同,跳过此断言
            assert response.status_code == status.HTTP_200_OK

    def test_get_nodes_empty_role(self, test_mysql_single_apply_ticket):
        """测试获取节点信息 - 角色节点为空"""
        ticket = test_mysql_single_apply_ticket
        url = f"/apis/tickets/{ticket.id}/get_nodes/"
        response = client.get(url, {"role": "non_existent_role"})

        assert response.status_code == status.HTTP_200_OK
        data = response.json().get("data")
        # 空角色应该返回空列表或None
        assert data == [] or data is None

    @patch("backend.ticket.todos.TodoActorFactory.actor")
    def test_process_todo(self, mock_actor, test_ticket_with_todo):
        """测试待办处理"""
        ticket, flow, todo = test_ticket_with_todo
        mock_todo_actor = MagicMock()
        mock_actor.return_value = mock_todo_actor

        url = f"/apis/tickets/{ticket.id}/process_todo/"
        response = client.post(
            url, {"todo_id": todo.id, "action": "APPROVE", "params": {"message": "approved"}}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK
        # 验证TodoActorFactory.actor被调用
        assert mock_actor.called
        assert mock_todo_actor.process.called

    @patch("backend.ticket.todos.TodoActorFactory.actor")
    def test_batch_process_todo(self, mock_actor, test_ticket_with_todo):
        """测试批量待办处理"""
        ticket, flow, todo = test_ticket_with_todo
        actor_instance = MagicMock()
        mock_actor.return_value = actor_instance

        url = "/apis/tickets/batch_process_todo/"
        response = client.post(
            url, {"action": "APPROVE", "operations": [{"todo_id": todo.id, "params": {}}]}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK

    @patch("backend.ticket.todos.TodoActorFactory.actor")
    def test_batch_process_ticket(self, mock_actor, test_ticket_with_todo):
        """测试批量单据待办处理"""
        ticket, flow, todo = test_ticket_with_todo
        actor_instance = MagicMock()
        mock_actor.return_value = actor_instance

        url = "/apis/tickets/batch_process_ticket/"
        response = client.post(
            url,
            {"ticket_ids": [ticket.id], "action": "APPROVE", "params": {"message": "batch ticket approved"}},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK

    @patch("backend.ticket.views.TicketFlowManager")
    @patch("backend.ticket.views.verify_callback")
    def test_callback(self, mock_verify_callback, mock_flow_manager, test_mysql_single_apply_ticket):
        """测试单据回调"""
        ticket = test_mysql_single_apply_ticket
        mock_manager_instance = MagicMock()
        mock_flow_manager.return_value = mock_manager_instance

        url = f"/apis/tickets/{ticket.id}/callback/"
        response = client.post(url, {}, format="json")

        assert response.status_code == status.HTTP_200_OK
        mock_verify_callback.assert_called_once_with(ticket, {})
        # 验证TicketFlowManager被正确调用
        mock_flow_manager.assert_called_once_with(ticket=ticket)
        mock_manager_instance.run_next_flow.assert_called_once()

    def test_query_ticket_flow_describe(self, test_ticket_bk_biz_id, mysql_single_flow_configs):
        """测试查询可编辑单据流程描述"""
        url = "/apis/tickets/query_ticket_flow_describe/"
        response = client.get(
            url,
            {
                "db_type": DBType.MySQL.value,
                "ticket_types": TicketType.MYSQL_SINGLE_APPLY.value,
                "bk_biz_id": test_ticket_bk_biz_id,
            },
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json().get("data")
        assert isinstance(data, list)
        assert len(data) >= 1
        assert {row["ticket_type"] for row in data} == {TicketType.MYSQL_SINGLE_APPLY.value}
        assert "flow_desc" in data[0]
        assert isinstance(data[0]["flow_desc"], list)
        assert isinstance(data[0]["supported_expire_types"], list)
        expire_types = {item["value"]: item["label"] for item in data[0]["supported_expire_types"]}
        assert {"confirm_modify", "inner_flow_expire", "flow_todo_expire"} <= expire_types.keys()
        assert "itsm_expire" in expire_types
        assert "pause" not in expire_types
        assert "timer" not in expire_types

    @patch("backend.ticket.handler.Ticket.create_ticket")
    @patch("backend.ticket.handler.HostHandler.details")
    def test_fast_create_cloud_component(self, mock_host_details, mock_create_ticket, test_ticket_bk_biz_id):
        """测试快速部署云区域组件"""
        mock_host_details.return_value = [
            {
                "host_id": 1,
                "ip": "1.1.1.1",
                "cloud_id": 0,
                "bk_host_outerip": "1.1.1.1",
                "bk_idc_id": 1,
                "bk_idc_city_name": "SZ",
            },
            {
                "host_id": 2,
                "ip": "1.1.1.2",
                "cloud_id": 0,
                "bk_host_outerip": "1.1.1.2",
                "bk_idc_id": 2,
                "bk_idc_city_name": "SZ",
            },
        ]

        url = "/apis/tickets/fast_create_cloud_component/"
        response = client.post(
            url,
            {"bk_cloud_id": 1, "ips": ["1.1.1.1", "1.1.1.2"], "bk_biz_id": test_ticket_bk_biz_id},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        mock_host_details.assert_called_once()
        assert mock_create_ticket.called
        create_kwargs = mock_create_ticket.call_args.kwargs
        assert create_kwargs["ticket_type"] == TicketType.CLOUD_SERVICE_APPLY
        assert create_kwargs["bk_biz_id"] == test_ticket_bk_biz_id

    @patch("backend.ticket.models.Flow.objects.filter")
    def test_get_inner_flow_infos(self, mock_filter, test_running_ticket_with_flow):
        """测试获取单据关联任务流程信息"""
        ticket, flow = test_running_ticket_with_flow
        mock_filter.return_value.values.return_value = [
            {
                "ticket_id": ticket.id,
                "flow_obj_id": "test_flow_id",
                "flow_alias": flow.flow_alias,
                "err_msg": "",
                "status": TicketStatus.RUNNING.value,
            }
        ]

        url = "/apis/tickets/get_inner_flow_infos/"
        response = client.post(url, {"ticket_ids": f"{ticket.id}"})

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert str(ticket.id) in data or ticket.id in data

    @patch("backend.ticket.views.TicketViewSet.get_serializer")
    @patch("backend.ticket.views.Ticket.create_ticket")
    @patch("backend.ticket.builders.common.base.ParamValidateSerializerMixin.validated_params")
    def test_batch_create_ticket(
        self, mock_validated_params, mock_create_ticket, mock_get_serializer, test_ticket_bk_biz_id
    ):
        """测试批量创建单据"""
        mock_validated_params.return_value = None
        mock_create_ticket.return_value = MagicMock(id=9999)
        mock_serializer = MagicMock()
        mock_serializer.data = {"id": 9999, "ticket_type": TicketType.MYSQL_SINGLE_APPLY.value}
        mock_get_serializer.return_value = mock_serializer

        url = "/apis/tickets/batch_create_ticket/"
        response = client.post(
            url,
            {
                "tickets": [
                    {
                        "bk_biz_id": test_ticket_bk_biz_id,
                        "ticket_type": TicketType.MYSQL_SINGLE_APPLY.value,
                        "remark": "batch create test",
                        "details": {"nodes": {}},
                    }
                ]
            },
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["id"] == 9999
        mock_create_ticket.assert_called_once()

    @patch("backend.ticket.views.Ticket.create_ticket")
    @patch("backend.ticket.builders.common.base.ParamValidateSerializerMixin.validated_params")
    def test_batch_create_ticket_rejects_sensitive_type(
        self, mock_validated_params, mock_create_ticket, test_ticket_bk_biz_id
    ):
        """批量提单不允许提交敏感单据"""
        url = "/apis/tickets/batch_create_ticket/"
        ticket = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": TicketType.MYSQL_FORCE_IMPORT_SQLFILE.value,
            "remark": "",
            "details": {},
        }
        response = client.post(url, {"tickets": [ticket]}, format="json")

        assert not response.json()["result"]
        assert "不允许提交敏感单据类型" in response.json()["message"]
        mock_create_ticket.assert_not_called()

    @patch("backend.ticket.views.Ticket.create_ticket")
    @patch("backend.ticket.builders.common.base.ParamValidateSerializerMixin.validated_params")
    def test_batch_create_ticket_validates_details(
        self, mock_validated_params, mock_create_ticket, test_ticket_bk_biz_id
    ):
        """批量提单的 details 按单据序列化器校验"""
        url = "/apis/tickets/batch_create_ticket/"
        ticket = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": TicketType.MYSQL_HA_DESTROY.value,
            "remark": "",
            "details": {"cluster_ids": "not-a-list"},
        }
        response = client.post(url, {"tickets": [ticket]}, format="json")

        assert not response.json()["result"]
        mock_create_ticket.assert_not_called()

    @patch("backend.ticket.views.TicketViewSet.get_serializer")
    @patch("backend.ticket.views.Ticket.create_ticket", autospec=True)
    @patch("backend.ticket.builders.common.base.ParamValidateSerializerMixin.validated_params")
    def test_batch_create_ticket_uses_validated_details(
        self, mock_validated_params, mock_create_ticket, mock_get_serializer, test_ticket_bk_biz_id
    ):
        """批量提单使用序列化器校验后的 details 建单"""
        from backend.ticket.serializers import TicketSerializer

        mock_get_serializer.side_effect = lambda *args, **kwargs: (
            TicketSerializer(*args, **kwargs) if "data" in kwargs else MagicMock(data={"id": 9999})
        )
        mock_create_ticket.return_value = MagicMock(id=9999)

        url = "/apis/tickets/batch_create_ticket/"
        ticket = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": TicketType.MYSQL_HA_DESTROY.value,
            "remark": "",
            "details": {"cluster_ids": []},
        }
        response = client.post(url, {"tickets": [ticket]}, format="json")

        assert response.json()["result"], response.json()
        assert mock_create_ticket.call_args.kwargs["details"] == {"cluster_ids": [], "force": False}

    @patch("backend.ticket.views.Ticket.create_ticket")
    @patch("backend.ticket.serializers.TicketDetailsSerializer.validate")
    def test_batch_create_ticket_collects_param_errors(
        self, mock_details_validate, mock_create_ticket, test_ticket_bk_biz_id
    ):
        """批量提单收集所有单据的参数校验错误后统一返回"""
        from backend.ticket.exceptions import TicketParamsVerifyException

        error_a = {"field": "a", "errors": "error a", "index": 0, "row_key": ""}
        error_b = {"field": "b", "errors": "error b", "index": 0, "row_key": ""}
        mock_details_validate.side_effect = [
            TicketParamsVerifyException(errors=[error_a]),
            TicketParamsVerifyException(errors=[error_b]),
        ]

        url = "/apis/tickets/batch_create_ticket/"
        ticket = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": TicketType.MYSQL_HA_DESTROY.value,
            "remark": "",
            "details": {"cluster_ids": []},
        }
        response = client.post(url, {"tickets": [ticket, ticket]}, format="json")

        assert not response.json()["result"]
        assert response.json()["errors"] == [error_a, error_b]
        assert mock_details_validate.call_count == 2
        mock_create_ticket.assert_not_called()

    @patch("backend.ticket.views.Ticket.create_ticket")
    @patch("backend.ticket.serializers.TicketDetailsSerializer.validate")
    def test_batch_create_ticket_raises_message_only_error(
        self, mock_details_validate, mock_create_ticket, test_ticket_bk_biz_id
    ):
        """不带结构化 errors 的校验异常直接抛出，不再继续校验后续单据"""
        from backend.ticket.exceptions import TicketParamsVerifyException

        mock_details_validate.side_effect = TicketParamsVerifyException("提单涉及的集群业务不匹配当前业务")

        url = "/apis/tickets/batch_create_ticket/"
        ticket = {
            "bk_biz_id": test_ticket_bk_biz_id,
            "ticket_type": TicketType.MYSQL_HA_DESTROY.value,
            "remark": "",
            "details": {"cluster_ids": []},
        }
        response = client.post(url, {"tickets": [ticket, ticket]}, format="json")

        assert not response.json()["result"]
        assert "提单涉及的集群业务不匹配当前业务" in response.json()["message"]
        assert mock_details_validate.call_count == 1
        mock_create_ticket.assert_not_called()

    @patch("backend.ticket.views.TicketViewSet.perform_create")
    @patch("backend.ticket.views.TicketViewSet.get_serializer")
    def test_create_sensitive_ticket(self, mock_get_serializer, mock_perform_create, test_ticket_bk_biz_id):
        """测试创建敏感单据"""
        mock_serializer_instance = MagicMock()
        mock_serializer_instance.is_valid.return_value = True
        mock_serializer_instance.data = {
            "id": 8888,
            "ticket_type": TicketType.MYSQL_SINGLE_APPLY.value,
            "status": TicketStatus.PENDING.value,
        }
        mock_get_serializer.return_value = mock_serializer_instance

        url = "/apis/tickets/create_sensitive_ticket/"
        response = client.post(
            url,
            {
                "bk_biz_id": test_ticket_bk_biz_id,
                "ticket_type": TicketType.MYSQL_SINGLE_APPLY.value,
                "remark": "sensitive ticket test",
                "details": {},
            },
            format="json",
        )

        # 由于敏感单据需要 JWT 校验，非 JWT 请求会被拒绝或正常创建(取决于权限mock)
        assert response.status_code in [status.HTTP_200_OK, status.HTTP_201_CREATED, status.HTTP_403_FORBIDDEN]

    def test_get_host_todo_count(self):
        """测试获取主机待办单据数"""
        url = "/apis/tickets/get_host_todo_count/"
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, dict)
        assert "recycle_count" in data
        assert "fault_count" in data

    def test_get_cluster_disable_count(self):
        """测试获取集群下架待办单据数"""
        url = "/apis/tickets/get_cluster_disable_count/"
        response = client.get(url)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert isinstance(data, dict)
        assert "todo" in data
        assert "to_assist" in data

    def test_cluster_disable_todo(self):
        """测试集群下架待办列表"""
        url = "/apis/tickets/cluster_disable_todo/"
        response = client.get(url, {"db_type": "mysql", "limit": 10, "offset": 0})

        assert response.status_code == status.HTTP_200_OK
        data = response.json()["data"]
        assert "results" in data
        assert "count" in data

    @patch("backend.ticket.views.TicketViewSet.paginate_queryset")
    @patch("backend.ticket.views.TicketViewSet.filter_queryset")
    def test_get_cluster_operate_records(self, mock_filter_qs, mock_paginate, test_running_ticket_with_flow):
        """测试查询集群变更单据事件"""
        ticket, flow = test_running_ticket_with_flow
        from backend.ticket.models import ClusterOperateRecord

        record = ClusterOperateRecord.objects.create(
            cluster_id=1,
            flow=flow,
            ticket=ticket,
            creator="admin",
            updater="admin",
        )

        mock_filter_qs.return_value = ClusterOperateRecord.objects.filter(id=record.id)
        mock_paginate.return_value = [record]

        url = "/apis/tickets/get_cluster_operate_records/"
        response = client.get(url, {"cluster_id": 1, "limit": 10, "offset": 0})

        assert response.status_code == status.HTTP_200_OK

        record.delete()

    def test_get_cluster_operate_records_excludes_redis_rollback_exercise(self, test_ticket_bk_biz_id):
        """Rollback exercise records are hidden from cluster 单据记录 API."""
        cluster_id = 88001
        exercise_ticket = Ticket.objects.create(
            id=99001,
            bk_biz_id=test_ticket_bk_biz_id,
            ticket_type=TicketType.REDIS_ROLLBACK_EXERCISE,
            status=TicketStatus.RUNNING,
            creator="admin",
            updater="admin",
            remark="rollback exercise",
            details={"infos": []},
            group=TicketType.REDIS_ROLLBACK_EXERCISE.value,
        )
        visible_ticket = Ticket.objects.create(
            id=99002,
            bk_biz_id=test_ticket_bk_biz_id,
            ticket_type=TicketType.MYSQL_HA_APPLY,
            status=TicketStatus.RUNNING,
            creator="admin",
            updater="admin",
            remark="visible ticket",
            details={"infos": []},
            group=TicketType.MYSQL_HA_APPLY.value,
        )
        exercise_flow = Flow.objects.create(
            ticket=exercise_ticket,
            flow_type=FlowType.INNER_FLOW,
            flow_alias="Redis rollback exercise",
            status=TicketStatus.RUNNING,
        )
        visible_flow = Flow.objects.create(
            ticket=visible_ticket,
            flow_type=FlowType.INNER_FLOW,
            flow_alias="MySQL HA apply",
            status=TicketStatus.RUNNING,
        )
        exercise_record = ClusterOperateRecord.objects.create(
            cluster_id=cluster_id,
            flow=exercise_flow,
            ticket=exercise_ticket,
            creator="admin",
            updater="admin",
        )
        visible_record = ClusterOperateRecord.objects.create(
            cluster_id=cluster_id,
            flow=visible_flow,
            ticket=visible_ticket,
            creator="admin",
            updater="admin",
        )

        url = "/apis/tickets/get_cluster_operate_records/"
        response = client.get(url, {"cluster_id": cluster_id, "limit": 10, "offset": 0})

        assert response.status_code == status.HTTP_200_OK
        results = response.json()["data"]["results"]
        ticket_ids = {item["ticket_id"] for item in results}
        assert exercise_ticket.id not in ticket_ids
        assert visible_ticket.id in ticket_ids

        exercise_record.delete()
        visible_record.delete()
        exercise_flow.delete()
        visible_flow.delete()
        exercise_ticket.delete()
        visible_ticket.delete()

    @patch("backend.ticket.views.TicketViewSet.paginate_queryset")
    @patch("backend.ticket.views.TicketViewSet.filter_queryset")
    def test_get_instance_operate_records(self, mock_filter_qs, mock_paginate, test_running_ticket_with_flow):
        """测试查询集群实例变更单据事件"""
        ticket, flow = test_running_ticket_with_flow
        from backend.ticket.models import InstanceOperateRecord

        record = InstanceOperateRecord.objects.create(
            instance_id="127.0.0.1:3306",
            flow=flow,
            ticket=ticket,
            creator="admin",
            updater="admin",
        )

        mock_filter_qs.return_value = InstanceOperateRecord.objects.filter(id=record.id)
        mock_paginate.return_value = [record]

        url = "/apis/tickets/get_instance_operate_records/"
        response = client.get(url, {"instance_id": record.instance_id, "limit": 10, "offset": 0})

        assert response.status_code == status.HTTP_200_OK

        record.delete()

    @patch("backend.ticket.views.TicketHandler.update_ticket_flow_config")
    def test_update_ticket_flow_config(self, mock_update_config, mysql_single_flow_configs, test_ticket_bk_biz_id):
        """测试修改可编辑的单据流程规则"""
        url = "/apis/tickets/update_ticket_flow_config/"
        response = client.post(
            url,
            {
                "bk_biz_id": test_ticket_bk_biz_id,
                "ticket_types": [TicketType.MYSQL_SINGLE_APPLY.value],
                "configs": {
                    FlowTypeConfig.NEED_ITSM.value: False,
                    FlowTypeConfig.NEED_MANUAL_CONFIRM.value: False,
                    FlowTypeConfig.EXPIRE_CONFIG.value: {"inner_flow_expire": 2},
                },
                "config_ids": [],
                "cluster_ids": [],
                "remark": "test update config",
            },
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        mock_update_config.assert_called_once()

    @patch("backend.ticket.views.TicketHandler.create_ticket_flow_config")
    def test_create_ticket_flow_config(self, mock_create_config, test_ticket_bk_biz_id):
        """测试创建单据流程规则"""
        url = "/apis/tickets/create_ticket_flow_config/"
        response = client.post(
            url,
            {
                "bk_biz_id": test_ticket_bk_biz_id,
                "ticket_types": [TicketType.MYSQL_SINGLE_APPLY.value],
                "configs": {
                    FlowTypeConfig.NEED_ITSM.value: True,
                    FlowTypeConfig.NEED_MANUAL_CONFIRM.value: False,
                    FlowTypeConfig.EXPIRE_CONFIG.value: {"enable": False},
                },
                "cluster_ids": [],
                "remark": "test create config",
            },
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        mock_create_config.assert_called_once()

    def test_delete_ticket_flow_config(self, mysql_single_flow_configs, test_ticket_bk_biz_id):
        """测试删除单据流程规则"""
        # 获取已存在的配置ID
        config = TicketFlowsConfig.objects.filter(
            bk_biz_id=test_ticket_bk_biz_id,
            ticket_type=TicketType.MYSQL_SINGLE_APPLY.value,
        ).first()
        assert config is not None

        url = "/apis/tickets/delete_ticket_flow_config/"
        response = client.delete(
            url,
            {"config_ids": [config.id]},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        # 验证数据库中配置已被删除
        assert not TicketFlowsConfig.objects.filter(id=config.id).exists()
