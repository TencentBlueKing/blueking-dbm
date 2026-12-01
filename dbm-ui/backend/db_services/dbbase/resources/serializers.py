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

from backend.db_meta.api.cluster_state.filters import collect_state_filters
from backend.db_meta.enums import (
    ClusterEntryRole,
    ClusterEntryType,
    ClusterStatus,
    ClusterType,
    InstanceStatus,
    MachineType,
    TenDBClusterSpiderRole,
)
from backend.db_meta.models.cluster import Cluster
from backend.flow.consts import SqlserverSyncMode


class ListResourceSLZ(serializers.Serializer):
    id = serializers.CharField(required=False)
    name = serializers.CharField(required=False)
    instance = serializers.CharField(required=False)
    domain = serializers.CharField(required=False)
    creator = serializers.CharField(required=False)
    major_version = serializers.CharField(required=False)
    region = serializers.CharField(required=False)
    city = serializers.CharField(required=False)
    disaster_tolerance_level = serializers.CharField(required=False)
    cluster_ids = serializers.CharField(help_text=_("集群ID(多个过滤以逗号分隔)"), required=False)
    exact_domain = serializers.CharField(help_text=_("精确域名查询"), required=False)
    status = serializers.CharField(required=False, help_text=_("状态"))
    db_module_id = serializers.CharField(required=False, help_text=_("所属DB模块"))
    bk_cloud_id = serializers.CharField(required=False, help_text=_("管控区域"))
    cluster_type = serializers.CharField(required=False, help_text=_("集群类型"))
    ordering = serializers.CharField(required=False, help_text=_("排序字段,非必填"))
    tag_ids = serializers.CharField(required=False, help_text=_("标签"))
    tag_keys = serializers.CharField(required=False, help_text=_("标签键"))
    create_at__gte = serializers.DateTimeField(required=False, help_text=_("创建时间"))
    create_at__lte = serializers.DateTimeField(required=False, help_text=_("创建时间"))

    def validate(self, attrs):
        # 集群状态过滤参数 state__{key}[__gte|__lte] 随字段声明动态变化，不逐个声明，统一透传给状态框架校验
        state_filters = collect_state_filters(self.initial_data)
        if state_filters:
            attrs["state_filters"] = state_filters
        return attrs


class ListKubernetesResourceSLZ(ListResourceSLZ):
    bk_username = serializers.CharField(required=False, help_text=_("蓝鲸用户"))


class ListMySQLResourceSLZ(ListResourceSLZ):
    master_domain = serializers.CharField(required=False)
    slave_domain = serializers.CharField(required=False)


class ListTendbClusterResourceSLZ(ListMySQLResourceSLZ):
    spider_slave_exist = serializers.BooleanField(required=False)


class ListRedisResourceSLZ(ListResourceSLZ):
    redis_cluster_type = serializers.CharField(help_text=_("集群架构"), required=False)


class ListSQLServerResourceSLZ(ListResourceSLZ):
    sys_mode = serializers.ChoiceField(help_text=_("模块类型"), choices=SqlserverSyncMode.get_choices(), required=False)


class ListMongoDBResourceSLZ(ListResourceSLZ):
    domains = serializers.CharField(help_text=_("批量域名查询(逗号分割)"), required=False)


class ClusterSLZ(serializers.ModelSerializer):
    cluster_name = serializers.CharField(source="name")
    cluster_alias = serializers.CharField(source="alias")

    class Meta:
        model = Cluster
        fields = ["id", "cluster_name", "cluster_type", "cluster_alias"]


class SearchResourceTreeSLZ(serializers.Serializer):
    cluster_type = serializers.ChoiceField(choices=ClusterType.get_choices())


class InstanceAddressSerializer(serializers.Serializer):
    instance = serializers.CharField(help_text=_("实例地址(ip:port)"), required=False)
    instance_address = serializers.CharField(help_text=_("实例地址(ip:port-兼容字段)"), required=False)
    ip = serializers.CharField(help_text=_("IP"), required=False)
    port = serializers.CharField(help_text=_("端口"), required=False)

    def to_internal_value(self, data):
        data["instance"] = data.get("instance") or data.get("instance_address", "")
        return super().to_internal_value(data)


