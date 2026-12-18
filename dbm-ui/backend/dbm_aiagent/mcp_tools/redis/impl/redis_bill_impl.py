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

import random
import string
from collections import defaultdict
from itertools import chain

from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import FormatType, LevelName
from backend.configuration.constants import AffinityEnum, DBPrivSecurityType, DBType
from backend.configuration.handlers.password import DBPasswordHandler
from backend.db_meta.enums import InstanceRole
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.enums.spec import SpecMachineType
from backend.db_meta.models import AppCache, Cluster, Spec, StorageInstanceTuple
from backend.db_services.dbresource.apply_protocol import MIN_ZONE_COUNT_BY_AFFINITY, RANDOM_REGION
from backend.flow.consts import DEFAULT_DB_MODULE_ID, ClusterRoleEnum, ConfigTypeEnum, RedisCapacityUpdateType
from backend.flow.utils.base.payload_handler import PayloadHandler
from backend.flow.utils.redis.redis_package_resolver import (
    REDIS_PROXY_PKG_TYPES,
    REDIS_STORAGE_PKG_TYPES,
    RedisUpgradePackageResolver,
)
from backend.ticket.builders.common.base import IpSource
from backend.ticket.builders.common.constants import REDIS_PROXY_MIN
from backend.ticket.constants import SwitchConfirmType, TicketType
from backend.ticket.models import Ticket

# redis_cluster_apply 支持克隆申请的集群类型（均为带proxy层的架构）
REDIS_CLUSTER_APPLY_SUPPORTED_TYPES = [
    ClusterType.TendisTwemproxyRedisInstance,
    ClusterType.TwemproxyTendisSSDInstance,
    ClusterType.TendisPredixyRedisCluster,
    ClusterType.TendisPredixyTendisplusCluster,
    ClusterType.TendisPredixyTendisplusInstance,
]

# Redis 相关规格的机器类型：proxy层 + 三类后端存储层（RedisCluster架构复用TendisCache的后端规格，故不单列）
_REDIS_SPEC_MACHINE_TYPES = (
    SpecMachineType.PROXY.value,
    SpecMachineType.TendisTwemproxyRedisInstance.value,
    SpecMachineType.TendisPredixyTendisplusCluster.value,
    SpecMachineType.TwemproxyTendisSSDInstance.value,
)
_MCP_DESC_MARK = "mcp_allow"


def _mcp_allowed_spec_queryset(machine_type: str = ""):
    """启用中、备注(desc)含 mcp_allow（大小写不敏感）的 Redis 规格。"""
    qs = Spec.objects.filter(
        spec_cluster_type=DBType.Redis.value,
        enable=True,
        spec_machine_type__in=_REDIS_SPEC_MACHINE_TYPES,
    ).filter(Q(desc__icontains=_MCP_DESC_MARK))
    mt = (machine_type or "").strip()
    if mt:
        qs = qs.filter(spec_machine_type=mt)
    return qs


def list_redis_specs(machine_type: str = ""):
    """
    列出启用中、备注(desc)含 mcp_allow（大小写不敏感）的 Redis 规格。
    仅返回白名单备注规格，避免名称混乱时全表瞎选。
    """
    qs = _mcp_allowed_spec_queryset(machine_type)

    results = []
    for s in qs.order_by("spec_machine_type", "spec_id"):
        info = s.get_spec_info()
        results.append(
            {
                "spec_id": s.spec_id,
                "spec_name": s.spec_name,
                "machine_type": s.spec_machine_type,
                "cpu": info.get("cpu") or {},
                "mem": info.get("mem") or {},
                "device_class": info.get("device_class") or [],
                "storage_spec": info.get("storage_spec") or [],
                "desc": s.desc or "",
            }
        )
    return {"results": results, "count": len(results)}


def generate_custom_id():
    """生成格式: 6位数字_13位数字_6位数字"""
    part1 = "".join(random.choices(string.digits, k=6))
    part2 = "".join(random.choices(string.digits, k=13))
    part3 = "".join(random.choices(string.digits, k=6))
    return f"{part1}_{part2}_{part3}"


def _validate_new_cluster_name(new_cluster_name, field_name="new_cluster_name"):
    """校验申请单据传入的新集群名，不合法时返回 error dict，合法返回 None。

    集群名最终会被拼成域名 {prefix}.{cluster_name}.{db_app_abbr}.db，
    调用方容易误把"新集群域名"直接当作集群名传进来（如 cache.abc.dba.db），
    这种情况下生成的域名是错的，且单据要到后续校验才报错，这里提前拦掉。

    @param field_name: 出参提示里使用的参数名，不同入口的参数名不一样（new_cluster_name / cluster_name）
    """
    name = (new_cluster_name or "").strip()
    if not name:
        return {"error": "{} 不能为空".format(field_name)}
    if "." in name:
        return {
            "error": "{} {} 不能包含'.'字符，请传入集群名而不是集群域名"
            "（域名由系统按 {{前缀}}.{{集群名}}.{{业务缩写}}.db 自动生成）".format(field_name, new_cluster_name)
        }


def _normalize_cloud_location(bk_cloud_region=None, cloud_zone_list=None):
    """规整云地域、云可用区：去首尾空白，可用区去重保序"""
    region = str(bk_cloud_region or "").strip()
    zones = []
    for zone in cloud_zone_list or []:
        zone = str(zone or "").strip()
        if zone and zone not in zones:
            zones.append(zone)
    return region, zones


def _resolve_source_cloud_location(cluster_obj, machines):
    """取源集群的云地域、云可用区

    存量集群可能还没刷 bk_cloud_region，此时按部署机器的云地域兜底；
    云可用区仍以集群记录为准（空列表表示不限可用区）
    """
    region, zones = _normalize_cloud_location(cluster_obj.bk_cloud_region, cluster_obj.cloud_zone_list)
    if not region:
        for machine in machines:
            machine_region = str(getattr(machine, "bk_cloud_region", "") or "").strip()
            if machine_region:
                region = machine_region
                break
    return region, zones


def _build_cloud_location_spec(bk_cloud_region, cloud_zone_list):
    """构造资源申请 V2 的位置参数（云地域 + 云可用区），为空的条件不下发"""
    location_spec = {}
    if bk_cloud_region:
        location_spec["bk_cloud_region"] = bk_cloud_region
    if cloud_zone_list:
        location_spec["bk_cloud_zone_list"] = cloud_zone_list
    return location_spec


