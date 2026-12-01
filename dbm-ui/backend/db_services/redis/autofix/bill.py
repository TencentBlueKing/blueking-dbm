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
import datetime
import json
import logging
import traceback

from django.db.models import QuerySet
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType
from backend.configuration.models.dba import DBAdministrator
from backend.core.notify.constants import MsgType
from backend.db_meta.api.cluster.apis import query_cluster_by_hosts
from backend.db_meta.enums import ClusterType, InstanceRole, MachineType, MachineTypeInstanceRoleMap
from backend.db_meta.models import Cluster, Machine
from backend.db_periodic_task.models import FailoverDrillConfig
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.mongodb.autofix.mongodb_autofix_ticket import mongo_create_ticket
from backend.db_services.redis.util import is_support_redis_auotfix
from backend.ticket.constants import TicketStatus, TicketType
from backend.ticket.models import Ticket
from backend.utils.time import datetime2str

from .enums import AutofixItem, AutofixStatus
from .message import get_ticket_heplers, send_msg_2_qywx
from .models import RedisAutofixCore, RedisAutofixCtl, RedisIgnoreAutofix

logger = logging.getLogger("root")

_MONGO_FAULT_TYPES = {MachineType.MONGOS.value, MachineType.MONGODB.value, MachineType.MONOG_CONFIG.value} | {
    role.value for role in MachineTypeInstanceRoleMap[MachineType.MONGODB]
}
_MONGO_MONGOD_ROLES = {role.value for role in MachineTypeInstanceRoleMap[MachineType.MONGODB]} | {
    role.value for role in MachineTypeInstanceRoleMap[MachineType.MONOG_CONFIG]
}


def is_failover_drill_cluster(immute_domain: str) -> bool:
    """演练集群只认已启用演练配置中指定的 cluster_domain"""
    if not immute_domain:
        return False
    return FailoverDrillConfig.objects.filter(switch_flag=True, cluster_domain=immute_domain).exists()


def build_failed_only_send_msg_config() -> dict:
    """演练单据仅在失败、待执行(人工确认 TODO)时发送企微，审批/成功等其余状态不发送。"""
    notify_statuses = {TicketStatus.FAILED.value, TicketStatus.TODO.value}
    return {
        status: {MsgType.RTX.value: True} if status in notify_statuses else {} for status in TicketStatus.get_values()
    }


def mongodb_autofix_enabled() -> bool:
    """Mongo 自愈总开关。读失败视为关闭，避免 Redis 侧把故障静默丢掉。"""
    try:
        from backend.db_services.mongodb.autofix.ctl import is_autofix_enabled

        return is_autofix_enabled()
    except Exception as exc:  # noqa: BLE001
        logger.warning("read mongodb autofix switch fail, keep redis mongo ticket path err=%s", exc)
        return False


def generate_autofix_ticket(fault_clusters: QuerySet):
    """自愈创建单据"""
    for cluster in fault_clusters:
        # 目前仅支持这三种架构
        if not is_support_redis_auotfix(cluster.cluster_type):
            logger.info(
                "cluster_autofix_ignore {}, not supported cluster_type {} ".format(
                    cluster.immute_domain, cluster.cluster_type
                )
            )
            cluster.status_version = get_random_string(12)
            cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            cluster.deal_status = AutofixStatus.AF_IGNORE.value
            cluster.save(update_fields=["status_version", "deal_status", "update_at"])
            continue

        # 忽略自愈，支持按集群名配置
        if will_ignore_autofix_by_domain(cluster):
            cluster.status_version = _("ignore_by_ctl:{}".format(get_random_string(12)))
            cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            cluster.deal_status = AutofixStatus.AF_IGNORE.value
            cluster.save(update_fields=["status_version", "deal_status", "update_at"])
            continue

        # 忽略proxy和master 同时挂的情况下的自愈
        if will_ignore_autofix_by_half_switch(cluster):
            cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            cluster.deal_status = AutofixStatus.AF_IGNORE.value
            cluster.save(update_fields=["status_version", "deal_status", "update_at"])
            continue

        # 忽略 一个机器上有多种角色的实例自愈; 理论上不应该存在这种
        if will_ignore_autofix_by_mutil_role(cluster):
            # cluster.status_version = _("ignore_by_mutil_role:{}".format(get_random_string(12)))
            cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            cluster.deal_status = AutofixStatus.AF_IGNORE.value
            cluster.save(update_fields=["status_version", "deal_status", "update_at"])
            continue

        # 如果已经创建了单据，则本次忽略，避免重复提单（实时从DB读取，避免内存缓存）
        # 建议：select_for_update 强一致校验
        from django.db import transaction

        with transaction.atomic():
            cluster_locked = RedisAutofixCore.objects.select_for_update().get(id=cluster.id)
            if cluster_locked.ticket_id and cluster_locked.ticket_id > 0:
                logger.info(
                    "cluster_autofix skip duplicate, {} ticket_id={}".format(
                        cluster.immute_domain, cluster_locked.ticket_id
                    )
                )
                continue
            # 在锁内创建单据

        generate_single_autofix_ticket(cluster)


