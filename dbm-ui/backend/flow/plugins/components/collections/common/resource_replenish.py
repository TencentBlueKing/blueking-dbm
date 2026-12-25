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

from collections import Counter

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.activity import StaticIntervalGenerator

from backend.components.dbresource.client import DBResourceApi
from backend.components.hcm.client import HCMApi
from backend.components.hcm.constants import SUBZONE_ALL
from backend.db_meta.models import Spec
from backend.db_services.cmdb.biz import get_hcm_apply_resource_biz
from backend.db_services.dbresource.handlers import ResourceHandler
from backend.db_services.ipchooser.query.resource import ResourceQueryHelper
from backend.flow.plugins.components.collections.common.base_service import BaseService
from backend.flow.utils.base.flow_output import FlowOutputHandler
from backend.ticket.models import Flow, Ticket


def _get_candidate_device_classes(spec, kwargs):
    """获取本次补货的候选机型：指定机型时仅在指定范围内（去重保序、不截断），否则沿用规格机型列表"""
    specified = list(dict.fromkeys(kwargs.get("device_class") or []))
    return specified or list(spec.device_class or [])


def _build_disk_params(spec, kwargs):
    """构造海磊申请磁盘参数：指定了容量的挂载点用指定值，未指定的挂载点沿用规格 min"""
    capacity_map = {item["mount_point"]: item["size"] for item in (kwargs.get("disk_capacities") or [])}
    disks = []
    for storage in spec.storage_spec or []:
        disk_size = capacity_map.get(storage.get("mount_point"), storage.get("min"))
        if disk_size:
            disks.append({"disk_type": storage["type"], "disk_size": disk_size})
    return disks


