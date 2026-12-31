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

import copy
from collections import Counter
from contextlib import contextmanager

import yaml
from django.utils.translation import gettext as _

from backend.components import KubernetesApi
from backend.db_meta.models import Cluster
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import (
    POD_PAGE_SIZE,
    cluster_params,
)
from backend.flow.utils.k8s_db.consts import SCHEDULE_INTERVAL_SECONDS, SCHEDULE_MAX_RETRIES
from backend.flow.utils.k8s_db.vm.consts import COMPONENT_VMSELECT, STORAGE_ADDON_TYPE
from backend.ticket.constants import TicketType
from backend.utils.redis import RedisConn

WAIT_TIMEOUT = SCHEDULE_INTERVAL_SECONDS * SCHEDULE_MAX_RETRIES


@contextmanager
def storage_lock(cluster_id, owner, uid=None):
    """来源变更和扩容刷新共用查询集群锁；提交标记跨滚动发布阶段保留。"""
    with RedisConn.lock(f"vmselect:storage:{cluster_id}", timeout=WAIT_TIMEOUT, blocking_timeout=1):
        key = f"vmselect:patch:{cluster_id}"
        current = RedisConn.get(key)
        if current and current != str(owner):
            raise ValueError(_("该查询集群有其他单据正在更新存储来源"))
        Cluster.handle_exclusive_operations(
            cluster_ids=[cluster_id],
            ticket_type=TicketType.K8S_VICTORIAMETRICS_SELECT_MODIFY_STORAGE.value,
            exclude_ticket_ids=[uid] if uid else [],
        )
        yield key


def submit_config(context, username, key, owner):
    """调用方持有 storage_lock；PATCH 没有 OpsRequest，提交不确定时只能先回读。"""
    live = get_config(context, username)
    if live == context.target_config:
        return
    if (
        live != context.original_config
        or not vmselect_ready(context, username, live)
        or get_config(context, username) != live
    ):
        raise ValueError(_("vmselect 配置或实例状态已变化，停止覆盖"))
    if not RedisConn.set(key, owner, nx=True, ex=WAIT_TIMEOUT):
        raise ValueError(_("配置已提交但尚未生效，请核对 DBS 发布状态后重试"))
    patch_config(context, username)


def get_config(context, username):
    params = {**cluster_params(context, username), "componentName": COMPONENT_VMSELECT}
    component = KubernetesApi.component_config(params, use_admin=True) or {}
    config = component.get("config")
    if any(component.get(key) != params[key] for key in ("clusterName", "namespace", "componentName")):
        raise ValueError(_("vmselect 组件身份不符"))
    if not isinstance(config, dict) or not isinstance(config.get("storageNode"), str):
        raise ValueError(_("vmselect EXTRA_ARGS 或 storageNode 缺失，禁止覆盖"))
    return config


def patch_config(context, username):
    # DataAPI 会把 retry_times 写回句柄，单独复制以免影响其他单据。PATCH 会整体重建 EXTRA_ARGS。
    patch = copy.copy(KubernetesApi.patch_component_config)
    patch(
        {
            **cluster_params(context, username),
            "async_to_dbm": False,
            "storageAddonType": STORAGE_ADDON_TYPE,
            "componentList": [{"componentName": COMPONENT_VMSELECT, "config": context.target_config}],
        },
        use_admin=True,
        retry_times=1,
    )


def _pod_ready(params, pod_name, config):
    detail = KubernetesApi.pod_detail({**params, "podName": pod_name}, use_admin=True) or {}
    pod = yaml.safe_load(detail.get("manifest") or "") or {}
    meta = pod.get("metadata") or {}
    labels = meta.get("labels") or {}
    if (
        pod.get("kind") != "Pod"
        or meta.get("name") != pod_name
        or meta.get("namespace") != params["namespace"]
        or labels.get("app.kubernetes.io/instance") != params["clusterName"]
        or labels.get("apps.kubeblocks.io/component-name") != COMPONENT_VMSELECT
    ):
        raise ValueError(_("vmselect Pod {} 身份校验失败").format(pod_name))
    if meta.get("deletionTimestamp") or not any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in (pod.get("status") or {}).get("conditions", [])
    ):
        return False
    # DBS 只解析首个 Pod，且 map 会丢失重复参数。逐个核对运行实例，无法无损回写时禁止变更。
    args = [
        env.get("value", "")
        for container in (pod.get("spec") or {}).get("containers", [])
        if container["name"] == COMPONENT_VMSELECT
        for env in container.get("env", [])
        if env["name"] == "EXTRA_ARGS"
    ]
    return len(args) == 1 and Counter(args[0].split()) == Counter(f"--{k}={v}" for k, v in config.items())


def vmselect_ready(context, username, config):
    params = cluster_params(context, username)
    detail = KubernetesApi.cluster_describe(params, use_admin=True) or {}
    phase = (detail.get("status") or {}).get("phase")
    if phase in ("Failed", "Abnormal", "Stopped"):
        raise ValueError(_("VM 查询集群状态异常 {}").format(phase))
    if phase != "Running":
        return False
    components = [
        item
        for item in (detail.get("spec") or {}).get("componentList", [])
        if item.get("componentName") == COMPONENT_VMSELECT
    ]
    replicas = components[0].get("replicas") if len(components) == 1 else None
    if type(replicas) is not int or not 0 < replicas <= 1000:
        raise ValueError(_("查询集群必须包含唯一且副本数有效的 vmselect 组件"))
    names = set()
    for page in range(1, (replicas + POD_PAGE_SIZE - 1) // POD_PAGE_SIZE + 1):
        pods = (
            KubernetesApi.component_pods(
                {**params, "componentName": COMPONENT_VMSELECT, "page": page, "limit": POD_PAGE_SIZE}, use_admin=True
            )
            or {}
        )
        if pods.get("count") != replicas:
            return False
        for row in pods.get("result") or []:
            name = row.get("podName")
            if not name or name in names or not _pod_ready(params, name, config):
                return False
            names.add(name)
    return len(names) == replicas
