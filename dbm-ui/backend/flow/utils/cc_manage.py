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
import json
import logging
from collections import defaultdict
from typing import Any, Dict, List

from blueapps.core.celery.celery import app
from django.db import transaction
from django.db.models import Q

from backend import env
from backend.components import BKBaseApi, BKLogApi, BKMonitorV3Api, CCApi
from backend.configuration.constants import DBType
from backend.configuration.models import BizSettings, DBAdministrator
from backend.db_meta.enums import ClusterType, ClusterTypeMachineTypeDefine
from backend.db_meta.models import AppMonitorTopo, Cluster, ClusterMonitorTopo, Machine, ProxyInstance, StorageInstance
from backend.db_meta.models.cluster_monitor import (
    HOST_BKLOG_PLUGINS,
    INSTANCE_BKLOG_PLUGINS,
    INSTANCE_MONITOR_PLUGINS,
    SERVICE_INSTANCE_BKLOG_PLUGINS,
    get_monitor_set_name,
)
from backend.db_monitor.models import CollectInstance, MonitorPolicy
from backend.db_monitor.utils import create_bklog_collector
from backend.db_services.cmdb.biz import (
    get_or_create_cmdb_module_with_name,
    get_or_create_pending_module,
    get_or_create_set_with_name,
    get_resource_biz,
)
from backend.db_services.ipchooser.constants import IDLE_HOST_MODULE
from backend.db_services.ipchooser.query.resource import ResourceQueryHelper
from backend.dbm_init.constants import CC_HOST_DBM_ATTR
from backend.dbm_init.services import Services
from backend.exceptions import ApiError
from backend.flow.consts import OperateCollectorActionEnum
from backend.utils.redis import RedisConn

logger = logging.getLogger("flow")