def _validate_cloud_location(disaster_tolerance_level, bk_cloud_region, cloud_zone_list):
    """校验云地域、云可用区与容灾级别是否匹配，不合法返回错误信息，合法返回 None"""
    real_region = "" if bk_cloud_region == RANDOM_REGION else bk_cloud_region
    if cloud_zone_list and not real_region:
        return "指定了云可用区(cloud_zone_list)时必须同时指定云地域(bk_cloud_region)"
    if (
        disaster_tolerance_level in [AffinityEnum.SAME_SUBZONE, AffinityEnum.SAME_SUBZONE_CROSS_SWTICH]
        and not real_region
    ):
        return "容灾级别{}要求指定云地域(bk_cloud_region)".format(disaster_tolerance_level)
    min_zone_count = MIN_ZONE_COUNT_BY_AFFINITY.get(disaster_tolerance_level)
    if min_zone_count and cloud_zone_list and len(cloud_zone_list) < min_zone_count:
        return "容灾级别{}要求至少指定{}个云可用区，当前只有{}个".format(disaster_tolerance_level, min_zone_count, len(cloud_zone_list))
    return None


def _build_redis_cluster_apply_details(
    bk_cloud_id,
    db_app_abbr,
    city_code,
    disaster_tolerance_level,
    cluster_type,
    db_version,
    cluster_name,
    cluster_alias,
    proxy_pwd,
    port,
    proxy_spec_id,
    proxy_count,
    backend_spec_id,
    group_num,
    shard_num,
    apply_clb=False,
    apply_polaris=False,
    bk_cloud_region="",
    cloud_zone_list=None,
):
    """
    组装 REDIS_CLUSTER_APPLY 单据的 details 参数（含 resource_spec）
    供「克隆申请」「全新申请」两种入口共用，避免重复拼装逻辑
    """
    # 规格详情，用于补充resource_spec的展示字段
    proxy_spec = Spec.objects.get(spec_id=proxy_spec_id)
    backend_spec = Spec.objects.get(spec_id=backend_spec_id)

    cloud_zone_list = list(cloud_zone_list or [])
    location_spec = _build_cloud_location_spec(bk_cloud_region, cloud_zone_list)
    return {
        "bk_cloud_id": bk_cloud_id,
        "cap_key": "",
        "proxy_port": port,
        "proxy_pwd": proxy_pwd,
        "db_app_abbr": db_app_abbr,
        # 旧口径城市，兼容未改造完的按城市展示/回填逻辑
        "city_code": city_code,
        "bk_cloud_region": bk_cloud_region,
        "bk_cloud_zone_list": cloud_zone_list,
        "disaster_tolerance_level": disaster_tolerance_level,
        "cluster_type": cluster_type,
        "db_version": db_version,
        "cluster_name": cluster_name,
        "cluster_alias": cluster_alias or cluster_name,
        "ip_source": IpSource.RESOURCE_POOL.value,
        "cluster_shard_num": shard_num,
        "apply_clb": apply_clb,
        "apply_polaris": apply_polaris,
        "resource_spec": {
            "proxy": {
                "count": proxy_count,
                "spec_id": proxy_spec_id,
                "capacity": proxy_spec.capacity,
                "cpu": proxy_spec.cpu,
                "mem": proxy_spec.mem,
                "qps": proxy_spec.qps,
                "spec_name": proxy_spec.spec_name,
                "storage_spec": proxy_spec.storage_spec,
                "affinity": disaster_tolerance_level,
                "location_spec": location_spec,
                "spec_cluster_type": proxy_spec.spec_cluster_type,
                "spec_machine_type": proxy_spec.spec_machine_type,
            },
            "backend_group": {
                "affinity": disaster_tolerance_level,
                "count": group_num,
                "location_spec": location_spec,
                "spec_id": backend_spec_id,
                "spec_info": {
                    "cluster_capacity": backend_spec.capacity * group_num,
                    "cluster_shard_num": shard_num,
                    "machine_pair": group_num,
                    "qps": backend_spec.qps,
                    "spec_name": backend_spec.spec_name,
                },
            },
        },
    }


