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
from unittest.mock import MagicMock, patch

import pytest
from rest_framework.exceptions import PermissionDenied

from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.serializers import (
    ListStorageSourceClustersSerializer,
)
from backend.db_services.kubernetes.victoriametrics.victoriametricsselect.views import (
    VictoriaMetricsSelectResourceViewSet,
)
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.iam_app.handlers.drf_perm.base import DBManagePermission, ResourceActionPermission
from backend.ticket.constants import TicketType
from backend.ticket.serializers import TicketDetailsSerializer
from backend.ticket.views import TicketViewSet


@pytest.mark.parametrize("params", [{}, {"exclude_bound_of": 42}])
def test_storage_source_permissions(params):
    view = VictoriaMetricsSelectResourceViewSet(detail=False, serializer_class=ListStorageSourceClustersSerializer)
    view.action = "list_storage_source_clusters"
    with patch.object(view, "params_validate", return_value=params):
        business, *extra = view._get_custom_permissions()
    assert isinstance(business, DBManagePermission)
    if params:
        (permission,) = extra
        assert permission.actions == [ActionEnum.K8S_VICTORIAMETRICS_VIEW]
        assert permission.resource_meta == ResourceEnum.K8S_VICTORIAMETRICS
        assert permission.get_instance_ids(None, view) == [42]
    else:
        assert not extra


@pytest.mark.parametrize(
    "ticket_type",
    [TicketType.K8S_VICTORIAMETRICS_SELECT_APPLY, TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE],
)
@pytest.mark.parametrize("batch", [False, True])
def test_storage_ticket_permissions(ticket_type, batch):
    request = MagicMock(data={"ticket_type": ticket_type, "bk_biz_id": 10})
    view = TicketViewSet()
    context = {"request": request, "view": view}
    if batch:
        context.update(ticket_type=ticket_type, bk_biz_id=10)
        request.data = {"tickets": []}
    serializer = TicketDetailsSerializer(context=context)
    with patch.object(ResourceActionPermission, "has_permission", autospec=True, return_value=False) as check:
        with pytest.raises(PermissionDenied):
            serializer.validate({"storage_cluster_ids": [11, 12]})
    permission, checked_request, checked_view = check.call_args.args
    assert checked_request is request and checked_view is view
    assert permission.actions == [ActionEnum.K8S_VICTORIAMETRICS_VIEW]
    assert permission.resource_meta == ResourceEnum.K8S_VICTORIAMETRICS
    assert permission.get_instance_ids(request, view) == [11, 12]
