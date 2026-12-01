# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

资源申请协议适配（v2）

`POST /v2/resource/apply` 的位置口径由请求级 `affinity_dimension` 决定，dbm-ui 只用 cloud 模式：
location_spec 只允许 `bk_cloud_region` / `bk_cloud_zone_list` / `exclude_bk_cloud_zone_list`。
园区口径字段（`city` / `sub_zone_ids` 等）已下线，出现即报错，避免容灾约束被静默放宽。
`bk_cloud_region="default"` 表示地域随机，按「不限地域」处理。
"""
import logging
import uuid
from typing import Any, Dict, List

from django.utils.translation import gettext as _

from backend.components.dbresource.client import DBResourceApi
from backend.db_meta.models.city_map import BKSubzone
from backend.db_services.dbresource.exceptions import ResourceApplyException

logger = logging.getLogger("root")

# 「地域随机」的哨兵值，不是真实地域，用到云地域的场景必须先过滤
RANDOM_REGION = "default"

# 位置主维：云可用区，v2 显式传，避免服务端按园区口径兜底
CLOUD_ZONE_DIMENSION = "bk_cloud_zone"

# 同位置亲和性：必须给云地域
SAME_LOCATION_AFFINITIES = {"SAME_SUBZONE", "SAME_SUBZONE_CROSS_SWTICH"}

# 各亲和性要求的最少可用区数，count>1 时校验指定的可用区列表
MIN_ZONE_COUNT_BY_AFFINITY = {"CROS_SUBZONE": 2, "CROSS_SUBZONE_WEAK": 2, "CROSS_SUBZONE_STRONG": 3}


class CloudZoneIndex(object):
    """一次申请内已登记的云可用区集合，避免逐条查库

    只认登记过云可用区的值：园区 ID / 园区名属于 v1 口径，出现了就由调用方报错。
    """

    def __init__(self):
        self.zones = {
            (row["bk_cloud_zone"] or "").strip()
            for row in BKSubzone.objects.values("bk_cloud_zone")
            if (row["bk_cloud_zone"] or "").strip()
        }


# 已下线的园区口径字段：出现即报错，静默丢弃会放宽容灾约束
LEGACY_LOCATION_FIELDS = ("sub_zone_ids", "exclude_sub_zone_ids", "exclude_rack_ids", "exclude_net_device_ids")


def _coerce_affinity(affinity: Any) -> str:
    """亲和性常量统一成字符串，v2 不会把 None 收成 NONE，需要自己兜底"""
    if affinity is None:
        return ""
    value = getattr(affinity, "value", affinity)
    value = str(value).strip()
    return value


def _build_v2_location_spec(location_spec: Dict[str, Any], index: CloudZoneIndex, group_mark: str) -> Dict[str, Any]:
    """校验并转换 location_spec：只保留云地域 + 云可用区

    三类输入直接报错，避免位置约束被悄悄放宽：园区口径字段（已下线）、
    没登记过的可用区（可能传的是园区 ID）、给了可用区却没给地域。
    """
    legacy = [field for field in LEGACY_LOCATION_FIELDS if location_spec.get(field)]
    city = str(location_spec.get("city") or "").strip()
    if city and city != RANDOM_REGION:
        legacy.append("city")
    if location_spec.get("include_or_exclue") is False:
        legacy.append("include_or_exclue")
    if legacy:
        logger.error("resource apply: %s location_spec still contains legacy fields %s", group_mark, legacy)
        raise ResourceApplyException(_("资源申请参数仍在使用已下线的园区口径字段 {}，请按云地域 + 云可用区重新提单").format(legacy))

    new_location_spec: Dict[str, Any] = {}
    # 地域随机（default）不是真实地域，按没传处理
    region = str(location_spec.get("bk_cloud_region") or "").strip()
    if region and region != RANDOM_REGION:
        new_location_spec["bk_cloud_region"] = region
    else:
        region = ""

    for field in ("bk_cloud_zone_list", "exclude_bk_cloud_zone_list"):
        values = location_spec.get(field) or []
        if isinstance(values, (str, int)):
            values = [values]
        zones = list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))
        unknown = [zone for zone in zones if zone not in index.zones]
        if unknown:
            logger.error("resource apply: cannot resolve cloud zone for %s=%s", field, unknown)
            raise ResourceApplyException(_("资源申请位置解析失败：{} 中的 {} 无法识别为云可用区，请检查园区与可用区的登记关系").format(field, unknown))
        if zones:
            new_location_spec[field] = zones

    if new_location_spec.get("bk_cloud_zone_list") and not region:
        logger.error(
            "resource apply: %s cloud zones %s have no cloud region",
            group_mark,
            new_location_spec["bk_cloud_zone_list"],
        )
        raise ResourceApplyException(_("资源申请位置解析失败：指定了可用区但没有云地域"))

    if not new_location_spec:
        # 随机地域 / 无可用区：不传位置条件即可（等价不限位置）
        logger.info("resource apply: %s has no usable location condition, location_spec is omitted", group_mark)
    return new_location_spec


def _build_v2_current_hosts(current_hosts: List[Dict[str, Any]], group_mark: str) -> List[Dict]:
    """current_hosts 只保留能给出 `bk_cloud_zone` 的主机

    不再从园区 ID 反查可用区：拿不到就直接把这台主机从亲和计算里剔掉，
    避免用推断出来的位置影响整单选机。
    """
    result, dropped = [], []
    for host in current_hosts or []:
        host = dict(host)
        zone = str(host.get("bk_cloud_zone") or "").strip()
        if not zone:
            dropped.append(host.get("ip") or host.get("bk_host_id"))
            continue
        host["bk_cloud_zone"] = zone
        result.append(host)
    if dropped:
        logger.error(
            "resource apply: %s current_hosts %s have no cloud zone, they are ignored in affinity/tolerance",
            group_mark,
            dropped,
        )
    return result


def _validate_cloud_zone_count(new_detail: Dict[str, Any], affinity: str, group_mark: str) -> None:
    """本地提前校验「指定可用区时的数量下限」

    服务端同样会拦，但本地拦下来能直接告诉提单人差什么，不用去翻资源池日志。
    协议里数量校验只在 count > 1 时生效，这里保持一致。
    """
    min_count = MIN_ZONE_COUNT_BY_AFFINITY.get(affinity)
    if not min_count:
        return
    try:
        count = int(new_detail.get("count") or 0)
    except (TypeError, ValueError):
        return
    if count <= 1:
        return
    zones = (new_detail.get("location_spec") or {}).get("bk_cloud_zone_list") or []
    if zones and len(zones) < min_count:
        raise ResourceApplyException(_("亲和性 {} 要求至少指定 {} 个可用区，当前只有 {}").format(affinity, min_count, len(zones)))


def _build_v2_detail(detail: Dict[str, Any], index: CloudZoneIndex) -> Dict[str, Any]:
    """单组申请参数从 v1 结构转成 v2 结构

    `affinity_dimension` 是请求级字段，detail 里不允许出现，这里顺手清掉。
    """
    group_mark = detail.get("group_mark", "")
    new_detail = dict(detail)
    new_detail.pop("affinity_dimension", None)
    affinity = _coerce_affinity(detail.get("affinity"))
    if affinity:
        new_detail["affinity"] = affinity
    else:
        new_detail.pop("affinity", None)

    # 指定主机申请时没有 location_spec，跳过位置转换（也不能给 v2 传 null）
    location_spec = detail.get("location_spec")
    new_detail.pop("location_spec", None)
    if location_spec:
        new_location_spec = _build_v2_location_spec(location_spec, index, group_mark)
        if new_location_spec:
            new_detail["location_spec"] = new_location_spec
        # 解析不出地域（随机地域）且没有可用区时 location_spec 保持缺省：
        # 整组不传等价于「不限位置」，不能塞 "default" 这种假地域
        elif affinity in SAME_LOCATION_AFFINITIES:
            # SAME_* 要求非空 bk_cloud_region，本地给个可读的错误
            raise ResourceApplyException(_("亲和性 {} 要求指定地域，但申请参数里没有可用的云地域").format(affinity))

    if detail.get("current_hosts"):
        new_detail["current_hosts"] = _build_v2_current_hosts(detail["current_hosts"], group_mark)

    _validate_cloud_zone_count(new_detail, affinity, group_mark)

    return new_detail


def build_v2_apply_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """把内部申请参数转成 `/v2/resource/apply` 的入参

    只保留 v2 文档里声明的顶层字段，其余（如 dry_run）按需透传。
    `affinity_dimension` 整单一个值，放在请求顶层。
    """
    index = CloudZoneIndex()
    new_params = dict(params)
    # 位置模式整单统一一个值，放在请求顶层
    new_params["details"] = [_build_v2_detail(detail, index) for detail in params.get("details") or []]
    new_params["affinity_dimension"] = CLOUD_ZONE_DIMENSION
    return new_params


V1_CLOUD_LOCATION_FIELDS = ("bk_cloud_region", "bk_cloud_zone_list", "exclude_bk_cloud_zone_list")


def build_v1_apply_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """v1 申请参数：走 v1 的单据仍用园区口径（city + sub_zone_ids），原样下发

    改造后各单据已恢复成园区口径，这里只做兜底校验：出现云地域/云可用区，
    说明该单据没切到 V2 却用了 V2 口径，直接报错而不是让位置约束被资源池静默忽略。
    """
    for detail in params.get("details") or []:
        location_spec = detail.get("location_spec") or {}
        if any(location_spec.get(field) for field in V1_CLOUD_LOCATION_FIELDS):
            raise ResourceApplyException(
                _("单据 {} 未按资源池 V2 协议申请，但位置参数是云地域/云可用区，请确认是否漏加 V2 标记").format(params.get("bill_type") or "")
            )
    return params


def _build_request_id(payload: Dict[str, Any]) -> str:
    """生成 X-Request-ID

    v2 没有请求号不会选机，这里必须兜底。优先用单据号/任务号拼出来，
    排查时能直接从资源池日志对回 dbm 的单据；都没有才退化成随机值。
    """
    bill_id = str(payload.get("bill_id") or "").strip()
    task_id = str(payload.get("task_id") or "").strip()
    if bill_id and task_id:
        request_id = "dbm-{}-{}".format(bill_id, task_id)
    elif bill_id or task_id:
        request_id = "dbm-{}".format(bill_id or task_id)
    else:
        request_id = "dbm-{}".format(uuid.uuid4().hex)
    return request_id[:64]


def apply_resource(params: Dict[str, Any], raw: bool = True, **kwargs) -> Dict[str, Any]:
    """资源申请统一入口，只走 v2 协议

    v2 需要 X-Request-ID，服务端拿不到请求号不会选机，这里固定生成一个。
    """
    payload = build_v2_apply_params(params)
    headers = {"X-Request-ID": (kwargs.pop("headers", None) or {}).get("X-Request-ID") or _build_request_id(payload)}
    logger.info(
        "resource apply via v2, bill_id=%s task_id=%s request_id=%s groups=%s",
        payload.get("bill_id"),
        payload.get("task_id"),
        headers["X-Request-ID"],
        [_d.get("group_mark") for _d in payload.get("details") or []],
    )
    return DBResourceApi.resource_apply_v2(params=payload, raw=raw, headers=headers, **kwargs)


def normalize_location_zones(source: Dict[str, Any], strict: bool = True) -> List[str]:
    """把位置来源规范化成云可用区列表（ap-xxx-N）

    写集群元数据、资源申请都走这里，保证口径一致。只接受登记过的云可用区：
    园区 ID / 园区名属于已下线的 v1 口径，不再反查，出现即报错。

    兼容两套字段名：集群元数据用 `cloud_zone_list` / `zone_list`，
    location_spec 用 `bk_cloud_zone_list`。

    @param strict: 解析不出来时抛 ValueError。写元数据场景必须为 True，
        避免把园区 ID 之类写进 `Cluster.cloud_zone_list`。
    """
    source = source or {}
    values = source.get("cloud_zone_list") or source.get("bk_cloud_zone_list") or source.get("zone_list") or []
    if not values:
        return []

    index = CloudZoneIndex()
    zones, unresolved = [], []
    for value in values:
        zone = str(value).strip()
        if zone in index.zones:
            zones.append(zone)
        else:
            unresolved.append(zone)

    if unresolved and strict:
        raise ValueError(f"cannot resolve cloud zone for {unresolved}, check BKSubzone")

    return list(dict.fromkeys(zones))