# 忽略 一个机器上有多种角色的实例自愈; 理论上不应该存在这种
def will_ignore_autofix_by_mutil_role(tofix: RedisAutofixCore):
    cluster = Cluster.objects.prefetch_related("storageinstance_set", "storageinstance_set__machine").get(
        id=tofix.cluster_id
    )
    master_ips = set(
        [
            master.machine.ip
            for master in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value)
        ]
    )
    slave_ips = set(
        [
            slave.machine.ip
            for slave in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_SLAVE.value)
        ]
    )
    slave_ips2 = set(
        [
            obj.as_ejector.get().receiver.machine.ip
            for obj in cluster.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value)
        ]
    )
    mutil_role, diff_slave = {x for x in master_ips if x in slave_ips}, slave_ips ^ slave_ips2
    logger.info(
        """cluster_4_autofix before start check: {}#{}; mutile_role:{},diff_slaves:{};
master_ips:{},slave_ips:{},slave_ips_by_tuple:{}""".format(
            tofix.cluster_id, tofix.immute_domain, mutil_role, diff_slave, master_ips, slave_ips, slave_ips2
        )
    )
    if mutil_role or diff_slave:
        cluster.status_version = _("集群中存在同时是Master和Slave的IP:{} or {}".format(mutil_role, diff_slave))
        msgs, title = {}, _("{} - 🥸🥸忽略自愈🥸🥸".format(cluster.immute_domain))
        msgs[_("BKID")] = cluster.bk_biz_id
        msgs[_("集群类型")] = cluster.cluster_type
        msgs[_("切换来源")] = cluster.switch_source
        msgs[_("故障机S")] = json.dumps(cluster.fault_machines)
        msgs[_("忽略原因")] = _("屮-集群中存在同时是Master和Slave的IP:{} or {}".format(mutil_role, diff_slave))
        send_msg_2_qywx(title, msgs)
        return True
    else:
        return False


# 如果 proxy 和后端master 同时挂， proxy自愈应该忽略
def will_ignore_autofix_by_half_switch(cluster: RedisAutofixCore):
    try:
        half_switch = RedisIgnoreAutofix.objects.filter(
            bk_biz_id=cluster.bk_biz_id,
            cluster_id=cluster.cluster_id,
            instance_type="redis_master",
            create_at__gt=cluster.create_at - datetime.timedelta(minutes=30),
        ).first()
        if half_switch:
            cluster.status_version = _("ignore_by_half_switch:{}".format(half_switch.sw_result))
            msgs, title = {}, _("{} - 🥸忽略自愈🥸".format(cluster.immute_domain))
            msgs[_("BKID")] = cluster.bk_biz_id
            msgs[_("集群类型")] = cluster.cluster_type
            msgs[_("切换来源")] = cluster.switch_source
            msgs[_("故障机S")] = json.dumps(cluster.fault_machines)
            msgs[_("忽略原因")] = _(
                "(30分钟内)Redis部分切换: {}#{}(来源:{}) ".format(
                    half_switch.ip, json.dumps(half_switch.sw_result), half_switch.switch_source
                )
            )
            send_msg_2_qywx(title, msgs)
            return True
        return False
    except RedisIgnoreAutofix.DoesNotExist:
        return False