class ListInstancesSerializer(InstanceAddressSerializer):
    domain = serializers.CharField(help_text=_("域名"), required=False)
    status = serializers.CharField(help_text=_("状态"), required=False)
    role = serializers.CharField(help_text=_("角色"), required=False)
    cluster_id = serializers.CharField(help_text=_("集群ID"), required=False)
    cluster_type = serializers.CharField(required=False, help_text=_("集群类型"))
    ip = serializers.CharField(required=False)
    id = serializers.CharField(required=False)
    bk_sub_zone = serializers.CharField(help_text=_("园区"), required=False)
    bk_cloud_zone = serializers.CharField(help_text=_("可用区"), required=False)
    bk_cloud_region = serializers.CharField(help_text=_("地域"), required=False)
    city = serializers.CharField(help_text=_("城市"), required=False)
    bk_os_name = serializers.CharField(help_text=_("操作系统"), required=False)
    cluster_name = serializers.CharField(help_text=_("集群名称"), required=False)
    create_at__gte = serializers.DateTimeField(required=False, help_text=_("创建时间"))
    create_at__lte = serializers.DateTimeField(required=False, help_text=_("创建时间"))
    region = serializers.CharField(help_text=_("区域"), required=False)
    name = serializers.CharField(help_text=_("名称"), required=False)
    version = serializers.CharField(help_text=_("版本"), required=False)
    extra = serializers.IntegerField(help_text=_("额外信息"), required=False)
    ordering = serializers.CharField(help_text=_("排序字段"), required=False)
    # spider额外参数
    spider_ctl = serializers.BooleanField(help_text=_("中控节点"), required=False)
    # 额外过滤角色参数
    role_exclude = serializers.CharField(help_text=_("需要过滤的角色"), required=False)
    mongodb_state = serializers.CharField(help_text=_("副本集状态"), required=False)
    shard = serializers.CharField(help_text=_("分片名"), required=False)
    # k8s集群相关参数
    k8s_cluster_name = serializers.CharField(help_text=_("k8s集群名称"), required=False)
    namespace = serializers.CharField(help_text=_("命名空间"), required=False)
    component_name = serializers.CharField(help_text=_("组件名称"), required=False)
    node = serializers.CharField(help_text=_("节点ip"), required=False)
    pod_name = serializers.CharField(help_text=_("pod名称"), required=False)


class SqlserverListInstanceSerializer(ListInstancesSerializer):
    db_module_id = serializers.CharField(required=False, help_text=_("所属DB模块"))


class MongoDBListInstancesSerializer(ListInstancesSerializer):
    exact_ip = serializers.CharField(help_text=_("精确IP查询"), required=False)


class RetrieveInstancesSerializer(InstanceAddressSerializer):
    """获取实例序列化器"""

    cluster_id = serializers.IntegerField(help_text=_("集群ID"), required=False)


class ListNodesSLZ(serializers.Serializer):
    role = serializers.CharField(help_text=_("角色"))
    keyword = serializers.CharField(help_text=_("关键字过滤"), required=False, allow_blank=True)


class ListMachineSLZ(serializers.Serializer):
    bk_host_id = serializers.IntegerField(help_text=_("主机ID"), required=False)
    ip = serializers.CharField(help_text=_("IP(多个IP过滤以逗号分隔)"), required=False)
    cluster_ids = serializers.CharField(help_text=_("集群ID(多个过滤以逗号分隔)"), required=False)
    cluster_status = serializers.ChoiceField(help_text=_("集群状态"), choices=ClusterStatus.get_choices(), required=False)
    cluster_type = serializers.CharField(help_text=_("集群类型"), required=False)
    bk_city_id = serializers.CharField(help_text=_("城市id"), required=False)
    bk_city_name = serializers.CharField(help_text=_("城市名(多个过滤以逗号分隔)"), required=False)
    machine_type = serializers.ChoiceField(help_text=_("机器类型"), choices=MachineType.get_choices(), required=False)
    bk_os_name = serializers.CharField(help_text=_("os名字"), required=False)
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"), required=False)
    bk_sub_zone_id = serializers.CharField(help_text=_("园区ID"), required=False)
    bk_sub_zone = serializers.CharField(help_text=_("园区名称"), required=False)
    bk_cloud_zone = serializers.CharField(help_text=_("可用区名称"), required=False)
    bk_cloud_region = serializers.CharField(help_text=_("地域"), required=False)
    city = serializers.CharField(help_text=_("城市"), required=False)
    bk_svr_device_cls_name = serializers.CharField(help_text=_("机型"), required=False)
    bk_agent_id = serializers.CharField(help_text=_("agent id"), required=False)
    instance_role = serializers.CharField(help_text=_("机器部署的实例角色(多个过滤以逗号分隔)"), required=False)
    instance_status = serializers.ChoiceField(
        help_text=_("集群状态"), choices=InstanceStatus.get_choices(), required=False
    )
    spec_id = serializers.CharField(help_text=_("规格ID(多个过滤以逗号分隔)"), required=False)
    spec_name = serializers.CharField(help_text=_("规格名称(多个过滤以逗号分隔)"), required=False)
    domain = serializers.CharField(help_text=_("集群域名(按集群域名模糊匹配, 支持多域名逗号分隔)"), required=False)
    creator = serializers.CharField(help_text=_("创建者"), required=False)


class ListRedisMachineResourceSLZ(ListMachineSLZ):
    add_role_count = serializers.BooleanField(required=False)


class ListTendbClusterMachineResourceSLZ(ListMachineSLZ):
    spider_role = serializers.ChoiceField(
        help_text=_("spider角色"), choices=TenDBClusterSpiderRole.get_choices(), required=False
    )


class ListClusterEntriesSLZ(serializers.Serializer):
    instance = serializers.CharField(required=False)
    domain = serializers.CharField(required=False)
    role = serializers.ChoiceField(required=False, choices=ClusterEntryRole.get_choices())
    cluster_entry_type = serializers.ChoiceField(required=False, choices=ClusterEntryType.get_choices())
    cluster_name = serializers.CharField(required=False)
