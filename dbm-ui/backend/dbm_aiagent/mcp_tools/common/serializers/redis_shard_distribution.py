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

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers


class QueryRedisShardDistributionInputSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(
        help_text=_("集群 ID。与 cluster_domain 二选一，都传时以 cluster_id 为准"),
        required=False,
        default=None,
        allow_null=True,
    )
    cluster_domain = serializers.CharField(
        help_text=_("集群域名。与 cluster_id 二选一"),
        required=False,
        default=None,
        allow_null=True,
        allow_blank=True,
    )

    def validate(self, attrs):
        if not attrs.get("cluster_id") and not (attrs.get("cluster_domain") or "").strip():
            raise serializers.ValidationError(_("cluster_id or cluster_domain is required"))
        return attrs


class QueryRedisShardDistributionOutputSerializer(serializers.Serializer):
    cluster_id = serializers.IntegerField(help_text=_("集群 ID"))
    bk_biz_id = serializers.IntegerField(help_text=_("业务 ID"))
    immute_domain = serializers.CharField(help_text=_("集群域名"))
    cluster_type = serializers.CharField(help_text=_("集群类型"))
    shard_count = serializers.IntegerField(help_text=_("分片数（按 master 计）"))
    has_seg_range = serializers.BooleanField(help_text=_("元数据中是否有分片范围。Predixy/RedisCluster 常为 false"))
    shards = serializers.ListField(
        child=serializers.DictField(),
        help_text=_("分片列表。每项只含 seg_range、master（ip:port）、slaves（ip:port 列表），位置信息见 machines"),
    )
    machines = serializers.ListField(
        child=serializers.DictField(),
        help_text=_("机器位置只出现一次：ip、bk_cloud_region、bk_cloud_zone、机房、机架，以及 master_count、slave_count"),
    )
