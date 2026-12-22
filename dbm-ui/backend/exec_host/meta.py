# -*- coding: utf-8 -*-
from django.utils.translation import gettext as _

from backend.db_meta.models import BKCity, Cluster, Machine
from backend.exec_host.exceptions import ExecHostNotAvailableException


def resolve_host_meta(bk_host_id=None, ip=None, bk_cloud_id=None):
    """从 Machine / CMDB 补全执行机地域与园区。"""
    machine = None
    qs = Machine.objects.select_related("bk_city__logical_city")
    if bk_host_id:
        machine = qs.filter(bk_host_id=bk_host_id).first()
    if not machine and ip and bk_cloud_id is not None:
        machine = qs.filter(ip=ip, bk_cloud_id=bk_cloud_id).first()
    if machine:
        region = ""
        if machine.bk_city_id and machine.bk_city.logical_city_id:
            region = machine.bk_city.logical_city.name or ""
        return {
            "bk_host_id": machine.bk_host_id,
            "ip": machine.ip,
            "bk_cloud_id": machine.bk_cloud_id,
            "region": region,
            "bk_sub_zone": machine.bk_sub_zone or "",
            "bk_sub_zone_id": machine.bk_sub_zone_id or 0,
        }

    if not bk_host_id:
        raise ExecHostNotAvailableException(_("注册 ExecHost 需要 bk_host_id，或 Machine 表中已有对应 IP"))

    info = Machine.get_host_info_from_cmdb(int(bk_host_id))
    city_name = info.get("bk_idc_city_name") or ""
    region = city_name
    bk_city = BKCity.objects.filter(bk_idc_city_name=city_name).select_related("logical_city").first()
    if bk_city and bk_city.logical_city_id:
        region = bk_city.logical_city.name or city_name
    return {
        "bk_host_id": int(info.get("bk_host_id") or bk_host_id),
        "ip": info.get("bk_host_innerip") or ip or "",
        "bk_cloud_id": int(info.get("bk_cloud_id") or bk_cloud_id or 0),
        "region": region,
        "bk_sub_zone": info.get("sub_zone") or "",
        "bk_sub_zone_id": int(info.get("bk_sub_zone_id") or 0),
    }


def cluster_region_and_zone(cluster):
    """解析集群地域与用于就近分配的园区。"""
    region = (getattr(cluster, "region", None) or "").strip()
    sub_zone_id = 0
    cluster_id = getattr(cluster, "id", None) or getattr(cluster, "cluster_id", None)
    if cluster_id:
        try:
            cluster_id = int(cluster_id)
        except (TypeError, ValueError):
            cluster_id = None
    if cluster_id:
        orm_cluster = Cluster.objects.filter(id=cluster_id).first()
        if orm_cluster:
            if not region or region == "default":
                region = (orm_cluster.region or "").strip()
            storage = orm_cluster.storageinstance_set.select_related("machine__bk_city__logical_city").first()
            if storage and storage.machine:
                sub_zone_id = storage.machine.bk_sub_zone_id or 0
                if (not region or region == "default") and storage.machine.bk_city_id:
                    region = storage.machine.bk_city.logical_city.name
    return region, sub_zone_id
