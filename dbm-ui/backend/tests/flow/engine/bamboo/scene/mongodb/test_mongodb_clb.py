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
from unittest.mock import MagicMock, patch

from backend.flow.engine.bamboo.scene.mongodb.mongodb_clb import MongoDBClbFlow
from backend.flow.engine.controller.mongodb import MongoDBController
from backend.ticket.builders.mongodb.plugin_create_clb import MongoDBPluginCreateCLBFlowParamBuilder
from backend.ticket.builders.mongodb.plugin_delete_clb import MongoDBPluginDeleteCLBFlowParamBuilder


class TestMongoDBClbFlow:
    def test_clb_create_flow_skips_domain_bind(self):
        mock_pipeline = MagicMock()

        with patch(
            "backend.flow.engine.bamboo.scene.mongodb.mongodb_clb.Builder",
            return_value=mock_pipeline,
        ):
            flow = MongoDBClbFlow(
                root_id="test-root-id",
                data={"uid": "test-mongo-clb-create-001", "cluster_id": 1, "created_by": "admin"},
            )
            flow.clb_create_flow()

        actual_ops = [
            call.kwargs["kwargs"]["name_service_operation_type"] for call in mock_pipeline.add_act.call_args_list
        ]
        assert actual_ops == ["create_clb", "add_clb_info_to_meta", "add_clb_domain_to_dns"]
        mock_pipeline.run_pipeline.assert_called_once()

    def test_clb_delete_flow_skips_domain_unbind(self):
        mock_pipeline = MagicMock()

        with patch(
            "backend.flow.engine.bamboo.scene.mongodb.mongodb_clb.Builder",
            return_value=mock_pipeline,
        ):
            flow = MongoDBClbFlow(
                root_id="test-root-id",
                data={"uid": "test-mongo-clb-delete-001", "cluster_id": 1, "created_by": "admin"},
            )
            flow.clb_delete_flow()

        actual_ops = [
            call.kwargs["kwargs"]["name_service_operation_type"] for call in mock_pipeline.add_act.call_args_list
        ]
        assert actual_ops == ["delete_clb_domain_from_dns", "delete_clb", "delete_clb_info_from_meta"]
        mock_pipeline.run_pipeline.assert_called_once()

    def test_ticket_builders_use_mongodb_controller(self):
        assert MongoDBPluginCreateCLBFlowParamBuilder.controller is MongoDBController.clb_create
        assert MongoDBPluginDeleteCLBFlowParamBuilder.controller is MongoDBController.clb_delete
