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
import time
from dataclasses import dataclass
from typing import Optional

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import StaticIntervalGenerator

from backend.db_services.kubernetes.victoriametrics import storage
from backend.db_services.kubernetes.victoriametrics.victoriametricscluster.query import (
    VictoriaMetricsClusterListRetrieveResource,
)
from backend.exceptions import ApiError
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.plugins.components.collections.k8s_vm.prepare_k8s_vmstorage_scale_out import storage_summary
from backend.flow.utils.k8s_db.consts import SCHEDULE_INTERVAL_SECONDS
from backend.flow.utils.k8s_db.vm.k8s_vm_context_dataclass import K8sVmSelectStorageContext
from backend.flow.utils.k8s_db.vm.storage_binding import plan_storage_refresh
from backend.flow.utils.k8s_db.vm.vmselect_config import (
    WAIT_TIMEOUT,
    get_config,
    storage_lock,
    submit_config,
    vmselect_ready,
)
from backend.utils.redis import RedisConn

REFRESH_BATCH_SIZE = 5


@dataclass
class RefreshPlan:
    """子流程私有上下文；旧绑定已失效时不携带查询集群配置。"""

    storage_crd_id: int
    select_crd_id: int
    binding_id: int
    query: Optional[K8sVmSelectStorageContext] = None

    def is_current(self):
        return storage.list_bound_select_versions(self.storage_crd_id).get(self.select_crd_id) == self.binding_id


def _source(context, biz):
    summary = storage_summary(context, biz)
    cluster = VictoriaMetricsClusterListRetrieveResource.get_cluster(biz, context.cluster_id)
    if cluster.name != context.cluster_name or cluster.immute_domain != context.vm_domain:
        raise ValueError(_("扩容存储集群的名称或域名已变化"))
    return summary


class _RefreshService(BaseService):
    __need_schedule__ = True
    interval = StaticIntervalGenerator(SCHEDULE_INTERVAL_SECONDS)

    def _execute(self, data, parent_data):
        context = data.get_one_of_inputs("trans_data")
        if not isinstance(context, RefreshPlan):
            if not context.storage_crd_id:
                raise ValueError(_("缺少扩容存储集群的 DBS 主键"))
            if not (
                context.expose_verified and context.restart_vmselect_verified and context.restart_vminsert_verified
            ):
                raise ValueError(_("标准集群尚未完成重启及 Running 验收，禁止刷新关联查询集群"))
        state = data.get_one_of_inputs("kwargs")
        state["deadline"] = time.time() + WAIT_TIMEOUT
        data.inputs.kwargs = state
        data.outputs["trans_data"] = context
        return True

    def _schedule(self, data, parent_data, callback_data=None):
        state = data.get_one_of_inputs("kwargs")
        if time.time() >= state["deadline"]:
            raise ValueError(_("等待存储入口或查询集群发布超时，请核对 DBS 后仅重试当前节点"))
        try:
            if self._poll(data, state, data.get_one_of_inputs("global_data")):
                self.finish_schedule()
        except ApiError as error:
            self.log_warning(_("等待查询集群配置生效，读取 DBS 失败：{}").format(error))
        finally:
            data.inputs.kwargs = state
        return True

    def _submit(self, context, ticket, summary, plan):
        if summary.get("vmstorageReplicas") != context.target_replicas:
            self.log_info(_("等待 DBS 同步扩容后的 vmstorage 副本数"))
            return False
        target = storage.get_bound_select_cluster(ticket["bk_biz_id"], plan.select_crd_id, plan.binding_id)
        if target["k8s_cluster_name"] != context.k8s_cluster_name and summary.get("storageEntryEnabled") is not True:
            self.log_info(_("等待 DBS 同步跨 BCS 存储入口"))
            return False
        query = K8sVmSelectStorageContext(**{key: value for key, value in target.items() if key != "binding_id"})
        owner = self.runtime_attrs["root_pipeline_id"]
        with storage_lock(query.cluster_id, owner, ticket.get("uid")) as marker:
            config = get_config(query, ticket["created_by"])
            plan_storage_refresh(query, config, summary, context.vm_domain, context.target_replicas)
            detail = storage.get_query_cluster_detail(ticket["bk_biz_id"], query.cluster_id)
            if (
                detail["id"] != query.select_crd_id
                or detail["clusterName"] != query.cluster_name
                or detail["namespace"] != query.namespace
                or detail["k8sClusterConfig"]["clusterName"] != query.k8s_cluster_name
            ):
                raise ValueError(_("关联查询集群 {} 身份已变化").format(query.cluster_id))
            if not plan.is_current():
                self.log_info(_("查询集群 {} 已解绑或重绑，跳过旧绑定").format(query.cluster_id))
                return True
            if config != query.target_config and RedisConn.get(marker) != owner:
                try:
                    submit_config(query, ticket["created_by"], marker, owner)
                except Exception as error:  # pylint: disable=broad-except
                    if RedisConn.get(marker) != owner:
                        raise
                    self.log_warning(_("查询集群 {} 配置提交结果不确定，等待回读：{}").format(query.cluster_id, error))
            plan.query = query
        return True

    def _ready(self, plan, ticket):
        query = plan.query
        if not query or not plan.is_current():
            return True
        owner = self.runtime_attrs["root_pipeline_id"]
        with storage_lock(query.cluster_id, owner, ticket.get("uid")) as marker:
            live = get_config(query, ticket["created_by"])
            if live not in (query.original_config, query.target_config):
                raise ValueError(_("查询集群 {} 出现计划外配置，停止覆盖").format(query.cluster_id))
            if live != query.target_config or not vmselect_ready(query, ticket["created_by"], live):
                return False
            if RedisConn.get(marker) == owner:
                RedisConn.delete(marker)
            self.log_info(_("查询集群 {} 的 vmselect 存储节点已生效").format(query.cluster_id))
            return True


