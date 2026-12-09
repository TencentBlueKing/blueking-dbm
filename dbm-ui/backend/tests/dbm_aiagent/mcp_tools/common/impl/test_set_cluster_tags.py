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

import pytest

from backend.db_meta.enums.comm import TagType
from backend.dbm_aiagent.mcp_tools.common.impl import set_cluster_tags as mod
from backend.dbm_aiagent.mcp_tools.common.serializers.set_cluster_tags import SetClusterTagsInputSerializer
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpForbiddenException


def _cluster(cid=1, domain="m1.set.dba.db"):
    cluster = MagicMock()
    cluster.id = cid
    cluster.immute_domain = domain
    cluster.tags = MagicMock()
    return cluster


class TestSetClusterTags:
    @patch.object(mod, "Tag")
    @patch.object(mod, "Cluster")
    def test_update_clears_and_adds(self, mock_cluster, mock_tag):
        cluster = _cluster(cid=11)
        mock_cluster.objects.filter.return_value = [cluster]
        tag = MagicMock()
        mock_tag.objects.update_or_create.return_value = (tag, True)

        result = mod.set_cluster_tags(
            bk_biz_id=3,
            mode=mod.ClusterTagMode.UPDATE.value,
            tags=[{"env": "prod"}],
            cluster_ids=[11],
        )

        assert result == {"updated_cluster_ids": [11], "mode": "update"}
        cluster.tags.clear.assert_called_once()
        cluster.tags.add.assert_called_once_with(tag)

    @patch.object(mod, "Tag")
    @patch.object(mod, "Cluster")
    def test_add_skips_existing_key(self, mock_cluster, mock_tag):
        cluster = _cluster(cid=12)
        mock_cluster.objects.filter.return_value = [cluster]
        tag = MagicMock()
        tag.id = 99
        tag.key = "env"
        mock_tag.objects.update_or_create.return_value = (tag, False)

        exclude_qs = MagicMock()
        exclude_qs.__iter__ = lambda self: iter([])
        filtered = MagicMock()
        filtered.exclude.return_value = exclude_qs
        # first filter for resolve, second for add path
        mock_cluster.objects.filter.side_effect = [[cluster], filtered]

        through = MagicMock()
        mock_cluster.tags.through = through

        result = mod.set_cluster_tags(
            bk_biz_id=3,
            mode=mod.ClusterTagMode.ADD.value,
            tags=[{"env": "prod"}],
            cluster_ids=[12],
        )

        assert result["mode"] == "add"
        through.objects.bulk_create.assert_not_called()

    @patch.object(mod, "Tag")
    @patch.object(mod, "Cluster")
    def test_remove_by_keys(self, mock_cluster, mock_tag):
        cluster = _cluster(cid=13)
        mock_cluster.objects.filter.return_value = [cluster]
        mock_tag.objects.filter.return_value.values_list.return_value = [7, 8]
        through = MagicMock()
        mock_cluster.tags.through = through

        result = mod.set_cluster_tags(
            bk_biz_id=3,
            mode=mod.ClusterTagMode.REMOVE.value,
            keys=["env", "owner"],
            cluster_ids=[13],
        )

        assert result == {"updated_cluster_ids": [13], "mode": "remove"}
        mock_tag.objects.filter.assert_called_once_with(bk_biz_id=3, type=TagType.CLUSTER, key__in=["env", "owner"])
        through.objects.filter.assert_called_once_with(cluster_id__in=[13], tag_id__in=[7, 8])
        through.objects.filter.return_value.delete.assert_called_once()

    @patch.object(mod, "Cluster")
    def test_cluster_not_in_biz_rejected(self, mock_cluster):
        mock_cluster.objects.filter.return_value = []
        with pytest.raises(DBMMcpForbiddenException):
            mod.set_cluster_tags(
                bk_biz_id=3,
                mode=mod.ClusterTagMode.UPDATE.value,
                tags=[{"env": "prod"}],
                cluster_ids=[999],
            )


class TestSetClusterTagsSerializer:
    def test_rejects_multi_key_and_blank_value(self):
        multi = SetClusterTagsInputSerializer(
            data={"bk_biz_id": 3, "cluster_ids": [1], "tags": [{"env": "prod", "owner": "a"}]}
        )
        blank = SetClusterTagsInputSerializer(data={"bk_biz_id": 3, "cluster_ids": [1], "tags": [{"env": ""}]})
        assert not multi.is_valid()
        assert not blank.is_valid()

    def test_remove_keeps_only_the_single_key(self):
        slz = SetClusterTagsInputSerializer(
            data={"bk_biz_id": 3, "cluster_ids": [1], "mode": "remove", "tags": [{"env": "prod"}]}
        )
        assert slz.is_valid(), slz.errors
        assert slz.validated_data["keys"] == ["env"]