class HCMResourceReplenishService(BaseService):
    """
    海磊申请补货原子节点，具体流程：
    1. 先查询有容量的机型，一个都没有就返回错误
    2. execute要么新建单，要么就修改需求单重试，从0开始遍历。
    3. schedule发现没货，总是修改需求单重试，从execute获得的index开始遍历
    """

    __need_schedule__ = True
    interval = StaticIntervalGenerator(10)
    # 候选机型数量，先固定为10
    CANDIDATE_DEVICE_NUM = 10

    def __get_ticket_flow(self, global_data):
        try:
            ticket = Ticket.objects.get(id=global_data["uid"])
            flow = ticket.flows.get(flow_obj_id=self.runtime_attrs["root_pipeline_id"])
            return ticket, flow
        except (Ticket.DoesNotExist, Flow.DoesNotExist):
            raise Exception(_("关联单据/flow不存在，推测此流程已结束/已废弃，建议终止任务"))

    def __do_create_apply(self, bk_biz_id, ticket, spec, kwargs, apply_count, device_index):
        device_types = _get_candidate_device_classes(spec, kwargs)
        disk = _build_disk_params(spec, kwargs)
        device_index = self.__find_candidate_device(spec, kwargs, device_index)
        try:
            apply_id = HCMApi.create_apply(
                bk_biz_id=bk_biz_id,
                ticket_id=ticket.id,
                username=ticket.creator,
                city=kwargs["city"],
                subzone=kwargs["subzone"],
                os_name=kwargs["os_name"],
                device_types=device_types,
                disk=disk,
                count=apply_count,
                device_index=device_index,
            )
            return apply_id, device_index
        except Exception as e:
            self.log_error(_("创建申请单错误: {}, 尝试下一个机型申请({} {})").format(e, kwargs["city"], device_types[device_index]))
            return self.__do_create_apply(bk_biz_id, ticket, spec, kwargs, apply_count, device_index + 1)

    def __do_modify_apply(self, suborder_id, bk_biz_id, ticket, spec, kwargs, apply_count, device_index):
        device_types = _get_candidate_device_classes(spec, kwargs)
        disk = _build_disk_params(spec, kwargs)
        device_index = self.__find_candidate_device(spec, kwargs, device_index)
        try:
            HCMApi.modify_apply(
                suborder_id=suborder_id,
                bk_biz_id=bk_biz_id,
                ticket_id=ticket.id,
                username=ticket.creator,
                subzone=kwargs["subzone"],
                city=kwargs["city"],
                os_name=kwargs["os_name"],
                device_types=device_types,
                disk=disk,
                count=apply_count,
                device_index=device_index,
            )
            return device_index
        except Exception as e:
            self.log_error(_("修改申请单错误: {}, 尝试下一个机型申请({} {})").format(e, kwargs["city"], device_types[device_index]))
            return self.__do_modify_apply(suborder_id, bk_biz_id, ticket, spec, kwargs, apply_count, device_index + 1)

    def __find_candidate_device(self, spec, kwargs, candidate_index):
        candidates = _get_candidate_device_classes(spec, kwargs)
        # 指定机型时不再套用 CANDIDATE_DEVICE_NUM 上限；未指定时保持原有候选数量限制
        limit = len(candidates) if kwargs.get("device_class") else min(len(candidates), self.CANDIDATE_DEVICE_NUM)
        # subzone=SUBZONE_ALL（可用区全部+分 Campus（Camplus）生产）：跨园区调度，跳过单园区容量预检，
        # 直接把资源分配交给海磊提单接口，失败时走既有换机型重试流程。
        # 与普通园区一致，候选机型同样不超过 CANDIDATE_DEVICE_NUM，避免机型偏离过远
        if kwargs["subzone"] == SUBZONE_ALL:
            if candidate_index >= limit:
                raise Exception(_("在所有候选机型中，都没有库存容量，请稍后重试"))
            return candidate_index
        for index in range(candidate_index, limit):
            capacity = HCMApi.get_cvm_device_capacity(candidates[index], kwargs["subzone"])
            if capacity > 0:
                return index

        raise Exception(_("在所有候选机型中，都没有库存容量，请稍后重试"))

    def _execute(self, data, parent_data):
        global_data = data.get_one_of_inputs("global_data")
        kwargs = data.get_one_of_inputs("kwargs")
        bk_biz_id = get_hcm_apply_resource_biz()

        # 获取当前单据信息和申请补货信息
        ticket, flow = self.__get_ticket_flow(global_data)
        count = kwargs["count"]
        spec = Spec.objects.get(spec_id=kwargs["spec_id"])

        # 修正补货数量，排除已经申请的机器
        apply_count = count - len(flow.output_data[0]["values"]) if flow.output_data else count
        data.outputs.apply_count = apply_count

        if not apply_count:
            self.log_info(_("补货数量已满足，忽略此次申请"))
            return True

        if not spec.device_class:
            self.log_error(_("该规格{}不存在机型，无法进行资源补货").format(spec.spec_name))
            return False

        # 第一次申请发起新的申请单，如果已有申请单且仍为失败暂停状态，则修改申请单重试。
        device_index = 0
        apply_id, suborder_id = flow.context.get("apply_id"), flow.context.get("suborder_id")
        if suborder_id:
            # 旧申请单已非失败暂停(可能已 DONE/终止)，不能继续修改申请，改为重新发起申请
            apply_ticket = HCMApi.get_apply_status(params={"order_id": apply_id}, use_admin=True)["info"][0]
            if apply_ticket["stage"] != "SUSPEND":
                self.log_info(_("单据{}状态为{}，非失败暂停状态，重新发起申请").format(apply_id, apply_ticket["stage"]))
                suborder_id = None

        if not suborder_id:
            apply_id, device_index = self.__do_create_apply(bk_biz_id, ticket, spec, kwargs, apply_count, device_index)
        else:
            device_index = self.__do_modify_apply(
                suborder_id, bk_biz_id, ticket, spec, kwargs, apply_count, device_index
            )

        self.log_info(_("海磊资源单发起成功，单号: {}").format(apply_id))
        data.outputs.apply_id = apply_id
        data.outputs.device_index = device_index
        return True

    def _schedule(self, data, parent_data, callback_data=None):
        global_data = data.get_one_of_inputs("global_data")
        kwargs = data.get_one_of_inputs("kwargs")
        apply_id = data.get_one_of_outputs("apply_id")
        apply_count = data.get_one_of_outputs("apply_count")
        device_index = data.get_one_of_outputs("device_index")
        ticket, flow = self.__get_ticket_flow(global_data)
        bk_biz_id = get_hcm_apply_resource_biz()
        spec = Spec.objects.get(spec_id=kwargs["spec_id"])

        if not apply_count:
            self.finish_schedule()
            return True

        # 查询单据执行阶段
        # "UNCOMMIT": 未提交, "AUDIT": 审核中, "RUNNING": 生产中, "SUSPEND": 失败暂停, "TERMINATE": 终止, "DONE": 已完成
        # 单据终止-退出; 单据进行中-继续轮询
        apply_ticket = HCMApi.get_apply_status(params={"order_id": apply_id}, use_admin=True)["info"][0]
        if apply_ticket["stage"] == "TERMINATE":
            self.log_error(_("备货异常：{}，流程退出").format(apply_id))
            return False
        elif apply_ticket["stage"] not in ["DONE", "SUSPEND"]:
            self.log_info(_("资源申请中，单号: {}, 状态: {}").format(apply_id, apply_ticket["stage"]))
            return True

        # 更新flow上下文，存海磊单据信息
        suborder_id = apply_ticket["suborder_id"]
        flow.update_context(suborder_id=suborder_id, apply_id=apply_id)

        # 已经申请到资源，获取申请资源详情给到资源导入
        apply_detail = HCMApi.get_apply_device(
            params={"order_id": apply_id, "suborder_id": suborder_id}, use_admin=True
        )["info"]

        # 当前机型没有申请到任何资源，则更换机型进行再次申请
        if not apply_detail:
            data.outputs.device_index = self.__do_modify_apply(
                suborder_id, bk_biz_id, ticket, spec, kwargs, apply_count, device_index + 1
            )
            return True

        # 格式化申请的主机信息
        host_ips = [host["ip"] for host in apply_detail]
        tree_node = {"bk_biz_id": bk_biz_id, "bk_inst_id": "", "bk_obj_id": ""}
        conditions = [{"field": "bk_host_innerip", "operator": "in", "value": host_ips}]
        resp = ResourceQueryHelper.query_cc_hosts(tree_node, conditions, page_size=len(host_ips), bk_cloud_id=0)
        hosts = ResourceHandler.standardized_resource_host(resp["info"])

        # 申请到的机器和cc查询机器数量不一致，可能录入有延迟，推迟到下个周期查询
        if len(host_ips) != len(hosts):
            self.log_info(_("申请到的机器数量与CC查询到的机器数量不一致，推迟到下个周期查询"))
            return True

        # 校验主机是否与申请机型参数一致(暂时仅打印日志提示)，以实际申请的机型为准（重试可能已切换机型）
        current_device_index = device_index or 0
        candidate_devices = _get_candidate_device_classes(spec, kwargs)
        expected_device_class = (
            candidate_devices[current_device_index] if current_device_index < len(candidate_devices) else ""
        )
        for host in hosts:
            if host["device_class"] != expected_device_class:
                self.log_error(_("主机{}机型与申请机型{}不一致").format(host["device_class"], expected_device_class))

        # 指定了机型/磁盘容量时，仅符合指定条件的主机才计入交付；两项都不填时保持原流程不变
        specified_devices = kwargs.get("device_class") or []
        disk_capacities = kwargs.get("disk_capacities") or []
        if specified_devices or disk_capacities:
            cvm_detail = {}
            if disk_capacities:
                cvm_detail = DBResourceApi.resource_cvm_detail({"ips": host_ips}) or {}
            required_sizes = Counter(capacity["size"] for capacity in disk_capacities)
            qualified_hosts, filtered_hosts = [], []
            for host in hosts:
                reason = None
                if specified_devices and host["device_class"] not in specified_devices:
                    reason = _("机型{}不在指定机型{}内").format(host["device_class"], specified_devices)
                elif disk_capacities:
                    # CVM 详情的数据盘无挂载点信息，按交付标称容量(DiskSize)集合比对指定容量
                    disk_sizes = Counter(
                        int(disk.get("DiskSize") or 0)
                        for disk in (cvm_detail.get(host["ip"]) or {}).get("datadiskList") or []
                    )
                    if any(disk_sizes[size] < count for size, count in required_sizes.items()):
                        reason = _("交付标称容量{}与指定容量{}不一致").format(dict(disk_sizes), dict(required_sizes))
                if reason:
                    self.log_error(_("主机{}不符合指定条件，不计入交付：{}").format(host["ip"], reason))
                    filtered_hosts.append({"ip": host["ip"], "bk_host_id": host["bk_host_id"], "reason": reason})
                else:
                    qualified_hosts.append(host)
            if filtered_hosts:
                # 被过滤主机清单记录在flow.details，不参与output_data数量统计，重试清空context也不丢失
                filtered_host_map = {item["bk_host_id"]: item for item in flow.details.get("filtered_hosts") or []}
                filtered_host_map.update({item["bk_host_id"]: item for item in filtered_hosts})
                flow.update_details(filtered_hosts=list(filtered_host_map.values()))
            if not qualified_hosts:
                self.log_error(
                    _("申请单{}交付的{}台主机均不符合指定条件，未入池主机: {}").format(
                        apply_id, len(hosts), [item["ip"] for item in filtered_hosts]
                    )
                )
                return False
            hosts = qualified_hosts

        # 写入单据摘要和上下文信息，要排除已经申请的机器
        from backend.flow.engine.bamboo.scene.common.machine_os_init import ResourceReplenishOutputSerializer

        exist_hosts = flow.output_data[0]["values"] if flow.output_data else []
        exist_host_ids = [host["bk_host_id"] for host in exist_hosts]
        hosts = [host for host in hosts if host["bk_host_id"] not in exist_host_ids]

        root_id = self.runtime_attrs["root_pipeline_id"]
        FlowOutputHandler(ResourceReplenishOutputSerializer).insert_data(root_id, hosts)

        data.outputs.trans_data = {"hosts": hosts}
        self.log_info(_("成功申请到的机器信息：{}").format(hosts))

        self.finish_schedule()
        return True


class HCMResourceReplenishComponent(Component):
    name = _("海磊-主机资源补货")
    code = "RESOURCE_HCM_REPLENISH"
    bound_service = HCMResourceReplenishService
