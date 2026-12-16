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
from copy import deepcopy
from typing import Dict, List

from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterType, InstanceInnerRole
from backend.db_meta.exceptions import ClusterNotExistException
from backend.db_meta.models import BKCity, Cluster, Machine, ProxyInstance, StorageInstance
from backend.db_periodic_task.constants import FailoverDrillVersion, canonical_failover_drill_version
from backend.db_report.enums import ReportStateType
from backend.db_report.models import FailoverDrillReport
from backend.db_services.redis.autofix.enums import DBHASwitchResult
from backend.db_services.redis.util import is_support_redis_auotfix
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket
from backend.utils.basic import generate_root_id

from ..common.failover_drill_base import BaseFailoverDrill, DrillTarget, FailoverDrillTargetType
from .utils import send_drill_alert_to_qywx

# v2 演练覆盖所有支持自愈的 Redis 集群类型；v1 覆盖除 PredixyTendisplusInstance 外的同批类型
V2_DRILL_CLUSTER_TYPES = [ct.value for ct in ClusterType.redis_cluster_types() if is_support_redis_auotfix(ct.value)]
V1_DRILL_CLUSTER_TYPES = [
    ct for ct in V2_DRILL_CLUSTER_TYPES if ct != ClusterType.TendisPredixyTendisplusInstance.value
]
# 没有接入层的集群类型，不做 proxy 演练
PROXYLESS_CLUSTER_TYPES = {ClusterType.TendisRedisInstance.value}


class RedisFailoverDrillTaskStatus:
    # Pre-DBHA Status
    NO_CLUSTER = "no drill cluster"
    NO_CLUSTER_DOMAIN = "no drill cluster domain configured"
    ABNORMAL_CLUSTER = "drill cluster abnormal"
    CLUSTER_ERROR = "cluster error"
    NO_DBHA_V2_SERVICE_IP = "dbha-v2 service ip unavailable"
    DRILL_TICKET_FAILED = "drill ticket failed"

    # Post-DBHA Status
    DBHA_QUERY_FAILED = "dbha switch queue query failed"
    SWITCH_FAILED = "switch failed"
    SWITCHED_NO_AUTOFIX = "switched but autofix not generated"
    SWITCHED_AUTOFIX_ERROR = "switched but autofix failed"

    SUCCESS = "succeeded"


UNKNOWN_CITY = "-"


def build_drill_targets(conf: Dict) -> List[DrillTarget]:
    """
    一行配置对应一个演练集群，恒为一个目标，域名只取配置的 cluster_domain，城市由演练主机解析；
    域名为空时由演练单元终止并告警
    """
    return [DrillTarget(city="", immute_domain=(conf.get("cluster_domain") or "").strip())]


