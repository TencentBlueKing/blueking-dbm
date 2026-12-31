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
import time
from concurrent.futures import ThreadPoolExecutor

import yaml
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import StaticIntervalGenerator

from backend.components import KubernetesApi
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.flow.engine.bamboo.engine import BambooEngine
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import (
    POD_PAGE_SIZE,
    cluster_params,
    storage_pod_names,
    storage_replicas,
)
from backend.flow.utils.k8s_db.consts import SCHEDULE_INTERVAL_SECONDS, SCHEDULE_MAX_RETRIES
from backend.flow.utils.k8s_db.vm.consts import (
    COMPONENT_VMINSERT,
    COMPONENT_VMSELECT,
    COMPONENT_VMSTORAGE,
    RESTART_TARGETS,
)

POD_CHECK_BATCH_SIZE = 50
POD_CHECK_WORKERS = 5


class InvalidVmOperation(ValueError):
    """操作身份或配置不符，不能继续等待或放行。"""


def validate_operation(detail, context, stage):
    metadata = detail.get("metadata") or {}
    spec = detail.get("spec") or {}
    if (
        metadata.get("opsRequestName") != getattr(context, f"{stage}_ops_request_name")
        or metadata.get("namespace") != context.namespace
        or spec.get("clusterName") != context.cluster_name
    ):
        raise InvalidVmOperation(_("OpsRequest 身份与目标集群不符"))
    if stage in RESTART_TARGETS:
        component = RESTART_TARGETS[stage]
        if spec.get("type") != "Restart" or spec.get("restart") != [{"componentName": component}]:
            raise InvalidVmOperation(_("OpsRequest 不是目标组件 {component} 的单组件重启").format(component=component))
        return
    if stage == "scale_out":
        scaling = spec.get("horizontalScaling") or []
        if (
            spec.get("type") != "HorizontalScaling"
            or len(scaling) != 1
            or scaling[0].get("componentName") != "vmstorage"
            or (scaling[0].get("scaleOut") or {}).get("replicaChanges") != context.replica_changes
            or scaling[0].get("scaleIn")
        ):
            raise InvalidVmOperation(_("扩容 OpsRequest 与冻结的 vmstorage 扩容参数不符"))
        return

    exposes = spec.get("expose") or []
    if (
        spec.get("type") != "Expose"
        or len(exposes) != 1
        or exposes[0].get("componentName") != "vmstorage"
        or exposes[0].get("switch") != "Enable"
    ):
        raise InvalidVmOperation(_("暴露 OpsRequest 未启用 vmstorage 实例服务"))
    services = exposes[0].get("services") or []
    expected = dict(zip(context.target_pod_names, context.target_ordinals))
    if len(expected) != context.target_replicas or len(services) != len(expected):
        raise InvalidVmOperation(_("暴露 OpsRequest 未覆盖全部目标实例"))
    seen = set()
    for service in services:
        selector = service.get("podSelector") or {}
        pod_name = selector.get("apps.kubeblocks.io/pod-name")
        if pod_name not in expected or pod_name in seen:
            raise InvalidVmOperation(_("暴露 OpsRequest 的 Pod 集合不符或重复"))
        seen.add(pod_name)
        ordinal = expected[pod_name]
        ports = service.get("ports") or []
        clb_id = VictoriaMetricsClusterListRetrieveResource.extract_load_balancer_id(service.get("annotations") or {})
        if (
            service.get("name") != f"clb-storage-{ordinal}"
            or service.get("serviceType") != "LoadBalancer"
            or selector.get("app.kubernetes.io/instance") != context.cluster_name
            or selector.get("apps.kubeblocks.io/component-name") != "vmstorage"
            or selector.get("app.kubernetes.io/managed-by") != "kubeblocks"
            or clb_id != context.clb_id
            or len(ports) != 1
            or ports[0].get("port") != 8000 + ordinal
            or ports[0].get("targetPort") != 8401
            or ports[0].get("protocol") != "TCP"
        ):
            raise InvalidVmOperation(_("实例 {pod_name} 的暴露配置与共享 CLB/端口规则不符").format(pod_name=pod_name))


