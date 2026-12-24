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
import datetime
import itertools
import json
import logging
import time
from collections import defaultdict
from datetime import timedelta

from blueapps.core.celery.celery import app
from celery import current_app, shared_task
from django.core.cache import cache
from django.utils.translation import gettext as _

from backend import env
from backend.components import BKMonitorV3Api
from backend.configuration.constants import DEFAULT_DB_ADMINISTRATORS, PLAT_BIZ_ID, DBType, SystemSettingsEnum
from backend.configuration.models import DBAdministrator, SystemSettings
from backend.constants import CACHE_CLUSTER_STATS
from backend.core.notify.constants import MsgType
from backend.core.notify.handlers import BkChatHandler, CmsiHandler
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster
from backend.db_monitor.constants import (
    CLUSTER_LOAD_QUERY_RANGE_HOURS,
    CLUSTER_LOAD_RULE_DEFAULT_TAG_VALUE,
    CLUSTER_LOAD_RULE_TAG_KEY,
    CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE,
    CLUSTER_TYPE_LOAD_RULES,
    DEFAULT_ALERT_NOTICE,
    EXPORTER_UP_QUERY_TEMPLATE,
    QUERY_TEMPLATE,
    SAME_QUERY_TEMPLATE_CLUSTER_TYPE_MAP,
    UNIFY_QUERY_PARAMS,
    RedisLoadStatus,
    TimeUnit,
)
from backend.db_monitor.exceptions import DutyNoticeScheduleException
from backend.exceptions import ApiResultError

logger = logging.getLogger("celery")


@shared_task
def update_app_policy(bk_biz_id, notify_group_id, db_type):
    """业务监控策略刷新
    当业务运维配置了业务dba时，可调用该task立即下发策略更新
    notify_group_id: 新建的蓝鲸告警组
    """
    from .models import MonitorPolicy, NoticeGroup

    if not notify_group_id:
        logger.error("update_app_policy skip empty notify_group_id: %s", notify_group_id)
        return

    logger.warning(
        "update_app_policy start bk_biz_id=%s, notify_group_id=%s, db_type=%s", bk_biz_id, notify_group_id, db_type
    )

    # TODO: 批量更新，不太适合自定义策略，告警组很难做聚合
    # policies = MonitorPolicy.get_policies(db_type, bk_biz_id)
    # BKMonitorV3Api.update_partial_strategy_v3({
    #     "ids": policies,
    #     "edit_data": {
    #         "notice_group_list": [
    #             monitor_group_id
    #         ]
    #     },
    #     "bk_biz_id": env.DBA_APP_BK_BIZ_ID
    # })

    if bk_biz_id == PLAT_BIZ_ID:
        logger.error("update_app_policy skip built in policy of %s", bk_biz_id)
        return

    # 逐个策略更新
    for policy in MonitorPolicy.objects.filter(db_type=db_type, bk_biz_id=bk_biz_id):
        plat_groups = NoticeGroup.get_groups(PLAT_BIZ_ID, id_name="id")
        plat_group_id = plat_groups.get(policy.db_type)

        old_notify_groups = copy.deepcopy(policy.notify_groups)

        # 移除平台告警组
        if plat_group_id in policy.notify_groups:
            try:
                policy.notify_groups.remove(plat_group_id)
            except ValueError:
                pass

        # 添加目标告警组
        if notify_group_id not in policy.notify_groups:
            policy.notify_groups.append(notify_group_id)

        if set(policy.notify_groups) != set(old_notify_groups):
            logger.warning(
                "update_app_policy update policy=%s, notify_group_id=%s, db_type=%s: %s -> %s",
                policy.name,
                notify_group_id,
                db_type,
                old_notify_groups,
                policy.notify_groups,
            )
            policy.save()
        else:
            logger.warning(
                "update_app_policy skip policy=%s, notify_group_id=%s, db_type=%s",
                policy.name,
                notify_group_id,
                db_type,
            )


@shared_task
def update_db_notice_group(db_type: str):
    """更新DB类型的告警组"""
    from backend.db_monitor.models import NoticeGroup

    for notice_group in NoticeGroup.objects.filter(is_built_in=True, db_type=db_type):
        logger.info("[local_notice_group] update notice group: %s", notice_group.name)
        notice_group.save()


