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
from copy import deepcopy
from unittest.mock import patch

import pytest
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, Machine, Spec, StorageInstance
from backend.dbm_aiagent.mcp_tools.es.impl.es_bill import submit_es_apply_bill
from backend.dbm_aiagent.mcp_tools.es.serializers.es_bill import SubmitBillEsApplyInputSerializer
from backend.tests.mock_data.ticket.es_flow import (
    ES_APPLY_DATA,
    ES_CLUSTER_DATA,
    ES_DISABLE_DATA,
    ES_MACHINE_DATA,
    ES_SCALE_UP_DATA,
    ES_SHRINK_DATA,
    ES_SPEC_DATA,
    ES_STORAGE_INSTANCE,
)
from backend.tests.ticket.decorator import use_pipeline_mock
from backend.tests.ticket.server_base import BaseTicketTest
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.es.es_apply import EsApplyDetailSerializer
from backend.ticket.constants import TicketType

logger = logging.getLogger("test")
pytestmark = pytest.mark.django_db


@pytest.fixture(scope="class", autouse=True)
def setup_es_database(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        # 初始化集群数据
        cluster = Cluster.objects.create(**ES_CLUSTER_DATA)
        Machine.objects.bulk_create([Machine(**data) for data in ES_MACHINE_DATA])
        Spec.objects.bulk_create([Spec(**data) for data in ES_SPEC_DATA])
        storage_instances = StorageInstance.objects.bulk_create(
            [StorageInstance(**data) for data in ES_STORAGE_INSTANCE]
        )
        storage_instances[0].cluster.add(cluster)
        storage_instances[1].cluster.add(cluster)
        yield
        es_cluster_types = ClusterType.db_type_to_cluster_types(DBType.Es)
        Cluster.objects.filter(cluster_type__in=es_cluster_types).delete()
        StorageInstance.objects.filter(cluster_type__in=es_cluster_types).delete()
        Machine.objects.filter(cluster_type__in=es_cluster_types).delete()
        Spec.objects.filter(spec_cluster_type=DBType.Es).delete()


# mock_data中的单据信息不符合流程构建的参数。
class TestEsFlow(BaseTicketTest):
    """
    es测试类
    """

    def test_only_deployment_uses_v2(self):
        assert BuilderFactory.need_resource_apply_v2(TicketType.ES_APPLY)
        assert not BuilderFactory.need_resource_apply_v2(TicketType.ES_SCALE_UP)
        assert not BuilderFactory.need_resource_apply_v2(TicketType.ES_REPLACE)

    def test_apply_location(self):
        data = deepcopy(ES_APPLY_DATA["details"])
        data["resource_spec"]["master"]["location_spec"] = {"city": "default"}
        context = {"bk_biz_id": ES_APPLY_DATA["bk_biz_id"], "ticket_type": TicketType.ES_APPLY}
        slz = EsApplyDetailSerializer(data=data, context=context)
        slz.is_valid(raise_exception=True)
        assert "city_code" not in slz.validated_data
        for spec in slz.validated_data["resource_spec"].values():
            assert spec["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}

        data["resource_spec"]["master"]["location_spec"] = {"bk_cloud_region": "ap-shanghai"}
        with pytest.raises(serializers.ValidationError, match="云地域"):
            EsApplyDetailSerializer(data=data, context=context).is_valid(raise_exception=True)

    @pytest.mark.parametrize("serializer", [EsApplyDetailSerializer, SubmitBillEsApplyInputSerializer])
    @pytest.mark.parametrize("field", ["region", "city_code"])
    def test_apply_rejects_legacy_city(self, field, serializer):
        data = {
            **ES_APPLY_DATA["details"],
            "bk_biz_id": 3,
            "version": "7.2.0",
            "bk_cloud_region": "default",
            field: "上海",
        }
        slz = serializer(data=data)
        assert not slz.is_valid()
        assert field in slz.errors

    @pytest.mark.parametrize("role_region", ["ap-shanghai", "default"])
    def test_mcp_apply_rejects_conflicting_region(self, role_region):
        data = deepcopy(ES_APPLY_DATA["details"])
        data["resource_spec"]["hot"]["location_spec"] = {"bk_cloud_region": role_region}
        slz = SubmitBillEsApplyInputSerializer(data={**data, "bk_biz_id": 3, "version": data["db_version"]})
        assert not slz.is_valid()
        assert "resource_spec" in slz.errors

    def test_apply_infers_missing_top_region(self):
        data = deepcopy(ES_APPLY_DATA["details"])
        data.pop("bk_cloud_region")
        data["resource_spec"]["master"].pop("location_spec")
        attrs = EsApplyDetailSerializer().to_internal_value(data)
        assert attrs["bk_cloud_region"] == "ap-guangzhou"
        assert attrs["resource_spec"]["master"]["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}

    def test_mcp_apply_uses_cloud_location(self):
        data = deepcopy(ES_APPLY_DATA["details"])
        data["resource_spec"]["hot"].pop("location_spec")
        slz = SubmitBillEsApplyInputSerializer(data={**data, "bk_biz_id": 3, "version": data["db_version"]})
        slz.is_valid(raise_exception=True)
        with patch("backend.dbm_aiagent.mcp_tools.es.impl.es_bill.Ticket.create_ticket") as create_ticket:
            submit_es_apply_bill(**slz.validated_data)
        details = create_ticket.call_args.kwargs["details"]
        assert details["bk_cloud_region"] == "ap-guangzhou"
        assert "city_code" not in details
        for spec in details["resource_spec"].values():
            assert spec["location_spec"] == {"bk_cloud_region": "ap-guangzhou"}

    @use_pipeline_mock
    def test_es_apply_flow(self):
        # es集群部署
        self.flow_test(ES_APPLY_DATA)

    @use_pipeline_mock
    def test_es_scale_up_flow(self):
        # es集群扩容
        self.flow_test(ES_SCALE_UP_DATA)

    @use_pipeline_mock
    def test_es_shrink_flow(self):
        # es集群缩容
        self.flow_test(ES_SHRINK_DATA)

    @use_pipeline_mock
    def test_es_disable(self):
        # es禁用
        self.flow_test(ES_DISABLE_DATA)
