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

import io
from collections import namedtuple
from unittest.mock import patch

import pytest
from django.test import RequestFactory
from openpyxl.writer.excel import save_virtual_workbook

from backend.db_meta.enums import ClusterType
from backend.db_meta.models import AppCache, Cluster
from backend.db_services.mysql.permission.authorize.dataclass import (
    HostInAuthorizeFilterMeta,
    MySQLAuthorizeMeta,
    MySQLExcelAuthorizeMeta,
)
from backend.db_services.mysql.permission.authorize.handlers import MySQLAuthorizeHandler
from backend.db_services.mysql.permission.constants import AUTHORIZE_EXCEL_HEADER
from backend.db_services.mysql.permission.exceptions import DBPermissionBaseException
from backend.tests.mock_data import constant
from backend.tests.mock_data.components.gcs import GCS_CLUSTER_INSTANCE, GcsApiMock, ScrApiMock
from backend.tests.mock_data.components.mysql_priv_manager import DBPrivManagerApiMock
from backend.tests.mock_data.db_services.mysql.permission.authorize import AUTHORIZE_DATA, EXCEL_DATA_DICT__LIST
from backend.ticket.constants import TicketStatus, TicketType
from backend.ticket.models import Ticket
from backend.utils.excel import ExcelHandler

pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def query_fixture(django_db_blocker):
    pass


class TestAuthorizeHandler:
    """
    AuthorizeHandler的测试类
    """

    handler = MySQLAuthorizeHandler(bk_biz_id=constant.BK_BIZ_ID)

    @classmethod
    def setup_class(cls):
        cls.patchers = [
            patch("backend.db_services.dbpermission.db_account.handlers.DBPrivManagerApi", DBPrivManagerApiMock),
            patch("backend.db_services.dbpermission.db_authorize.handlers.DBPrivManagerApi", DBPrivManagerApiMock),
            patch("backend.db_services.mysql.permission.authorize.handlers.DBPrivManagerApi", DBPrivManagerApiMock),
            patch("backend.db_services.mysql.permission.authorize.handlers.GcsApi", GcsApiMock),
            patch("backend.db_services.mysql.permission.authorize.handlers.ScrApi", ScrApiMock),
        ]
        [patcher.start() for patcher in cls.patchers]

    @classmethod
    def teardown_class(cls):
        [patcher.stop() for patcher in cls.patchers]

    def test_pre_check_rules(self, query_fixture):
        authorize = MySQLAuthorizeMeta(**AUTHORIZE_DATA)
        authorize_result = self.handler.pre_check_rules(authorize)
        assert authorize_result["pre_check"] is True

    def test_pre_check_excel_rules(self, query_fixture):
        data_dict__list = EXCEL_DATA_DICT__LIST
        excel_bytes = save_virtual_workbook(ExcelHandler.serialize(data_dict__list, headers=AUTHORIZE_EXCEL_HEADER))
        excel = io.BytesIO(excel_bytes)

        excel_obj = namedtuple("ExcelObj", ["file"])(file=excel)
        excel_authorize = MySQLExcelAuthorizeMeta(authorize_file=excel_obj, cluster_type=ClusterType.TenDBHA)
        excel_authorize.authorize_excel_data = ExcelHandler.paser(excel_authorize.authorize_file.file)

        authorize_data_list = self.handler.pre_check_excel_rules(excel_authorize)
        assert authorize_data_list["pre_check"] is True

    def _create_authorize_ticket(self, bk_biz_id):
        details = {"authorize_data": {"source_ips": [{"ip": "1.1.1.1"}]}}
        ticket_type = TicketType.MYSQL_AUTHORIZE_RULES
        Ticket.objects.bulk_create(
            [Ticket(bk_biz_id=bk_biz_id, ticket_type=ticket_type, creator="admin", details=details)]
        )
        return Ticket.objects.filter(bk_biz_id=bk_biz_id).last()

    def test_get_host_in_authorize(self):
        ticket = self._create_authorize_ticket(constant.BK_BIZ_ID)
        with patch(
            "backend.db_services.mysql.permission.authorize.handlers.ResourceQueryHelper.search_cc_hosts",
            return_value=[],
        ):
            result = self.handler.get_host_in_authorize(HostInAuthorizeFilterMeta(ticket_id=ticket.id))
        assert result["ip_whitelist"] == [{"ip": "1.1.1.1"}]

    def test_get_host_in_authorize_other_biz(self):
        ticket = self._create_authorize_ticket(constant.BK_BIZ_ID + 1)
        with pytest.raises(DBPermissionBaseException):
            self.handler.get_host_in_authorize(HostInAuthorizeFilterMeta(ticket_id=ticket.id))

    def test_authorize_apply(self, bk_user, init_mysql_cluster):
        request = RequestFactory().post("")
        request.user = bk_user

        # 测试集群在dbm的授权流程
        cluster = Cluster.objects.filter(cluster_type=ClusterType.TenDBHA).first()
        task = self.handler.authorize_apply(
            request=request,
            user="test",
            access_db="test_db",
            source_ips="127.0.0.1",
            target_instance=cluster.immute_domain,
            bk_biz_id=cluster.bk_biz_id,
            operator=bk_user.username,
        )
        task_info = self.handler.query_authorize_apply_result(task["task_id"], task["platform"])
        assert Ticket.objects.filter(id=task["task_id"]).exists()
        assert task_info["status"] == TicketStatus.RUNNING

        # 测试集群在gcs的授权流程
        app = AppCache.objects.get(bk_biz_id=constant.BK_BIZ_ID)
        task = self.handler.authorize_apply(
            request=request,
            user="test",
            access_db="test_db",
            source_ips="127.0.0.1",
            target_instance=GCS_CLUSTER_INSTANCE,
            app=app.db_app_abbr,
            operator=bk_user.username,
        )
        assert task["task_id"] == "gcs_task"
