# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers


class StorageSourceClusterFilterSerializer(serializers.Serializer):
    enabled_only = serializers.BooleanField(help_text=_("仅返回在线且已启用存储入口的标准集群"), default=False)
    keyword = serializers.CharField(help_text=_("集群名、域名或别名"), required=False, allow_blank=True)
    k8s_cluster_name = serializers.CharField(help_text=_("目标 BCS 集群"), required=False, allow_blank=True)
    exclude_bound_of = serializers.IntegerField(help_text=_("排除指定查询集群已绑定的标准集群"), required=False, min_value=1)


class ListStorageSourceClustersSerializer(StorageSourceClusterFilterSerializer):
    limit = serializers.IntegerField(help_text=_("每页条数，-1 表示不分页"), default=20, min_value=-1)
    offset = serializers.IntegerField(help_text=_("分页偏移量"), default=0, min_value=0)

    def validate_limit(self, value):
        if value == 0:
            raise serializers.ValidationError(_("每页条数必须为正数或 -1"))
        return value


class ListStorageNodesSerializer(serializers.Serializer):
    storage_cluster_id = serializers.IntegerField(help_text=_("标准集群 ID"), min_value=1, max_value=2**63 - 1)
    query_cluster_id = serializers.IntegerField(
        help_text=_("查询集群 ID"), required=False, min_value=1, max_value=2**63 - 1
    )
    k8s_cluster_name = serializers.CharField(help_text=_("拟部署的目标 BCS 集群"), required=False)

    def validate(self, attrs):
        if ("query_cluster_id" in attrs) == ("k8s_cluster_name" in attrs):
            raise serializers.ValidationError(_("query_cluster_id 与 k8s_cluster_name 必须且只能提供一个"))
        return attrs