@shared_task
def delete_monitor_duty_rule(db_type: str, monitor_duty_rule_id):
    """解绑相关告警组，删除轮值策略，调用此函数之前保证轮值已从DBM中删除"""
    update_db_notice_group(db_type)

    logger.info("[duty_rule] delete duty rule: %s", monitor_duty_rule_id)

    try:
        BKMonitorV3Api.delete_duty_rules({"ids": [monitor_duty_rule_id], "bk_biz_ids": [env.DBA_APP_BK_BIZ_ID]})
    except (ApiResultError, Exception) as e:
        # 轮值删除错误暂可忽略，因为删除之前已经停用不会生效，并且在DBM数据也清理。只是会在监控平台留下一条脏数据
        logger.error("[duty_rule] error in deleting duty: %s", e)


def query_cluster_exporter_up(db_type, exporter):
    """查询某类集群的 exporter 是否正常"""
    # 获取查询模板
    query_template = EXPORTER_UP_QUERY_TEMPLATE.get(db_type)
    if not query_template:
        logger.error("No query template for cluster type: %s and exporter: %s", db_type, exporter)
        return {}

    # 查询业务固定为DBA，查询时间取模板range
    params = copy.deepcopy(UNIFY_QUERY_PARAMS)
    params["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
    params["end_time"] = int(time.time())
    params["start_time"] = params["end_time"] - int(query_template["range"]) * 60
    params["query_configs"][0]["promql"] = query_template[exporter]

    # 查询exporter up指标
    series = BKMonitorV3Api.unify_query(params)["series"]
    cluster_exporter_up_map = {
        data["dimensions"]["cluster_domain"]: data["datapoints"][0][0] for data in series if data["datapoints"]
    }
    return cluster_exporter_up_map


def query_cap(bk_biz_id, cluster_type, cap_key="used", immute_domains=None):
    """查询某类集群的某种容量: used/total"""

    cluster_type = SAME_QUERY_TEMPLATE_CLUSTER_TYPE_MAP.get(cluster_type, cluster_type)
    query_template = QUERY_TEMPLATE.get(cluster_type)
    if not query_template:
        logger.error("No query template for cluster type: %s", cluster_type)
        return {}

    # now-5/15m ~ now
    end_time = datetime.datetime.now(datetime.timezone.utc)
    start_time = end_time - datetime.timedelta(minutes=query_template["range"])

    params = copy.deepcopy(UNIFY_QUERY_PARAMS)

    # mysql 的指标不连续，使用 "type": "instant" 会导致查询结果为空
    if cluster_type in [ClusterType.TenDBSingle.value, ClusterType.TenDBHA.value, ClusterType.TenDBCluster.value]:
        params.pop("type", "")

    params["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
    params["start_time"] = int(start_time.timestamp())
    params["end_time"] = int(end_time.timestamp())
    filters = 'appid="{}"'.format(bk_biz_id)

    # 获取指定域名的指标数据
    if immute_domains:
        filters = '{}, cluster_domain=~"{}"'.format(filters, "|".join(c for c in immute_domains))
    params["query_configs"][0]["promql"] = query_template[cap_key] % filters

    series = BKMonitorV3Api.unify_query(params)["series"]

    cluster_bytes = {}
    extra_info = defaultdict(dict)
    for serie in series:
        # 集群：cluster_domain | influxdb: instance_host
        cluster_domain = serie["dimensions"]["cluster_domain"]
        datapoints = list(filter(lambda dp: dp[0] is not None, serie["datapoints"]))

        if not datapoints:
            logger.info("No datapoints for cluster: %s -> %s", cluster_domain, serie["datapoints"])
            continue
        cluster_bytes[cluster_domain] = datapoints[-1][0]
        if cluster_type == ClusterType.TenDBHA.value or cluster_type == ClusterType.TenDBSingle.value:
            extra_info[cluster_domain]["mount_point"] = serie["dimensions"].get("mount_point", "")
            extra_info[cluster_domain]["instance_host"] = serie["dimensions"].get("instance", "").split("-")[0]
    return cluster_bytes, extra_info


def is_valid_capacity(used, total) -> bool:
    """校验容量指标是否可用于计算使用率
    total 为 0(如 redis 未设置 maxmemory)或负数(指标异常上报)时无法作为分母
    """
    if used is None or total is None:
        return False
    return used >= 0 and total > 0


def query_cluster_capacity(bk_biz_id, cluster_type):
    """查询集群容量"""

    cluster_cap_bytes = defaultdict(dict)
    domains = list(
        Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=cluster_type)
        .values_list("immute_domain", flat=True)
        .distinct()
    )

    used_data, _ = query_cap(bk_biz_id, cluster_type, "used")
    for cluster, used in used_data.items():
        # 排除无效集群
        if cluster not in domains:
            continue
        cluster_cap_bytes[cluster]["used"] = used

    total_data, _ = query_cap(bk_biz_id, cluster_type, "total")
    for cluster, used in total_data.items():
        # 排除无效集群
        if cluster not in domains:
            continue
        cluster_cap_bytes[cluster]["total"] = used

    return cluster_cap_bytes


def query_capacity_for_clusters(bk_biz_id, cluster_type, immute_domains) -> (dict, list):
    """查询指定的集群的容量"""

    if not immute_domains:
        raise Exception("immute_domains parameter is empty")
    cluster_cap_bytes = defaultdict(dict)
    no_stats = []
    used_data, extra_info = query_cap(bk_biz_id, cluster_type, "used", immute_domains)
    total_data, _ = query_cap(bk_biz_id, cluster_type, "total", immute_domains)
    for cluster in immute_domains:
        if (
            cluster in used_data
            and cluster in total_data
            and cluster in extra_info
            and is_valid_capacity(used_data[cluster], total_data[cluster])
        ):
            cluster_cap_bytes[cluster]["used"] = used_data[cluster]
            cluster_cap_bytes[cluster]["total"] = total_data[cluster]
            cluster_cap_bytes[cluster]["mount_point"] = extra_info[cluster]["mount_point"]
            cluster_cap_bytes[cluster]["host"] = extra_info[cluster]["instance_host"]
            cluster_cap_bytes[cluster]["used_percent"] = "{}%".format(
                round(used_data[cluster] / total_data[cluster] * 100.0, 2)
            )
        else:
            logger.error(
                "No capacity stats for cluster: %s, used: %s, total: %s, mount_point: %s",
                cluster,
                used_data.get(cluster),
                total_data.get(cluster),
                extra_info.get(cluster),
            )
            no_stats.append(cluster)
    return cluster_cap_bytes, no_stats


def _load_cluster_tags(clusters):
    """批量加载集群标签与所属业务，返回 {cluster_domain: {tag_key: set(tag_value)}}"""
    cluster_tags = {}
    cluster_biz_ids = {}
    if not clusters:
        return cluster_tags, cluster_biz_ids

    cluster_qs = Cluster.objects.filter(immute_domain__in=clusters).prefetch_related("tags")
    for cluster in cluster_qs:
        tags = defaultdict(set)
        for tag in cluster.tags.all():
            tags[tag.key].add(tag.value)
        cluster_tags[cluster.immute_domain] = tags
        cluster_biz_ids[cluster.immute_domain] = cluster.bk_biz_id
    return cluster_tags, cluster_biz_ids


def _load_cluster_load_rule_map(cluster_type, biz_ids):
    """批量加载当前集群类型可用的负载规则，返回 {(machine_type, metric): [ClusterLoadRule]}"""
    from backend.db_monitor.models import ClusterLoadRule

    cluster_type_value = getattr(cluster_type, "value", cluster_type)
    try:
        db_type = ClusterType.cluster_type_to_db_type(cluster_type_value)
    except ValueError:
        logger.warning("cluster_type %s has no db_type, skip ClusterLoadRule", cluster_type_value)
        return {}

    biz_id_set = {0, *[int(biz_id) for biz_id in biz_ids if biz_id is not None]}
    rules = ClusterLoadRule.objects.filter(
        is_enabled=True,
        db_type=db_type,
        cluster_type__in=["", cluster_type_value],
        bk_biz_id__in=sorted(biz_id_set),
    ).order_by("-priority", "id")
    rule_map = defaultdict(list)
    for rule in rules:
        rule_map[(rule.machine_type, rule.metric)].append(rule)
    return rule_map


def _resolve_cluster_load_threshold(
    rule_map, cluster_tags, cluster_biz_id, cluster_type, machine, target, check, default_rule
):
    """按 业务/集群类型/标签/优先级 解析阈值，未命中规则时回退默认配置和代码默认值

    匹配键依次为：业务级规则 > 指定 cluster_type 规则 > 标签匹配级别 > priority > 先创建的规则。
    标签匹配级别：
    - 规则未配置 tag_value：0（通用规则）；
    - tag_key 为“优先级”：命中集群“优先级”标签值为 2，P2 默认规则兜底为 1；
    - 其他自定义 tag_key：命中集群同名标签的 tag_value 为 2，未命中不生效。

    集群未打优先级标签时，默认 P2 规则以级别 1 匹配（已打其他优先级但未配置对应规则时也回退 P2），
    不会压过命中真实自定义标签的规则；任何配置在集群上的标签（不受“优先级”限制）都可作为自定义标签生效。
    """
    machine_type = getattr(machine, "value", machine)
    cluster_type_value = getattr(cluster_type, "value", cluster_type)

    priority_values = cluster_tags.get(CLUSTER_LOAD_RULE_TAG_KEY, ())

    best_rule = None
    best_key = None
    for rule in rule_map.get((machine_type, target), []):
        if rule.cluster_type and rule.cluster_type != cluster_type_value:
            continue
        if rule.bk_biz_id and rule.bk_biz_id != cluster_biz_id:
            continue

        if not rule.tag_value:
            tag_match_level = 0
        elif rule.tag_key == CLUSTER_LOAD_RULE_TAG_KEY:
            if rule.tag_value in priority_values:
                tag_match_level = 2
            elif rule.tag_value == CLUSTER_LOAD_RULE_DEFAULT_TAG_VALUE:
                tag_match_level = 1
            else:
                continue
        elif rule.tag_value in cluster_tags.get(rule.tag_key, ()):
            tag_match_level = 2
        else:
            continue

        match_key = (
            1 if rule.bk_biz_id else 0,
            1 if rule.cluster_type else 0,
            tag_match_level,
            rule.priority,
            -getattr(rule, "id", 0),
        )
        if best_key is None or match_key > best_key:
            best_key = match_key
            best_rule = rule

    fallback_rule = default_rule.get(machine, {}) if isinstance(default_rule, dict) else {}
    if not fallback_rule and isinstance(default_rule, dict):
        fallback_rule = default_rule.get(machine_type, {})
    fallback_threshold = fallback_rule.get(target, {}) if isinstance(fallback_rule, dict) else {}
    max_value = fallback_threshold.get("max", check["max"])
    min_value = fallback_threshold.get("min", check["min"])

    if best_rule is not None:
        max_value = best_rule.max_value
        if best_rule.min_value is not None:
            min_value = best_rule.min_value
    return max_value, min_value


def query_cluster_load(cluster_type, clusters, time_range=60) -> (dict, dict):
    """查询集群负载"""

    if cluster_type not in CLUSTER_TYPE_LOAD_RULES:
        raise Exception(_("暂不支持该集群类型的查询: {}").format(cluster_type))

    if not clusters:
        return {}, {}

    common_params = copy.deepcopy(UNIFY_QUERY_PARAMS)
    common_params["bk_biz_id"] = env.DBA_APP_BK_BIZ_ID
    # 默认查询前后1h的数据
    now = datetime.datetime.now(datetime.timezone.utc)
    common_params["end_time"] = int(now.timestamp())
    common_params["start_time"] = int((now - datetime.timedelta(minutes=time_range)).timestamp())

    # 初始化cluster负载数据结构
    load_tpl_map = defaultdict(dict)
    for machine in CLUSTER_TYPE_LOAD_RULES[cluster_type]:
        load_tpl_map[machine].update({index: {} for index in CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE[machine]})
    cluster_load_map = defaultdict(lambda: copy.deepcopy(load_tpl_map))

    cluster_load_rule = SystemSettings.get_setting_value(SystemSettingsEnum.CLUSTER_LOAD_RULE, default={})
    if not isinstance(cluster_load_rule, dict):
        cluster_load_rule = {}

    # 批量查询集群标签和当前可用的负载判定规则
    cluster_tags, cluster_biz_ids = _load_cluster_tags(clusters)
    load_rule_map = _load_cluster_load_rule_map(cluster_type, set(cluster_biz_ids.values()))

    # 批量查询集群负载指标
    for machine in CLUSTER_TYPE_LOAD_RULES[cluster_type]:
        for target, check in CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE[machine].items():

            params = copy.deepcopy(common_params)
            params["query_configs"][0]["promql"] = check["promql"].replace("{cluster_domains}", "|".join(clusters))
            series = BKMonitorV3Api.unify_query(params)["series"]
            # 解析时序数据，默认取第一个数据节点
            for data in series:
                cluster_domain = data["dimensions"].pop("cluster_domain")
                target_value = list(data["dimensions"].values())[0]

                data_point = data["datapoints"][0][0] if data["datapoints"] else None
                if not data_point:
                    continue

                max_value, min_value = _resolve_cluster_load_threshold(
                    load_rule_map,
                    cluster_tags.get(cluster_domain, {}),
                    cluster_biz_ids.get(cluster_domain, 0),
                    cluster_type,
                    machine,
                    target,
                    check,
                    cluster_load_rule,
                )
                # 更新负载数据
                cluster_load_map[cluster_domain][machine][target].update({target_value: data_point})
                # 更新负载状态
                if data_point > max_value:
                    cluster_load_map[cluster_domain][machine][target].update(status=RedisLoadStatus.HIGH.value)
                elif data_point < min_value:
                    cluster_load_map[cluster_domain][machine][target].update(status=RedisLoadStatus.LOW.value)
                else:
                    cluster_load_map[cluster_domain][machine][target].update(status="")

    def __update_cluster_load(data_map, loads):
        status_list = list(set([load["status"] for load in loads.values() if "status" in load]))
        # 任意一个组件有高负载则定义为高负载，所有组件都处于低负载则定义为低负载
        if RedisLoadStatus.HIGH.value in status_list:
            data_map.update(status=RedisLoadStatus.HIGH.value)
        elif len(status_list) == 1 and status_list[0] == RedisLoadStatus.LOW.value:
            data_map.update(status=RedisLoadStatus.LOW.value)
        else:
            data_map.update(status="")

    # 汇总 machine 维度负载状态
    load_status_map = defaultdict(lambda: {m: {} for m in CLUSTER_TYPE_LOAD_RULES[cluster_type]})
    for cluster_domain, machine_loads in cluster_load_map.items():
        for machine, loads in machine_loads.items():
            __update_cluster_load(load_status_map[cluster_domain][machine], loads)
        __update_cluster_load(load_status_map[cluster_domain], load_status_map[cluster_domain])

    return load_status_map, cluster_load_map


def sync_cluster_load_state(bk_biz_id, cluster_type, load_status_map):
    """
    将集群负载判定结果写入集群状态的 ClusterLoadField（未声明该字段的集群类型跳过）。
    每次同步覆盖同业务同类型的全部集群：高/低负载写入，其余状态清除，避免展示过期的负载状态。
    load_status_map 为空通常意味着监控查询无数据（抖动/延迟），此时保留已有状态避免误清。
    """
    # db_meta.api 会间接 import db_monitor.models，模块级 import 会循环引用
    from backend.db_meta.api.cluster_state import ClusterStateService
    from backend.db_meta.api.cluster_state.fields import ClusterLoadField

    if not load_status_map:
        logger.warning("skip sync_cluster_load_state because load_status_map is empty: %s_%s", bk_biz_id, cluster_type)
        return
    if ClusterLoadField.key not in ClusterStateService.get_fields(cluster_type):
        return

    domain_ids = dict(
        Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=cluster_type).values_list("immute_domain", "id")
    )
    values = {}
    for domain, cluster_id in domain_ids.items():
        status = (load_status_map.get(domain) or {}).get("status")
        if status in (RedisLoadStatus.HIGH.value, RedisLoadStatus.LOW.value):
            values[cluster_id] = (status, None)

    ClusterStateService.bulk_mark(ClusterLoadField.key, values)
    ClusterStateService.bulk_unmark(ClusterLoadField.key, set(domain_ids.values()) - set(values))


