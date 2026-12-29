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
import os

from django.conf import settings

DEFAULT_ORG_ID = 1
DEFAULT_ORG_NAME = "dbm"

DASHBOARD_JSON_PATH = os.path.join(settings.BASE_DIR, "backend/bk_dataview/dashboards/json")
DASHBOARD_APP_ID = "dbm"

# k8s 组件指标中用于定位集群的维度，代理层按这些维度鉴权
# bk_monitor_namespace 形如 {name}-{biz_name}-{biz_id}
K8S_NAMESPACE_KEY = "bk_monitor_namespace"
# 部分 k8s 指标用原生 namespace 标签，与 bk_monitor_namespace 同义，仅鉴权用、不作为 URL 参数
K8S_NS_KEY = "namespace"
# DBM K8S 集群名
K8S_INSTANCE_KEY = "app_kubernetes_io_instance"
# 平台自带 k8s 集群的字面标签（如 bkbase 监控平台的 monitor-op-* / query-gse），
# 与 app_kubernetes_io_instance 不同：值通过 SystemSettings 的 GRAFANA_K8S_CLUSTER_BIZ_MAP
# 映射配置解析归属业务后做业务鉴权，不参与 DBM Cluster 表定位
K8S_CLUSTER_KEY = "cluster"
# VM 面板把集群名填入 bk_monitor_name 标签（形如 {cluster}-servicemonitor），
# 映射解析时按其约定去掉后缀得到集群名
K8S_MONITOR_NAME_KEY = "bk_monitor_name"
PLATFORM_CLUSTER_MONITOR_NAME_SUFFIX = "-servicemonitor"
# BCS 集群 ID
K8S_BCS_CLUSTER_ID_KEY = "bcs_cluster_id"
K8S_AUTH_KEYS = (K8S_NAMESPACE_KEY, K8S_NS_KEY, K8S_INSTANCE_KEY, K8S_BCS_CLUSTER_ID_KEY)
