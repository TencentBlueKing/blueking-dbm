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

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import AffinityEnum
from backend.db_meta.models import Cluster
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.apply_protocol import RANDOM_REGION
from backend.db_services.redis.rollback.constants import ROLLBACK_CLUSTER_TYPES
from backend.db_services.redis.rollback.exceptions import RollbackPlanError
from backend.flow.engine.bamboo.scene.redis.redis_rollback.plan import RollbackPlan
from backend.flow.engine.bamboo.scene.redis.redis_rollback.planner import RollbackPlanner
from backend.flow.engine.controller.redis import RedisController
from backend.ticket import builders
from backend.ticket.builders.common.base import BaseOperateResourceParamBuilder
from backend.ticket.builders.common.field import DBTimezoneField
from backend.ticket.builders.redis.base import (
    BaseRedisTicketFlowBuilder,
    ClusterValidateMixin,
    RedisBaseOperateDetailSerializer,
)
from backend.ticket.constants import TicketType


class RedisRollbackDetailSerializer(RedisBaseOperateDetailSerializer):
    class InfoSerializer(ClusterValidateMixin, serializers.Serializer):
        cluster_id = serializers.IntegerField(help_text=_("集群ID"), required=True)
        resource_spec = serializers.JSONField(help_text=_("资源规格"), required=True)
        backup_identify = serializers.CharField(help_text=_("备份批次"), required=True)
        shard_values = serializers.ListField(
            help_text=_("勾选的分片（该批次当时的 shard_value），为空表示该批次全部分片"),
            child=serializers.CharField(),
            required=False,
            allow_empty=True,
        )
        recovery_time_point = DBTimezoneField(
            help_text=_("回档目标时刻，支持 binlog 的集群在所选全备基础上回放到该时刻；Cache 集群忽略"),
            required=False,
            allow_blank=True,
            default="",
        )
        allow_binlog_nonconsecutive = serializers.BooleanField(
            help_text=_("允许 binlog 序号不连续（接受缺失这段写入）"), required=False, default=False
        )
        max_concurrency = serializers.IntegerField(
            help_text=_("临时压低单机各阶段并发，0 为按主机硬件自动"), required=False, default=0, min_value=0
        )

        def validate(self, attr):
            attr = super().validate(attr)
            cluster = Cluster.objects.get(id=attr.get("cluster_id"))
            if cluster.cluster_type not in ROLLBACK_CLUSTER_TYPES:
                raise serializers.ValidationError(
                    _("集群{} 类型{} 暂不支持，请改用 REDIS_DATA_STRUCTURE 单据").format(cluster.immute_domain, cluster.cluster_type)
                )

            # Host count constraints are evaluated by planner.build(pack=True).
            try:
                plan = RollbackPlanner(cluster, attr).build(pack=True)
            except RollbackPlanError as exc:
                raise serializers.ValidationError(getattr(exc, "message", str(exc)))
            # Undeclared on purpose: callers cannot supply them, and the return value becomes ticket details.
            attr["locked_rounds"] = plan.locked_rounds
            attr["plan_id"] = plan.save()
            return attr

    infos = serializers.ListField(help_text=_("批量操作参数列表"), child=InfoSerializer())
    skip_mannual_confirm = serializers.BooleanField(help_text=_("跳过人工确认"), default=False)
    ip_source = serializers.ChoiceField(
        help_text=_("主机来源"), choices=IpSource.get_choices(), default=IpSource.RESOURCE_POOL
    )


class RedisRollbackParamBuilder(builders.FlowParamBuilder):
    controller = RedisController.redis_rollback

    def format_ticket_data(self):
        super().format_ticket_data()


class RedisRollbackResourceParamBuilder(BaseOperateResourceParamBuilder):
    def format(self):
        # Load plans first so resource apply succeeds even if the source cluster was deleted after submission.
        plans_by_id = {
            info["plan_id"]: RollbackPlan.load(info["plan_id"])
            for info in self.ticket_data["infos"]
            if info.get("plan_id")
        }
        fallback_cluster_ids = [
            info["cluster_id"]
            for info in self.ticket_data["infos"]
            if not info.get("plan_id") or not plans_by_id[info["plan_id"]].bk_cloud_region
        ]
        id__cluster = (
            {cluster.id: cluster for cluster in Cluster.objects.filter(id__in=fallback_cluster_ids)}
            if fallback_cluster_ids
            else {}
        )
        for info in self.ticket_data["infos"]:
            plan = plans_by_id.get(info.get("plan_id"))
            if plan is not None:
                bk_cloud_region = plan.bk_cloud_region
                if not bk_cloud_region and info["cluster_id"] in id__cluster:
                    bk_cloud_region = id__cluster[info["cluster_id"]].bk_cloud_region
                bk_cloud_id = plan.bk_cloud_id
            else:
                cluster = id__cluster[info["cluster_id"]]
                bk_cloud_region = cluster.bk_cloud_region
                bk_cloud_id = cluster.bk_cloud_id

            region = (bk_cloud_region or "").strip()
            location_spec = {"bk_cloud_region": region} if region and region != RANDOM_REGION else None
            info["resource_spec"]["redis"].update(affinity=AffinityEnum.NONE.value, location_spec=location_spec)
            info.update(bk_cloud_id=bk_cloud_id, bk_biz_id=self.ticket.bk_biz_id)

    def post_callback(self):
        super().post_callback()


@builders.BuilderFactory.register(TicketType.REDIS_ROLLBACK, is_apply=True)
class RedisRollbackFlowBuilder(BaseRedisTicketFlowBuilder):
    serializer = RedisRollbackDetailSerializer
    inner_flow_builder = RedisRollbackParamBuilder  # type: ignore
    inner_flow_name = _("Redis 备份恢复")  # type: ignore
    resource_batch_apply_builder = RedisRollbackResourceParamBuilder  # type: ignore

    def patch_ticket_detail(self):
        plan_ids = [info["plan_id"] for info in self.ticket.details["infos"] if info.get("plan_id")]
        RollbackPlan.bind_ticket(plan_ids, self.ticket.id)
        super().patch_ticket_detail()