def sync_cluster_load_by_cluster_type(
    bk_biz_id, cluster_type, time_range_hours=CLUSTER_LOAD_QUERY_RANGE_HOURS, update_state=False
):
    """
    按集群类型查询各集群负载状态
    :param time_range_hours: 负载查询时间窗口(单位: 小时)，默认 24h
    :param update_state: 是否同步写入 ClusterState，仅在固定标准时间窗口下生效；
        查询接口不应更新全局状态，由后台周期任务传 True 刷新
    """
    cluster_domains = list(
        Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=cluster_type)
        .values_list("immute_domain", flat=True)
        .distinct()
    )
    if not cluster_domains:
        return {}, {}
    # 时间窗口(小时)，转换为分钟供底层查询使用
    load_status_map, cluster_load_map = query_cluster_load(
        cluster_type, cluster_domains, time_range=time_range_hours * 60
    )
    if update_state and time_range_hours == CLUSTER_LOAD_QUERY_RANGE_HOURS:
        try:
            sync_cluster_load_state(bk_biz_id, cluster_type, load_status_map)
        except Exception as e:  # pylint: disable=broad-except
            logger.exception("sync_cluster_load_state error: %s_%s -> %s", bk_biz_id, cluster_type, e)
    return load_status_map, cluster_load_map