# 集群部署（克隆申请）
def redis_cluster_apply(
    request,
    bk_biz_id,
    cluster_domain,
    new_cluster_name,
    keep_source_password=False,
    bk_cloud_region=None,
    cloud_zone_list=None,
):
    """
    参照已有集群的部署参数，克隆申请一个新的redis集群
    new_cluster_name为新集群名，由调用方传入，不能与已有集群重名；机器来源固定为资源池，规格/分片数/组数/容灾级别/城市等均与原集群保持一致
    注意：new_cluster_name 必须是"集群名"而不是"集群域名"，不能包含"."字符；
         新集群域名由系统按 {前缀}.{集群名}.{业务缩写}.db 自动生成
    new_cluster_name为新集群名，由调用方传入，不能与已有集群重名；机器来源固定为资源池，规格/分片数/组数/容灾级别/云地域/云可用区等默认与原集群保持一致
    仅支持带proxy层的架构：TwemproxyRedisInstance、TwemproxyTendisSSDInstance、
    PredixyRedisCluster、PredixyTendisplusCluster、PredixyTendisplusInstance
    @param keep_source_password: 新集群的proxy密码是否与源集群保持一致，默认 False（生成新随机密码）；
                                设置为 True 时将复用源集群的proxy密码；若源集群无proxy密码则回退到生成新随机密码
    @param bk_cloud_region: 可选，若指定则覆盖源集群的云地域
    @param cloud_zone_list: 可选，若指定则覆盖源集群的云可用区；传空列表表示不限可用区
    """
    name_err = _validate_new_cluster_name(new_cluster_name)
    if name_err:
        return name_err

    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    if cluster_obj.cluster_type not in REDIS_CLUSTER_APPLY_SUPPORTED_TYPES:
        return {
            "error": "集群类型{}暂不支持通过该工具克隆申请，仅支持: {}".format(
                cluster_obj.cluster_type, [t.value for t in REDIS_CLUSTER_APPLY_SUPPORTED_TYPES]
            )
        }

    if Cluster.objects.filter(
        bk_biz_id=bk_biz_id, cluster_type=cluster_obj.cluster_type, name=new_cluster_name
    ).exists():
        return {"error": "新集群名{}已存在，请更换".format(new_cluster_name)}

    proxy_ins_list = list(cluster_obj.proxyinstance_set.select_related("machine").all())
    if not proxy_ins_list:
        return {"error": "集群{}未找到proxy实例，无法获取部署参数".format(cluster_domain)}

    master_ins_list = list(
        cluster_obj.storageinstance_set.select_related("machine").filter(instance_role=InstanceRole.REDIS_MASTER.value)
    )
    if not master_ins_list:
        return {"error": "集群{}未找到master实例，无法获取部署参数".format(cluster_domain)}

    proxy_spec_id = proxy_ins_list[0].machine.spec_id
    proxy_count = len(proxy_ins_list)

    backend_spec_id = master_ins_list[0].machine.spec_id
    # 机器组数：master去重后的机器数
    master_ips = list(dict.fromkeys([ins.machine.ip for ins in master_ins_list]))
    group_num = len(master_ips)
    # 分片数：master实例总数
    shard_num = len(master_ins_list)
    if (
        cluster_obj.cluster_type
        in (
            ClusterType.TendisPredixyRedisCluster,
            ClusterType.TendisPredixyTendisplusCluster,
        )
        and shard_num < 3
    ):
        return {"error": "源集群分片数 {} < 3，无法克隆该类型集群".format(shard_num)}

    db_app_abbr = AppCache.get_app_attr(bk_biz_id, "db_app_abbr") or str(bk_biz_id)
    city_code = cluster_obj.region
    disaster_tolerance_level = cluster_obj.disaster_tolerance_level
    # 云地域、云可用区未指定时沿用源集群的
    source_region, source_zones = _resolve_source_cloud_location(
        cluster_obj, [ins.machine for ins in chain(proxy_ins_list, master_ins_list)]
    )
    if bk_cloud_region is None:
        bk_cloud_region = source_region
    if cloud_zone_list is None:
        cloud_zone_list = source_zones
    bk_cloud_region, cloud_zone_list = _normalize_cloud_location(bk_cloud_region, cloud_zone_list)
    location_error = _validate_cloud_location(disaster_tolerance_level, bk_cloud_region, cloud_zone_list)
    if location_error:
        return {"error": location_error}
    # 云地域被覆盖成其他地域时，旧口径城市不再沿用源集群，交由元数据层按部署机器回填
    if bk_cloud_region and bk_cloud_region != source_region:
        city_code = ""
    # proxy访问密码：若指定与源集群保持一致则复用源集群proxy密码，否则随机生成
    if keep_source_password:
        source_pwd_map = PayloadHandler.redis_get_cluster_password(cluster=cluster_obj)
        proxy_pwd = source_pwd_map.get("redis_proxy_password", "")
        if not proxy_pwd:
            # 源集群未取到proxy密码，回退到随机生成，避免单据因密码缺失无法继续
            proxy_pwd = DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.REDIS_PASSWORD)
    else:
        # 默认行为：随机生成，满足平台密码强度策略
        proxy_pwd = DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.REDIS_PASSWORD)

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis cluster apply(clone from {}) ticket".format(cluster_domain),
        "ticket_type": TicketType.REDIS_CLUSTER_APPLY,
        "details": _build_redis_cluster_apply_details(
            bk_cloud_id=cluster_obj.bk_cloud_id,
            db_app_abbr=db_app_abbr,
            city_code=city_code,
            disaster_tolerance_level=disaster_tolerance_level,
            cluster_type=cluster_obj.cluster_type,
            db_version=cluster_obj.major_version,
            cluster_name=new_cluster_name,
            cluster_alias=new_cluster_name,
            proxy_pwd=proxy_pwd,
            port=50000,
            proxy_spec_id=proxy_spec_id,
            proxy_count=proxy_count,
            backend_spec_id=backend_spec_id,
            group_num=group_num,
            shard_num=shard_num,
            bk_cloud_region=bk_cloud_region,
            cloud_zone_list=cloud_zone_list,
        ),
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


# 集群部署（全新申请，非克隆）
def redis_cluster_new_apply(
    request,
    bk_biz_id,
    cluster_name,
    cluster_type,
    db_version,
    proxy_spec_id,
    proxy_count,
    backend_spec_id,
    group_num,
    shard_num,
    cluster_alias=None,
    bk_cloud_id=0,
    city_code="",
    bk_cloud_region="",
    cloud_zone_list=None,
    disaster_tolerance_level=AffinityEnum.NONE.value,
    proxy_pwd=None,
    port=50000,
    apply_clb=False,
    apply_polaris=False,
):
    """
    全新申请一个redis集群（不依赖任何已有集群），机器来源固定为资源池
    仅支持带proxy层的架构：TwemproxyRedisInstance、TwemproxyTendisSSDInstance、
    PredixyRedisCluster、PredixyTendisplusCluster、PredixyTendisplusInstance

    @param bk_cloud_region: 云地域，如 ap-shanghai；不传或传空表示不限地域
    @param cloud_zone_list: 云可用区列表；不传或传空表示不限可用区，指定时需同时指定云地域
    @param proxy_spec_id/backend_spec_id: proxy/后端存储 使用的机器规格id
    @param proxy_count: proxy机器数量，至少2台
    @param group_num: 后端机器组数（master去重后的机器对数）
    @param shard_num: 集群总分片数；RedisCluster/Tendisplus集群协议类型要求 >= 3，且不能小于group_num
    @param proxy_pwd: 不传则自动生成满足密码强度策略的随机密码

    注意：cluster_name 必须是"集群名"而不是"集群域名"，不能包含"."字符；
         集群域名由系统按 {前缀}.{集群名}.{业务缩写}.db 自动生成
    """
    name_err = _validate_new_cluster_name(cluster_name, field_name="cluster_name")
    if name_err:
        return name_err

    if cluster_type not in REDIS_CLUSTER_APPLY_SUPPORTED_TYPES:
        return {
            "error": "集群类型{}暂不支持通过该工具申请，仅支持: {}".format(
                cluster_type, [t.value for t in REDIS_CLUSTER_APPLY_SUPPORTED_TYPES]
            )
        }

    if Cluster.objects.filter(bk_biz_id=bk_biz_id, cluster_type=cluster_type, name=cluster_name).exists():
        return {"error": "集群名{}已存在，请更换".format(cluster_name)}

    if proxy_count < REDIS_PROXY_MIN:
        return {"error": "proxy数量至少为{}".format(REDIS_PROXY_MIN)}

    if group_num < 1:
        return {"error": "机器组数(group_num)必须 >= 1"}

    if shard_num < group_num:
        return {"error": "分片数(shard_num) 不能小于机器组数(group_num)"}

    if cluster_type in (ClusterType.TendisPredixyRedisCluster, ClusterType.TendisPredixyTendisplusCluster):
        if shard_num < 3:
            return {"error": "{}集群分片数(shard_num)至少大于3".format(cluster_type)}

    bk_cloud_region, cloud_zone_list = _normalize_cloud_location(bk_cloud_region, cloud_zone_list)
    location_error = _validate_cloud_location(disaster_tolerance_level, bk_cloud_region, cloud_zone_list)
    if location_error:
        return {"error": location_error}

    db_app_abbr = AppCache.get_app_attr(bk_biz_id, "db_app_abbr") or str(bk_biz_id)
    proxy_pwd = proxy_pwd or DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.REDIS_PASSWORD)

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis cluster new apply ticket",
        "ticket_type": TicketType.REDIS_CLUSTER_APPLY,
        "details": _build_redis_cluster_apply_details(
            bk_cloud_id=bk_cloud_id,
            db_app_abbr=db_app_abbr,
            city_code=city_code,
            bk_cloud_region=bk_cloud_region,
            cloud_zone_list=cloud_zone_list,
            disaster_tolerance_level=disaster_tolerance_level,
            cluster_type=cluster_type,
            db_version=db_version,
            cluster_name=cluster_name,
            cluster_alias=cluster_alias,
            proxy_pwd=proxy_pwd,
            port=port,
            proxy_spec_id=proxy_spec_id,
            proxy_count=proxy_count,
            backend_spec_id=backend_spec_id,
            group_num=group_num,
            shard_num=shard_num,
            apply_clb=apply_clb,
            apply_polaris=apply_polaris,
        ),
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


