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

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import StaticIntervalGenerator

from backend.exceptions import ApiError
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.k8s_db.consts import SCHEDULE_INTERVAL_SECONDS
from backend.flow.utils.k8s_db.vm.storage_binding import plan_storage_change, query_context, sync_storage_bindings
from backend.flow.utils.k8s_db.vm.vmselect_config import (
    WAIT_TIMEOUT,
    get_config,
    storage_lock,
    submit_config,
    vmselect_ready,
)
from backend.utils.redis import RedisConn


def _storage_lock(ticket):
    return storage_lock(ticket["cluster_id"], ticket["uid"], ticket["uid"])


def _prepare(ticket, original_config=None):
    context = query_context(ticket)
    config = original_config or get_config(context, ticket["created_by"])
    plan_storage_change(ticket, context, config)
    return context


class PrepareVmSelectStorageService(BaseService):
    def _execute(self, data, parent_data):
        ticket = data.get_one_of_inputs("global_data")
        context = _prepare(ticket)
        if not vmselect_ready(context, ticket["created_by"], context.original_config):
            raise ValueError(_("vmselect 尚未就绪或各实例启动参数不一致，请检查集群"))
        before, target = context.original_bindings.keys(), context.target_bindings.keys()
        self.log_info(
            _("存储来源新增 {}，移除 {}，保留 {}").format(
                sorted(target - before), sorted(before - target), sorted(before & target)
            )
        )
        data.outputs["trans_data"] = context
        return True


class PrepareVmSelectStorageComponent(Component):
    name = __name__
    code = "prepare_vmselect_storage"
    bound_service = PrepareVmSelectStorageService


class ModifyVmSelectConfigService(BaseService):
    def _execute(self, data, parent_data):
        ticket = data.get_one_of_inputs("global_data")
        context = data.get_one_of_inputs("trans_data")
        username = ticket["created_by"]
        data.outputs["trans_data"] = context
        with _storage_lock(ticket) as key:
            if _prepare(ticket, context.original_config) != context:
                raise ValueError(_("VM 集群、绑定或存储地址已变化，停止覆盖"))
            submit_config(context, username, key, ticket["uid"])
        return True


class ModifyVmSelectConfigComponent(Component):
    name = __name__
    code = "modify_vmselect_config"
    bound_service = ModifyVmSelectConfigService


class WaitVmSelectConfigService(BaseService):
    __need_schedule__ = True
    interval = StaticIntervalGenerator(SCHEDULE_INTERVAL_SECONDS)

    def _execute(self, data, parent_data):
        kwargs = data.get_one_of_inputs("kwargs")
        kwargs["deadline"] = time.time() + WAIT_TIMEOUT
        data.inputs.kwargs = kwargs
        data.outputs["trans_data"] = data.get_one_of_inputs("trans_data")
        return True

    def _schedule(self, data, parent_data, callback_data=None):
        context = data.get_one_of_inputs("trans_data")
        username = data.get_one_of_inputs("global_data")["created_by"]
        data.outputs["trans_data"] = context
        if time.time() >= data.get_one_of_inputs("kwargs")["deadline"]:
            raise ValueError(_("等待 vmselect 配置及 Pod 就绪超时，请检查发布状态并重试等待节点"))
        try:
            live = get_config(context, username)
            if live not in (context.original_config, context.target_config):
                raise ValueError(_("vmselect 出现计划外配置，停止同步绑定"))
            if live == context.target_config and vmselect_ready(context, username, live):
                self.finish_schedule()
        except ApiError as error:
            self.log_warning(_("等待 vmselect 滚动更新，查询失败 {}").format(error))
        return True


class WaitVmSelectConfigComponent(Component):
    name = __name__
    code = "wait_vmselect_config"
    bound_service = WaitVmSelectConfigService


class SyncVmStorageBindingsService(BaseService):
    def _execute(self, data, parent_data):
        ticket = data.get_one_of_inputs("global_data")
        context = data.get_one_of_inputs("trans_data")
        username = ticket["created_by"]
        data.outputs["trans_data"] = context
        with _storage_lock(ticket) as key:
            if get_config(context, username) != context.target_config or not vmselect_ready(
                context, username, context.target_config
            ):
                raise ValueError(_("vmselect 目标配置未生效，停止同步绑定"))
            sync_storage_bindings(ticket, context)
            if get_config(context, username) != context.target_config:
                raise ValueError(_("同步绑定期间 vmselect 配置已变化，请核对"))
            RedisConn.delete(key)
        return True


class SyncVmStorageBindingsComponent(Component):
    name = __name__
    code = "sync_vm_storage_bindings"
    bound_service = SyncVmStorageBindingsService
