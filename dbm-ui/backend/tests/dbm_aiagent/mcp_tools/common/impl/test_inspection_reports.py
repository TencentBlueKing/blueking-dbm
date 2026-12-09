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

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from backend.configuration.constants import DBType
from backend.dbm_aiagent.mcp_tools.common.impl import inspection_reports as mod
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpForbiddenException


class TestQueryInspectionReportsDispatch:
    @patch.object(mod, "query_redis_reports_by_biz")
    def test_redis_by_biz_dispatches(self, mock_redis):
        mock_redis.return_value = {"total": 0, "items": []}
        result = mod.query_inspection_reports_by_biz(
            db_type=DBType.Redis.value,
            bk_biz_ids=[3],
            subtypes=None,
            states=["abnormal"],
            limit=10,
        )
        assert result == {"total": 0, "items": []}
        mock_redis.assert_called_once()
        assert mock_redis.call_args.kwargs["bk_biz_ids"] == [3]

    @patch.object(mod, "query_redis_reports_by_cluster")
    def test_redis_by_cluster_dispatches(self, mock_redis):
        mock_redis.return_value = {"total": 1, "items": [{"cluster": "c.db"}]}
        result = mod.query_inspection_reports_by_cluster(
            db_type=DBType.Redis.value,
            cluster_domain="c.db",
            limit=5,
        )
        assert result["total"] == 1
        mock_redis.assert_called_once_with(
            cluster_domain="c.db",
            subtypes=None,
            states=None,
            start_time=None,
            end_time=None,
            limit=5,
        )

    def test_unsupported_db_type(self):
        with pytest.raises(DBMMcpForbiddenException):
            mod.query_inspection_reports_by_biz(db_type="mysql", bk_biz_ids=[3])


class TestMongoInspectionReports:
    @patch.object(mod, "MongodbBackupCheckReport")
    def test_mongodb_filters_and_dedup(self, mock_model):
        now = datetime(2026, 3, 9, 12, 0, 0)
        older = datetime(2026, 3, 9, 11, 0, 0)
        qs = MagicMock()
        mock_model.objects.filter.return_value = qs
        qs.filter.return_value = qs
        qs.order_by.return_value = qs
        qs.__getitem__ = MagicMock(return_value=qs)
        qs.values.return_value = [
            {
                "bk_biz_id": 3,
                "cluster": "m1.set.dba.db",
                "cluster_type": "MongoReplicaSet",
                "shard": "set0",
                "instance": "127.0.0.1:27017",
                "subtype": "full_backup",
                "msg": "ok-new",
                "create_at": now,
                "failed_days": 0,
                "state": "abnormal",
            },
            {
                "bk_biz_id": 3,
                "cluster": "m1.set.dba.db",
                "cluster_type": "MongoReplicaSet",
                "shard": "set0",
                "instance": "127.0.0.1:27017",
                "subtype": "full_backup",
                "msg": "ok-old",
                "create_at": older,
                "failed_days": 1,
                "state": "abnormal",
            },
        ]

        result = mod.query_inspection_reports_by_biz(
            db_type=DBType.MongoDB.value,
            bk_biz_ids=[3],
            subtypes=["full_backup"],
            states=["abnormal"],
            limit=10,
        )

        assert result["total"] == 1
        assert result["items"][0]["msg"] == "ok-new"
        mock_model.objects.filter.assert_called()

    def test_mongodb_invalid_subtype(self):
        with pytest.raises(DBMMcpForbiddenException):
            mod.query_inspection_reports_by_biz(
                db_type=DBType.MongoDB.value,
                bk_biz_ids=[3],
                subtypes=["not_a_real_subtype"],
            )

    @patch.object(mod, "query_redis_reports_by_biz")
    def test_all_biz_and_pagination_redis(self, mock_redis):
        mock_redis.return_value = {
            "total": 3,
            "items": [{"cluster": "c1.db"}, {"cluster": "c2.db"}, {"cluster": "c3.db"}],
        }
        result = mod.query_inspection_reports_by_biz(
            db_type=DBType.Redis.value,
            bk_biz_ids=[],
            offset=1,
            limit=2,
        )
        assert result == {"total": 2, "items": [{"cluster": "c2.db"}, {"cluster": "c3.db"}]}
        assert mock_redis.call_args.kwargs["bk_biz_ids"] == []
        assert mock_redis.call_args.kwargs["limit"] == 3

    def test_by_biz_serializer_allows_all_biz_and_large_limit(self):
        from backend.dbm_aiagent.mcp_tools.common.serializers.inspection_reports import (
            InspectionReportsByBizInputSerializer,
        )

        slz = InspectionReportsByBizInputSerializer(
            data={"db_type": DBType.MongoDB.value, "offset": 200, "limit": 1000}
        )
        assert slz.is_valid(), slz.errors
        assert slz.validated_data["offset"] == 200
        assert slz.validated_data["limit"] == 1000