def component_pod_names(context, username, component, replicas):
    if component == COMPONENT_VMSTORAGE:
        return storage_pod_names(context, username, replicas)

    params = {**cluster_params(context, username), "componentName": component, "limit": POD_PAGE_SIZE}
    names = []
    for page in range(1, (replicas + POD_PAGE_SIZE - 1) // POD_PAGE_SIZE + 1):
        pods = KubernetesApi.component_pods({**params, "page": page}, use_admin=True) or {}
        if pods.get("count") != replicas or not pods.get("result"):
            raise ValueError(_("{} Pod 数量与副本数不符或分页不完整").format(component))
        names.extend(row.get("podName") for row in pods["result"])
    expected = [f"{context.cluster_name}-{component}-{ordinal}" for ordinal in range(replicas)]
    if len(names) != replicas or set(names) != set(expected):
        raise ValueError(_("{} Pod 名称不连续、重复或不属于目标集群").format(component))
    return expected


def pod_is_ready(context, username, pod_name, component=COMPONENT_VMSTORAGE):
    # DataAPI 带可变调用状态，并发读取使用独立句柄。
    api = KubernetesApi.generate_data_api(
        method="GET", url="/v4/dbs/k8s_cluster/pod", description=_("检查 VM Pod 就绪"), max_retry_times=1
    )
    detail = api({**cluster_params(context, username), "podName": pod_name}, use_admin=True) or {}
    manifest = yaml.safe_load(detail.get("manifest") or "") or {}
    if not manifest:
        return False
    metadata = manifest.get("metadata") or {}
    labels = metadata.get("labels") or {}
    if (
        manifest.get("kind") != "Pod"
        or metadata.get("name") != pod_name
        or metadata.get("namespace") != context.namespace
        or labels.get("app.kubernetes.io/instance") != context.cluster_name
        or labels.get("apps.kubeblocks.io/component-name") != component
    ):
        raise InvalidVmOperation(_("Pod {pod_name} 的身份校验失败").format(pod_name=pod_name))
    if metadata.get("deletionTimestamp"):
        return False
    return any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in (manifest.get("status") or {}).get("conditions", [])
    )