# 主从克隆申请：参照已有主从，克隆申请一个新的redis主从
REDIS_INS_APPLY_SUPPORTED_TYPES = [ClusterType.TendisRedisInstance]


def _get_redis_databases(cluster: Cluster) -> int:
    """读取源 redis 主从集群配置里的 databases（db 数量），读不到时回退到默认 16"""
    try:
        resp = DBConfigApi.query_conf_item(
            params={
                "bk_biz_id": str(cluster.bk_biz_id),
                "level_name": LevelName.CLUSTER.value,
                "level_value": cluster.immute_domain,
                "level_info": {"module": str(DEFAULT_DB_MODULE_ID)},
                "conf_file": cluster.major_version,
                "conf_type": ConfigTypeEnum.DBConf.value,
                "namespace": cluster.cluster_type,
                "format": FormatType.MAP.value,
            }
        )
        return int(resp.get("content", {}).get("databases", 16))
    except Exception:  # noqa: BLE001
        return 16


def redis_ins_apply(
    request,
    bk_biz_id,
    cluster_domain,
    new_cluster_name,
    spec_id=None,
    keep_source_password=False,
    master_ip=None,
    bk_cloud_region=None,
    cloud_zone_list=None,
):
    """
    参照已有主从，克隆申请一个新的redis主从（TendisRedisInstance, REDIS_INS_APPLY）

    新集群的单据参数（db_version/port/容灾级别/城市/db数量）与克隆目标实例保持一致。
    注意：new_cluster_name 必须是"集群名"而不是"集群域名"，不能包含"."字符；
         新集群域名由系统按 {前缀}.{集群名}.{业务缩写}.db 自动生成
    新集群的单据参数（db_version/port/容灾级别/云地域/云可用区/db数量）与克隆目标实例保持一致。
    @param spec_id: 全新机器部署（资源池）时使用的机器规格id；当传入 master_ip 走追加部署模式时本参数忽略
    @param keep_source_password: 新集群的redis密码是否与源集群保持一致，默认 False（生成新随机密码）；
                                设置为 True 时将复用源集群的redis密码；若源集群无redis密码则回退到生成新随机密码
    @param master_ip: 可选，cluster_domain集群下某个已有master的IP。传入时走"追加部署"（append_apply），
                     在该master及其对应slave所在的主机对上追加部署新的redis主从实例，不占用新机器；
                     不传时默认使用资源池全新机器部署
    @param bk_cloud_region: 可选，资源池模式使用的云地域；不传则沿用源集群的云地域（追加部署始终沿用源集群）
    @param cloud_zone_list: 可选，资源池模式使用的云可用区列表；不传则沿用源集群的云可用区，传空列表表示不限可用区
    """
    name_err = _validate_new_cluster_name(new_cluster_name)
    if name_err:
        return name_err

    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    if cluster_obj.cluster_type not in REDIS_INS_APPLY_SUPPORTED_TYPES:
        return {
            "error": "集群类型{}暂不支持通过该工具克隆申请主从，仅支持: {}".format(
                cluster_obj.cluster_type, [t.value for t in REDIS_INS_APPLY_SUPPORTED_TYPES]
            )
        }

    if Cluster.objects.filter(
        bk_biz_id=bk_biz_id, cluster_type=cluster_obj.cluster_type, name=new_cluster_name
    ).exists():
        return {"error": "新集群名{}已存在，请更换".format(new_cluster_name)}

    master_ins_list = list(
        cluster_obj.storageinstance_set.select_related("machine").filter(instance_role=InstanceRole.REDIS_MASTER.value)
    )
    if not master_ins_list:
        return {"error": "集群{}未找到master实例，无法获取部署参数".format(cluster_domain)}

    db_app_abbr = AppCache.get_app_attr(bk_biz_id, "db_app_abbr") or str(bk_biz_id)
    city_code = cluster_obj.region
    disaster_tolerance_level = cluster_obj.disaster_tolerance_level
    source_region, source_zones = _resolve_source_cloud_location(cluster_obj, [ins.machine for ins in master_ins_list])

    # redis访问密码：若指定与源集群保持一致则复用源集群redis密码，否则随机生成
    if keep_source_password:
        source_pwd_map = PayloadHandler.redis_get_cluster_password(cluster=cluster_obj)
        redis_pwd = source_pwd_map.get("redis_password", "")
        if not redis_pwd:
            redis_pwd = DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.REDIS_PASSWORD)
    else:
        redis_pwd = DBPasswordHandler.get_random_password(security_type=DBPrivSecurityType.REDIS_PASSWORD)

    # 克隆目标实例的 db 数量，保持与源集群一致
    databases = _get_redis_databases(cluster_obj)

    # 新集群的单据参数与源集群保持一致
    details = {
        "bk_cloud_id": cluster_obj.bk_cloud_id,
        "city_code": city_code,
        "cluster_type": cluster_obj.cluster_type,
        "db_app_abbr": db_app_abbr,
        "disaster_tolerance_level": disaster_tolerance_level,
        "redis_pwd": redis_pwd,
        "append_apply": False,
    }

    if master_ip:
        # 追加部署模式：master_ip 必须是 cluster_domain 现有的某个master，
        # 在其与对应slave所在的主机对上追加部署新的redis主从实例（不占用新机器）
        master_ip_map = {ins.machine.ip: ins for ins in master_ins_list}
        master_ins = master_ip_map.get(master_ip)
        if not master_ins:
            return {
                "error": "master_ip {} 不属于集群{}的master实例，请从以下master中选择一个: {}".format(
                    master_ip, cluster_domain, list(master_ip_map.keys())
                )
            }
        slave_tuple = (
            StorageInstanceTuple.objects.select_related("receiver__machine").filter(ejector=master_ins).first()
        )
        if not slave_tuple:
            return {"error": "未找到master {} 对应的slave实例，无法追加部署".format(master_ip)}
        slave_machine = slave_tuple.receiver.machine
        master_machine = master_ins.machine

        backend_group = {
            "master": {
                "ip": master_machine.ip,
                "bk_cloud_id": master_machine.bk_cloud_id,
                "bk_host_id": master_machine.bk_host_id,
            },
            "slave": {
                "ip": slave_machine.ip,
                "bk_cloud_id": slave_machine.bk_cloud_id,
                "bk_host_id": slave_machine.bk_host_id,
            },
        }
        details.update(
            # 追加部署沿用源集群的云地域、云可用区（流程里优先取 infos 内各集群的值）
            bk_cloud_region=source_region,
            bk_cloud_zone_list=source_zones,
            ip_source=IpSource.MANUAL_INPUT.value,
            append_apply=True,
            infos=[{"cluster_name": new_cluster_name, "databases": databases, "backend_group": backend_group}],
        )
    else:
        # 默认：资源池全新机器部署，port/db_version 仅资源池模式需要（追加部署由master实例反推，无需指定）
        if not spec_id:
            return {"error": "全新机器部署模式需要传入 spec_id（机器规格id）"}
        bk_cloud_region = source_region if bk_cloud_region is None else bk_cloud_region
        cloud_zone_list = source_zones if cloud_zone_list is None else cloud_zone_list
        bk_cloud_region, cloud_zone_list = _normalize_cloud_location(bk_cloud_region, cloud_zone_list)
        location_error = _validate_cloud_location(disaster_tolerance_level, bk_cloud_region, cloud_zone_list)
        if location_error:
            return {"error": location_error}
        if bk_cloud_region and bk_cloud_region != source_region:
            # 云地域被覆盖成其他地域时，旧口径城市不再沿用源集群，交由元数据层按部署机器回填
            details["city_code"] = ""
        backend_spec = Spec.objects.get(spec_id=spec_id)
        details.update(
            bk_cloud_region=bk_cloud_region,
            bk_cloud_zone_list=cloud_zone_list,
            ip_source=IpSource.RESOURCE_POOL.value,
            port=cluster_obj.access_port,
            db_version=cluster_obj.major_version,
            infos=[{"cluster_name": new_cluster_name, "databases": databases}],
            resource_spec={
                "backend_group": {
                    "count": 1,
                    "spec_id": spec_id,
                    "cpu": backend_spec.cpu,
                    "mem": backend_spec.mem,
                    "qps": backend_spec.qps,
                    "capacity": backend_spec.capacity,
                    "spec_name": backend_spec.spec_name,
                    "storage_spec": backend_spec.storage_spec,
                    "affinity": disaster_tolerance_level,
                    "labels": [],
                    "label_names": [],
                    "location_spec": _build_cloud_location_spec(bk_cloud_region, cloud_zone_list),
                }
            },
        )

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis ins apply(clone from {}) ticket".format(cluster_domain),
        "ticket_type": TicketType.REDIS_INS_APPLY,
        "details": details,
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


