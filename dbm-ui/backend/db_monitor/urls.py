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
from rest_framework.routers import DefaultRouter

from backend.db_monitor.views.cluster_load_rule import MonitorClusterLoadRuleViewSet
from backend.db_monitor.views.collect import CollectViewSet
from backend.db_monitor.views.duty_rule import MonitorDutyRuleViewSet
from backend.db_monitor.views.event import AlertView
from backend.db_monitor.views.grafana import MonitorGrafanaViewSet
from backend.db_monitor.views.notice_group import MonitorNoticeGroupViewSet
from backend.db_monitor.views.policy import MonitorPolicyViewSet
from backend.db_monitor.views.shield import AlarmShieldView
from backend.db_monitor.views.subscribe import MonitorSubscribeViewSet

routers = DefaultRouter(trailing_slash=True)

routers.register(r"grafana", MonitorGrafanaViewSet, basename="grafana")
routers.register(r"policy", MonitorPolicyViewSet, basename="policy")
routers.register(r"notice_group", MonitorNoticeGroupViewSet, basename="notice_group")
routers.register(r"duty_rule", MonitorDutyRuleViewSet, basename="duty_rule")
routers.register(r"alarm_shield", AlarmShieldView, basename="alarm_shield")
routers.register(r"event", AlertView, basename="event")
routers.register(r"subscribe", MonitorSubscribeViewSet, basename="subscribe")
routers.register(r"collect", CollectViewSet, basename="collect")
routers.register(r"cluster_load_rule", MonitorClusterLoadRuleViewSet, basename="cluster_load_rule")


urlpatterns = routers.urls
