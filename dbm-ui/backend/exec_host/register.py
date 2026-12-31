# -*- coding: utf-8 -*-
from backend.db_proxy.constants import ExtensionType
from backend.db_proxy.models import DBExtension
from backend.exec_host.meta import resolve_host_meta
from backend.exec_host.models import ExecHost, ExecHostStatus

CENTER_TYPES = (ExtensionType.REDIS_KEYSTAT_CENTER, ExtensionType.MONGODB_EXPORT_CENTER)


def import_centers_from_db_extension(username="system"):
    created, skipped = [], []
    qs = DBExtension.objects.filter(extension__in=CENTER_TYPES)
    for ext in qs:
        details = ext.details or {}
        ip = details.get("ip")
        bk_host_id = details.get("bk_host_id")
        if not ip and not bk_host_id:
            skipped.append({"id": ext.id, "reason": "missing ip/bk_host_id"})
            continue
        try:
            meta = resolve_host_meta(bk_host_id=bk_host_id, ip=ip, bk_cloud_id=ext.bk_cloud_id)
        except Exception as err:  # pylint: disable=broad-except
            skipped.append({"id": ext.id, "reason": str(err)})
            continue
        defaults = {
            "name": meta["ip"] or ip or "",
            "bk_cloud_id": ext.bk_cloud_id,
            "ip": meta["ip"] or ip,
            "region": meta["region"] or "",
            "bk_sub_zone": meta["bk_sub_zone"],
            "bk_sub_zone_id": meta["bk_sub_zone_id"],
            "status": ExecHostStatus.RUNNING.value,
            "remark": f"imported from {ext.extension}",
            "updater": username,
        }
        host = (
            ExecHost.objects.filter(bk_host_id=meta["bk_host_id"])
            .exclude(status=ExecHostStatus.DESTROYED.value)
            .first()
        )
        if host:
            for field, value in defaults.items():
                setattr(host, field, value)
            host.save()
            is_created = False
        else:
            host = ExecHost.objects.create(bk_host_id=meta["bk_host_id"], creator=username, **defaults)
            is_created = True
        created.append({"id": host.id, "ip": host.ip, "created": is_created})
    return {"imported": created, "skipped": skipped}
