# -*- coding: utf-8 -*-
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from backend.exec_host.exceptions import ExecHostNotAvailableException
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostLeaseStatus, ExecHostRegionGroup, ExecHostStatus


def _ticket_id_from_data(data):
    if not data:
        return None
    uid = data.get("uid")
    return uid if isinstance(uid, int) else None


def allowed_regions(target_region: str):
    """返回允许匹配的地域集合。空或 default 表示不按地域过滤。"""
    region = (target_region or "").strip()
    if not region or region == "default":
        return None
    allowed = {region}
    groups = ExecHostRegionGroup.objects.filter(is_enabled=True)
    for group in groups:
        regions = group.regions or []
        if region in regions:
            allowed.update(item for item in regions if item)
    return allowed


def _rank_host(host, target_region, target_sub_zone_id):
    same_region = bool(target_region) and host.region == target_region
    same_zone = bool(target_sub_zone_id) and host.bk_sub_zone_id == target_sub_zone_id
    if same_zone and same_region:
        priority = 0
    elif same_region or not target_region or target_region == "default":
        priority = 1
    else:
        priority = 2
    idle_ratio = host.free_slots / max(int(host.max_slots) or 1, 1)
    return (priority, -idle_ratio, host.used_slots, host.id)


class ExecHostAllocator:
    @classmethod
    def acquire(
        cls,
        bk_cloud_id,
        region,
        root_id,
        ticket_id=None,
        scene="",
        cluster_id=0,
        bk_sub_zone_id=0,
        created_by="system",
        exec_host_id=None,
    ):
        cluster_id = int(cluster_id or 0)
        ticket_id = ticket_id if isinstance(ticket_id, int) else None
        with transaction.atomic():
            existing = (
                ExecHostLease.objects.select_for_update()
                .filter(root_id=root_id, cluster_id=cluster_id)
                .select_related("exec_host")
                .first()
            )
            if existing and existing.status == ExecHostLeaseStatus.ACQUIRED.value:
                return existing.exec_host
            if existing and existing.status == ExecHostLeaseStatus.RELEASED.value:
                return cls._reacquire_lease(existing, created_by)

            if exec_host_id:
                host = ExecHost.objects.select_for_update().filter(id=int(exec_host_id)).first()
                if (
                    not host
                    or host.status != ExecHostStatus.RUNNING.value
                    or host.bk_cloud_id != bk_cloud_id
                    or host.used_slots >= host.max_slots
                ):
                    raise ExecHostNotAvailableException(
                        context={"bk_cloud_id": bk_cloud_id, "region": region or "default"}
                    )
            else:
                allowed = allowed_regions(region)
                qs = ExecHost.objects.select_for_update().filter(
                    bk_cloud_id=bk_cloud_id,
                    status=ExecHostStatus.RUNNING.value,
                    used_slots__lt=F("max_slots"),
                )
                if allowed is not None:
                    qs = qs.filter(region__in=allowed)
                hosts = list(qs)
                if not hosts:
                    raise ExecHostNotAvailableException(
                        context={"bk_cloud_id": bk_cloud_id, "region": region or "default"}
                    )
                hosts.sort(key=lambda item: _rank_host(item, region, bk_sub_zone_id))
                host = hosts[0]
            updated = ExecHost.objects.filter(pk=host.pk, used_slots__lt=F("max_slots")).update(
                used_slots=F("used_slots") + 1
            )
            if not updated:
                raise ExecHostNotAvailableException(
                    context={"bk_cloud_id": bk_cloud_id, "region": region or "default"}
                )
            host.refresh_from_db()
            ExecHostLease.objects.create(
                exec_host=host,
                root_id=root_id,
                ticket_id=ticket_id,
                scene=scene or "",
                cluster_id=cluster_id,
                status=ExecHostLeaseStatus.ACQUIRED.value,
                creator=created_by or "system",
                updater=created_by or "system",
            )
            return host

    @classmethod
    def _reacquire_lease(cls, lease, created_by="system"):
        host = ExecHost.objects.select_for_update().get(pk=lease.exec_host_id)
        if host.status != ExecHostStatus.RUNNING.value or host.used_slots >= host.max_slots:
            raise ExecHostNotAvailableException(
                context={"bk_cloud_id": host.bk_cloud_id, "region": host.region or "default"}
            )
        updated = ExecHost.objects.filter(pk=host.pk, used_slots__lt=F("max_slots")).update(
            used_slots=F("used_slots") + 1
        )
        if not updated:
            raise ExecHostNotAvailableException(
                context={"bk_cloud_id": host.bk_cloud_id, "region": host.region or "default"}
            )
        lease.status = ExecHostLeaseStatus.ACQUIRED.value
        lease.released_at = None
        lease.updater = created_by or "system"
        lease.save(update_fields=["status", "released_at", "updater", "update_at"])
        host.refresh_from_db()
        return host

    @classmethod
    def release_by_root_id(cls, root_id):
        if not root_id:
            return 0
        released = 0
        with transaction.atomic():
            leases = list(
                ExecHostLease.objects.select_for_update()
                .filter(root_id=root_id, status=ExecHostLeaseStatus.ACQUIRED.value)
                .select_related("exec_host")
            )
            now = timezone.now()
            for lease in leases:
                ExecHost.objects.filter(pk=lease.exec_host_id, used_slots__gt=0).update(used_slots=F("used_slots") - 1)
                lease.status = ExecHostLeaseStatus.RELEASED.value
                lease.released_at = now
                lease.save(update_fields=["status", "released_at", "update_at"])
                released += 1
        return released

    @classmethod
    def reacquire_by_root_id(cls, root_id):
        if not root_id:
            return 0
        count = 0
        with transaction.atomic():
            leases = list(
                ExecHostLease.objects.select_for_update()
                .filter(root_id=root_id, status=ExecHostLeaseStatus.RELEASED.value)
                .select_related("exec_host")
            )
            for lease in leases:
                cls._reacquire_lease(lease)
                count += 1
        return count

    @classmethod
    def acquire_for_cluster(cls, cluster, root_id, data, scene, created_by="system", exec_host_id=None):
        from backend.exec_host.meta import cluster_region_and_zone

        region, sub_zone_id = cluster_region_and_zone(cluster)
        cluster_id = getattr(cluster, "id", None) or getattr(cluster, "cluster_id", 0)
        return cls.acquire(
            bk_cloud_id=getattr(cluster, "bk_cloud_id", 0),
            region=region,
            root_id=root_id,
            ticket_id=_ticket_id_from_data(data),
            scene=scene,
            cluster_id=cluster_id,
            bk_sub_zone_id=sub_zone_id,
            created_by=created_by or (data or {}).get("created_by") or "system",
            exec_host_id=exec_host_id,
        )


def snapshot_keystat_pkg():
    from backend.flow.consts import MediumEnum
    from backend.flow.utils.redis.redis_util import get_redis_package_v2_release

    pkg = get_redis_package_v2_release(pkg_type=MediumEnum.RedisKeystat)
    return {"pkg": pkg.name, "pkg_md5": pkg.md5}