@shared_task
def sync_cluster_load_state_by_cluster_type(bk_biz_id, cluster_type):
    """后台周期任务：按固定标准时间窗口查询并刷新集群负载状态"""
    return sync_cluster_load_by_cluster_type(
        bk_biz_id,
        cluster_type,
        time_range_hours=CLUSTER_LOAD_QUERY_RANGE_HOURS,
        update_state=True,
    )


@current_app.task
def sync_cluster_stat_by_cluster_type(bk_biz_id, cluster_type):
    """
    按集群类型同步各集群容量状态
    """

    logger.info("sync_cluster_stat_from_monitor started")
    try:
        cluster_stats = query_cluster_capacity(bk_biz_id, cluster_type)
    except Exception as e:
        logger.error("query_cluster_capacity error: %s -> %s", cluster_type, e)
        return {}

    # 计算使用率
    for cluster, cap in cluster_stats.items():
        # 兼容查不到数据的情况
        if not ("used" in cap and "total" in cap):
            continue
        # 跳过容量指标非法的集群，避免单个集群阻断整个业务的容量查询
        if not is_valid_capacity(cap["used"], cap["total"]):
            logger.warning("skip invalid capacity for cluster: %s -> %s", cluster, cap)
            continue
        cap["in_use"] = round(cap["used"] * 100.0 / cap["total"], 2)

    cache.set(
        f"{CACHE_CLUSTER_STATS}_{bk_biz_id}_{cluster_type}", json.dumps(cluster_stats), timeout=2 * TimeUnit.HOUR
    )
    # 写入集群状态表，统一管理
    try:
        sync_cluster_capacity_state(bk_biz_id, cluster_type, cluster_stats)
    except Exception as e:  # pylint: disable=broad-except
        logger.exception("sync_cluster_capacity_state error: %s_%s -> %s", bk_biz_id, cluster_type, e)

    return cluster_stats


