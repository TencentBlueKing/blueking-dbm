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

from django.utils.translation import gettext as _
from rest_framework.decorators import action
from rest_framework.response import Response

from backend import env
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.bk_web.viewsets import SystemViewSet
from backend.components import BKMonitorV3Api
from backend.configuration.models import DBAdministrator
from backend.db_monitor import serializers
from backend.db_monitor.alert_filters import alert_appid, alert_host_ip, pop_alert_conditions, quoted
from backend.db_monitor.constants import SWAGGER_TAG
from backend.db_monitor.models import MonitorPolicy
from backend.iam_app.dataclass import ActionEnum, ResourceEnum
from backend.iam_app.handlers.drf_perm.monitor import ListAlertEventPermission
from backend.iam_app.handlers.permission import Permission


class AlertView(SystemViewSet):
    action_permission_map = {("search",): [ListAlertEventPermission()], ("metric_list",): []}

    @common_swagger_auto_schema(
        operation_summary=_("告警事件列表"),
        request_body=serializers.ListAlertSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["POST"], serializer_class=serializers.ListAlertSerializer)
    @Permission.decorator_permission_field(
        id_field=alert_appid,
        data_field=lambda d: d["alerts"],
        actions=[ActionEnum.ALERT_SHIELD_MANAGE],
        resource_meta=ResourceEnum.BUSINESS,
    )
    def search(self, request):
        params = self.validated_data

        self_manage = params.pop("self_manage")
        self_assist = params.pop("self_assist")
        managed_biz_ids = None
        scopes = set()
        if self_manage or self_assist:
            username = request.user.username
            dbas = DBAdministrator.objects.filter(users__contains=username)
            scopes = {
                (dba.bk_biz_id, dba.db_type.upper())
                for dba in dbas
                if username in dba.users and (dba.users[0] == username) == self_manage
            }
            if not scopes:
                return Response({"alerts": [], "total": 0, "overview": {}, "aggs": []})
            managed_biz_ids = {biz_id for biz_id, _ in scopes}

        # 在覆盖监控业务 ID 前，将用户选择的业务转换为 appid 条件。
        conditions = pop_alert_conditions(params, managed_biz_ids)
        # 域名没有匹配的集群时直接返回空结果，避免省略域名条件后查出其他集群的告警。
        if conditions is None:
            return Response({"alerts": [], "total": 0, "overview": {}, "aggs": []})
        if scopes:
            # 保留业务与数据库类型的对应关系，避免扩大待办范围。
            pairs = [f'(tags.appid : "{biz_id}" AND labels: "DBM_{db_type}")' for biz_id, db_type in sorted(scopes)]
            conditions.append("(" + " OR ".join(pairs) + ")")

        # 保留监控默认的 overview 和 aggs，工作台角标和告警级别计数依赖这些统计。
        params.update(
            {
                "bk_biz_ids": [env.DBA_APP_BK_BIZ_ID],
                "start_time": self.validated_data.get("start_time").timestamp(),
                "end_time": self.validated_data.get("end_time").timestamp(),
                "page": int(self.validated_data.get("offset") / self.validated_data.get("limit") + 1),
                "page_size": self.validated_data.get("limit"),
            }
        )

        # 拼接集群类型查询条件
        cluster_type_conditions = []
        for db_type in params.pop("db_types", []):
            cluster_type_conditions.append(f'labels : {quoted("DBM_" + db_type.upper())}')

        if cluster_type_conditions:
            conditions.append(f'({" OR ".join(cluster_type_conditions)})')

        params["query_string"] = " AND ".join(conditions)
        # 监控默认按 status 优先排序，不同状态的告警时间会交错。
        # 未指定 ordering 时按产生时间倒序，同一时间再按状态、序号倒序。
        if not params.get("ordering"):
            params["ordering"] = ["-create_time", "status", "-seq_id"]
        data = BKMonitorV3Api.search_alert(params)
        strategy_ids = [alert["strategy_id"] for alert in data["alerts"] if alert.get("strategy_id")]
        monitor_policies = MonitorPolicy.objects.filter(monitor_policy_id__in=strategy_ids)
        strategy_info_map = {
            policy.monitor_policy_id: {
                "name": policy.name,
                "id": policy.id,
                "parent_id": policy.parent_id,
                "db_type": policy.db_type,
                "target_level": policy.target_level,
                "bk_biz_id": policy.bk_biz_id,
            }
            for policy in monitor_policies
        }
        # 对于维度不包含appid的，暂时标记，无法做到鉴权和屏蔽
        for alert in data["alerts"]:
            policy_info = strategy_info_map.get(alert.get("strategy_id", 0), {})
            # 这里只补齐展示字段，保留监控返回的整页记录和总数。
            alert.update(ip=alert_host_ip(alert), dbm_event=bool(alert_appid(alert)), dbm_policy=policy_info)

        return Response(data)

    @common_swagger_auto_schema(
        operation_summary=_("获取维度信息"),
        request_body=serializers.MetricListSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(detail=False, methods=["POST"], serializer_class=serializers.MetricListSerializer)
    def metric_list(self, request, *args, **kwargs):
        params = self.validated_data
        resp = BKMonitorV3Api.metric_list(params, use_admin=True)
        return Response(resp)
