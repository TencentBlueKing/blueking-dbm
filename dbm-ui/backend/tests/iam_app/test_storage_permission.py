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

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.core.storages.serializers import BatchDownloadFileSerializer, DirDownloadSerializer, FileSerializer
from backend.core.storages.views import StorageViewSet
from backend.db_package.constants import INIT_DB_PKG_SETTINGS
from backend.db_services.mysql.sql_import.constants import BKREPO_SQLSERVER_DATA_EXPORT_PATH
from backend.exceptions import PermissionDeniedError
from backend.flow.consts import MONGODB_DATA_EXPORT_PATH
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.iam_app.handlers.drf_perm.storage import StoragePermission
from backend.ticket.builders.mongodb.base import MONGODB_JS_FILE_PREFIX
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket


@pytest.fixture(autouse=True)
def package_settings():
    with patch("backend.iam_app.handlers.drf_perm.storage.SystemSettings.get_setting_value") as settings:
        settings.return_value = INIT_DB_PKG_SETTINGS
        yield settings


def test_new_paths_use_third_segment_without_ticket_lookup():
    paths = [
        f"{BKREPO_SQLSERVER_DATA_EXPORT_PATH.format(biz=13)}/a.zip",
        f"{MONGODB_DATA_EXPORT_PATH.format(biz=14)}/b.tar.gz",
        MONGODB_JS_FILE_PREFIX.format(biz=15, uid=31, cluster_name="test"),
        "mongodb/script_result/16/",
    ]
    request = SimpleNamespace(method="POST", data={"file_path_list": paths})
    view = StorageViewSet(request=request, serializer_class=BatchDownloadFileSerializer)
    permission = StoragePermission()
    assert set(permission.instance_id_getter(request, view)) == {13, 14, 15, 16}
    assert permission.actions == [ActionEnum.DB_MANAGE]
    assert permission.resource_meta == ResourceEnum.BUSINESS


@pytest.mark.django_db
def test_mixed_paths_only_look_up_legacy_script_results(django_assert_num_queries):
    ticket = Ticket.objects.create(bk_biz_id=42, ticket_type=TicketType.MONGODB_EXEC_SCRIPT_APPLY)
    paths = [
        "data_export/11/a.zip",
        "/staging/mongodb-data-export/12/b.tar.gz",
        "sqlserver/data_export/13/a.zip",
        "mongodb/data_export/14/b.tar.gz",
        "mongodb/script_result/15/31.test",
        f"mongodb/script_result/{ticket.pk}.first",
        f"mongodb/script_result/{ticket.pk}.second",
    ]
    request = SimpleNamespace(method="POST", data={"file_path_list": paths})
    view = StorageViewSet(request=request, serializer_class=BatchDownloadFileSerializer)
    with django_assert_num_queries(2):
        assert set(StoragePermission().instance_id_getter(request, view)) == {11, 12, 13, 14, 15, 42}

    paths.append(f"mongodb/script_result/{ticket.pk + 1}.missing")
    with pytest.raises(PermissionDeniedError):
        StoragePermission().instance_id_getter(request, view)


@pytest.mark.parametrize(
    "path",
    ["mysql/sqlfile", "mysql/sqlfile/bad", "data_export/bad/a.zip", "redis/keyfiles/2/..", "staging/staging/1/a"],
)
def test_invalid_path_rejects_whole_batch(path):
    request = SimpleNamespace(method="POST", data={"file_path_list": ["redis/keyfiles/1", path]})
    view = StorageViewSet(request=request, serializer_class=DirDownloadSerializer)
    with pytest.raises(PermissionDeniedError):
        StoragePermission().instance_id_getter(request, view)


def test_package_path():
    request = SimpleNamespace(method="GET", query_params={"file_path": "/staging/mysql/mysql/8.0/a.tar.gz"})
    view = StorageViewSet(request=request, serializer_class=FileSerializer)
    permission = StoragePermission()
    assert permission.instance_id_getter(request, view) == ["mysql"]
    assert permission.actions == [ActionEnum.PACKAGE_VIEW]
    request.query_params["file_path"] = "mysql/mysql/../a.tar.gz"
    with pytest.raises(PermissionDeniedError):
        permission.instance_id_getter(request, view)


def test_custom_package_paths_use_configured_db_type(package_settings):
    package_settings.return_value = {"mysql": [{"value": "custom"}]}
    paths = ["mysql/custom/DBM/1.0/a.zip", "staging/mysql/custom/DBM/uid/b.zip"]
    request = SimpleNamespace(method="POST", data={"file_path_list": paths})
    view = StorageViewSet(request=request, serializer_class=BatchDownloadFileSerializer)
    permission = view.get_default_permission_class()[0]
    assert permission is not view.get_default_permission_class()[0]
    assert permission.instance_id_getter(request, view) == ["mysql"]
    assert permission.actions == [ActionEnum.PACKAGE_VIEW]
    package_settings.assert_called_once()


@pytest.mark.parametrize("path", ["redis/custom/DBM/1/a.zip", "unknown/mysql/1/a.zip", "mysql/custom/1/a.zip"])
def test_invalid_package_path(path, package_settings):
    package_settings.return_value = {"mysql": [{"value": "custom"}]}
    request = SimpleNamespace(method="GET", query_params={"file_path": path})
    view = StorageViewSet(request=request, serializer_class=FileSerializer)
    with pytest.raises(PermissionDeniedError):
        StoragePermission().instance_id_getter(request, view)
