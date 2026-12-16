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
from rest_framework import serializers

from .query import VictoriaMetricsSelectListRetrieveResource

REF_NAME = "victoriametricsselect"


class BoundStorageClusterSLZ(serializers.Serializer):
    id = serializers.IntegerField()
    cluster_name = serializers.CharField()
    cluster_alias = serializers.CharField()
    immute_domain = serializers.CharField()
    k8s_cluster_name = serializers.CharField()
    vmstorage_replicas = serializers.IntegerField()
    access_mode = serializers.ChoiceField(choices=["in_cluster", "clb_vip"])
    storage_nodes = serializers.ListField(child=serializers.CharField())
    bound_at = serializers.DateTimeField()


class BoundStorageClusterListSLZ(serializers.Serializer):
    count = serializers.IntegerField()
    results = BoundStorageClusterSLZ(many=True)


paginated_resource_example = {
    "count": 10,
    "next": "http://xxxxx?limit=5&offset=10",
    "previous": "http://xxxxx?limit=5&offset=10",
    "results": [
        {
            "id": 1,
            "cluster_name": "bk-dbm",
            "query_entry": "victoriametrics.bk-dbm.blueking.db:8481",
            # 列表接口只返回空列表占位，真实节点由详情接口返回
            "storage_nodes": [],
            "status": "normal",
            "tags": ["env:prod"],
            "major_version": "v1.115.0",
            "region": "sh",
            "creator": "admin",
            "create_at": "2024-01-01 10:00:00",
            "...": "...",
        }
    ],
}


class PaginatedResourceSLZ(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": paginated_resource_example}
        ref_name = f"{REF_NAME}_PaginatedResourceSLZ"


# storage_nodes 依赖组件配置查询，仅在详情接口返回
retrieve_resource_example = {
    **paginated_resource_example["results"][0],
    "storage_nodes": ["victoriametrics.bk-dbm.4.db:8000"],
}


class ResourceFieldSLZ(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": VictoriaMetricsSelectListRetrieveResource.get_fields()}
        ref_name = f"{REF_NAME}_ResourceFieldSLZ"


class ResourceSLZ(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": retrieve_resource_example}
        ref_name = f"{REF_NAME}_ResourceSLZ"


class ResourceTopoGraphSLZ(serializers.Serializer):
    class Meta:
        swagger_schema_fields = {"example": {"nodes": [], "groups": [], "lines": []}}
        ref_name = f"{REF_NAME}_ResourceTopoGraphSLZ"


class StorageSourceClusterSLZ(serializers.Serializer):
    id = serializers.IntegerField()
    cluster_name = serializers.CharField()
    cluster_alias = serializers.CharField()
    immute_domain = serializers.CharField()
    k8s_cluster_name = serializers.CharField()
    phase = serializers.CharField()
    vmstorage_replicas = serializers.IntegerField()
    is_storage_entry_enabled = serializers.BooleanField()
    access_mode = serializers.ChoiceField(choices=["in_cluster", "clb_vip"], allow_blank=True)
    selectable = serializers.BooleanField()


class StorageSourceClusterListSLZ(serializers.Serializer):
    count = serializers.IntegerField()
    results = StorageSourceClusterSLZ(many=True)


class StorageNodesSLZ(serializers.Serializer):
    storage_cluster_id = serializers.IntegerField()
    cluster_name = serializers.CharField()
    same_k8s_cluster = serializers.BooleanField()
    access_mode = serializers.ChoiceField(choices=["in_cluster", "clb_vip"])
    is_storage_entry_enabled = serializers.BooleanField()
    storage_nodes = serializers.ListField(child=serializers.CharField())