def sync_cluster_capacity_state(bk_biz_id, cluster_type, cluster_stats):
    """
    容量写入集群状态的 CapacityField（未声明该字段的集群类型跳过）。
    每次采集覆盖同业务同类型的全部集群：采集到有效容量的写入，其余清除，避免展示过期的容量
    """
    # db_meta.api 会间接 import db_monitor.models，模块级 import 会循环引用
    from backend.db_meta.api.cluster_state import ClusterStateService
    from backend.db_meta.api.cluster_state.fields import CapacityExtra, CapacityField

    if CapacityField.key not in ClusterStateService.get_fields(cluster_type):
        return

    domain_ids = dict(
        Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=cluster_type).values_list("immute_domain", "id")
    )
    values = {
        domain_ids[domain]: (
            round(cap["in_use"]),
            CapacityExtra(used=cap["used"], total=cap["total"], in_use=cap["in_use"]),
        )
        for domain, cap in cluster_stats.items()
        if domain in domain_ids and "in_use" in cap
    }
    ClusterStateService.bulk_mark(CapacityField.key, values)
    ClusterStateService.bulk_unmark(CapacityField.key, set(domain_ids.values()) - set(values))


@shared_task
def send_duty_schedule(db_type):
    """发送轮值排班表"""
    from backend.db_monitor.models import DutyRule

    def __format_arrange_str(rule, arranges):
        # 格式化排版表文本
        date_space = " " * 10  # 2000-01-01
        work_time_space = " " * (max([len(d["work_times"]) for d in arranges]) * 12)  # 00:00--23:59
        content = _("日期{}时段{}轮值人员").format(date_space, work_time_space)
        for arrange in arranges:
            arrange_str = f"{arrange['date']}  {','.join(arrange['work_times'])}  {','.join(arrange['members'])}"
            content += f"\n{arrange_str}"

        # 格式化标题
        now_date = f"{now.month}.{now.day}"
        after_now = now + timedelta(days=notice_after)
        after_date = f"{after_now.month}.{after_now.day}"
        title = _("[{} {}] {}-{} 轮值排班表").format(DBType.get_choice_label(db_type), rule.name, now_date, after_date)

        return title, content

    # 获取对应组件的轮值通知设置
    notice_cfg = SystemSettings.get_setting_value(SystemSettingsEnum.BKM_DUTY_NOTICE.value, default={}).get(db_type)
    if not notice_cfg:
        raise DutyNoticeScheduleException(_("轮值通知配置[{}]不存在").format(db_type))

    # 轮值通知天数包含今天，所以-1
    notice_after = notice_cfg["after"] - 1
    now = datetime.datetime.now(datetime.timezone.utc)

    # 获取有效的轮值规则
    duty_rules = DutyRule.objects.filter(db_type=db_type, is_enabled=True)
    for rule in duty_rules:
        # 获取排班表和接收人
        arranges = rule.get_date_schedule(date=now, after=notice_after)
        members = list(set(itertools.chain(*[a["members"] for a in arranges])))
        if not arranges:
            continue

        # 获取通知内容
        title, arrange_content = __format_arrange_str(rule, arranges)
        # 根据通知渠道进行通知
        msg_types = [msg_type for msg_type in notice_cfg["channels"] if notice_cfg["channels"][msg_type]]
        for msg_type in msg_types:
            receivers = members
            # 企业微信机器人通知，通知人群ID，加上@所有人
            if msg_type == MsgType.WECOM_ROBOT:
                receivers = [notice_cfg["channels"][msg_type]]
                arrange_content += _("\n<@所有人>")

            try:
                if msg_type in BkChatHandler.get_msg_type() and env.BKCHAT_APIGW_DOMAIN:
                    BkChatHandler(title, arrange_content, receivers).send_custom_msg()
                else:
                    CmsiHandler(title, arrange_content, receivers).send_msg(msg_type, context=None)
            except (ApiResultError, Exception) as e:
                logger.error("[%s]send_duty_schedule error: %s", msg_type, e)


