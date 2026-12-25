# -*- coding: utf-8 -*-
"""跨 DB 执行机：长期复用池，任务只占/还并发槽位。"""

from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.db import models
from django.utils.translation import gettext_lazy as _

from backend.bk_web.constants import LEN_LONG, LEN_NORMAL, LEN_SHORT
from backend.bk_web.models import AuditedModel


class ExecHostStatus(StrStructuredEnum):
    DEPLOYING = EnumField("deploying", _("deploying"))
    RUNNING = EnumField("running", _("running"))
    UNAVAILABLE = EnumField("unavailable", _("unavailable"))
    DESTROYING = EnumField("destroying", _("destroying"))
    DESTROYED = EnumField("destroyed", _("destroyed"))


class ExecHostLeaseStatus(StrStructuredEnum):
    ACQUIRED = EnumField("acquired", _("acquired"))
    RELEASED = EnumField("released", _("released"))


class ExecHostScene(StrStructuredEnum):
    MONGODB_DATA_EXPORT = EnumField("mongodb_data_export", _("mongodb_data_export"))
    MONGODB_DTS = EnumField("mongodb_dts", _("mongodb_dts"))
    REDIS_KEYSTAT = EnumField("redis_keystat", _("redis_keystat"))
    REDIS_VALUE_EXTRACT = EnumField("redis_value_extract", _("redis_value_extract"))


class ExecHost(AuditedModel):
    """执行机池：登记后长期复用，按槽位并发执行任务。"""

    name = models.CharField(_("名称"), max_length=LEN_NORMAL, default="")
    bk_biz_id = models.IntegerField(_("业务ID"), default=0)
    bk_cloud_id = models.IntegerField(_("云区域ID"), default=0, db_index=True)
    bk_host_id = models.BigIntegerField(_("主机 ID"), null=True, blank=True, db_index=True)
    status = models.CharField(
        _("状态"),
        max_length=LEN_SHORT,
        choices=ExecHostStatus.get_choices(),
        default=ExecHostStatus.RUNNING.value,
    )
    ip = models.CharField(_("IP"), max_length=LEN_NORMAL, default="", db_index=True)
    region = models.CharField(_("地域"), max_length=LEN_NORMAL, db_index=True, default="")
    bk_sub_zone = models.CharField(_("园区"), max_length=LEN_NORMAL, default="", blank=True)
    bk_sub_zone_id = models.IntegerField(_("园区 ID"), default=0)
    max_slots = models.PositiveIntegerField(_("最大并发槽位"), default=4)
    used_slots = models.PositiveIntegerField(_("已占用槽位"), default=0)
    deploy_path = models.CharField(_("部署路径"), max_length=LEN_LONG, default="")
    version = models.CharField(_("版本"), max_length=LEN_NORMAL, default="")
    db_type = models.CharField(_("数据库类型"), max_length=LEN_NORMAL, default="")
    purpose = models.CharField(_("用途"), max_length=LEN_NORMAL, default="")
    tags = models.JSONField(_("标签"), default=dict)
    remark = models.CharField(_("备注"), max_length=LEN_LONG, default="", blank=True)

    class Meta:
        verbose_name = verbose_name_plural = _("执行机表")
        indexes = [
            models.Index(fields=["bk_cloud_id", "ip"], name="exec_host_cloud_ip_idx"),
            models.Index(fields=["bk_biz_id", "name"], name="exec_host_biz_name_idx"),
        ]

    def __str__(self):
        return f"{self.bk_cloud_id}:{self.ip}"

    @property
    def free_slots(self):
        return max(int(self.max_slots) - int(self.used_slots), 0)


class ExecHostRegionGroup(AuditedModel):
    """可互相共享 ExecHost 的邻近地域组。"""

    name = models.CharField(_("分组名称"), max_length=LEN_NORMAL, unique=True)
    regions = models.JSONField(_("地域列表"), default=list)
    is_enabled = models.BooleanField(_("是否启用"), default=True)

    class Meta:
        verbose_name = verbose_name_plural = _("执行机共享地域组")

    def __str__(self):
        return self.name


class ExecHostLease(AuditedModel):
    """槽位占用租约。同一 (root_id, cluster_id) 只占一次。"""

    exec_host = models.ForeignKey(ExecHost, on_delete=models.PROTECT, related_name="leases")
    root_id = models.CharField(_("流程 root_id"), max_length=LEN_NORMAL, db_index=True)
    ticket_id = models.BigIntegerField(_("单据 ID"), null=True, blank=True, db_index=True)
    scene = models.CharField(_("使用场景"), max_length=LEN_NORMAL, default="")
    cluster_id = models.BigIntegerField(_("目标集群 ID"), default=0)
    status = models.CharField(
        _("状态"),
        max_length=LEN_SHORT,
        choices=ExecHostLeaseStatus.get_choices(),
        default=ExecHostLeaseStatus.ACQUIRED.value,
    )
    released_at = models.DateTimeField(_("释放时间"), null=True, blank=True)

    class Meta:
        unique_together = ("root_id", "cluster_id")
        verbose_name = verbose_name_plural = _("执行机槽位租约")

    def __str__(self):
        return f"{self.root_id}:{self.cluster_id}:{self.status}"
