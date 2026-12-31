# -*- coding: utf-8 -*-
"""注册执行机 元数据：仅业务表 + Machine，不建 Cluster / Entry。"""

import logging

from django.db import transaction
from django.utils.translation import gettext as _

from backend.db_meta import request_validator
from backend.db_meta.api import machine
from backend.db_meta.enums import MachineType
from backend.db_meta.exceptions import DBMetaException
from backend.db_meta.models import Machine
from backend.exec_host.models import ExecHost, ExecHostStatus

logger = logging.getLogger("root")

_ACTIVE_STATUSES = (
    ExecHostStatus.DEPLOYING.value,
    ExecHostStatus.RUNNING.value,
    ExecHostStatus.UNAVAILABLE.value,
    ExecHostStatus.DESTROYING.value,
)


@transaction.atomic
def create(
    bk_biz_id: int,
    bk_cloud_id: int,
    name: str,
    ip: str,
    deploy_path: str = "",
    version: str = "",
    db_type: str = "",
    purpose: str = "",
    tags: dict = None,
    creator: str = "",
    max_slots: int = 4,
    remark: str = "",
    spec_id: int = 0,
    spec_config: dict = None,
) -> ExecHost:
    bk_biz_id = request_validator.validated_integer(bk_biz_id)
    bk_cloud_id = request_validator.validated_integer(bk_cloud_id)
    name = (name or "").strip()
    ip = (ip or "").strip()
    if not name:
        raise DBMetaException(message=_("执行机名称为空"))
    if not ip:
        raise DBMetaException(message=_("执行机 IP 为空"))

    _assert_name_available(bk_biz_id=bk_biz_id, name=name)
    _assert_ip_available_for_exec_host(bk_cloud_id=bk_cloud_id, ip=ip)
    spec_id = int(spec_id or 0)
    spec_config = spec_config or {}
    machine.get_or_create(
        bk_cloud_id=bk_cloud_id,
        machines=[
            {
                "ip": ip,
                "bk_biz_id": bk_biz_id,
                "bk_cloud_id": bk_cloud_id,
                "machine_type": MachineType.EXEC_HOST.value,
                "spec_id": spec_id,
                "spec_config": spec_config,
            }
        ],
        creator=creator,
    )
    machine_obj = (
        Machine.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id).select_related("bk_city__logical_city").first()
    )
    if machine_obj and spec_id and int(machine_obj.spec_id or 0) == 0:
        machine_obj.spec_id = spec_id
        machine_obj.spec_config = spec_config
        machine_obj.save(update_fields=["spec_id", "spec_config", "update_at"])
    region = ""
    if machine_obj and machine_obj.bk_city_id and machine_obj.bk_city.logical_city_id:
        region = machine_obj.bk_city.logical_city.name or ""

    host_fields = {
        "name": name,
        "bk_biz_id": bk_biz_id,
        "bk_cloud_id": bk_cloud_id,
        "bk_host_id": getattr(machine_obj, "bk_host_id", None),
        "status": ExecHostStatus.RUNNING.value,
        "ip": ip,
        "region": region,
        "bk_sub_zone": getattr(machine_obj, "bk_sub_zone", "") or "",
        "bk_sub_zone_id": getattr(machine_obj, "bk_sub_zone_id", 0) or 0,
        "deploy_path": deploy_path or "",
        "version": version or "",
        "db_type": db_type or "",
        "purpose": purpose or "",
        "tags": tags or {},
        "max_slots": max(int(max_slots or 4), 1),
        "used_slots": 0,
        "remark": remark or "",
        "updater": creator,
    }
    _assert_bk_host_id_available(host_fields["bk_host_id"])
    exec_host = ExecHost.objects.create(creator=creator, **host_fields)
    logger.info(_("ExecHost registered: name={} id={} ip={}").format(name, exec_host.id, ip))
    return exec_host


def _assert_name_available(bk_biz_id: int, name: str):
    exists = (
        ExecHost.objects.select_for_update()
        .filter(
            bk_biz_id=bk_biz_id,
            name=name,
            status__in=_ACTIVE_STATUSES,
        )
        .exists()
    )
    if exists:
        raise DBMetaException(message=_("业务 {} 下执行机名称 {} 已存在或正在回收").format(bk_biz_id, name))


def _assert_ip_available_for_exec_host(bk_cloud_id: int, ip: str):
    existing = Machine.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id).first()
    if existing and existing.machine_type != MachineType.EXEC_HOST.value:
        raise DBMetaException(message=_("IP {} 已存在且机型为 {}，禁止注册为执行机").format(ip, existing.machine_type))
    active = (
        ExecHost.objects.select_for_update()
        .filter(ip=ip, bk_cloud_id=bk_cloud_id, status__in=_ACTIVE_STATUSES)
        .first()
    )
    if active:
        raise DBMetaException(
            message=_("IP {} 已有活跃执行机(id={}, name={})，请改用执行机 ID 复用，禁止重复注册").format(ip, active.id, active.name)
        )


def _assert_bk_host_id_available(bk_host_id):
    if not bk_host_id:
        return
    active = ExecHost.objects.select_for_update().filter(bk_host_id=bk_host_id, status__in=_ACTIVE_STATUSES).first()
    if active:
        raise DBMetaException(
            message=_("主机 ID {} 已有活跃执行机(id={}, name={})，禁止重复注册").format(bk_host_id, active.id, active.name)
        )
