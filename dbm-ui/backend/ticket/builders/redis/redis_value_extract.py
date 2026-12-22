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

import json
import logging
import os

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend.configuration.constants import DBType
from backend.core.storages.storage import get_storage
from backend.db_meta.enums import ClusterType, InstanceRole
from backend.db_meta.models import Cluster
from backend.exec_host.allocator import ExecHostAllocator
from backend.flow.engine.controller.redis import RedisController
from backend.ticket import builders
from backend.ticket.builders import TicketFlowBuilder
from backend.ticket.builders.redis.base import (
    KEY_FILE_PREFIX,
    RedisKeyBaseDetailSerializer,
    RedisTicketFlowBuilderPatchMixin,
)
from backend.ticket.constants import TicketFlowStatus, TicketType

logger = logging.getLogger("root")

VALUE_EXTRACT_KEY_COUNT_FILE = "key_count.json"

MEMORY_CLUSTER_TYPES = [
    ClusterType.TendisTwemproxyRedisInstance.value,
    ClusterType.TendisPredixyRedisCluster.value,
    ClusterType.TendisRedisInstance.value,
]


def result_files(files):
    """结果目录中排除 Key 数量 sidecar，避免计入大小和文件列表。"""
    return [item for item in files if item.get("name") != VALUE_EXTRACT_KEY_COUNT_FILE]


def read_key_count_sidecar(storage, path, files):
    """读取提取阶段写入的 key_count.json。文件不存在时返回 None。"""
    if not any(item.get("name") == VALUE_EXTRACT_KEY_COUNT_FILE for item in files):
        return None
    sidecar_path = os.path.join(path, VALUE_EXTRACT_KEY_COUNT_FILE)
    try:
        with storage.open(sidecar_path) as fp:
            payload = json.loads(fp.read())
    except Exception:
        logger.exception("read value extract key_count sidecar failed path=%s", sidecar_path)
        return None
    count = payload.get("key_count") if isinstance(payload, dict) else None
    if isinstance(count, int) and count >= 0:
        return count
    return None


def resolve_rule_key_count(ticket, rule, storage, path, files):
    """优先用单据 details 中已落库的 key_count；缺失时读 sidecar。历史记录返回 None。"""
    if ticket.ticket_type != TicketType.REDIS_VALUES_EXTRACT:
        return None
    for item in ticket.details.get("rules") or []:
        if item.get("cluster_id") == rule.get("cluster_id") and "key_count" in item:
            count = item.get("key_count")
            if isinstance(count, int) and count >= 0:
                return count
            return None
    return read_key_count_sidecar(storage, path, files)


def persist_value_extract_key_counts(ticket):
    """流程成功后把 sidecar 中的 Key 数量写入 ticket.details.rules。制品库异常不影响单据流转。"""
    try:
        storage = get_storage()
        changed = False
        for rule in ticket.details.get("rules") or []:
            try:
                biz_domain_name = f'{ticket.id}.{rule["domain"]}'
                path = os.path.join(KEY_FILE_PREFIX.format(biz=ticket.bk_biz_id), biz_domain_name)
                _, files = storage.listdir(path)
                count = read_key_count_sidecar(storage, path, files)
                if count is None:
                    continue
                if rule.get("key_count") != count:
                    rule["key_count"] = count
                    changed = True
            except Exception:
                logger.exception(
                    "persist value extract key_count failed ticket_id=%s domain=%s",
                    ticket.id,
                    rule.get("domain"),
                )
        if changed:
            ticket.save(update_fields=["details"])
    except Exception:
        logger.exception("persist value extract key_counts failed ticket_id=%s", getattr(ticket, "id", None))


class RedisValueExtractDetailSerializer(RedisKeyBaseDetailSerializer):
    def validate(self, attrs):
        attrs = super().validate(attrs)
        for rule in attrs.get("rules") or []:
            cluster_id = rule.get("cluster_id")
            try:
                cluster = Cluster.objects.get(pk=cluster_id)
            except Cluster.DoesNotExist:
                raise serializers.ValidationError(_("集群{}不存在.").format(cluster_id))
            if cluster.cluster_type not in MEMORY_CLUSTER_TYPES:
                raise serializers.ValidationError(_("仅支持内存版 Redis 提取 Value"))
            slaves = rule.get("slaves") or []
            if slaves:
                slave_addrs = {
                    f"{ins.machine.ip}:{ins.port}"
                    for ins in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_SLAVE)
                }
                for addr in slaves:
                    if addr not in slave_addrs:
                        raise serializers.ValidationError(_("实例 {} 不是 Slave").format(addr))
            if not (rule.get("white_regex") or rule.get("black_regex") or rule.get("keys")):
                raise serializers.ValidationError(_("请填写精确 Key、包含正则或排除正则"))
        return attrs


class RedisValueExtractFlowParamBuilder(builders.FlowParamBuilder):
    controller = RedisController.redis_value_extract

    def format_ticket_data(self):
        for rule in self.ticket_data["rules"]:
            biz_domain_name = f'{self.ticket.id}.{rule["domain"]}'
            rule["path"] = f"{KEY_FILE_PREFIX.format(biz=self.ticket_data['bk_biz_id'])}/{biz_domain_name}"
            keys = rule.get("keys") or []
            if isinstance(keys, str):
                rule["keys"] = [line.strip() for line in keys.splitlines() if line.strip()]

    def post_callback(self):
        flow = self.ticket.current_flow()
        if flow:
            ExecHostAllocator.release_by_root_id(flow.flow_obj_id)
        if flow and flow.status == TicketFlowStatus.SUCCEEDED.value:
            try:
                persist_value_extract_key_counts(self.ticket)
            except Exception:
                logger.exception("persist value extract key_counts failed ticket_id=%s", self.ticket.id)


@builders.BuilderFactory.register(TicketType.REDIS_VALUES_EXTRACT)
class RedisValueExtractFlowBuilder(RedisTicketFlowBuilderPatchMixin, TicketFlowBuilder):
    group = DBType.Redis.value
    cluster_types = MEMORY_CLUSTER_TYPES
    serializer = RedisValueExtractDetailSerializer
    inner_flow_builder = RedisValueExtractFlowParamBuilder
    inner_flow_name = _("提取 Value")
    default_need_itsm = False