class UpdateBoundVmSelectService(_RefreshService):
    def _poll(self, data, state, ticket):
        context = data.get_one_of_inputs("trans_data")
        plan = RefreshPlan(context.storage_crd_id, state["select_crd_id"], state["binding_id"])
        if not plan.is_current():
            self.log_info(_("查询集群 DBS ID {} 已解绑或重绑，跳过旧绑定").format(plan.select_crd_id))
        elif not self._submit(context, ticket, _source(context, ticket["bk_biz_id"]), plan):
            return False
        data.outputs["trans_data"] = plan
        return True


class UpdateBoundVmSelectComponent(Component):
    name = __name__
    code = "update_bound_vmselect_storage"
    bound_service = UpdateBoundVmSelectService


class WaitBoundVmSelectService(_RefreshService):
    def _poll(self, data, state, ticket):
        return self._ready(data.get_one_of_inputs("trans_data"), ticket)


class WaitBoundVmSelectComponent(Component):
    name = __name__
    code = "wait_bound_vmselect_storage"
    bound_service = WaitBoundVmSelectService


class RefreshBoundVmSelectService(_RefreshService):
    """汇聚后只补偿新增或重绑的目标；快照不可用时按实时绑定全量刷新。"""

    def _execute(self, data, parent_data):
        super()._execute(data, parent_data)
        context = data.get_one_of_inputs("trans_data")
        context.select_refresh_verified = False
        state = data.get_one_of_inputs("kwargs")
        if state.get("snapshot") is None:
            self.log_warning(_("编排时未取得绑定快照，按运行时绑定全量刷新"))
        # 所有静态分支均不可跳过。汇聚后仍为同一版本的绑定已验收，不依赖子流程回写父上下文。
        state.update(verified=list(state.get("snapshot") or []), plans={})
        data.inputs.kwargs = state
        return True

    def _poll(self, data, state, ticket):
        context = data.get_one_of_inputs("trans_data")
        data.outputs["trans_data"] = context
        versions = storage.list_bound_select_versions(context.storage_crd_id)
        verified = dict(state["verified"])
        pending = [(key, version) for key, version in sorted(versions.items()) if verified.get(key) != version]
        if pending:
            # 固定当前批次，避免新增绑定挤占已提交但尚未验收的名额。
            active = [plan for plan in state["plans"].values() if versions.get(plan.select_crd_id) == plan.binding_id]
            if not active:
                active = [RefreshPlan(context.storage_crd_id, *item) for item in pending[:REFRESH_BATCH_SIZE]]
            state["plans"] = {str(plan.binding_id): plan for plan in active}
            summary = _source(context, ticket["bk_biz_id"])
            for plan in active:
                if plan.query is None and not self._submit(context, ticket, summary, plan):
                    continue
                if self._ready(plan, ticket):
                    state["verified"].append([plan.select_crd_id, plan.binding_id])
                    del state["plans"][str(plan.binding_id)]
            if state["plans"]:
                return False
            versions = storage.list_bound_select_versions(context.storage_crd_id)
            verified = dict(state["verified"])
            if any(verified.get(key) != version for key, version in versions.items()):
                state["deadline"] = time.time() + WAIT_TIMEOUT
                return False
        context.bound_select_clusters = [
            {"select_crd_id": key, "binding_id": version} for key, version in sorted(versions.items())
        ]
        context.select_refresh_verified = True
        self.log_info(_("关联查询集群存储节点验收完成，共 {} 个集群").format(len(versions)))
        return True


class RefreshBoundVmSelectComponent(Component):
    name = __name__
    code = "refresh_bound_vmselect_storage"
    bound_service = RefreshBoundVmSelectService