# 增加支持忽略自愈控制
def will_ignore_autofix_by_domain(cluster: RedisAutofixCore):
    ignore_domains = []
    try:
        ctl_item = RedisAutofixCtl.objects.filter(
            ctl_name=AutofixItem.IGNORE_DOMAINS.value, bk_biz_id=cluster.bk_biz_id
        ).get()
        if ctl_item:
            ignore_domains = json.loads(ctl_item.ctl_value)
    except RedisAutofixCtl.DoesNotExist:
        RedisAutofixCtl.objects.create(
            bk_cloud_id=cluster.bk_cloud_id,
            bk_biz_id=cluster.bk_biz_id,
            ctl_value=json.dumps("[]"),
            ctl_name=AutofixItem.IGNORE_DOMAINS.value,
        ).save()
        return False
    # 在忽略自愈的对象里边，直接返回就是
    if cluster.immute_domain in ignore_domains:
        logger.info(
            "cluster_autofix_ignore {}, admin confied ignore domains {}/{} ".format(
                cluster.immute_domain, cluster.immute_domain, ignore_domains
            )
        )
        msgs, title = {}, _("{} - 🥸忽略自愈🥸".format(cluster.immute_domain))
        msgs[_("BKID")] = cluster.bk_biz_id
        msgs[_("集群类型")] = cluster.cluster_type
        msgs[_("切换来源")] = cluster.switch_source
        msgs[_("故障机S")] = json.dumps(cluster.fault_machines)
        msgs[_("忽略原因")] = _("存在配置了忽略的集群: {} ".format(json.dumps(ignore_domains)))
        send_msg_2_qywx(title, msgs)
        return True
    # 默认发起自愈
    return False


# 独立出来
def generate_single_autofix_ticket(cluster: RedisAutofixCore):
    try:
        fault_machines = json.loads(cluster.fault_machines)
        mongo_takeover = mongodb_autofix_enabled()
        mongos_list, mongod_list, redis_proxies, redis_slaves, cluster_ids = [], [], [], [], [cluster.cluster_id]
        for fault_machine in fault_machines:
            fault_ip = fault_machine["ip"]
            instance_type = fault_machine["instance_type"]
            if mongo_takeover and instance_type in _MONGO_FAULT_TYPES:
                logger.info(
                    "skip mongo fault in redis bill, mongodb autofix enabled {}#{}".format(
                        cluster.immute_domain, fault_ip
                    )
                )
                continue
            fault_obj = Machine.objects.filter(ip=fault_ip, bk_biz_id=cluster.bk_biz_id).get()
            fault_info = {
                "ip": fault_ip,
                "spec_id": fault_obj.spec_id,
                "bk_sub_zone": fault_obj.bk_sub_zone,
                "bk_sub_zone_id": fault_obj.bk_sub_zone_id,
                "city": fault_obj.bk_city.logical_city.name,
                "instance_type": instance_type,
                "spec_config": fault_obj.spec_config,
                "cluster_type": cluster.cluster_type,
                "bk_host_id": fault_obj.bk_host_id,
            }
            if instance_type in [MachineType.TWEMPROXY.value, MachineType.PREDIXY.value]:
                redis_proxies.append(fault_info)
            elif instance_type == MachineType.MONGOS.value:
                mongos_list.append(fault_info)
            elif instance_type in _MONGO_MONGOD_ROLES:
                mongod_list.append(fault_info)
                if cluster.cluster_type == ClusterType.MongoReplicaSet.value:
                    clusters = query_cluster_by_hosts(hosts=[fault_ip])
                    cluster_ids = [cls_obj["cluster_id"] for cls_obj in clusters]
            else:
                if fault_obj.cluster_type == ClusterType.TendisRedisInstance.value:
                    clusters = query_cluster_by_hosts(hosts=[fault_ip])
                    cluster_ids = [cls_obj["cluster_id"] for cls_obj in clusters]
                    cluster.immute_domain = ";".join([cls_obj["cluster"] for cls_obj in clusters])
                redis_slaves.append(fault_info)

        logger.info(
            "cluster_summary_fault {}; proxies:{}, storages:{}".format(
                cluster.immute_domain, redis_proxies, redis_slaves
            )
        )
        if mongos_list or mongod_list:
            logger.info(
                "mongodb cluster_summary_fault {}; cluster_ids:{}; mongos_list:{}, mongod_list:{}".format(
                    cluster.immute_domain, cluster_ids, mongos_list, mongod_list
                )
            )
            try:
                mongo_create_ticket(cluster, cluster_ids, mongos_list, mongod_list)
            except Exception as e:  # pylint: disable=broad-except
                logger.error(
                    "mongodb create autofix ticket for cluster {} , failed : {}".format(cluster.immute_domain, e)
                )
            return
        if not redis_proxies and not redis_slaves:
            logger.info(
                "redis autofix ignore, mongo faults handled by mongodb autofix domain=%s",
                cluster.immute_domain,
            )
            cluster.status_version = get_random_string(12)
            cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
            cluster.deal_status = AutofixStatus.AF_IGNORE.value
            cluster.save(update_fields=["status_version", "deal_status", "update_at"])
            return
        # 只鞥一次高一个角色，，sinc 2025-12-xxs
        if len(redis_slaves) > 0:
            create_ticket(cluster, cluster_ids, [], redis_slaves, InstanceRole.REDIS_SLAVE.value)
        if len(redis_proxies) > 0:
            create_ticket(cluster, cluster_ids, redis_proxies, [], InstanceRole.REDIS_PROXY.value)
    except Exception as e:
        logger.error("create autofix ticket for cluster {} , failed : {}".format(cluster.immute_domain, e))
        cluster.status_version = "create ticket failed by : {}".format(str(e)[:30])
        cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
        cluster.deal_status = AutofixStatus.AF_FAIL.value
        cluster.save(update_fields=["status_version", "deal_status", "update_at"])
        return


