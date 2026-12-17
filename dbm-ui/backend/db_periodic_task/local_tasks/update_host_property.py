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
import logging
import math
import time
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import islice

from blueapps.core.celery.celery import app
from celery.schedules import crontab
from django.core.cache import cache
from django.utils.translation import gettext as _

from backend.components import CCApi
from backend.components.dbresource.client import DBResourceApi
from backend.configuration.tasks.host_operators import reconcile_host_operators
from backend.db_dirty.constants import PoolType
from backend.db_dirty.models import DirtyMachine
from backend.db_meta.models import Machine
from backend.db_periodic_task.local_tasks.context_manager import start_new_span
from backend.db_periodic_task.local_tasks.register import register_periodic_task
from backend.db_periodic_task.utils import TimeUnit, calculate_countdown
from backend.db_proxy.constants import DB_CLOUD_MACHINE_EXPIRE_TIME
from backend.utils.redis import RedisConn

logger = logging.getLogger("root")

DEFAULT_BK_EVENT_TYPES = ["update"]
DEFAULT_BK_FIELDS = [
    "idc_city_id",
    "idc_city_name",
    "bk_host_id",
    "bk_os_name",
    "bk_idc_area",
    "bk_idc_area_id",
    "sub_zone",
    "sub_zone_id",
    "rack",
    "rack_id",
    "bk_svr_device_cls_name",
    "idc_name",
    "idc_id",
    "svr_device_class",
    "bk_cloud_region",
    "bk_cloud_zone",
]


# 需要更新主机的属性
def update_hosts(host_dict, update_map):
    machines_to_update = []

    for host_id, updates in update_map.items():
        host = host_dict.get(host_id)
        if not host:
            continue

        # 确定哪些字段确实需要更新
        updated_fields = {field: value for field, value in updates.items() if hasattr(host, field)}

        if updated_fields:
            for field, value in updated_fields.items():
                setattr(host, field, value)
            machines_to_update.append(host)

    return machines_to_update


@register_periodic_task(run_every=crontab(hour="*/1", minute=0))
def update_host_property():
    """
    更新主机属性：
    第一次拿前一小时的主机更新事件 后面用拿到更新事件的最后一条事件的bk_cursor继续监听获取事件
    """
    try:
        # 初始化请求参数
        params = {"bk_event_types": DEFAULT_BK_EVENT_TYPES, "bk_fields": DEFAULT_BK_FIELDS, "bk_resource": "host"}

        # 检查缓存中的游标
        machine_cursor = cache.get("machine_cursor")
        if not machine_cursor:
            now = datetime.now()
            one_hour_ago = now - timedelta(hours=1)
            params["bk_start_from"] = int(one_hour_ago.timestamp())
        else:
            params["bk_cursor"] = machine_cursor

        # 获取主机更新事件
        results = CCApi.check_host_event(params, use_admin=True)
        # 如果没有监听到事件， 直接返回
        if not results.get("bk_watched"):
            logger.info(_("没有监听到事件"))
            return

        events = results.get("bk_events", [])

        # 获取更新事件最后一条事件的cursor
        if events:
            last_cursor = events[-1].get("bk_cursor", "")
            if last_cursor:
                # 缓存过期时间需大于定时执行时间
                cache.set("machine_cursor", last_cursor, timeout=62 * 60)

        machine_fields = [
            ("bk_os_name", "bk_os_name"),
            ("bk_idc_area", "bk_idc_area"),
            ("bk_idc_area_id", "bk_idc_area_id"),
            ("bk_sub_zone", "sub_zone"),
            ("bk_sub_zone_id", "sub_zone_id"),
            ("bk_rack", "rack"),
            ("bk_rack_id", "rack_id"),
            ("bk_svr_device_cls_name", "bk_svr_device_cls_name"),
            ("bk_city_id", "idc_city_id"),
            ("bk_cloud_region", "bk_cloud_region"),
            ("bk_cloud_zone", "bk_cloud_zone"),
        ]

        dirty_machine_fields = [
            ("os_name", "bk_os_name"),
            ("city", "idc_city_name"),
            ("device_class", "svr_device_class"),
            ("sub_zone", "sub_zone"),
            ("rack_id", "rack_id"),
            ("bk_cloud_region", "bk_cloud_region"),
            ("bk_cloud_zone", "bk_cloud_zone"),
        ]

        host_updates = {
            event["bk_detail"]["bk_host_id"]: {
                # 确保包含_id的字段不为None 否则更新会出错
                field_name: 0
                if (field_name.endswith("_id") and event["bk_detail"].get(detail_name) is None)
                else event["bk_detail"].get(detail_name)
                for field_name, detail_name in machine_fields + dirty_machine_fields
            }
            for event in events
            if "bk_detail" in event and "bk_host_id" in event["bk_detail"]
        }

        # 获取需要更新的主机
        relevant_hosts = host_updates.keys()
        machines = {machine.bk_host_id: machine for machine in Machine.objects.filter(bk_host_id__in=relevant_hosts)}
        dirty_machines = {
            dirty_machine.bk_host_id: dirty_machine
            for dirty_machine in DirtyMachine.objects.filter(bk_host_id__in=relevant_hosts)
        }

        # 批量更新machine属性
        machines_to_update = update_hosts(machines, host_updates)
        if machines_to_update:
            Machine.objects.bulk_update(
                machines_to_update, fields=[field for field, __ in machine_fields if hasattr(Machine, field)]
            )
            for machine in machines_to_update:
                logger.info("Updated Machine ID %s: %s", machine.bk_host_id, machine.ip)

        dirty_machines_to_update = update_hosts(dirty_machines, host_updates)
        if dirty_machines_to_update:
            DirtyMachine.objects.bulk_update(
                dirty_machines_to_update,
                fields=[field for field, __ in dirty_machine_fields if hasattr(DirtyMachine, field)],
            )
            for machine in dirty_machines_to_update:
                logger.info("Updated Dirty Machine ID %s: %s", machine.bk_host_id, machine.ip)

    except Exception as e:
        logger.exception(f"Error during sync_update_host_property: {e}")