@shared_task
def update_dba_notice_group(dba_id: int):
    from backend.db_monitor.models import NoticeGroup

    dba = DBAdministrator.objects.get(id=dba_id)
    receiver_users = dba.users or DEFAULT_DB_ADMINISTRATORS
    try:
        group_name = f"{dba.get_db_type_display()}_DBA"
        group_receivers = [{"id": user, "type": "user"} for user in receiver_users if user]
        logger.info("[local_notice_group] update_or_create notice group: %s", group_name)
        try:
            group = NoticeGroup.objects.get(bk_biz_id=dba.bk_biz_id, db_type=dba.db_type, is_built_in=True)
        except NoticeGroup.DoesNotExist:
            NoticeGroup.objects.create(
                name=group_name,
                receivers=group_receivers,
                details={"alert_notice": DEFAULT_ALERT_NOTICE},
                bk_biz_id=dba.bk_biz_id,
                db_type=dba.db_type,
                is_built_in=True,
            )
        else:
            group.name = group_name
            group.receivers = group_receivers
            if not group.details:
                group.details = {"alert_notice": DEFAULT_ALERT_NOTICE}
            group.save(update_fields=["name", "receivers", "details", "monitor_group_id", "monitor_duty_rule_id"])
    except Exception as e:
        logger.exception("[local_notice_group] update_or_create notice group error: %s", e)


@app.task
def sync_biz_dispatch_policy(bk_biz_id):
    from backend.db_monitor.models import DispatchGroup

    latest_rules = DispatchGroup.get_rules(bk_biz_id)
    try:
        dispatch_group = DispatchGroup.objects.get(bk_biz_id=bk_biz_id)
        logger.info("sync_plat_dispatch_policy: update biz_rules(%s)\n %s \n", bk_biz_id, latest_rules)
        dispatch_group.rules = latest_rules
        dispatch_group.save()
    except DispatchGroup.DoesNotExist:
        logger.info("sync_plat_dispatch_policy: create biz_rules(%s)\n %s \n", bk_biz_id, latest_rules)
        dispatch_group = DispatchGroup(bk_biz_id=bk_biz_id, rules=latest_rules)
        dispatch_group.save()