# 集群扩容
def redis_general_scale_down(request, bk_biz_id, cluster_domain, target_group_num):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    if cluster_obj.cluster_type in [ClusterType.TendisPredixyTendisplusCluster, ClusterType.TendisPredixyRedisCluster]:
        return predixy_tendisplus_rediscluster_scale_down(request, bk_biz_id, cluster_domain, target_group_num)
    elif cluster_obj.cluster_type in [
        ClusterType.TendisTwemproxyRedisInstance,
        ClusterType.TwemproxyTendisSSDInstance,
    ]:
        return twemproxy_ssd_cache_scale_down(request, bk_biz_id, cluster_domain, target_group_num)
    else:
        return {"error": "redis_cluster_scale_down tools not support {}".format(cluster_obj.cluster_type)}


def predixy_tendisplus_rediscluster_scale_down(request, bk_biz_id, cluster_domain, target_group_num):
    """
    predixy集群slot迁移扩缩容。 单机分片数不变。
    """
    if target_group_num < 3:
        return {"error": "redis_cluster_scale_down target_group_num must >= 3"}
    # tendisplus分片扩缩容， 对应单据：集群分片变更（Slot迁移）
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    storageinstance_set = cluster_obj.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value).all()

    master_ips = []
    spec_id = 0
    for st in storageinstance_set:
        ip = st.machine.ip
        if ip not in master_ips:
            master_ips.append(ip)
            spec_id = st.machine.spec_id
    spec_mem = int(Spec.objects.get(spec_id=spec_id).get_spec_info().get("mem", {}).get("min", 0))

    current_group_num = len(master_ips)
    current_shard_num = len(storageinstance_set)
    target_shard_num = target_group_num * current_shard_num / current_group_num

    current_capacity = current_group_num * spec_mem
    future_capacity = target_group_num * spec_mem
    infos = []
    # 扩容
    if target_group_num > current_group_num:
        ticket_type = TicketType.REDIS_SHARD_ADD
        # 扩容组数
        count = target_group_num - current_group_num
        #
        infos = [
            {
                "bk_cloud_id": cluster_obj.bk_cloud_id,
                "capacity": current_capacity,
                "cluster_id": cluster_obj.id,
                "db_version": cluster_obj.major_version,
                "future_capacity": future_capacity,
                "group_num": target_group_num,
                "resource_spec": {
                    "backend_group": {"count": count, "label_names": [], "labels": [], "spec_id": spec_id}
                },
                "row_key": generate_custom_id(),
                "shard_num": target_shard_num,
                "update_mode": RedisCapacityUpdateType.SLOT_MIGRATE_UP,
            }
        ]
    # 缩容
    else:
        ticket_type = TicketType.REDIS_SHARD_REDUCE
        infos = [
            {
                "bk_cloud_id": cluster_obj.bk_cloud_id,
                "capacity": current_capacity,
                "cluster_id": cluster_obj.id,
                "current_group_num": current_group_num,
                "db_version": cluster_obj.major_version,
                "future_capacity": future_capacity,
                "group_num": target_group_num,
                "row_key": generate_custom_id(),
                "shard_num": target_shard_num,
                "spec_id": spec_id,
                "update_mode": RedisCapacityUpdateType.SLOT_MIGRATE_DOWN,
            }
        ]

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp {} scale ticket".format(cluster_obj.cluster_type),
        "ticket_type": ticket_type,
        "details": {
            # 扩容
            "infos": infos,
            "ip_source": IpSource.RESOURCE_POOL.value,
        },
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def twemproxy_ssd_cache_scale_down(request, bk_biz_id, cluster_domain, target_group_num):
    """
    twemproxy集群容量变更。 总分片数不变
    """
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    master_ins = cluster_obj.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value).all()

    master_ips = []
    spec_id_statistics = defaultdict(int)
    target_spec_id = ""
    max_spec_id_count = 0
    backend_hosts = []
    for ins in master_ins:
        # 整个集群里的spec_id可能不一样？选用数量最多的那个
        spec_id = ins.machine.spec_id
        spec_id_statistics[spec_id] += 1
        if spec_id_statistics[spec_id] > max_spec_id_count:
            target_spec_id = spec_id

        if ins.machine.ip not in master_ips:
            master_ips.append(ins.machine.ip)
            backend_hosts.append(
                {
                    "ip": ins.machine.ip,
                    "bk_biz_id": bk_biz_id,
                    "bk_host_id": ins.machine.bk_host_id,
                    "bk_cloud_id": cluster_obj.bk_cloud_id,
                }
            )

            slave = StorageInstanceTuple.objects.get(ejector=ins).receiver
            backend_hosts.append(
                {
                    "ip": slave.machine.ip,
                    "bk_biz_id": bk_biz_id,
                    "bk_host_id": slave.machine.bk_host_id,
                    "bk_cloud_id": cluster_obj.bk_cloud_id,
                }
            )

    current_group_num = len(master_ips)
    shard_num = len(master_ins)

    # 如果是扩容,不需要替换机器
    if target_group_num > current_group_num:
        update_mode = RedisCapacityUpdateType.KEEP_CURRENT_MACHINES
        need_apply_machine_group_count = target_group_num - len(master_ips)
        # 扩容置空
        backend_hosts = []
    # 如果是缩容，需要将当前机器下架
    else:
        update_mode = RedisCapacityUpdateType.ALL_MACHINES_REPLACE
        need_apply_machine_group_count = target_group_num

    spec_info = Spec.objects.get(spec_id=target_spec_id)
    spec_mem = int(spec_info.get_spec_info().get("mem", {}).get("min", 0))
    current_capacity = current_group_num * spec_mem
    future_capacity = target_group_num * spec_mem

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp {} scale ticket".format(cluster_obj.cluster_type),
        "ticket_type": TicketType.REDIS_SCALE_UPDOWN,
        "details": {
            "infos": [
                {
                    "bk_cloud_id": cluster_obj.bk_cloud_id,
                    "capacity": current_capacity,
                    "cluster_id": cluster_obj.id,
                    "db_version": cluster_obj.major_version,
                    "display_info": {
                        # "cluster_capacity": 14,
                        "cluster_shard_num": shard_num,
                        "cluster_spec": spec_info.to_dict(),
                        # "cluster_stats": {
                        #     "used": 68100520,
                        #     "total": 15334772736,
                        #     "in_use": 0.44
                        # },
                        "machine_pair_cnt": current_group_num,
                    },
                    "future_capacity": future_capacity,
                    "group_num": target_group_num,
                    "old_nodes": {"backend_hosts": backend_hosts},
                    "online_switch_type": SwitchConfirmType.USER_CONFIRM,
                    "resource_spec": {
                        "backend_group": {
                            "affinity": cluster_obj.disaster_tolerance_level,
                            "count": need_apply_machine_group_count,
                            "label_names": [],
                            "labels": [],
                            "spec_id": target_spec_id,
                        }
                    },
                    "shard_num": shard_num,
                    "update_mode": update_mode,
                }
            ],
            "ip_source": IpSource.RESOURCE_POOL.value,
        },
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


