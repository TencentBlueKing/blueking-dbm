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

from backend.dbm_aiagent.mcp_tools.common.impl.set_cluster_tags import ClusterTagMode


class SetClusterTagsInputSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(help_text=_("业务 ID"))
    cluster_ids = serializers.ListField(
        child=serializers.IntegerField(),
        help_text=_("集群 ID 列表"),
        required=False,
        default=None,
        allow_null=True,
    )
    cluster_domains = serializers.ListField(
        child=serializers.CharField(),
        help_text=_("集群域名列表（与 cluster_ids 二选一，都传时以 cluster_ids 为准）"),
        required=False,
        default=None,
        allow_null=True,
    )
    mode = serializers.ChoiceField(
        choices=ClusterTagMode.get_choices(),
        default=ClusterTagMode.UPDATE.value,
        help_text=_("update=覆盖；add=追加（已有同 key 跳过）；remove=按 key 删除"),
    )
    tags = serializers.ListField(
        child=serializers.DictField(),
        help_text=_("标签列表，格式 [{'key':'value'}, ...]；remove 模式可只传 key"),
        required=False,
        default=list,
    )
    keys = serializers.ListField(
        child=serializers.CharField(),
        help_text=_("remove 模式下的标签 key 列表；也可用 tags 中的 key"),
        required=False,
        default=list,
    )

    def validate(self, attrs):
        if not attrs.get("cluster_ids") and not attrs.get("cluster_domains"):
            raise serializers.ValidationError(_("cluster_ids or cluster_domains is required"))
        mode = attrs.get("mode") or ClusterTagMode.UPDATE.value
        tags = [_parse_tag_item(item) for item in (attrs.get("tags") or [])]
        attrs["tags"] = [{key: value} for key, value in tags]
        if mode == ClusterTagMode.REMOVE.value:
            keys = [_require_nonempty_str(key, "keys") for key in (attrs.get("keys") or [])]
            keys.extend(key for key, _value in tags)
            if not keys:
                raise serializers.ValidationError(_("remove mode requires keys or tags with keys"))
            attrs["keys"] = keys
        elif not tags:
            raise serializers.ValidationError(_("tags is required for update/add mode"))
        return attrs


def _require_nonempty_str(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise serializers.ValidationError(_("{field} must be a non-empty string").format(field=field_name))
    return value


def _parse_tag_item(tag_item):
    if not isinstance(tag_item, dict) or len(tag_item) != 1:
        raise serializers.ValidationError(_("each tag must be a single key-value dict like {'key':'value'}"))
    key, value = next(iter(tag_item.items()))
    return _require_nonempty_str(key, "tag key"), _require_nonempty_str(value, "tag value")


class SetClusterTagsOutputSerializer(serializers.Serializer):
    updated_cluster_ids = serializers.ListField(child=serializers.IntegerField(), help_text=_("已处理的集群 ID 列表"))
    mode = serializers.CharField(help_text=_("实际执行的模式"))