class RedisFailoverDrill(BaseFailoverDrill):
    """
    Redis容灾演练
    """

    def __init__(
        self,
        city: str,
        labels: List[str],
        bk_biz_id: int,
        bk_cloud_id: int,
        instance_type: FailoverDrillTargetType,
        version: str = FailoverDrillVersion.V1.value,
        immute_domain: str = "",
        cluster_type: str = ClusterType.TendisTwemproxyRedisInstance.value,
    ):
        self.main_task_id = generate_root_id()
        self.drill_cluster_type = cluster_type
        self.labels = labels
        # 指定域名的演练不带城市，待拿到演练主机后再解析
        self.resolve_city = not city
        self.city = city or UNKNOWN_CITY
        self.bk_biz_id = bk_biz_id
        self.bk_cloud_id = bk_cloud_id
        self.version = canonical_failover_drill_version(version)
        self.immute_domain = immute_domain
        self.failover_drill_info = {}
        self.instance_type = instance_type
        self.target_instances = []
        self.init_report()

    def cluster_type(self) -> str:
        return self.drill_cluster_type

    def init_report(self):
        FailoverDrillReport.objects.create(
            bk_biz_id=self.bk_biz_id,
            bk_cloud_id=self.bk_cloud_id,
            state=ReportStateType.ABNORMAL,
            dbha_status=DBHASwitchResult.INFO,
            main_task_id=self.main_task_id,
            cluster_domain=self.get_immute_domain(),
            cluster_type=self.cluster_type(),
            city=self.city,
            instance_type=self.instance_type,
            version=self.version,
        )

    def get_immute_domain(self):
        """
        集群域名：只认配置的 cluster_domain，没有默认命名规则
        """
        return self.immute_domain

    def get_instance_info(self, cluster, instance_type) -> dict:
        """
        根据选择目标角色返回IP和城市信息
        """
        match instance_type:
            case FailoverDrillTargetType.PROXY:
                ip = ProxyInstance.objects.filter(cluster=cluster).first().machine.ip
            case FailoverDrillTargetType.BACKEND:
                ip = (
                    cluster.storageinstance_set.filter(instance_inner_role=InstanceInnerRole.MASTER).first().machine.ip
                )
            case _:
                raise ValueError(f"Invalid instance role: {instance_type}, available roles: `proxy`, `backend`")

        logical_city_id = BKCity.objects.get(
            bk_idc_city_id=Machine.objects.get(ip=ip, bk_cloud_id=self.bk_cloud_id).bk_city_id
        ).logical_city_id

        return {
            "ip": ip,
            "logical_city_id": logical_city_id,
        }

    def resolve_city_by_ip(self, ip: str) -> str:
        try:
            bk_city_id = Machine.objects.get(ip=ip, bk_cloud_id=self.bk_cloud_id).bk_city_id
            return BKCity.objects.get(bk_idc_city_id=bk_city_id).logical_city.name
        except Exception:  # pylint: disable=broad-except
            return UNKNOWN_CITY

    def get_roles(self) -> List[str]:
        return FailoverDrillTargetType.expand_roles(self.instance_type)

    def get_drill_logical_city_id(self):
        for drill_info in self.failover_drill_info["drill_infos"]:
            if self.instance_type in drill_info:
                return drill_info[self.instance_type]["logical_city_id"]
            roles = drill_info.get("types") or self.get_roles()
            for role in roles:
                if role in drill_info:
                    return drill_info[role]["logical_city_id"]
        raise KeyError(self.instance_type)

    def get_drill_logical_city_ids(self) -> List[int]:
        if not self.failover_drill_info:
            return [self.get_drill_logical_city_id()]
        city_ids: List[int] = []
        for drill_info in self.failover_drill_info.get("drill_infos", []):
            roles = drill_info.get("types") or self.get_roles()
            for role in roles:
                if role in drill_info:
                    city_id = drill_info[role]["logical_city_id"]
                    if city_id not in city_ids:
                        city_ids.append(city_id)
        return city_ids or [self.get_drill_logical_city_id()]

    def get_drill_ips_by_role(self) -> Dict[str, str]:
        if not self.failover_drill_info:
            return {}
        ips_by_role: Dict[str, str] = {}
        for drill_info in self.failover_drill_info.get("drill_infos", []):
            roles = drill_info.get("types") or self.get_roles()
            for role in roles:
                if role in drill_info:
                    ips_by_role[role] = drill_info[role]["ip"]
        return ips_by_role

    def get_drill_ip_list(self) -> List[str]:
        ips_by_role = self.get_drill_ips_by_role()
        if ips_by_role:
            return list(dict.fromkeys(ips_by_role.values()))
        raw_ip = self.get_drill_ip()
        if not raw_ip or raw_ip == "<IP not set>":
            return []
        parsed = []
        for part in raw_ip.split(","):
            ip = part.split(":", 1)[-1].strip()
            if ip and ip not in parsed:
                parsed.append(ip)
        return parsed

    def cluster_filters(self) -> Dict:
        """
        演练集群的查询条件：校验业务/类型；云区域取自集群，不参与校验
        """
        return {
            "immute_domain": self.get_immute_domain(),
            "bk_biz_id": self.bk_biz_id,
            "cluster_type": self.cluster_type(),
        }

    def adopt_cluster_cloud(self, cluster: Cluster):
        """
        演练集群的云区域以集群为准，并回写报告
        """
        if self.bk_cloud_id == cluster.bk_cloud_id:
            return
        self.bk_cloud_id = cluster.bk_cloud_id
        FailoverDrillReport.objects.filter(main_task_id=self.main_task_id).update(bk_cloud_id=self.bk_cloud_id)

    def get_failover_drill_params(self):
        """
        Redis容灾演练单据参数
        """
        filters = self.cluster_filters()
        try:
            cluster = Cluster.objects.get(**filters)
        except Cluster.DoesNotExist:
            raise ClusterNotExistException(
                immute_domain=filters["immute_domain"], bk_biz_id=self.bk_biz_id, message=_("集群不存在")
            )
        self.adopt_cluster_cloud(cluster)

        roles = self.get_roles()
        # FailoverDrillFlow 按 drill_infos 列表并行编排、单条内的 types 串行编排；
        # 双角色同时故障时拆分为两条 drill_info 即可复用外层并行能力，无需在公共 Flow 中做特殊分支
        drill_infos = []
        for role in roles:
            drill_infos.append(
                {
                    "main_task_id": self.main_task_id,
                    "cluster_id": cluster.id,
                    "bk_cloud_id": cluster.bk_cloud_id,
                    "cluster_type": cluster.cluster_type,
                    "dbha_version": self.version,
                    "types": [role],
                    role: self.get_instance_info(cluster, role),
                }
            )

        self.failover_drill_info.update({"drill_infos": drill_infos})

        if self.resolve_city:
            cities: List[str] = []
            for item in drill_infos:
                for role in item["types"]:
                    resolved = self.resolve_city_by_ip(item[role]["ip"])
                    if resolved and resolved != UNKNOWN_CITY and resolved not in cities:
                        cities.append(resolved)
            self.city = ",".join(cities) if cities else UNKNOWN_CITY
            FailoverDrillReport.objects.filter(main_task_id=self.main_task_id).update(city=self.city)

    def get_drill_ip(self):
        """
        获取演练目标主机的ip展示字符串（单角色返回 IP，双角色返回角色+IP摘要）
        """
        if not self.failover_drill_info:
            return "<IP not set>"
        if self.instance_type not in FailoverDrillTargetType.valid_types():
            raise ValueError(_(f"Invalid instance_type: {self.instance_type}"))

        ips_by_role = self.get_drill_ips_by_role()
        if self.instance_type in (FailoverDrillTargetType.PROXY, FailoverDrillTargetType.BACKEND):
            return ips_by_role[self.instance_type]
        return ", ".join(f"{role}:{ip}" for role, ip in ips_by_role.items())

    def create_run_failover_drill_ticket(self):
        """
        构建参数，创建并执行容灾演练单据，返回待观察的实例
        """
        if not self.failover_drill_info:
            self.get_failover_drill_params()
        self.target_instances = (
            self.get_drill_instances()
        )  # For later checks, in case targets are switched and deleted.
        FailoverDrillReport.objects.filter(main_task_id=self.main_task_id).update(
            drill_info=_("容灾演练单据执行信息： {}").format(self.failover_drill_info)
        )
        return Ticket.create_ticket(
            ticket_type=TicketType.REDIS_FAILOVER_DRILL,
            creator="dba",
            bk_biz_id=self.bk_biz_id,
            remark=_("容灾演练单据执行"),
            details=self.failover_drill_info,
            auto_execute=True,
        )

    def get_drill_instances(self):
        """
        获取全部目标角色的待观察演练实例集合
        """
        if self.instance_type not in FailoverDrillTargetType.valid_types():
            raise ValueError(
                f"Invalid instance type: {self.instance_type}. "
                f"Valid types: {FailoverDrillTargetType.valid_types()}"
            )

        instance_model_map = {
            FailoverDrillTargetType.PROXY: ProxyInstance,
            FailoverDrillTargetType.BACKEND: StorageInstance,
        }

        ips_by_role = self.get_drill_ips_by_role()
        if not ips_by_role and self.instance_type in instance_model_map:
            ips_by_role = {self.instance_type: self.get_drill_ip()}

        target_instances = set()
        for role, drill_ip in ips_by_role.items():
            instance_model = instance_model_map.get(role)
            if not instance_model:
                raise ValueError(f"Invalid instance role: {role}. Valid roles: {list(instance_model_map.keys())}")
            try:
                machine = Machine.objects.get(ip=drill_ip, bk_cloud_id=self.bk_cloud_id)
            except Machine.DoesNotExist:
                raise Machine.DoesNotExist(
                    f"Machine with IP {drill_ip} and cloud_id {self.bk_cloud_id} does not exist"
                )
            instances = instance_model.objects.filter(machine=machine)
            target_instances.update(f"{instance.machine.ip}:{instance.port}" for instance in instances)

        return target_instances

    def get_dbha_info(self):
        """
        For Redis, this returns:
        dbha_infos: {
            "<ip>:<port>": <dbha_info>,
            "error": "",
            "query_failed": bool,  # 切换队列查询本身失败，结果不能说明 DBHA 是否切换
        }
        """
        drill_instances = deepcopy(self.target_instances)
        target_ips = set(self.get_drill_ip_list())
        if not target_ips and self.target_instances:
            target_ips = {inst.split(":")[0] for inst in self.target_instances if ":" in inst}
        dbha_infos = {
            "error": "",
            "query_failed": False,
        }
        try:
            resp = self.get_dbha_switch_data()
            code = resp["code"]
            msg = resp["msg"]

            if code == 0:
                resp_data = resp["data"]
                for d in resp_data:
                    matched_ips = dict.fromkeys(ip for ip in (d.get("ip"), d.get("slave_ip")) if ip in target_ips)
                    for matched_ip in matched_ips:
                        key = "{}:{}".format(matched_ip, d["port"])  # slave_port == port
                        # 同一实例可能有多条切换记录，优先保留成功的那条
                        if dbha_infos.get(key, {}).get("status") != DBHASwitchResult.SUCC:
                            dbha_infos[key] = d
                        if d.get("status") == DBHASwitchResult.SUCC:
                            drill_instances.discard(key)
            else:
                dbha_infos["query_failed"] = True
                dbha_infos["error"] += "HADB service query failed. code:{} msg:{}\n".format(code, msg)
        except Exception as e:
            dbha_infos["query_failed"] = True
            dbha_infos["error"] += "HADB service query error:{}\n".format(e)

        queue_status = (not dbha_infos["query_failed"]) and len(drill_instances) == 0
        if len(drill_instances) > 0:
            dbha_infos["error"] += "Not all instances is in the switch queue: {}\n".format(drill_instances)

        return dbha_infos, queue_status

    def update_drill_report(self, dbha_infos):
        """
        更新 DBHA 信息
        """
        instances = deepcopy(self.target_instances)
        rpt = FailoverDrillReport.objects.get(main_task_id=self.main_task_id)

        start_times = []
        finished_times = []
        switch_results = []

        for key, content in dbha_infos.items():
            if key in instances:
                rpt.dbha_info += f"{content}\n"
                switch_results.append(content.get("status", DBHASwitchResult.FAIL) == DBHASwitchResult.SUCC)

                switch_start_time = content.get("switch_start_time")
                if switch_start_time is not None:
                    start_times.append(switch_start_time)

                switch_finished_time = content.get("switch_finished_time")
                if switch_finished_time is not None:
                    finished_times.append(switch_finished_time)

        if len(dbha_infos["error"]) != 0:
            rpt.dbha_info += f"error found: {dbha_infos['error']}\n"

        # 查询失败或任一目标实例缺失/未成功切换时均记为失败
        dbha_status = (
            bool(instances)
            and len(switch_results) == len(instances)
            and all(switch_results)
            and not dbha_infos.get("query_failed")
        )
        rpt.dbha_status = DBHASwitchResult.SUCC if dbha_status else DBHASwitchResult.FAIL
        rpt.switch_start_time = min(start_times) if start_times else None
        rpt.switch_finished_time = max(finished_times) if finished_times else None
        rpt.save(
            update_fields=[
                "dbha_info",
                "dbha_status",
                "switch_start_time",
                "switch_finished_time",
            ]
        )

    def send_alert(self, failure_reason: str, task_status: str):
        send_drill_alert_to_qywx(
            city=self.city,
            bk_biz_id=self.bk_biz_id,
            cluster_domain=self.get_immute_domain(),
            instance_type=self.instance_type,
            drill_ip=self.get_drill_ip(),
            failure_reason=failure_reason,
            task_status=task_status,
            version=self.version,
        )
