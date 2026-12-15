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

from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.utils.translation import gettext_lazy as _

from backend.db_meta.enums.spec import SpecClusterType, SpecMachineType
from backend.db_services.dbresource.handlers import (
    MongoDBShardSpecFilter,
    RedisClusterSpecFilter,
    TenDBClusterSpecFilter,
    TendisCacheSpecFilter,
    TendisPlusSpecFilter,
    TendisSSDSpecFilter,
)

SWAGGER_TAG = _("资源池")

RESOURCE_IMPORT_TASK_FIELD = "{user}_resource_import_task_field"
RESOURCE_IMPORT_EXPIRE_TIME = 7 * 24 * 60 * 60


# 集群对应的规格筛选类
SPEC_FILTER_FACTORY = {
    SpecClusterType.TenDBCluster: {SpecMachineType.BACKEND: TenDBClusterSpecFilter},
    SpecClusterType.Redis: {
        SpecMachineType.TendisPredixyRedisCluster: RedisClusterSpecFilter,
        SpecMachineType.TendisPredixyTendisplusCluster: TendisPlusSpecFilter,
        SpecMachineType.TendisTwemproxyRedisInstance: TendisCacheSpecFilter,
        SpecMachineType.TwemproxyTendisSSDInstance: TendisSSDSpecFilter,
    },
    SpecClusterType.MongoDB: {SpecMachineType.MONGODB: MongoDBShardSpecFilter},
}

RESOURCE_UPDATE_REMARK = {
    "for_biz": _("所属业务"),
    "resource_type": _("所属DB"),
    "labels": _("资源标签"),
    "city": _("地域 "),
    "sub_zone": _("园区"),
    "rack_id": _("机架"),
    "device_class": _("机型"),
    "storage_device": _("数据盘"),
    "os_name": _("操作系统"),
}


class ResourceOperation(StrStructuredEnum):
    import_hosts = EnumField("imported", _("导入主机"))
    consume_hosts = EnumField("consumed", _("消费主机"))


class ResourceGroupByEnum(StrStructuredEnum):
    DEVICE_CLASS = EnumField("device_class", _("按照机型聚合"))
    SPEC = EnumField("spec", _("按规格聚合"))


class InventoryGroupByEnum(StrStructuredEnum):
    """库存结果表的分组维度，对应主机列表上的原字段。"""

    RESOURCE_TYPE = EnumField("resource_type", _("按所属DB类型"))
    CITY = EnumField("city", _("按地域"))
    SUB_ZONE = EnumField("sub_zone", _("按可用区"))
    DEVICE_CLASS = EnumField("device_class", _("按机型"))
