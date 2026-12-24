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
`bk_cloud_region="default"` 表示地域随机，按「不限地域」处理。
"""
import logging
import uuid
from typing import Any, Dict

from django.utils.translation import gettext as _

from backend.components.dbresource.client import DBResourceApi
from backend.configuration.constants import AffinityEnum
from backend.db_services.dbresource.exceptions import ResourceApplyException

logger = logging.getLogger("root")

# 「地域随机」的哨兵值，不是真实地域，用到云地域的场景必须先过滤
RANDOM_REGION = "default"


def usable_region(*candidates) -> str:
    """按顺序取第一个真实地域。空串和 `default` 都视为没指定。"""
    for value in candidates:
        region = str(value or "").strip()
        if region and region != RANDOM_REGION:
            return region
    return ""


# 位置主维：云可用区，v2 显式传，避免服务端按园区口径兜底
CLOUD_ZONE_DIMENSION = "bk_cloud_zone"

# 各亲和性要求的最少可用区数。服务端按 totalHosts = count + len(current_hosts) 判断，
# totalHosts > 1 且指定了可用区时，列表长度不能低于这里的下限。
MIN_ZONE_COUNT_BY_AFFINITY = {
    AffinityEnum.CROS_SUBZONE: 2,
    AffinityEnum.CROSS_SUBZONE_WEAK: 2,
    AffinityEnum.CROSS_SUBZONE_STRONG: 3,
}


def _affinity_value(affinity) -> str:
    return str(getattr(affinity, "value", affinity) or "")


def _tolerance_is_zero(tolerance) -> bool:
    try:
        return tolerance is not None and float(tolerance) == 0
    except (TypeError, ValueError):
        return False


def min_cloud_zone_count(affinity, total_hosts, tolerance=None) -> int:
    """服务端对非空 bk_cloud_zone_list 的最少条数。totalHosts <= 1 时不限制。"""
    try:
        total_hosts = int(total_hosts or 0)
    except (TypeError, ValueError):
        return 0
    if total_hosts <= 1:
        return 0
    affinity_value = _affinity_value(affinity)
    required = 0
    for key, count in MIN_ZONE_COUNT_BY_AFFINITY.items():
        if _affinity_value(key) == affinity_value:
            required = count
            break
    # CROS_SUBZONE 且 tolerance == 0 时，可用区数还不能少于总机器数
    if affinity_value == _affinity_value(AffinityEnum.CROS_SUBZONE) and _tolerance_is_zero(tolerance):
        required = max(required, total_hosts)
    return required


def cluster_region_parts(cluster) -> tuple:
    """集群可比对的云地域和逻辑城市。default 和空串都视为未指定。"""
    cloud = usable_region(getattr(cluster, "bk_cloud_region", ""))
    city = str(getattr(cluster, "region", "") or "").strip()
    if not city or city == RANDOM_REGION:
        city = ""
    return cloud, city


def cluster_region_label(cluster) -> str:
    """报错文案用的地域名。两边都空时写成「未指定」，避免拼出「地域为的集群」。"""
    cloud, city = cluster_region_parts(cluster)
    return cloud or city or str(_("未指定"))


def clusters_share_region(clusters) -> bool:
    """批量操作的地域是否一致。

    只有 1 个集群时直接通过，单集群没有跨集群地域不一致的问题。
    全部有云地域时比云地域；全部只有逻辑城市时比城市。
    过渡期一边是云地域、一边只有中文城市时，双方都有逻辑城市且城市相同才算一致。
    多个集群里任一侧既没有云地域也没有逻辑城市，不能当成同地域放行。
    """
    clusters = list(clusters or [])
    # 单集群不存在跨集群地域不一致，无地域也不能按批量规则拒单
    if len(clusters) <= 1:
        return True
    parts = [cluster_region_parts(cluster) for cluster in clusters]
    if any(not cloud and not city for cloud, city in parts):
        return False
    clouds = [cloud for cloud, _city in parts]
    cities = [city for _cloud, city in parts]
    if all(clouds):
        return len(set(clouds)) == 1
    if not any(clouds):
        return len(set(cities)) == 1
    if any(not city for city in cities):
        return False
    return len(set(cities)) == 1


def _normalize_location_spec(location_spec: Dict[str, Any]) -> Dict[str, Any]:
    """位置条件只保留云口径：随机地域不下发，空列表不下发"""
    new_location_spec: Dict[str, Any] = {}

    # 地域随机（default）不是真实地域，按没传处理
    region = str(location_spec.get("bk_cloud_region") or "").strip()
    if region and region != RANDOM_REGION:
        new_location_spec["bk_cloud_region"] = region

    for field in ("bk_cloud_zone_list", "exclude_bk_cloud_zone_list"):
        values = location_spec.get(field) or []
        if isinstance(values, (str, int)):
            values = [values]
        zones = list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))
        if zones:
            new_location_spec[field] = zones

    return new_location_spec


def _build_v2_detail(detail: Dict[str, Any]) -> Dict[str, Any]:
    """单组申请参数只归一位置条件，其余字段原样透传"""
    new_detail = dict(detail)
    # `affinity_dimension` 是请求级字段，detail 里出现就清掉
    new_detail.pop("affinity_dimension", None)

    location_spec = detail.get("location_spec") or {}
    new_detail.pop("location_spec", None)
    new_location_spec = _normalize_location_spec(location_spec)
    if new_location_spec:
        new_detail["location_spec"] = new_location_spec

    return new_detail


def validate_v2_apply_params(params: Dict[str, Any]) -> None:
    """灰度期护栏：单据还没全部切 V2 时，提前拦住「园区口径」的申请参数

    删掉这段之后，同样的错误由服务端按协议校验返回 4xx，只是报错没这里具体。
    """
    for detail in params.get("details") or []:
        group_mark = detail.get("group_mark", "")
        location_spec = detail.get("location_spec") or {}
        affinity = detail.get("affinity")

        # 已下线的园区口径字段：出现即说明单据没切干净，静默丢弃会放宽容灾约束
        legacy = []
        if location_spec.get("sub_zone_ids"):
            legacy.append("sub_zone_ids")
        if location_spec.get("include_or_exclue") is False:
            legacy.append("include_or_exclue")
        city = str(location_spec.get("city") or "").strip()
        if city and city != RANDOM_REGION:
            legacy.append("city")
        if legacy:
            logger.error("resource apply: %s location_spec still contains legacy fields %s", group_mark, legacy)
            raise ResourceApplyException(_("资源申请参数仍在使用已下线的园区口径字段 {}，请按云地域 + 云可用区重新提单").format(legacy))

        region = str(location_spec.get("bk_cloud_region") or "").strip()
        if region == RANDOM_REGION:
            region = ""
        zones = location_spec.get("bk_cloud_zone_list") or []
        exclude_zones = location_spec.get("exclude_bk_cloud_zone_list") or []
        include_set = {str(zone).strip() for zone in zones if str(zone).strip()}
        exclude_set = {str(zone).strip() for zone in exclude_zones if str(zone).strip()}
        overlap = sorted(include_set & exclude_set)
        if overlap:
            logger.error("resource apply: %s zones appear in both include and exclude lists: %s", group_mark, overlap)
            raise ResourceApplyException(_("可用区 {} 同时出现在包含列表和排除列表中").format(overlap))
        if zones and not region:
            logger.error("resource apply: %s cloud zones %s have no cloud region", group_mark, zones)
            raise ResourceApplyException(_("资源申请位置解析失败：指定了可用区但没有云地域"))
        if affinity in [AffinityEnum.SAME_SUBZONE, AffinityEnum.SAME_SUBZONE_CROSS_SWTICH] and not region:
            raise ResourceApplyException(_("亲和性 {} 要求指定地域，但申请参数里没有可用的云地域").format(affinity))

        try:
            count = int(detail.get("count") or 0)
        except (TypeError, ValueError):
            continue
        current_hosts = detail.get("current_hosts") or []
        total_hosts = count + len(current_hosts)
        min_zone_count = min_cloud_zone_count(affinity, total_hosts, detail.get("tolerance"))
        if min_zone_count and zones and len(zones) < min_zone_count:
            raise ResourceApplyException(
                _("亲和性 {} 要求至少指定 {} 个可用区，当前只有 {}").format(affinity, min_zone_count, len(zones))
            )


def build_v2_apply_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """把内部申请参数转成 `/v2/resource/apply` 的入参

    只保留 v2 文档里声明的顶层字段，其余（如 dry_run）按需透传。
    `affinity_dimension` 整单一个值，放在请求顶层。
    """
    # 灰度期护栏；全部单据切完 V2 后连同 validate_v2_apply_params 一起删掉
    validate_v2_apply_params(params)

    new_params = dict(params)
    new_params["details"] = [_build_v2_detail(detail) for detail in params.get("details") or []]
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