def batch_generator_large(queryset, batch_size=500):
    iterator = queryset.iterator()
    while batch := list(islice(iterator, batch_size)):
        yield batch


@register_periodic_task(run_every=crontab(hour=1, minute=10))
def update_all_host_property():
    try:
        machines = Machine.objects.all()
        machine_count = machines.count()
        task_count = machine_count // 500 if not machine_count % 500 else machine_count // 500 + 1

        for index, batch in enumerate(batch_generator_large(machines, 500)):
            countdown = calculate_countdown(count=task_count, index=index, duration=50 * TimeUnit.MINUTE)
            with start_new_span(update_machine_field):
                bk_host_ids = [machine.bk_host_id for machine in batch]
                update_machine_field.apply_async(kwargs={"bk_host_ids": bk_host_ids}, countdown=countdown)

    except Exception as e:
        logger.exception(f"Error during sync_update_host_property: {e}")


@app.task
def update_machine_field(bk_host_ids):
    # 初始化请求参数
    params = {"fields": [*DEFAULT_BK_FIELDS, "operator", "bk_bak_operator"], "page": {"start": 0, "limit": 500}}
    machine_fields = [
        ("bk_os_name", "bk_os_name"),
        ("bk_idc_area", "bk_idc_area"),
        ("bk_idc_area_id", "bk_idc_area_id"),
        ("bk_sub_zone", "sub_zone"),
        ("bk_sub_zone_id", "sub_zone_id"),
        ("bk_rack", "rack"),
        ("bk_rack_id", "rack_id"),
        ("bk_svr_device_cls_name", "bk_svr_device_cls_name"),
        ("bk_city_id", "idc_city_id"),
        ("bk_idc_id", "idc_id"),
        ("bk_idc_name", "idc_name"),
        ("bk_cloud_region", "bk_cloud_region"),
        ("bk_cloud_zone", "bk_cloud_zone"),
    ]

    params["host_property_filter"] = {
        "condition": "AND",
        "rules": [{"field": "bk_host_id", "operator": "in", "value": bk_host_ids}],
    }
    res = CCApi.list_hosts_without_biz(params, use_admin=True)
    host_infos = res.get("info", [])
    machines = Machine.objects.in_bulk(bk_host_ids)
    host_updates = {
        host["bk_host_id"]: {
            # CC 可能为 rack_id 等数字字段返回空字符串。
            field_name: 0
            if field_name.endswith("_id") and host.get(detail_name) in (None, "")
            else host.get(detail_name)
            for field_name, detail_name in machine_fields
            if detail_name in host
        }
        for host in host_infos
    }
    # 批量更新machine属性
    machines_to_update = update_hosts(machines, host_updates)
    if machines_to_update:
        Machine.objects.bulk_update(
            machines_to_update, fields=[field for field, __ in machine_fields if hasattr(Machine, field)]
        )

    # 硬件属性从 CMDB 拉取，主备负责人以 DBM 的 DBA 配置为准。
    reconcile_host_operators(machines, host_infos)