class WaitK8sVmStorageOpsService(BaseService):
    __need_schedule__ = True
    interval = StaticIntervalGenerator(SCHEDULE_INTERVAL_SECONDS)

    @staticmethod
    def _save(data, state):
        kwargs = data.get_one_of_inputs("kwargs")
        kwargs["vm_ops_state"] = state
        data.inputs.kwargs = kwargs
        data.outputs["vm_ops_state"] = state
        data.outputs["trans_data"] = state["context"]
        data.outputs["stage"] = state["stage"]
        data.outputs["ops_request_name"] = state["ops_request_name"]

    def _execute(self, data, parent_data):
        kwargs = data.get_one_of_inputs("kwargs")
        stage = kwargs["stage"]
        if stage not in ("scale_out", "expose") and stage not in RESTART_TARGETS:
            raise InvalidVmOperation(_("未知的 VM 运维阶段"))
        context = data.get_one_of_inputs("trans_data")
        name = getattr(context, f"{stage}_ops_request_name")
        if not name:
            raise InvalidVmOperation(_("缺少 OpsRequest 标识，禁止通过重新提交恢复"))
        state = kwargs.get("vm_ops_state")
        runtime = self.runtime_attrs or {}
        if runtime.get("root_pipeline_id") and runtime.get("id"):
            result = BambooEngine(runtime["root_pipeline_id"]).get_node_output_data(runtime["id"])
            if not result.result:
                raise InvalidVmOperation(_("无法读取节点检查点，停止恢复以避免丢失完成依据"))
            state = (result.data or {}).get("vm_ops_state") or state
        if state and (state["ops_request_name"] != name or state["stage"] != stage):
            if stage not in RESTART_TARGETS or state["stage"] != stage:
                raise InvalidVmOperation(_("检查点与当前 OpsRequest 不一致"))
            state = None  # 组件已重新提交，不能沿用上一轮重启的检查点。
        state = (
            copy.deepcopy(state)
            if state
            else {
                "context": context,
                "stage": stage,
                "ops_request_name": name,
                "operation_verified": False,
            }
        )
        if stage == "restart_vminsert":
            # 仅复用 OpsRequest 成功检查点，重试时重新验收整套标准集群。
            state["context"].restart_vminsert_verified = False
        state["attempt"] = 0
        state["deadline"] = time.time() + SCHEDULE_INTERVAL_SECONDS * SCHEDULE_MAX_RETRIES
        self._save(data, state)
        return True

    def _schedule(self, data, parent_data, callback_data=None):
        state = data.get_one_of_inputs("kwargs")["vm_ops_state"]
        context, stage = state["context"], state["stage"]
        username = data.get_one_of_inputs("global_data")["created_by"]
        state["attempt"] += 1
        try:
            if state["attempt"] > SCHEDULE_MAX_RETRIES or time.time() >= state["deadline"]:
                raise InvalidVmOperation(_("等待超时；请核对已记录的 OpsRequest，禁止重新提交扩容"))
            succeeded_field = f"{stage}_succeeded"
            if not getattr(context, succeeded_field):
                params = {
                    "k8sClusterName": context.k8s_cluster_name,
                    "namespace": context.namespace,
                    "opsRequestName": state["ops_request_name"],
                    "bk_username": username,
                }
                if not state["operation_verified"]:
                    detail = KubernetesApi.ops_request_describe(params, use_admin=True) or {}
                    validate_operation(detail, context, stage)
                    state["operation_verified"] = True
                    status = detail.get("status") or {}
                else:
                    status = KubernetesApi.ops_request_status(params, use_admin=True) or {}
                phase = status.get("phase")
                state["phase"] = phase
                if phase in ("Failed", "Cancelled", "Aborted"):
                    raise InvalidVmOperation(_("OpsRequest 进入失败终态 {phase}").format(phase=phase))
                if phase == "Succeed":
                    setattr(context, succeeded_field, True)
                self.log_info(
                    f"cluster_id={context.cluster_id} stage={stage} "
                    f"OpsRequest={state['ops_request_name']} phase={phase}"
                )
                return True

            if stage == "scale_out":
                if not self._verify_pods(state, username):
                    return True
                criterion = "OpsRequest=Succeed; all vmstorage Pods Ready"
            elif stage == "expose":
                criterion = "OpsRequest=Succeed; expose spec covers all target Pods; CLB listeners not probed"
            elif stage == "restart_vminsert":
                if not self._verify_standard_cluster(state, username):
                    return True
                criterion = "OpsRequest=Succeed; cluster Running; all vmstorage/vmselect/vminsert Pods Ready"
            else:
                criterion = f"OpsRequest=Succeed; restart target={RESTART_TARGETS[stage]}"
            setattr(context, f"{stage}_verified", True)
            data.outputs["completion_criterion"] = criterion
            self.finish_schedule()
            return True
        except InvalidVmOperation as error:
            state["last_error"] = str(error)
            self.log_error(
                f"cluster_id={context.cluster_id} stage={stage} OpsRequest={state['ops_request_name']}: {error}"
            )
            self.finish_schedule()
            return False
        except Exception as error:  # pylint: disable=broad-except
            state["last_error"] = str(error)
            self.log_warning(
                _(
                    "stage={stage} OpsRequest={ops_request_name} 查询/验收未完成 ({attempt}): {error}。"
                    "操作对象若已被清理且无成功检查点，需人工核对"
                ).format(
                    stage=stage, ops_request_name=state["ops_request_name"], attempt=state["attempt"], error=error
                )
            )
            return True
        finally:
            self._save(data, state)

    def _verify_pods(self, state, username):
        context = state["context"]
        if storage_replicas(context, username) != context.target_replicas:
            raise InvalidVmOperation(_("扩容后副本数与目标不符，请检查并发运维"))
        names = self._ready_pod_names(state, username, COMPONENT_VMSTORAGE, context.target_replicas)
        if not names:
            return False
        context.target_pod_names = names
        context.target_ordinals = list(range(context.target_replicas))
        return True

    def _verify_standard_cluster(self, state, username):
        context = state["context"]
        detail = KubernetesApi.cluster_describe(cluster_params(context, username), use_admin=True) or {}
        phase = (detail.get("status") or {}).get("phase")
        if phase in ("Failed", "Abnormal", "Stopped"):
            raise InvalidVmOperation(_("VM 标准集群状态异常 {}").format(phase))
        if phase != "Running":
            self.log_info(_("标准集群 {} 当前状态 {}，等待 Running").format(context.cluster_id, phase))
            return False

        components = (detail.get("spec") or {}).get("componentList") or []
        expected = {}
        for component in (COMPONENT_VMSTORAGE, COMPONENT_VMSELECT, COMPONENT_VMINSERT):
            matches = [item for item in components if item.get("componentName") == component]
            replicas = matches[0].get("replicas") if len(matches) == 1 else None
            if type(replicas) is not int or not 0 < replicas <= 1000:
                raise InvalidVmOperation(_("标准集群必须包含唯一且副本数有效的 {} 组件").format(component))
            expected[component] = replicas
        if expected[COMPONENT_VMSTORAGE] != context.target_replicas:
            raise InvalidVmOperation(_("标准集群 vmstorage 副本数与扩容目标不符，请检查并发运维"))
        return all(self._ready_pod_names(state, username, name, count) for name, count in expected.items())

    def _ready_pod_names(self, state, username, component, replicas):
        context = state["context"]
        names = component_pod_names(context, username, component, replicas)
        ready_count = 0
        with ThreadPoolExecutor(max_workers=POD_CHECK_WORKERS) as pool:
            for offset in range(0, len(names), POD_CHECK_BATCH_SIZE):
                if time.time() >= state["deadline"]:
                    raise InvalidVmOperation(_("Pod 就绪检查超时，请重试查询节点"))
                end = offset + POD_CHECK_BATCH_SIZE
                batch = names[offset:end]
                results = list(pool.map(lambda name: pod_is_ready(context, username, name, component), batch))
                ready_count += sum(results)
                if not all(results):
                    self.log_info(
                        _("cluster_id={cluster_id} 当前批次仍有 {component} Pod 未就绪").format(
                            cluster_id=context.cluster_id, component=component
                        )
                    )
                    return []
        self.log_info(f"cluster_id={context.cluster_id} {component} Ready={ready_count}/{replicas}")
        if component_pod_names(context, username, component, replicas) != names:
            raise InvalidVmOperation(_("Pod 就绪检查期间实例集合发生变化"))
        return names


class WaitK8sVmStorageOpsComponent(Component):
    name = __name__
    code = "wait_k8s_vmstorage_ops"
    bound_service = WaitK8sVmStorageOpsService
