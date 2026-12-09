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

from backend.configuration.constants import DBType
from backend.dbm_aiagent.mcp_tools.common.impl import inspection_reports as mod
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpForbiddenException


class TestQueryInspectionReportsDispatch:
    @patch.object(mod, "_query_redis_reports")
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
        assert mock_redis.call_args.kwargs["bk_biz_ids"] == [3]
        assert mock_redis.call_args.kwargs["offset"] == 0
        assert mock_redis.call_args.kwargs["limit"] == 10

    @patch.object(mod, "_query_redis_reports")
    def test_redis_by_cluster_dispatches(self, mock_redis):
        mock_redis.return_value = {"total": 4, "items": [{"cluster": "c.db"}]}
        result = mod.query_inspection_reports_by_cluster(
            db_type=DBType.Redis.value,
            cluster_domain="c.db",
            offset=2,
            limit=2,
        )
        assert result["total"] == 4
        mock_redis.assert_called_once_with(
            cluster_domain="c.db",
            subtypes=None,
            states=None,
            start_time=None,
            end_time=None,
            offset=2,
            limit=2,
        )

    def test_unsupported_db_type(self):
        with pytest.raises(DBMMcpForbiddenException):
            mod.query_inspection_reports_by_biz(db_type="mysql", bk_biz_ids=[3])


class TestMongoInspectionReports:
    def test_page_after_group_not_before_truncate(self):
        groups = [
            {"name": "A", "latest_at": 6},
            {"name": "B", "latest_at": 4},
            {"name": "C", "latest_at": 2},
            {"name": "D", "latest_at": 1},
        ]
        page = mod.paginate_latest_groups(groups, offset=2, limit=2)
        assert page["total"] == 4
        assert [group["name"] for group in page["groups"]] == ["C", "D"]

    @patch.object(mod, "_page_queryset", return_value={"total": 4, "items": [{"msg": "C"}, {"msg": "D"}]})
    def test_mongodb_pages_deduped_groups(self, mock_page):
        result = mod.query_inspection_reports_by_biz(
            db_type=DBType.MongoDB.value,
            bk_biz_ids=[3],
            subtypes=["full_backup"],
            states=["abnormal"],
            offset=2,
            limit=2,
        )
        assert result == {"total": 4, "items": [{"msg": "C"}, {"msg": "D"}]}
        assert mock_page.call_args.kwargs["offset"] == 2
        assert mock_page.call_args.kwargs["limit"] == 2
        assert mock_page.call_args.kwargs["group_fields"] == ["subtype", "cluster", "instance"]

    def test_mongodb_invalid_subtype(self):
        with pytest.raises(DBMMcpForbiddenException):
            mod.query_inspection_reports_by_biz(
                db_type=DBType.MongoDB.value,
                bk_biz_ids=[3],
                subtypes=["not_a_real_subtype"],
            )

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

        too_far = InspectionReportsByBizInputSerializer(data={"db_type": DBType.MongoDB.value, "offset": 10001})
        assert not too_far.is_valid()
