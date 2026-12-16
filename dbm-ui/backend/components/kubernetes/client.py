# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""

from django.utils.translation import gettext_lazy as _

from ..base import BaseApi
from ..domains import KUBERNETES_APIGW_DOMAIN


class _KubernetesApi(BaseApi):
    MODULE = _("k8s 服务")
    BASE = KUBERNETES_APIGW_DOMAIN

    def __init__(self):
        self.cluster_detail = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/cluster/dbm/{cluster_id}/",
            description=_("获取集群详情"),
        )
        self.batch_cluster_detail = self.generate_data_api(
            method="POST",
            url="/v4/dbs/metadata/cluster/dbm/batch",
            description=_("批量获取集群元数据"),
        )
        self.list_vm_cluster_bindings = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/vm_cluster_binding",
            description=_("查询 VM 集群绑定关系"),
        )
        self.create_vm_cluster_binding = self.generate_data_api(
            method="POST",
            url="/v4/dbs/metadata/vm_cluster_binding",
            description=_("创建 VM 集群绑定关系"),
            max_retry_times=1,
        )
        self.unbind_vm_cluster = self.generate_data_api(
            method="POST",
            url="/v4/dbs/metadata/vm_cluster_binding/unbind",
            description=_("解除 VM 集群绑定关系"),
            max_retry_times=1,
        )
        self.bcs_regions = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/k8s_cluster_config/regions",
            description=_("获取BCS集群信息"),
        )
        self.addon_versions = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/addon/versions",
            description=_("获取存储版本信息"),
        )
        self.addon_spec_plan = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/addon_spec_plan",
            description=_("查询集群部署套餐"),
        )
        self.component_pods = self.generate_data_api(
            method="GET",
            url="/v4/dbs/component/pods",
            description=_("获取组件实例列表"),
        )
        self.cluster_services = self.generate_data_api(
            method="GET",
            url="/v4/dbs/cluster/services",
            description=_("获取集群连接信息"),
        )
        self.pod_detail = self.generate_data_api(
            method="GET",
            url="/v4/dbs/k8s_cluster/pod",
            description=_("获取组件实例详情"),
        )
        self.cluster_describe = self.generate_data_api(
            method="POST",
            url="/v4/dbs/cluster/describe",
            description=_("获取集群信息"),
        )
        self.cluster_operation_log = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/cluster_operation_log",
            description=_("获取集群操作日志"),
        )
        self.restart_component = self.generate_data_api(
            method="POST",
            url="/v4/dbs/opsRequest/restart",
            description=_("重启组件"),
        )
        self.hscaling_component = self.generate_data_api(
            method="POST",
            url="/v4/dbs/opsRequest/hscaling",
            description=_("组件水平扩缩容"),
        )
        self.vscaling_component = self.generate_data_api(
            method="POST",
            url="/v4/dbs/opsRequest/vscaling",
            description=_("组件垂直扩容--升降配"),
        )
        self.vexpansion_component = self.generate_data_api(
            method="POST",
            url="/v4/dbs/opsRequest/vexpansion",
            description=_("组件磁盘扩容"),
        )
        self.delete_component = self.generate_data_api(
            method="POST",
            url="/v4/dbs/k8s_cluster/pod/delete",
            description=_("组件实例删除"),
        )
        self.component_config = self.generate_data_api(
            method="GET",
            url="/v4/dbs/dataweb/cluster/config",
            description=_("获取组件配置"),
        )
        self.patch_component_config = self.generate_data_api(
            method="PATCH",
            url="/v4/dbs/dataweb/cluster/config",
            description=_("修改组件配置"),
        )
        self.pod_log = self.generate_data_api(
            method="GET",
            url="/v4/dbs/k8s_cluster/pod/logs",
            description=_("获取组件日志"),
        )
        self.create_cluster = self.generate_data_api(
            method="POST",
            url="/v4/dbs/cluster/create",
            description=_("创建集群"),
        )
        self.apply_clb = self.generate_data_api(
            method="POST",
            url="/v4/dbs/clb",
            description=_("创建集群clb"),
        )
        self.get_clb = self.generate_data_api(
            method="POST",
            url="/v4/dbs/clb/search",
            description=_("获取集群clb"),
        )
        self.expose_ports = self.generate_data_api(
            method="POST",
            url="/v4/dbs/opsRequest/expose",
            description=_("暴露端口"),
        )
        self.expose_instance = self.generate_data_api(
            method="POST",
            url="/v4/dbs/opsRequest/expose/instance",
            description=_("vmstorage实例级CLB启停"),
        )
        self.get_regions = self.generate_data_api(
            method="GET",
            url="/v4/dbs/metadata/k8s_cluster_config/regions",
            description=_("获取区域列表"),
        )
        self.write_back_cluster_id = self.generate_data_api(
            method="PATCH",
            url="/v4/dbs/metadata/cluster",
            description=_("回写集群ID"),
        )
        self.partial_update_cluster = self.generate_data_api(
            method="POST",
            url="/v4/dbs/cluster/partial_update",
            description=_("部分更新集群"),
        )
        self.disable_cluster = self.generate_data_api(
            method="POST", url="/v4/dbs/opsRequest/stop", description=_("禁用集群")
        )
        self.enable_cluster = self.generate_data_api(
            method="POST", url="/v4/dbs/opsRequest/start", description=_("启用集群")
        )
        self.restart_cluster = self.generate_data_api(
            method="POST", url="/v4/dbs/opsRequest/restart", description=_("重启集群")
        )
        self.delete_cluster = self.generate_data_api(
            method="POST", url="/v4/dbs/cluster/delete", description=_("删除集群")
        )
        self.update_log_ticket_id = self.generate_data_api(
            method="PUT", url="/v4/dbs/metadata/cluster_operation_log", description=_("修改dbs log单据ID")
        )
        self.add_operation_log = self.generate_data_api(
            method="POST", url="/v4/dbs/metadata/cluster_operation_log", description=_("添加操作日志")
        )
        self.update_cluster_meta = self.generate_data_api(
            method="PATCH",
            url="/v4/dbs/metadata/cluster",
            description=_("更新集群元数据（别名/描述/标签）"),
        )

    def _single_ops_request_api(self, action, description):
        """每次构造独立句柄，避免修改共享 DataAPI 的重试次数和调用状态。"""
        return self.generate_data_api(
            method="POST", url=f"/v4/dbs/opsRequest/{action}", description=description, max_retry_times=1
        )

    @property
    def hscaling_component_once(self):
        return self._single_ops_request_api("hscaling", _("单次提交 vmstorage 水平扩容"))

    @property
    def expose_instance_once(self):
        return self._single_ops_request_api("expose/instance", _("单次提交 vmstorage 实例暴露"))

    @property
    def ops_request_status(self):
        return self._single_ops_request_api("status", _("查询 OpsRequest 状态"))

    @property
    def ops_request_describe(self):
        return self._single_ops_request_api("describe", _("查询 OpsRequest 详情"))


KubernetesApi = _KubernetesApi()
