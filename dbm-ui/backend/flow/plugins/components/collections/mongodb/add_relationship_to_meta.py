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
import logging
from typing import List

from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import Service

from backend.db_meta.api.cluster.mongocluster import pkg_create_mongo_cluster
from backend.db_meta.api.cluster.mongorepset import pkg_create_mongoset
from backend.db_meta.enums.cluster_type import ClusterType
from backend.flow.plugins.components.collections.common.base_service import BaseService

logger = logging.getLogger("json")


class ExecAddRelationshipOperation(BaseService):
    """
    MongoDB 添加关系到 meta
    """

    def _execute(self, data, parent_data) -> bool:
        """
        执行创建名字服务功能的函数
        global_data 单据全局变量，格式字典
        kwargs 私有变量
        """

        kwargs = data.get_one_of_inputs("kwargs")
        progress_callback = self.log_info

        try:
            self.log_info(
                "start add mongodb relationship to meta, cluster_type={}, name={}".format(
                    kwargs.get("cluster_type"), kwargs.get("name")
                )
            )
            if kwargs["cluster_type"] == ClusterType.MongoReplicaSet.value:
                pkg_create_mongoset(
                    bk_biz_id=kwargs["bk_biz_id"],
                    name=kwargs["name"],
                    immute_domain=kwargs["immute_domain"],
                    alias=kwargs["alias"],
                    major_version=kwargs["major_version"],
                    storages=kwargs["storages"],
                    creator=kwargs["creator"],
                    bk_cloud_id=kwargs["bk_cloud_id"],
                    db_module_id=kwargs["db_module_id"],
                    region=kwargs["region"],
                    skip_machine=kwargs["skip_machine"],
                    spec_id=kwargs["spec_id"],
                    spec_config=kwargs["spec_config"],
                    disaster_tolerance_level=kwargs.get("disaster_tolerance_level", "NONE"),
                    zone_list=kwargs["zone_list"],
                    bk_cloud_region=kwargs.get("bk_cloud_region") or "",
                    cloud_zone_list=kwargs["cloud_zone_list"] if "cloud_zone_list" in kwargs else None,
                    progress_callback=progress_callback,
                )
            elif kwargs["cluster_type"] == ClusterType.MongoShardedCluster.value:
                pkg_create_mongo_cluster(
                    bk_biz_id=kwargs["bk_biz_id"],
                    name=kwargs["name"],
                    immute_domain=kwargs["immute_domain"],
                    alias=kwargs["alias"],
                    db_module_id=kwargs["db_module_id"],
                    major_version=kwargs["major_version"],
                    proxies=kwargs["proxies"],
                    configs=kwargs["configs"],
                    storages=kwargs["storages"],
                    creator=kwargs["creator"],
                    bk_cloud_id=kwargs["bk_cloud_id"],
                    region=kwargs["region"],
                    machine_specs=kwargs["machine_specs"],
                    disaster_tolerance_level=kwargs.get("disaster_tolerance_level", "NONE"),
                    zone_list=kwargs["zone_list"],
                    bk_cloud_region=kwargs.get("bk_cloud_region") or "",
                    cloud_zone_list=kwargs["cloud_zone_list"] if "cloud_zone_list" in kwargs else None,
                    progress_callback=progress_callback,
                )
            else:
                self.log_error("unsupported cluster_type:{}".format(kwargs.get("cluster_type")))
                return False
        except Exception as e:
            self.log_error("add relationship to meta fail, error:{}".format(str(e)))
            return False
        self.log_info("add mongodb relationship to meta successfully")
        return True

    def inputs_format(self) -> List:
        return [
            Service.InputItem(name="kwargs", key="kwargs", type="dict", required=True),
            Service.InputItem(name="global_data", key="global_data", type="dict", required=True),
        ]


class ExecAddRelationshipOperationComponent(Component):
    """
    ExecAddRelationshipOperation组件
    """

    name = __name__
    code = "add_relationship_to_meta_operation"
    bound_service = ExecAddRelationshipOperation