class CcManage(object):
    """
    涉及到 bk-cmdb 的操作，都收敛到这个类中
    在这里通过 hosting_biz_id 来决定真实操作 cmdb 的业务
    """

    def __init__(self, bk_biz_id: int, cluster_type: str):
        # 业务
        self.bk_biz_id = bk_biz_id
        # 主机在 cmdb 上实际托管的业务（通常可能为 DBM 统一业务）
        self.hosting_biz_id = BizSettings.get_exact_hosting_biz(bk_biz_id, cluster_type)

    def get_or_create_set_module(
        self,
        db_type: str,
        cluster_type: str,
        bk_module_name: str,
        cluster_id: int = 0,
        instance_id: int = 0,
        creator: str = "",
    ):
        """创建监控拓扑相关模块"""
        # 是否同步采集项标志
        sync_collector_flag = False
        # 主机拓扑
        machine_topo = {}
        for machine_type in ClusterTypeMachineTypeDefine[cluster_type]:
            monitor_plugin = INSTANCE_MONITOR_PLUGINS[db_type][machine_type]
            app_monitor_topo = AppMonitorTopo.objects.filter(
                bk_biz_id=self.hosting_biz_id, db_type=db_type, machine_type=machine_type
            ).first()
            if app_monitor_topo is None:
                # 集群拓扑不存在则创建
                bk_set_name = get_monitor_set_name(db_type=db_type, monitor_plugin_name=monitor_plugin["name"])
                bk_set_id = get_or_create_set_with_name(self.hosting_biz_id, bk_set_name)
                app_monitor_topo, created = AppMonitorTopo.objects.update_or_create(
                    defaults={
                        "monitor_plugin_id": monitor_plugin["plugin_id"],
                        "bk_set_name": bk_set_name,
                        "monitor_plugin": monitor_plugin["name"],
                    },
                    bk_biz_id=self.hosting_biz_id,
                    machine_type=machine_type,
                    db_type=db_type,
                    bk_set_id=bk_set_id,
                )

                # 创建蓝鲸模块时，如果是独立托管的业务，需要更新采集，把新增的 集群/模块 同步给监控采集项/日志采集项
                if created and self.hosting_biz_id != env.DBA_APP_BK_BIZ_ID:
                    sync_collector_flag = True

            bk_set_id = app_monitor_topo.bk_set_id

            # cmdb get_or_create_module
            bk_module_id = get_or_create_cmdb_module_with_name(self.hosting_biz_id, bk_set_id, bk_module_name)

            # 保留一份集群监控拓扑数据
            topo, created = ClusterMonitorTopo.objects.get_or_create(
                defaults={
                    "creator": creator,
                    "cluster_id": cluster_id,
                    "instance_id": instance_id,
                },
                machine_type=machine_type,
                bk_biz_id=self.hosting_biz_id,
                bk_set_id=bk_set_id,
                bk_module_id=bk_module_id,
            )
            # 如果不是最新创建的，则保存最新的cluster_id
            if not created and topo.cluster_id != cluster_id:
                topo.cluster_id = cluster_id
                topo.save(update_fields=["cluster_id"])

            machine_topo[machine_type] = topo.bk_module_id

        # 同步采集项、监控策略
        if sync_collector_flag:
            try:
                create_bklog_collector(startswith=db_type)
                CollectInstance.sync_collect_strategy(db_type=db_type, force=True)
                MonitorPolicy.sync_plat_monitor_policy(db_type=db_type, force=True)
            except ApiError as e:
                logger.exception("{} sync_collector error: {}".format(db_type, e))

        logger.info("get_or_create_set_module machine_topo: {}".format(machine_topo))
        return machine_topo

    @staticmethod
    def get_biz_internal_module(bk_biz_id: int):
        """获取业务下的内置模块"""
        biz_internal_module = ResourceQueryHelper.get_biz_internal_module(bk_biz_id)
        module_type__module = {module["default"]: module for module in biz_internal_module["module"]}
        return module_type__module

    @staticmethod
    def batch_update_host(host_info_list: List[Dict[str, Any]], need_monitor: bool):
        """CC批量更新主机属性"""
        # 批量更新接口限制最多500条，这里取456条
        step_size = 456
        updated_hosts, failed_updates = [], []
        machine_count = len(host_info_list)
        for step in range(machine_count // step_size + 1):
            updates = []
            for machine in host_info_list[step * step_size : (step + 1) * step_size]:
                update_info = {
                    "properties": {
                        # 主机状态
                        env.CMDB_HOST_STATE_ATTR: (
                            env.CMDB_NEED_MONITOR_STATUS if need_monitor else env.CMDB_NO_MONITOR_STATUS
                        ),
                    },
                    "bk_host_id": machine["bk_host_id"],
                }
                # 其他主机属性可选更新字段：db_meta, 主要维护人，备份维护人
                update_fields = [CC_HOST_DBM_ATTR, "operator", "bk_bak_operator"]
                for field in update_fields:
                    if field in machine:
                        update_info["properties"][field] = machine[field]

                updates.append(update_info)

            updated_hosts.extend(updates)
            try:
                CCApi.batch_update_host({"update": updates}, use_admin=True)
            except ApiError as err:
                logger.exception(f"failed to batch_update_host {err}")
                failed_updates.extend(updates)

        return updated_hosts, failed_updates

    @staticmethod
    def operate_host_collectors(bk_host_ids: List[int], action: str):
        """
        操作主机采集器，前提是这些主机已经存在服务实例了
        """
        # 查询主机的服务实例
        bk_instance_ids = []
        bk_instance_ids.extend(
            list(
                StorageInstance.objects.filter(machine__bk_host_id__in=bk_host_ids).values_list(
                    "bk_instance_id", flat=True
                )
            )
        )
        bk_instance_ids.extend(
            list(
                ProxyInstance.objects.filter(machine__bk_host_id__in=bk_host_ids).values_list(
                    "bk_instance_id", flat=True
                )
            )
        )

        # 操作采集器
        trigger_operate_collector(bk_instance_ids=bk_instance_ids, action=action)

    def update_host_properties(
        self, bk_host_ids: List[int], need_monitor: bool = True, dbm_meta=None, update_operator: bool = True
    ):
        """
        批量更新主机属性
        """
        # 对主机ID 进行去重
        bk_host_ids = list(set(bk_host_ids))

        # 给业务主机模型增加dbm_meta自定义字段
        Services.init_cc_dbm_meta(self.bk_biz_id)

        # 如果传递了dbm_meta信息和选择不更新维护人，则无需查询machine表，可以直接构造主机属性
        if dbm_meta is not None and not update_operator:
            dbm_meta = json.dumps(dbm_meta)
            host_info_list = [{"bk_host_id": bk_host_id, CC_HOST_DBM_ATTR: dbm_meta} for bk_host_id in bk_host_ids]
        else:
            machines = Machine.objects.filter(bk_host_id__in=bk_host_ids)
            if machines.exists():
                # 这里可以认为一批操作的机器的数据库类型是相同的
                db_type = ClusterType.cluster_type_to_db_type(machines.first().cluster_type)
                biz_dba = DBAdministrator.get_biz_db_type_admins(bk_biz_id=self.bk_biz_id, db_type=db_type)
                operator = biz_dba[0]
                bk_bak_operator = biz_dba[1] if len(biz_dba) > 1 else operator
                host_info_list = [
                    {
                        "bk_host_id": machine.bk_host_id,
                        # 主要维护人
                        "operator": operator,
                        # 备份维护人
                        "bk_bak_operator": bk_bak_operator,
                        # db_meta信息
                        CC_HOST_DBM_ATTR: json.dumps(machine.dbm_meta),
                    }
                    for machine in machines
                ]
            else:
                host_info_list = [{"bk_host_id": bk_host_id} for bk_host_id in bk_host_ids]

        self._apply_host_updates(host_info_list, need_monitor)

    def write_host_properties(self, bk_host_ids: List[int], need_monitor: bool, properties: Dict[str, Any]):
        """按调用方给定的属性更新 CC 主机，不查询 Machine。"""
        bk_host_ids = list(set(bk_host_ids))
        Services.init_cc_dbm_meta(self.bk_biz_id)
        attrs = {}
        if "dbm_meta" in properties:
            attrs[CC_HOST_DBM_ATTR] = json.dumps(properties["dbm_meta"])
        for field in ("operator", "bk_bak_operator"):
            if properties.get(field):
                attrs[field] = properties[field]
        host_info_list = [{"bk_host_id": bk_host_id, **attrs} for bk_host_id in bk_host_ids]
        self._apply_host_updates(host_info_list, need_monitor)

    def _apply_host_updates(self, host_info_list: List[Dict[str, Any]], need_monitor: bool):
        """提交主机属性更新，并在批量失败时逐字段重试。"""
        # 更新CC主机属性
        __, failed_updates = self.batch_update_host(host_info_list, need_monitor)
        # 上报bkbase主机自定义维度信息
        try:
            BKBaseApi.report_dbm_host_dimensions(host_info_list)
        except Exception as e:
            logger.error(f"report bkbase dbm_host_dimensions error: {e}")

        # 容错处理：逐台机器、逐个属性更新，避免批量更新误伤有效ip
        for fail_update in failed_updates:
            for key, value in fail_update["properties"].items():
                try:
                    CCApi.update_host({"bk_host_id": fail_update["bk_host_id"], key: value}, use_admin=True)
                except Exception as e:  # pylint: disable=wildcard-import
                    logger.error("[update_host_dbmeta] single update error: %s:%s (%s)", key, value, e)

    def transfer_host_to_idlemodule(
        self, bk_biz_id: int, bk_host_ids: List[int], biz_idle_module: int = None, host_topo: List[Dict] = None
    ):
        """将主机转移到当前业务的空闲模块"""
        self.operate_host_collectors(bk_host_ids, OperateCollectorActionEnum.UNINSTALL.value)

        # 获取业务的空闲模块和主机拓扑信息
        biz_idle_module = biz_idle_module or self.get_biz_internal_module(bk_biz_id)[IDLE_HOST_MODULE]["bk_module_id"]
        if not host_topo:
            host_topo = CCApi.find_host_biz_relations({"bk_host_id": bk_host_ids})

        host__idle_module = {host["bk_host_id"]: host["bk_module_id"] for host in host_topo}
        transfer_host_ids: List[int] = [
            host_id for host_id in bk_host_ids if host__idle_module[host_id] != biz_idle_module
        ]
        transfer_host_ids = list(set(transfer_host_ids))
        if transfer_host_ids:
            resp = CCApi.transfer_host_to_idlemodule(
                {"bk_biz_id": bk_biz_id, "bk_host_id": transfer_host_ids}, raw=True, use_admin=True
            )
            if resp.get("result"):
                return
            # 针对主机已经转移过的场景，直接忽略即可
            if resp.get("code") == CCApi.ErrorCode.HOST_NOT_BELONG_BIZ:
                logger.warning(f"transfer_host_to_idlemodule, resp:{resp}")
            else:
                raise ApiError(f"transfer_host_to_idlemodule error, resp:{resp}")

    @classmethod
    def transfer_host_to_idlemodule_across_biz(cls, bk_biz_id: int, bk_host_ids: List[int]):
        """
        将一批主机转移到指定业务的空闲机
        """
        # 查询任意一台主机的业务信息，将当前主机转移到当前业务下
        src_biz = CCApi.find_host_biz_relations({"bk_host_id": bk_host_ids})[0]["bk_biz_id"]
        cls(src_biz, "").transfer_host_to_idlemodule(src_biz, bk_host_ids)

        if src_biz == bk_biz_id:
            return

        # 如果业务不同，在跨业务转移
        idle = cls.get_biz_internal_module(bk_biz_id)[IDLE_HOST_MODULE]["bk_module_id"]
        params = {
            "src_bk_biz_id": src_biz,
            "dst_bk_biz_id": bk_biz_id,
            "bk_host_id": bk_host_ids,
            "bk_module_id": idle,
        }
        CCApi.transfer_host_across_biz(params, use_admin=True)

    def transfer_host_module(
        self,
        bk_host_ids: list,
        target_module_ids: list,
        is_increment: bool = False,
        update_host_properties: dict = None,
        operate_collector_action: str = None,
    ):
        """
        @param bk_host_ids 主机id列表
        @param target_module_ids 目标模块id列表
        @param is_increment 是否增量转移，即主机处于多模块
        @param update_host_properties 主机属性更新选项
        @param operate_collector_action 是否操作主机采集器
        跨业务转移主机，需要先做中转处理
        循环判断处理，逻辑保证幂等操作
        考虑这几种情况：
        1. 业务空闲机 -> 业务模块
        2. 业务空闲机 -> DBA 业务模块
        3. DBA 业务空闲机 -> 业务模块
        4. DBA 业务空闲机 -> DBA 业务模块
        5. DBA 业务资源池 -> DBA 业务空闲机 -> 业务模块/DBA 业务模块
        """
        if not bk_host_ids:
            # 有些角色允许为空，所以要忽略
            return

        if operate_collector_action is not None:
            # 主机通常会在转移模块后再添加服务实例，添加服务实例后再操作采集器
            # 这里转移主机模块，大概率是给转移空闲机，进行采集器卸载操作
            self.operate_host_collectors(bk_host_ids, operate_collector_action)

        bk_host_ids = list(set(bk_host_ids))
        # 查询当前bk_hosts_ids的业务对应关系
        logger.info(f"transfer_host_module, bk_host_ids:{bk_host_ids}")
        hosts = CCApi.find_host_biz_relations({"bk_host_id": bk_host_ids})

        # 主机当前业务跟目标业务不一致，需转移业务的主机
        need_across_biz_host_ids = defaultdict(list)
        for host in hosts:
            host_biz_id = host["bk_biz_id"]
            if host_biz_id != self.hosting_biz_id:
                need_across_biz_host_ids[host_biz_id].append(host["bk_host_id"])

        # 业务id -> 业务空闲机模块映射
        dst_biz_internal_module = CCApi.get_biz_internal_module({"bk_biz_id": self.hosting_biz_id}, use_admin=True)
        free_bk_module_id = None
        # 获取dba空闲机模块的 bk_module_id
        for module in dst_biz_internal_module["module"]:
            if module["default"] == IDLE_HOST_MODULE:
                free_bk_module_id = module["bk_module_id"]

        # 将待跨业务转移主机先转移到当前业务的空闲机
        for src_bk_biz_id, transfer_host_ids in need_across_biz_host_ids.items():
            self.transfer_host_to_idlemodule(bk_biz_id=src_bk_biz_id, bk_host_ids=transfer_host_ids, host_topo=hosts)
            resp = CCApi.transfer_host_across_biz(
                {
                    "src_bk_biz_id": src_bk_biz_id,
                    "dst_bk_biz_id": self.hosting_biz_id,
                    "bk_host_id": transfer_host_ids,
                    "bk_module_id": free_bk_module_id,
                },
                use_admin=True,
                raw=True,
            )
            if not resp.get("result"):
                # 针对主机已经转移过的场景，直接忽略即可
                if resp.get("code") == CCApi.ErrorCode.HOST_NOT_BELONG_MODULE:
                    logger.warning(f"transfer_host_across_biz, resp:{resp}")
                else:
                    raise ApiError(f"transfer_host_across_biz error, resp:{resp}")

        # 主机转移到对应的模块下，机器可能对应多个集群，所有主机转移到多个模块下是合理的
        CCApi.transfer_host_module(
            {
                "bk_biz_id": self.hosting_biz_id,
                "bk_host_id": bk_host_ids,
                "bk_module_id": target_module_ids,
                "is_increment": is_increment,
            },
            use_admin=True,
        )
        # 如果没有传递update_host_properties，那就按照[需告警]来更新主机属性
        if not update_host_properties:
            self.update_host_properties(bk_host_ids, need_monitor=True)
        else:
            self.update_host_properties(bk_host_ids, **update_host_properties)

    def recycle_host(self, bk_host_ids: list, properties: dict = None):
        """
        转移到pending模块(管控业务则回到待回收)
        转移主机后会自动删除服务实例，无需额外操作
        properties 给定时直接写这些 CC 属性，不再查询 Machine
        """
        bk_host_ids = list(set(bk_host_ids))
        self.operate_host_collectors(bk_host_ids, OperateCollectorActionEnum.UNINSTALL.value)

        # 如果非独立管控业务，则将主机转移到自定义的pending模块
        # 独立业务则转移机器到待回收
        if self.hosting_biz_id == env.DBA_APP_BK_BIZ_ID:
            self.recycle_host_pending_module(bk_host_ids)
        else:
            params = {"bk_biz_id": self.hosting_biz_id, "bk_host_id": bk_host_ids}
            CCApi.transfer_host_to_recyclemodule(params=params, use_admin=True)

        if properties is None:
            self.update_host_properties(bk_host_ids, need_monitor=False, dbm_meta=[])
        else:
            self.write_host_properties(bk_host_ids, need_monitor=False, properties=properties)

    def recycle_host_pending_module(self, bk_host_ids: list):
        """
        将主机转移到资源业务的pending模块，用于机器下架的暂存
        独立管控业务此方法不生效
        """
        if self.hosting_biz_id != env.DBA_APP_BK_BIZ_ID:
            return

        resource_biz, pending_module = get_resource_biz(), get_or_create_pending_module()
        # 如果资源业务和DBA业务不相同，则先转移到资源业务空闲机
        if resource_biz != self.hosting_biz_id:
            self.transfer_host_to_idlemodule_across_biz(resource_biz, bk_host_ids)

        CCApi.transfer_host_module(
            {"bk_biz_id": resource_biz, "bk_host_id": bk_host_ids, "bk_module_id": [pending_module]},
            use_admin=True,
        )

    def add_service_instance(
        self,
        bk_module_id: int,
        bk_host_id: int,
        listen_ip: str,
        listen_port: int,
        func_name: str,
        bk_process_name: str,
        labels_dict: dict = None,
    ) -> int:
        """
        定义添加bk-cc的服务实例的公共方法
        @param: bk_module_id: 模块idx
        @param: bk_host_id:   机器id
        @param: listen_ip:    进程监听ip
        @param: listen_port:  进程监听端口（监控依赖）
        @param: func_name:    程序的二进制名称 比如zookeeper的二进制名称是java，则填java（监控依赖）
        @param: bk_process_name:    对外显示的服务名 比如程序的二进制名称为java的服务zookeeper，则填zookeeper
        @param: labels_dict:  待加入的标签字典
        """
        # 检查主机的服务实例，若已存在，则不新建
        service_instances = CCApi.list_service_instance_detail(
            {"bk_biz_id": self.hosting_biz_id, "bk_host_list": [bk_host_id], "page": {"start": 0, "limit": 1000}}
        )["info"]
        for ins in service_instances:
            for process in ins.get("process_instances") or []:
                bind_info = process["process"]["bind_info"] or [{"ip": "", "port": ""}]
                if all(
                    [
                        process["process"]["bk_func_name"] == func_name,
                        process["process"]["bk_process_name"] == bk_process_name,
                        bind_info[0]["ip"] == listen_ip,
                        bind_info[0]["port"] == str(listen_port),
                    ]
                ):
                    # 如果服务实例已存在,则只更新其标签即可
                    self.add_label_for_service_instance([ins["id"]], labels_dict)
                    return ins["id"]

        # 添加服务实例信息，目前只操作一个，所以返回也是只有一个元素
        bk_instance_ids = list(
            CCApi.create_service_instance(
                {
                    "bk_biz_id": self.hosting_biz_id,
                    "bk_module_id": bk_module_id,
                    "instances": [
                        {
                            "bk_host_id": bk_host_id,
                            "processes": [
                                {
                                    "process_template_id": 0,
                                    "process_info": {
                                        "bk_func_name": func_name,
                                        "bk_process_name": bk_process_name,
                                        "bind_info": [
                                            {
                                                "enable": True,
                                                "ip": listen_ip,
                                                "port": str(listen_port),
                                                "protocol": "1",
                                                # "type": func_type,
                                            }
                                        ],
                                    },
                                }
                            ],
                        }
                    ],
                },
                use_admin=True,
            )
        )
        self.add_label_for_service_instance(bk_instance_ids, labels_dict)
        return bk_instance_ids[0]

    def add_label_for_service_instance(self, bk_instance_ids: list, labels_dict: dict):

        # 添加集群信息标签
        if labels_dict:
            CCApi.add_label_for_service_instance(
                {
                    "bk_biz_id": self.hosting_biz_id,
                    "instance_ids": bk_instance_ids,
                    "labels": labels_dict,
                },
                use_admin=True,
            )
            trigger_operate_collector(bk_instance_ids=bk_instance_ids)

    def delete_service_instance(self, bk_instance_ids: List[int]):
        # 这里因为id不存在会导致接口异常退出，这里暂时接收所有错误，不让它直接退出
        try:
            CCApi.delete_service_instance(
                {
                    "bk_biz_id": self.hosting_biz_id,
                    "service_instance_ids": bk_instance_ids,
                },
                use_admin=True,
            )
        except Exception as error:
            logger.warning(error)

    def _list_bk_module_host_ids(self, bk_module_id: int) -> List[int]:
        res = CCApi.list_biz_hosts(
            {
                "bk_biz_id": self.hosting_biz_id,
                "bk_module_ids": [bk_module_id],
                "fields": ["bk_host_id"],
                "page": {"start": 0, "limit": 500},
            },
            use_admin=True,
        )
        return [host["bk_host_id"] for host in res.get("info") or []]

    def _find_host_module_ids_map_in_set(self, bk_set_id: int, bk_host_ids: List[int]) -> Dict[int, List[int]]:
        if not bk_host_ids:
            return {}

        bk_host_ids = list(dict.fromkeys(bk_host_ids))
        host_id__module_ids_map: Dict[int, List[int]] = {host_id: [] for host_id in bk_host_ids}
        # open_find_host_topo_relation 限制 bk_host_ids 一次最多 500 个
        host_query_batch_size = 500
        page_limit = 500
        for start in range(0, len(bk_host_ids), host_query_batch_size):
            host_id_batch = bk_host_ids[start : start + host_query_batch_size]
            page_start = 0
            while True:
                res = CCApi.find_host_topo_relation(
                    {
                        "bk_biz_id": self.hosting_biz_id,
                        "bk_set_ids": [bk_set_id],
                        "bk_host_ids": host_id_batch,
                        "page": {"start": page_start, "limit": page_limit},
                    },
                    use_admin=True,
                )
                relations = res.get("data") or []
                for relation in relations:
                    host_id = relation["bk_host_id"]
                    module_id = relation["bk_module_id"]
                    if host_id not in host_id__module_ids_map:
                        continue
                    if module_id not in host_id__module_ids_map[host_id]:
                        host_id__module_ids_map[host_id].append(module_id)
                if len(relations) < page_limit:
                    break
                page_start += page_limit
                count = res.get("count")
                if count is not None and page_start >= count:
                    break
        return host_id__module_ids_map

    def _detach_hosts_from_module(self, bk_set_id: int, bk_module_id: int, bk_host_ids: List[int]) -> None:
        """
        删除模块前，将仍挂在模块下的主机解绑。
        共享主机场景：主机仍被其它集群使用时，仅从当前模块摘除；
        独占主机场景：回收到 pending/待回收模块。
        """
        if not bk_host_ids:
            return

        host_id__module_ids_map = self._find_host_module_ids_map_in_set(bk_set_id, bk_host_ids)
        recycle_host_ids = []
        for host_id in bk_host_ids:
            module_ids = host_id__module_ids_map.get(host_id) or []
            if bk_module_id not in module_ids:
                continue
            remaining_module_ids = [module_id for module_id in module_ids if module_id != bk_module_id]
            if remaining_module_ids:
                CCApi.transfer_host_module(
                    {
                        "bk_biz_id": self.hosting_biz_id,
                        "bk_host_id": [host_id],
                        "bk_module_id": remaining_module_ids,
                        "is_increment": False,
                    },
                    use_admin=True,
                )
            else:
                recycle_host_ids.append(host_id)

        if recycle_host_ids:
            self.recycle_host(recycle_host_ids)

    def delete_cc_module(self, db_type: str, cluster_type: str, cluster_id: int = 0, instance_id: int = 0):
        """
        封装方法：现在bkcc的模块是跟cluster_id、db_type 的结合对应
        根据这些信息删除对应模块, 使用场景是回收集群
        """

        for machine_type in ClusterTypeMachineTypeDefine[cluster_type]:
            bk_set_id = AppMonitorTopo.objects.get(
                bk_biz_id=self.hosting_biz_id, db_type=db_type, machine_type=machine_type
            ).bk_set_id
            try:
                bk_module_obj = ClusterMonitorTopo.objects.get(
                    machine_type=machine_type,
                    bk_biz_id=self.hosting_biz_id,
                    cluster_id=cluster_id,
                    instance_id=instance_id,
                    bk_set_id=bk_set_id,
                )
            except ClusterMonitorTopo.DoesNotExist:
                # 集群拓扑已不存在，不处理
                logger.warning(
                    "ClusterMonitorTopo dose not exist. bk_biz_id: {bk_biz_id}, machine_type:{machine_type}"
                    "cluster_id:{cluster_id}, instance_id:{instance_id}".format(
                        bk_biz_id=self.hosting_biz_id,
                        machine_type=machine_type,
                        cluster_id=cluster_id,
                        instance_id=instance_id,
                    )
                )
                continue

            bk_host_ids = self._list_bk_module_host_ids(bk_module_obj.bk_module_id)
            self._detach_hosts_from_module(bk_module_obj.bk_set_id, bk_module_obj.bk_module_id, bk_host_ids)
            CCApi.delete_module(
                {
                    "bk_biz_id": bk_module_obj.bk_biz_id,
                    "bk_set_id": bk_module_obj.bk_set_id,
                    "bk_module_id": bk_module_obj.bk_module_id,
                }
            )
            bk_module_obj.delete(keep_parents=True)

    @transaction.atomic
    def delete_cluster_modules(self, db_type: str, cluster: Cluster):
        """
        @param db_type: db组件类型
        @param cluster： 集群对象
        """
        self.delete_cc_module(db_type, cluster.cluster_type, cluster_id=cluster.id)

    @transaction.atomic
    def delete_instance_modules(self, db_type: str, ins: StorageInstance, cluster_type: str):
        """
        @param db_type: db组件类型
        @param ins： 待删除模块所关联的ins_id
        @param cluster_type： 集群类型
        """
        self.delete_cc_module(db_type, cluster_type, instance_id=ins.id)


def format_operate_collector_cache_key(bk_biz_id, db_type, machine_type, action) -> str:
    """
    生成操作采集器缓存key
    按照 管控业务-组件-机器类型-动作 进行聚合
    """
    op = "____"
    cache_key = f"OperateCollectorV2{op}{bk_biz_id}{op}{db_type}{op}{machine_type}{op}{action}"
    return cache_key


def parser_operate_collector_cache_key(cache_key: str):
    """
    解析操作采集器缓存key
    """
    op = "____"
    prefix, bk_biz_id, db_type, machine_type, action = cache_key.split(op)
    return bk_biz_id, db_type, machine_type, action


@app.task
def operate_collector(bk_biz_id: int, db_type: str, machine_type: str, instance_id_to_host_id: list, action: str):
    """
    操作采集器
    调用监控/日志 API，针对本次变更的范围进行下发
    """
    if not instance_id_to_host_id:
        return

    logger.info(
        "operate_collector: {db_type} {machine_type} {bk_instance_ids} {action}".format(
            db_type=db_type, machine_type=machine_type, bk_instance_ids=instance_id_to_host_id, action=action
        )
    )

    # 获取下发的实例和采集范围
    nodes = [
        {"id": int(parts[0]), "bk_biz_id": bk_biz_id, "bk_host_id": int(parts[1]) if len(parts) > 1 else None}
        for id_str in instance_id_to_host_id
        for parts in [id_str.split("-", maxsplit=1)]
    ]
    scope = {"bk_biz_id": bk_biz_id, "object_type": "SERVICE", "node_type": "INSTANCE", "nodes": nodes}
    # 获取主机下发nodes
    bk_host_ids = list(set([node["bk_host_id"] for node in nodes if node["bk_host_id"]]))
    host_nodes = [{"bk_host_id": bk_host_id, "bk_biz_id": bk_biz_id} for bk_host_id in bk_host_ids]  # noqa

    # --- 下发监控采集器 ---
    plugin_id = INSTANCE_MONITOR_PLUGINS[db_type][machine_type]["plugin_id"]
    # mysql 和 tendbcluster 共用的mysql采集项
    collect_db_type = DBType.MySQL if db_type == DBType.TenDBCluster else db_type
    collect_instances = CollectInstance.objects.filter(db_type=collect_db_type, plugin_id=plugin_id)

    logger.info(f"collect info is {collect_instances.values('name', 'collect_id', 'plugin_id', 'machine_types')}")
    logger.info(f"collect count is {collect_instances.count()}")

    for collect_ins in collect_instances:
        # 当前采集绑定机器类型，且下发的实例不属于绑定范围，则跳过
        if collect_ins.machine_types and machine_type not in collect_ins.machine_types:
            continue
        # 下发采集器
        try:
            BKMonitorV3Api.run_collect_config(
                {"bk_biz_id": env.DBA_APP_BK_BIZ_ID, "id": collect_ins.collect_id, "scope": scope, "action": action},
                use_admin=True,
            )
            logger.info(f"[monitor] id:{collect_ins.collect_id} success, scope: {scope}")
        except ApiError as err:
            logger.error(f"[monitor] id:{collect_ins.collect_id} error: {err}")

    # --- 下发日志采集器 ---
    if db_type not in INSTANCE_BKLOG_PLUGINS or machine_type not in INSTANCE_BKLOG_PLUGINS[db_type]:
        return

    plugin_ids = INSTANCE_BKLOG_PLUGINS[db_type][machine_type]["plugin_ids"]
    # 获取当前采集项的列表
    data = BKLogApi.list_collectors({"bk_biz_id": env.DBA_APP_BK_BIZ_ID, "pagesize": 500, "page": 1}, use_admin=True)
    collectors_name__info_map = {collector["collector_config_name_en"]: collector for collector in data["list"]}
    for plugin_id in plugin_ids:
        collect = collectors_name__info_map.get(plugin_id)
        # 忽略不存在的采集项
        if not collect:
            continue
        bklog_scope = copy.deepcopy(scope)
        # bklog采集只放开部分主机和实例采集
        if plugin_id not in [*SERVICE_INSTANCE_BKLOG_PLUGINS, *HOST_BKLOG_PLUGINS]:
            continue
        # TODO: 主机维度的采集在实例卸载的时候也会触发卸载，暂时屏蔽
        if plugin_id in HOST_BKLOG_PLUGINS and action == OperateCollectorActionEnum.UNINSTALL.value:
            continue
        # 如果是主机维度的采集项，则维度为HOST
        if plugin_id in HOST_BKLOG_PLUGINS and action == OperateCollectorActionEnum.INSTALL.value:
            bklog_scope.update(object_type="HOST", nodes=host_nodes)
        # 下发采集器
        collect_id = collect["collector_config_id"]
        try:
            BKLogApi.run_databus_collectors(
                {
                    "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                    "collector_config_id": collect_id,
                    "scope": bklog_scope,
                    "action": action,
                },
                use_admin=True,
            )
            logger.info(f"[bklog] id:{collect_id} success, scope: {bklog_scope}")
        except ApiError as err:
            logger.error(f"[bklog] id:{collect_id} error: {err}")


def operate_bklog_host_collectors(bk_host_ids: List[int], action: str, collector_names: List[str], bk_biz_id: int):
    """
    按主机维度安装/卸载日志采集项，不依赖服务实例。
    用于资源池导入安装、回收流程卸载等场景。
    """
    if not bk_host_ids or not collector_names:
        return

    bk_host_ids = list(set(bk_host_ids))
    data = BKLogApi.list_collectors({"bk_biz_id": env.DBA_APP_BK_BIZ_ID, "pagesize": 500, "page": 1}, use_admin=True)
    collectors_name__info_map = {collector["collector_config_name_en"]: collector for collector in data["list"]}
    scope = {
        "bk_biz_id": bk_biz_id,
        "object_type": "HOST",
        "node_type": "INSTANCE",
        "nodes": [{"bk_host_id": bk_host_id, "bk_biz_id": bk_biz_id} for bk_host_id in bk_host_ids],
    }
    for collector_name in collector_names:
        collect = collectors_name__info_map.get(collector_name)
        if not collect:
            logger.warning(f"[bklog] collector {collector_name} not found, skip {action}")
            continue
        collect_id = collect["collector_config_id"]
        try:
            BKLogApi.run_databus_collectors(
                {
                    "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                    "collector_config_id": collect_id,
                    "scope": scope,
                    "action": action,
                },
                use_admin=True,
            )
            logger.info(f"[bklog] {action} {collector_name} id:{collect_id} success, scope: {scope}")
        except ApiError as err:
            logger.error(f"[bklog] {action} {collector_name} id:{collect_id} error: {err}")


def trigger_operate_collector(
    db_type: str = None,
    machine_type: str = None,
    bk_instance_ids: list = None,
    action=OperateCollectorActionEnum.INSTALL.value,
):
    """
    触发操作采集器
    """
    if bk_instance_ids is None:
        bk_instance_ids = []

    # 排除掉 bk_instance_ids 中包含 0 的值，可能是脏数据
    bk_instance_ids = [bk_instance_id for bk_instance_id in bk_instance_ids if bk_instance_id != 0]
    if not bk_instance_ids:
        return

    query = Q(bk_instance_id__in=bk_instance_ids)
    storage_queryset = StorageInstance.objects.filter(query).select_related("machine")
    proxy_queryset = ProxyInstance.objects.filter(query).select_related("machine")

    # 合并两个查询集并生成映射关系
    instance_id_to_host_id = [
        f"{instance.bk_instance_id}-{instance.machine.bk_host_id}"
        for instance in list(storage_queryset) + list(proxy_queryset)
    ]

    # 优化实例信息获取：优先从已查询的结果中获取
    ins = next(
        (instance for instance in storage_queryset if instance.bk_instance_id in bk_instance_ids),
        next((instance for instance in proxy_queryset if instance.bk_instance_id in bk_instance_ids), None),
    )

    if not ins:
        return

    # 监控某些场景下，不传入 db_type 和 machine_type 的情况，例如 dbha 切换后，仅更新标签
    if db_type is None and machine_type is None and bk_instance_ids is not None:
        machine_type = ins.machine_type
        db_type = ClusterType.cluster_type_to_db_type(ins.cluster_type)

    # 在多个集群同时部署的时候，可能存在不同管控业务在一个滑动窗口下发采集器
    # 因此聚合管控业务和实例，后续按照管控业务维度下发采集器
    # 按照管控业务发起任务下发
    # 注：这里mysql和tendbcluster采集ID一致，为避免重复下发，将dbtype认为是mysql
    hosting_biz = BizSettings.get_exact_hosting_biz(ins.bk_biz_id, ins.cluster_type)
    db_type = DBType.MySQL if db_type == DBType.TenDBCluster else db_type
    cache_key = format_operate_collector_cache_key(hosting_biz, db_type, machine_type, action)

    # 这里先推入下发任务，再将任务加入任务列表，保证执行一致性
    RedisConn.sadd(cache_key, *instance_id_to_host_id)
    RedisConn.sadd("operate_collector", cache_key)