@register_periodic_task(run_every=crontab(hour=1, minute=0))
def sync_machine_ip_cache():
    """
    定期同步machine表来缓存ip
    注：这里缓存只用于存在性判断，并且接受漏判(目前用于reverse api的校验)
    """
    logger.info("begin to cache machine ips...")

    hosts = Machine.objects.all().values("bk_cloud_id", "ip")
    cloud__ips_map = defaultdict(list)
    for host in hosts:
        cloud__ips_map[host["bk_cloud_id"]].append(host["ip"])

    batch_size = 2000
    # 根据云区域分组缓存ip
    for cloud, ips in cloud__ips_map.items():
        tmp_cache_key = f"cache_cloud_machine_tmp_{cloud}"
        cache_key = f"cache_cloud_machine_{cloud}"

        for index in range(0, len(ips), batch_size):
            RedisConn.sadd(tmp_cache_key, *ips[index : index + batch_size])

        RedisConn.rename(tmp_cache_key, cache_key)
        RedisConn.expire(cache_key, DB_CLOUD_MACHINE_EXPIRE_TIME)

    logger.info("cache machine task is finished, number is %s", len(hosts))


@register_periodic_task(run_every=crontab(hour=1, minute=0))
def migrate_hosts_to_pool():
    """
    补录主机池信息，主要是填充在machine / 资源池但没记录到主机池的主机
    这些漏网的主机无法进入主机管控 TODO: 暂不注册到定时任务
    """
    exist_hosts_ids = list(DirtyMachine.objects.all().values_list("bk_host_id", flat=True))

    # 补录machine表中所有主机
    bk_host_ids = list(Machine.objects.all().values_list("bk_host_id", flat=True))
    new_host_ids = list(set(bk_host_ids) - set(exist_hosts_ids))
    new_hosts = [{"bk_host_id": host_id} for host_id in new_host_ids]

    logger.info("machine not in host pool ids: %s", new_hosts)

    size = 200
    batch = math.ceil(len(new_hosts) / size)

    for page in range(0, batch):
        hosts = new_hosts[page * size : (page + 1) * size]
        # dbm主机，先转移到资源池，在更新pool为空字段，表示已占用
        DirtyMachine.hosts_pool_transfer(hosts=list(hosts), pool=PoolType.Resource, operator="admin")
        DirtyMachine.hosts_pool_transfer(hosts=list(hosts), pool="", operator="admin")
        print("machine batch %s 已完成...", page)
        time.sleep(0.01)

    # 补录资源池中所有主机
    params = {"limit": -1, "offset": 0}
    resource_data = DBResourceApi.resource_list(params=params)["details"]
    resource_host_ids = [resource["bk_host_id"] for resource in resource_data]
    new_host_ids = list(set(resource_host_ids) - set(exist_hosts_ids))
    new_hosts = [{"bk_host_id": host_id} for host_id in new_host_ids]

    logger.info("resource not in host pool ids: %s", new_hosts)

    batch = math.ceil(len(new_hosts) / size)
    for page in range(0, batch):
        hosts = new_hosts[page * size : (page + 1) * size]
        # 资源池主机直接导入到资源池
        DirtyMachine.hosts_pool_transfer(hosts=list(hosts), pool=PoolType.Resource, operator="admin")
        print("resource batch %s 已完成...", page)
        time.sleep(0.01)