# 主从版集群类型：单机可部署多实例、多个集群，整机替换不支持
REDIS_MASTER_SLAVE_CLUSTER_TYPES = [
    ClusterType.TendisRedisInstance.value,
    ClusterType.TendisTendisSSDInstance.value,
    ClusterType.TendisTendisplusInsance.value,
]


def redis_cluster_cutoff(request, bk_biz_id, cluster_domain, cutoff_ips):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    # 主从版集群一台机器上可能部署多个实例、隶属多个集群，整机替换无法保证一台旧机换一台新机，
    # 会出现承载机器被拆成多个单或漏替换，因此该形态暂不支持通过 MCP 整机替换。
    if cluster_obj.cluster_type in REDIS_MASTER_SLAVE_CLUSTER_TYPES:
        return {"error": "集群 {} 是主从版（{}），暂不支持整机替换，请使用集群版集群或通过页面提单".format(cluster_domain, cluster_obj.cluster_type)}
    cutoff_role_list = []
    spec_info_list = []
    count = len(cutoff_ips)
    resource_spec = {}
    spec_id = ""
    # 校验
    cutoff_ip = cutoff_ips[0]
    if cluster_obj.proxyinstance_set.filter(machine__ip=cutoff_ip):
        cutoff_role = "proxy"
        for ip in cutoff_ips:
            ins = cluster_obj.proxyinstance_set.filter(machine__ip=ip).first()
            if not ins:
                return {"error": "{} 与 {}不是相同角色".format(ip, cutoff_ip)}
            cutoff_role_list.append({"bk_host_id": ins.machine.bk_host_id, "ip": ip, "spec_id": ins.machine.spec_id})
            spec_info = Spec.objects.get(spec_id=ins.machine.spec_id).get_spec_info()
            spec_info["count"] = cluster_obj.proxyinstance_set.count()
            spec_info_list.append({"bk_host_id": ins.machine.bk_host_id, "ip": ip, "spec": spec_info})
            spec_id = ins.machine.spec_id
        resource_spec = {"new_proxy": {"count": count, "label_names": [], "labels": [], "spec_id": spec_id}}
    elif cluster_obj.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value).filter(
        machine__ip=cutoff_ip
    ):
        cutoff_role = "redis_master"
        for ip in cutoff_ips:
            ins = (
                cluster_obj.storageinstance_set.filter(instance_role=InstanceRole.REDIS_MASTER.value)
                .filter(machine__ip=ip)
                .first()
            )
            if not ins:
                return {"error": "{} 与 {}不是相同角色".format(ip, cutoff_ip)}
            cutoff_role_list.append({"bk_host_id": ins.machine.bk_host_id, "ip": ip, "spec_id": ins.machine.spec_id})
            spec_info = Spec.objects.get(spec_id=ins.machine.spec_id).get_spec_info()
            # 这个count应该没什么用,先直接填充，避免因为缺少这个东西报错
            spec_info["count"] = count
            spec_info_list.append({"bk_host_id": ins.machine.bk_host_id, "ip": ip, "spec": spec_info})
            # 补充slave
            slave = StorageInstanceTuple.objects.get(ejector=ins).receiver
            spec_info = Spec.objects.get(spec_id=slave.machine.spec_id).get_spec_info()
            spec_info["count"] = count
            spec_info_list.append({"bk_host_id": slave.machine.bk_host_id, "ip": slave.machine.ip, "spec": spec_info})
            spec_id = ins.machine.spec_id
        resource_spec = {"backend_group": {"count": count, "label_names": [], "labels": [], "spec_id": spec_id}}
    elif cluster_obj.storageinstance_set.filter(instance_role=InstanceRole.REDIS_SLAVE.value).filter(
        machine__ip=cutoff_ip
    ):
        cutoff_role = "redis_slave"
        resource_spec_map = defaultdict(dict)
        for ip in cutoff_ips:
            ins = (
                cluster_obj.storageinstance_set.filter(instance_role=InstanceRole.REDIS_SLAVE.value)
                .filter(machine__ip=ip)
                .first()
            )
            if not ins:
                return {"error": "{} 与 {}不是相同角色".format(ip, cutoff_ip)}
            cutoff_role_list.append({"bk_host_id": ins.machine.bk_host_id, "ip": ip, "spec_id": ins.machine.spec_id})
            spec_info = Spec.objects.get(spec_id=ins.machine.spec_id).get_spec_info()
            spec_info["count"] = count
            spec_info_list.append({"bk_host_id": ins.machine.bk_host_id, "ip": ip, "spec": spec_info})
            resource_spec_map[f"redis_slave_{ip}"] = {
                "count": 1,
                "label_names": [],
                "labels": [],
                "spec_id": ins.machine.spec_id,
            }
        resource_spec = dict(resource_spec_map)
    else:
        return {"error": "{} 不属于集群 {}".format(cutoff_ip, cluster_obj.immute_domain)}
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp {}-{} cutoff".format(cutoff_role, cutoff_ips),
        "ticket_type": TicketType.REDIS_CLUSTER_CUTOFF,
        "details": {
            "infos": [
                {
                    "bk_cloud_id": cluster_obj.bk_cloud_id,
                    "cluster_ids": [cluster_obj.id],
                    "switch_role": cutoff_role,
                    cutoff_role: cutoff_role_list,
                    # 页面展示
                    "old_nodes": {cutoff_role: spec_info_list},
                    "resource_spec": resource_spec,
                }
            ],
            "ip_source": IpSource.RESOURCE_POOL.value,
        },
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_proxy_reduce(request, bk_biz_id, cluster_domain, proxy_change_count):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    cluster_proxy_count = cluster_obj.proxyinstance_set.count()
    count = cluster_proxy_count - proxy_change_count
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp proxy reduce ticket",
        "ticket_type": TicketType.REDIS_PROXY_SCALE_DOWN,
        "details": {
            "infos": [{"cluster_id": cluster_id, "online_switch_type": "user_confirm", "target_proxy_count": count}],
        },
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_proxy_reduce_by_ip(request, bk_biz_id, cluster_domain, reduce_ips):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    proxys = cluster_obj.proxyinstance_set.all()
    count = len(proxys) - len(reduce_ips)
    remark = r"mcp proxy {} reduce ticket".format(reduce_ips)
    if count < 2:
        return {"error": _("缩容后集群proxy小于2，不满足亲和度要求")}
    # 获取主机相关的数据
    proxy_reduced_hosts = []
    for proxy in proxys:
        machine = proxy.machine
        if machine.ip in reduce_ips:
            proxy_reduced_hosts.append(
                {
                    "ip": machine.ip,
                    "bk_biz_id": machine.bk_biz_id,
                    "bk_host_id": machine.bk_host_id,
                    "bk_cloud_id": machine.bk_cloud_id,
                }
            )
    # 检查是否存在传入的IP与集群对应不上的
    if len(reduce_ips) != len(proxy_reduced_hosts):
        for proxy in proxy_reduced_hosts:
            reduce_ips.remove(proxy["ip"])
        return {"error": _("存在不属于集群{}的proxy{}".format(cluster_domain, reduce_ips))}
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": remark,
        "ticket_type": TicketType.REDIS_PROXY_SCALE_DOWN,
        "details": {
            "infos": [
                {
                    "old_nodes": {"proxy_reduced_hosts": proxy_reduced_hosts},
                    "cluster_id": cluster_id,
                    "online_switch_type": "user_confirm",
                    "target_proxy_count": count,
                }
            ],
        },
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_proxy_increase(request, bk_biz_id, cluster_domain, proxy_change_count):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    proxys = cluster_obj.proxyinstance_set.all()
    # 获取spec_id
    spec_id = cluster_obj.proxyinstance_set.first().machine.spec_id
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp proxy increase ticket",
        "ticket_type": TicketType.REDIS_PROXY_SCALE_UP,
        "details": {
            "infos": [
                {
                    "bk_cloud_id": cluster_obj.bk_cloud_id,
                    "cluster_id": cluster_id,
                    "resource_spec": {"proxy": {"count": proxy_change_count, "spec_id": spec_id}},
                    # 用于前端展示的参数
                    "current_proxy_num": len(proxys),
                    "target_proxy_count": len(proxys) + proxy_change_count,
                }
            ],
            "ip_source": IpSource.RESOURCE_POOL.value,
            "shrink_type": "QUANTITY",
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_full_backup(request, bk_biz_id, cluster_domain, backup_type, target):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.REDIS_BACKUP,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp backup ticket",
        "details": {
            "rules": [
                {"backup_type": backup_type, "cluster_id": cluster_id, "domain": cluster_domain, "target": target}
            ]
        },
    }
    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_flush_db(request, bk_biz_id, cluster_domain, is_force, is_backup):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    cluster_type = cluster_obj.cluster_type
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.REDIS_PURGE,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis flushdb ticket",
        "details": {
            "rules": [
                {
                    "force": is_force,
                    "backup": is_backup,
                    "domain": cluster_domain,
                    "db_list": [],
                    "flushall": True,
                    "cluster_id": cluster_id,
                    "cluster_type": cluster_type,
                }
            ]
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_extract_key(request, bk_biz_id, cluster_domain, white_regex, black_regex):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.REDIS_KEYS_EXTRACT,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis extract key ticket",
        "details": {
            "rules": [
                {
                    "domain": cluster_domain,
                    "cluster_id": cluster_id,
                    "black_regex": black_regex,
                    "white_regex": white_regex,
                }
            ]
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_delete_key_by_regex(request, bk_biz_id, cluster_domain, white_regex, black_regex, delete_rate):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.REDIS_KEYS_DELETE,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis delete key ticket",
        "details": {
            "delete_type": "regex",
            "rules": [
                {
                    "domain": cluster_domain,
                    "delete_rate": delete_rate,
                    "cluster_id": cluster_id,
                    "black_regex": black_regex,
                    "white_regex": white_regex,
                }
            ],
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_reinstall_dbmon(request, bk_biz_id, cluster_domain):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    cluster_id = cluster_obj.id
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.REDIS_CLUSTER_REINSTALL_DBMON,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis reinstall dbmon ticket",
        "details": {
            "is_stop": False,
            "bk_cloud_id": cluster_obj.bk_cloud_id,
            "restart_exporter": True,
            "cluster_ids": [cluster_id],
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_version_update_online(request, bk_biz_id, cluster_domain, node_type, target_version):
    pkg_types = REDIS_STORAGE_PKG_TYPES if node_type == ClusterRoleEnum.BACKEND else REDIS_PROXY_PKG_TYPES
    db_version_id = RedisUpgradePackageResolver(pkg_types).resolve_target(target_version).db_version_id
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    # 为了前端展示获取
    current_versions = set()
    ips = set()
    if node_type == ClusterRoleEnum.BACKEND:
        update_instance = cluster_obj.storageinstance_set.all()
    else:
        update_instance = cluster_obj.proxyinstance_set.all()

    for ins in update_instance:
        current_versions.add(ins.version)
        ips.add(ins.machine.ip)
    current_versions = list(current_versions)

    target_versions = [{"ip": ip, "db_version_id": db_version_id} for ip in ips]

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis version update ticket",
        "ticket_type": TicketType.REDIS_VERSION_UPDATE_ONLINE,
        "details": {
            "infos": [
                {
                    "cluster_id": cluster_obj.id,
                    "current_versions": current_versions,
                    "node_type": node_type,
                    "slave_current_versions": [],
                    "target_versions": target_versions,
                }
            ],
            "update_type": "cluster",
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_load_modules(request, bk_biz_id, cluster_domain, modules):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)
    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "ticket_type": TicketType.REDIS_CLUSTER_LOAD_MODULES,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis load modules ticket",
        "details": {
            "infos": [
                {"cluster_id": cluster_obj.id, "db_version": cluster_obj.major_version, "load_modules": modules}
            ],
            "bk_cloud_id": cluster_obj.bk_cloud_id,
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_hotkey_analysis(request, bk_biz_id, cluster_domain, analysis_time, ins):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)

    # 检查ins是否都属于这个集群
    errmsg = []
    cluster_ins = [
        "{}:{}".format(e.machine.ip, e.port)
        for e in chain(cluster_obj.storageinstance_set.all(), cluster_obj.proxyinstance_set.all())
    ]
    errmsg.extend(f"{i}不属于集群{cluster_domain}\n" for i in ins if i not in cluster_ins)
    if len(errmsg) != 0:
        return {"error": str(errmsg)}

    # 如果传参为空，则为所有proxy
    if len(ins) == 0:
        ins = ["{}:{}".format(e.machine.ip, e.port) for e in cluster_obj.proxyinstance_set.all()]

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis analysis hot key ticket",
        "ticket_type": TicketType.REDIS_HOT_KEY_ANALYSIS,
        "details": {
            "analysis_time": analysis_time,
            "bk_cloud_id": cluster_obj.bk_cloud_id,
            "infos": [
                {
                    "cluster_id": cluster_obj.id,
                    "cluster_type": ClusterType.TendisTwemproxyRedisInstance,
                    "immute_domain": cluster_domain,
                    "ins": ins,
                    # "record_id"
                }
            ],
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_memory_analysis(request, bk_biz_id, cluster_domain, ins):
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)

    # 检查ins是否都属于这个集群
    errmsg = []
    cluster_ins = [
        "{}:{}".format(e.machine.ip, e.port)
        for e in chain(cluster_obj.storageinstance_set.all(), cluster_obj.proxyinstance_set.all())
    ]
    errmsg.extend(f"{i}不属于集群{cluster_domain}\n" for i in ins if i not in cluster_ins)
    if len(errmsg) != 0:
        return {"error": str(errmsg)}

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis memory analysis ticket",
        "ticket_type": TicketType.REDIS_KEYSTAT,
        "details": {
            "bk_cloud_id": cluster_obj.bk_cloud_id,
            "analysis_time": 0,
            "infos": [
                {
                    "ins": [{"addr": n} for n in ins],
                    "delimiter": "#@_-",
                    "cluster_id": cluster_obj.id,
                    "cluster_type": cluster_obj.cluster_type,
                    "immute_domain": cluster_obj.immute_domain,
                    "check_last_visit": True,
                }
            ],
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}


def redis_master_slave_switch(request, bk_biz_id, cluster_domain, master_ips):
    """Redis集群主从切换（高危操作）"""
    cluster_obj = Cluster.objects.get(bk_biz_id=bk_biz_id, immute_domain=cluster_domain)

    # 去重，避免重复 IP 重复提单
    unique_master_ips = list(dict.fromkeys(master_ips))

    # 一次性批量查询集群下所有指定 master IP 对应的主从实例对，避免 N+1 查询
    slave_tuples = StorageInstanceTuple.objects.select_related("ejector__machine", "receiver__machine").filter(
        ejector__cluster=cluster_obj,
        ejector__instance_role=InstanceRole.REDIS_MASTER.value,
        ejector__machine__ip__in=unique_master_ips,
    )

    # 构建 master_ip -> slave_ip 映射
    master_slave_map = {tuple_obj.ejector.machine.ip: tuple_obj.receiver.machine.ip for tuple_obj in slave_tuples}

    # 一次性校验所有缺失的 IP，提供更友好的错误信息
    missing_ips = [ip for ip in unique_master_ips if ip not in master_slave_map]
    if missing_ips:
        raise ValueError(f"集群 {cluster_domain} 中无法找到以下 master IP 对应的主从关系: {missing_ips}")

    # 构建主从切换信息
    switch_infos = [
        {"redis_master": master_ip, "redis_slave": master_slave_map[master_ip]} for master_ip in unique_master_ips
    ]

    ticket_param = {
        "bk_biz_id": bk_biz_id,
        "creator": request.user.username,
        "helpers": [],
        "remark": "mcp redis master slave switch ticket (高危操作)",
        "ticket_type": TicketType.REDIS_MASTER_SLAVE_SWITCH,
        "details": {
            "infos": [
                {
                    "cluster_ids": [cluster_obj.id],
                    "pairs": switch_infos,
                    "online_switch_type": "user_confirm",
                }
            ],
        },
    }

    tk = Ticket.create_ticket(**ticket_param)
    return {"bill_id": tk.pk, "bill_url": tk.url}
