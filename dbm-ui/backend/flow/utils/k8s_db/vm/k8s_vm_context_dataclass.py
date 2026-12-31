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
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass()
class K8sVmActKwargs:
    """
    定义k8s vm活动节点的私有变量dataclass类
    """

    bk_cloud_id: int
    set_trans_data_dataclass: str = None  # 加载到上下文的dataclass类的名称


@dataclass()
class K8sVmApplyContext:
    """
    定义k8s vm集群申请的上下文数据类
    """

    # 保存同一次解析得到的节点地址和 DBS 主键，确保 vmselect 配置与后续写入的绑定指向同一批来源。
    storage_sources: Optional[list] = None
    clb_id: Optional[str] = None
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    vpc_id: Optional[str] = None
    vm_domain: Optional[str] = None
    clb_detail: Optional[dict] = None
    cluster_id: Optional[int] = None
    namespace: Optional[str] = None
    k8s_cluster_name: Optional[str] = None
    cluster_name: Optional[str] = None


@dataclass()
class K8sVmStorageScaleOutContext(K8sVmApplyContext):
    """存量 VM 标准集群的 vmstorage 扩容上下文；提交标记不代表远端操作已成功。"""

    original_replicas: int = 0
    target_replicas: int = 0
    replica_changes: int = 0
    scale_out_ops_request_name: Optional[str] = None
    expose_ops_request_name: Optional[str] = None
    scale_out_submitted: bool = False
    expose_submitted: bool = False
    scale_out_succeeded: bool = False
    expose_succeeded: bool = False
    scale_out_verified: bool = False
    expose_verified: bool = False
    restart_vmselect_ops_request_name: Optional[str] = None
    restart_vmselect_succeeded: bool = False
    restart_vmselect_verified: bool = False
    restart_vminsert_ops_request_name: Optional[str] = None
    restart_vminsert_succeeded: bool = False
    restart_vminsert_verified: bool = False
    target_pod_names: list = field(default_factory=list)
    target_ordinals: list = field(default_factory=list)
    storage_crd_id: Optional[int] = None
    bound_select_clusters: list = field(default_factory=list)
    select_refresh_verified: bool = False


@dataclass()
class DnsKwargs:
    """
    定义dns管理的活动节点专属参数
    """

    bk_cloud_id: int  # 操作的云区域id
    dns_op_type: Optional[Any]  # 操作的域名方式
    domain_name: str = None  # 如果添加域名时,添加域名名称
    dns_op_exec_port: int = None  # 如果做添加或者更新域名管理，执行实例的port


@dataclass
class K8sVmSelectStorageContext:
    """冻结查询集群身份、原始关系和完整目标，重试时不重新解释单据。"""

    cluster_id: int = 0
    select_crd_id: int = 0
    k8s_cluster_name: str = ""
    namespace: str = ""
    cluster_name: str = ""
    original_bindings: dict = field(default_factory=dict)  # DBM ID -> (DBS 主键, 绑定时间)
    target_bindings: dict = field(default_factory=dict)  # DBM ID -> DBS 主键
    original_config: dict = field(default_factory=dict)
    target_config: dict = field(default_factory=dict)