def create_ticket(
    cluster: RedisAutofixCore, cluster_ids: list, redis_proxies: list, redis_slaves: list, fix_role: str
):
    """redis自愈创建单据"""
    is_drill_cluster = is_failover_drill_cluster(cluster.immute_domain)
    send_msg_config = build_failed_only_send_msg_config() if is_drill_cluster else None
    details = {
        "ip_source": IpSource.RESOURCE_POOL.value,
        "infos": [],
    }
    if send_msg_config:
        details["send_msg_config"] = send_msg_config
    info = {
        "cluster_ids": cluster_ids,
        "immute_domain": cluster.immute_domain,
        "bk_cloud_id": cluster.bk_cloud_id,
        "bk_biz_id": cluster.bk_biz_id,
        "proxy": redis_proxies,
        "redis_slave": redis_slaves,
        "switch_role": fix_role,  # 兼容整机替换
        "resource_spec": {},
        "need_manual_confirm": not is_drill_cluster,
        "immediate_recycle": is_drill_cluster,
    }
    if fix_role == InstanceRole.REDIS_PROXY.value:
        info["resource_spec"] = {
            "new_proxy": {"spec_id": redis_proxies[0]["spec_id"], "count": len(redis_proxies)}  # proxy的规格id  # 替换的数量
        }
    elif fix_role == InstanceRole.REDIS_SLAVE.value:
        for slave in redis_slaves:
            info["resource_spec"]["redis_slave_{}".format(slave["ip"])] = {
                "spec_id": slave["spec_id"],
                "count": 1,  # 替换的数量
            }
    details["infos"].append(info)
    logger.info("create ticket for cluster {} , details : {}".format(cluster.immute_domain, details))
    ips = ["{}:{}".format(host["instance_type"], host["ip"]) for host in redis_proxies + redis_slaves]

    try:
        redisDBA = DBAdministrator.objects.get(bk_biz_id=cluster.bk_biz_id, db_type=DBType.Redis.value)
    except DBAdministrator.DoesNotExist:
        # 如果不存在，则取默认值
        redisDBA = DBAdministrator.objects.get(bk_biz_id=0, db_type=DBType.Redis.value)

    cluster.update_at = datetime2str(datetime.datetime.now(timezone.utc))
    # 初始化builder类
    try:
        ticket = Ticket.create_ticket(
            bk_biz_id=cluster.bk_biz_id,
            ticket_type=TicketType.REDIS_CLUSTER_AUTOFIX.value,
            creator=redisDBA.users[0],
            remark=_("自动发起-{}（切换来源:{}）".format(ips, cluster.switch_source)),
            details=details,
            send_msg_config=send_msg_config,
            helpers=get_ticket_heplers(),
        )

        cluster.ticket_id = ticket.id
        cluster.status_version = get_random_string(12)
        cluster.deal_status = AutofixStatus.AF_WFLOW.value

        # 更新DB状态
        cluster.save(update_fields=["ticket_id", "status_version", "deal_status", "update_at"])
        logger.info("create ticket for cluster {}, details : {}".format(cluster.immute_domain, details))

        msgs, title = {}, _("{} - 发起自愈".format(cluster.immute_domain))
        msgs[_("BKID")] = cluster.bk_biz_id
        msgs[_("流程ID")] = ticket.id
        msgs[_("集群IDS")] = cluster_ids
        msgs[_("集群类型")] = cluster.cluster_type
        msgs[_("切换来源")] = cluster.switch_source
        msgs[_("故障机S")] = json.dumps(ips)
        send_msg_2_qywx(title, msgs)
    except Exception as e:
        cluster.deal_status = AutofixStatus.AF_FAIL.value
        cluster.status_version = str(e)[:50]
        cluster.save(update_fields=["status_version", "deal_status", "update_at"])
        logger.error(
            "create ticket for cluster {} failed, details : {}::{}".format(
                cluster.immute_domain, details, traceback.format_exc()
            )
        )
