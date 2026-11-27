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
from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import PermissionDenied

from backend.iam_app.dataclass.actions import ActionEnum
from backend.iam_app.dataclass.resources import ResourceEnum
from backend.iam_app.handlers.drf_perm.base import BizDBTypeResourceActionPermission, MoreResourceActionPermission

pytestmark = pytest.mark.django_db

IAM_PERMISSION_PATH = "backend.iam_app.handlers.drf_perm.base.Permission"
IAM_SKIP_PATH = "backend.iam_app.handlers.drf_perm.base.env.BK_IAM_SKIP"
ADD_AUDIT_EVENT_PATH = "backend.iam_app.handlers.drf_perm.base.IAMPermission.add_audit_event"


def make_request():
    return Mock(user=Mock(is_superuser=False))


def patched_iam():
    return (
        patch(IAM_PERMISSION_PATH),
        patch(ADD_AUDIT_EVENT_PATH),
        patch(IAM_SKIP_PATH, False),
    )


class TestBizDBTypeResourceActionPermission:
    """业务+DB类型在 IAM 中是单个整体资源（V4 会合成），一次只校验一组，跨组请求直接拒绝"""

    def test_single_group_checked(self):
        permission = BizDBTypeResourceActionPermission(
            [ActionEnum.MONITOR_POLICY_MANAGE],
            instance_biz_getter=lambda request, view: [1],
            instance_dbtype_getter=lambda request, view: ["mysql"],
        )

        patch_permission, patch_audit, patch_skip = patched_iam()
        with patch_permission as iam, patch_audit, patch_skip:
            permission.has_permission(make_request(), Mock())

        iam.return_value.is_allowed.assert_called_once()
        [resources] = [iam.return_value.is_allowed.call_args.kwargs["resources"]]
        assert {(resource.type, resource.id) for resource in resources} == {
            (ResourceEnum.BUSINESS.id, "1"),
            (ResourceEnum.DBTYPE.id, "mysql"),
        }
        iam.return_value.batch_is_allowed.assert_not_called()

    @pytest.mark.parametrize(
        "biz_ids,db_types",
        [([1, 2], ["mysql"]), ([1], ["mysql", "redis"])],
    )
    def test_multi_group_rejected(self, biz_ids, db_types):
        """跨业务/跨组件只能靠伪造参数, 直接拒绝, 不能只校验其中一组"""
        permission = BizDBTypeResourceActionPermission(
            [ActionEnum.MONITOR_POLICY_MANAGE],
            instance_biz_getter=lambda request, view: biz_ids,
            instance_dbtype_getter=lambda request, view: db_types,
        )

        patch_permission, patch_audit, patch_skip = patched_iam()
        with patch_permission as iam, patch_audit, patch_skip:
            with pytest.raises(PermissionDenied):
                permission.has_permission(make_request(), Mock())

        iam.return_value.is_allowed.assert_not_called()
        iam.return_value.batch_is_allowed.assert_not_called()


class TestMoreResourceActionPermission:
    """其余多资源鉴权保持批量鉴权，不受逐组鉴权影响"""

    def test_multiple_groups_use_batch_auth(self):
        permission = MoreResourceActionPermission(
            [ActionEnum.MONITOR_POLICY_MANAGE],
            [ResourceEnum.DBTYPE],
            lambda request, view: [("mysql",), ("redis",)],
        )

        patch_permission, patch_audit, patch_skip = patched_iam()
        with patch_permission as iam, patch_audit, patch_skip:
            permission.has_permission(make_request(), Mock())

        iam.return_value.batch_is_allowed.assert_called_once()
        resources_list = iam.return_value.batch_is_allowed.call_args.kwargs["resources_list"]
        assert [len(resources) for resources in resources_list] == [1, 1]
        iam.return_value.is_allowed.assert_not_called()
