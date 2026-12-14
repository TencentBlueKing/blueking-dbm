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
from unittest.mock import patch

import pytest

from backend.flow.utils.mongodb.mongodb_dataclass import ActKwargs


def _make_relationships():
    return [
        {"ip": "127.0.0.1", "instances": [{"cluster_id": 100, "port": 27017}]},
        {"ip": "127.0.0.2", "instances": [{"cluster_id": 100, "port": 27017}]},
        {"ip": "127.0.0.3", "instances": [{"cluster_id": 100, "port": 27017}]},
    ]


class TestGetRoleKwargs:
    @patch("backend.flow.utils.mongodb.mongodb_dataclass.DRSApi.mongodb_rpc")
    @patch("backend.flow.utils.mongodb.mongodb_dataclass.MongoUtil.get_mongodb_DRS_args_direct", return_value={})
    def test_primary_placed_last(self, _mock_args, mock_rpc):
        mock_rpc.return_value = "127.0.0.2:27017\n"
        res = ActKwargs().get_role_kwargs(_make_relationships())

        assert [item["ip"] for item in res] == ["127.0.0.3", "127.0.0.1", "127.0.0.2"]
        assert res[-1]["instances"][0]["role_status"] == "primary"
        assert all(item["instances"][0]["role_status"] == "secondary" for item in res[:-1])

    @patch("backend.flow.utils.mongodb.mongodb_dataclass.DRSApi.mongodb_rpc")
    @patch("backend.flow.utils.mongodb.mongodb_dataclass.MongoUtil.get_mongodb_DRS_args_direct", return_value={})
    def test_raise_when_primary_unavailable(self, _mock_args, mock_rpc):
        mock_rpc.return_value = ""
        with pytest.raises(Exception) as exc_info:
            ActKwargs().get_role_kwargs(_make_relationships())

        msg = str(exc_info.value)
        assert "cluster_id:100" in msg
        assert "failed to get primary node" in msg
        assert "127.0.0.1:27017" in msg

    @patch("backend.flow.utils.mongodb.mongodb_dataclass.DRSApi.mongodb_rpc")
    @patch("backend.flow.utils.mongodb.mongodb_dataclass.MongoUtil.get_mongodb_DRS_args_direct", return_value={})
    def test_raise_when_primary_not_in_migrate_nodes(self, _mock_args, mock_rpc):
        mock_rpc.return_value = "127.0.0.4:27017"
        with pytest.raises(Exception) as exc_info:
            ActKwargs().get_role_kwargs(_make_relationships())

        msg = str(exc_info.value)
        assert "cluster_id:100" in msg
        assert "127.0.0.4:27017" in msg
        assert "not found in migrate nodes" in msg
