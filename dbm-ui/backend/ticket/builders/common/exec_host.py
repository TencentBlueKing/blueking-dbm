# -*- coding: utf-8 -*-
"""执行机新增 / 下架单据。新增只走资源池，下架后自动串联主机回收。"""

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from backend import env
from backend.db_meta.enums import ClusterType
from backend.db_meta.exceptions import DBMetaException
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.constants import RESOURCE_POOL_PUBLIC_TYPE, get_resource_pool_types
from backend.exec_host.lifecycle import (
    PREV_STATUS_DETAIL_KEY,
    collect_exec_host_ids,
    lock_exec_hosts_for_destroy,
    merge_exec_host_prev_status,
    unlock_exec_hosts_after_destroy_failure,
    validate_exec_hosts_for_destroy,
)
from backend.flow.engine.controller.base import BaseController
from backend.iam_app.dataclass import ActionEnum
from backend.ticket import builders
from backend.ticket.builders import ResourceApplyParamBuilder, TicketFlowBuilder
from backend.ticket.builders.common.base import SkipToRepresentationMixin, TicketBaseValidateSerializerMixin
from backend.ticket.constants import TicketFlowStatus, TicketType
from backend.ticket.models import Ticket


class ExecHostApplyDetailSerializer(
    TicketBaseValidateSerializerMixin, SkipToRepresentationMixin, serializers.Serializer
):
    bk_cloud_id = serializers.IntegerField(help_text=_("云区域ID"))
    ip_source = serializers.ChoiceField(
        help_text=_("主机来源，仅支持资源池"),
        choices=IpSource.get_choices(),
        required=False,
        default=IpSource.RESOURCE_POOL.value,
    )
    resource_spec = serializers.JSONField(help_text=_("资源池申请规格，角色固定为 exechost"))
    resource_type = serializers.CharField(
        help_text=_("资源池类型，默认 PUBLIC，可指定 mongodb / redis 等"),
        required=False,
        default=RESOURCE_POOL_PUBLIC_TYPE,
        allow_blank=False,
    )
    max_slots = serializers.IntegerField(help_text=_("最大并发槽位"), required=False, default=4, min_value=1)
    remark = serializers.CharField(help_text=_("备注"), required=False, allow_blank=True, default="")
    name_prefix = serializers.CharField(help_text=_("执行机名称前缀"), required=False, allow_blank=True, default="exec-host")

    def validated_biz_managed(self, attrs):
        # 执行机是平台级共用资源，归属 DBM 平台业务时不要求该业务先完成纳管。
        bk_biz_id = self.context.get("bk_biz_id")
        if bk_biz_id is not None and int(bk_biz_id) == int(env.DBA_APP_BK_BIZ_ID):
            return attrs
        return super().validated_biz_managed(attrs)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs.get("ip_source") and attrs["ip_source"] != IpSource.RESOURCE_POOL.value:
            raise serializers.ValidationError(_("执行机新增仅支持资源池申请"))
        attrs["ip_source"] = IpSource.RESOURCE_POOL.value
        resource_type = (attrs.get("resource_type") or RESOURCE_POOL_PUBLIC_TYPE).strip()
        if resource_type.upper() == RESOURCE_POOL_PUBLIC_TYPE:
            resource_type = RESOURCE_POOL_PUBLIC_TYPE
        if resource_type not in get_resource_pool_types():
            raise serializers.ValidationError(_("非法 resource_type: {}").format(resource_type))
        attrs["resource_type"] = resource_type
        resource_spec = attrs.get("resource_spec") or {}
        role_spec = resource_spec.get("exechost") or resource_spec.get("exec_host")
        if not role_spec:
            raise serializers.ValidationError(_("resource_spec.exechost 不能为空"))
        if role_spec.get("hosts"):
            raise serializers.ValidationError(_("执行机新增不支持手动指定主机"))
        if not role_spec.get("spec_id"):
            raise serializers.ValidationError(_("申请资源的规格id不能为0或为空"))
        if not role_spec.get("count"):
            raise serializers.ValidationError(_("申请资源的数量不能为0或为空"))
        attrs["resource_spec"] = {"exechost": role_spec}
        return attrs


class ExecHostApplyResourceParamBuilder(ResourceApplyParamBuilder):
    def format(self):
        self.ticket_data["ip_source"] = IpSource.RESOURCE_POOL.value
        self.ticket_data["resource_type"] = self.ticket_data.get("resource_type") or RESOURCE_POOL_PUBLIC_TYPE
        resource_spec = self.ticket_data.get("resource_spec") or {}
        role_spec = resource_spec.get("exechost") or resource_spec.get("exec_host") or {}
        self.ticket_data["resource_spec"] = {"exechost": role_spec}


class ExecHostApplyFlowParamBuilder(builders.FlowParamBuilder):
    controller = BaseController.exec_host_apply


@builders.BuilderFactory.register(TicketType.EXEC_HOST_APPLY, is_apply=True, iam=ActionEnum.PLATFORM_MANAGE)
class ExecHostApplyFlowBuilder(TicketFlowBuilder):
    serializer = ExecHostApplyDetailSerializer
    inner_flow_builder = ExecHostApplyFlowParamBuilder
    inner_flow_name = _("执行机新增")
    resource_apply_builder = ExecHostApplyResourceParamBuilder
    group = "common"
    cluster_types = [ClusterType.ExecHost.value]
    default_need_itsm = False
    default_need_manual_confirm = False
    editable_need_itsm = False
    editable_need_manual_confirm = False

    @property
    def need_resource_pool(self):
        return True

    def patch_ticket_detail(self):
        self.ticket.update_details(
            ip_source=IpSource.RESOURCE_POOL.value,
            resource_type=self.ticket.details.get("resource_type") or RESOURCE_POOL_PUBLIC_TYPE,
        )


class ExecHostDestroyDetailSerializer(
    TicketBaseValidateSerializerMixin, SkipToRepresentationMixin, serializers.Serializer
):
    exec_host_id = serializers.IntegerField(help_text=_("执行机 ID"), required=False)
    exec_host_ids = serializers.ListField(
        help_text=_("执行机 ID 列表"), child=serializers.IntegerField(), required=False, allow_empty=False
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        exec_host_ids = collect_exec_host_ids(attrs)
        if not exec_host_ids:
            raise serializers.ValidationError(_("请指定 exec_host_id 或 exec_host_ids"))
        try:
            validate_exec_hosts_for_destroy(exec_host_ids)
        except DBMetaException as err:
            raise serializers.ValidationError(str(err))
        attrs["exec_host_ids"] = exec_host_ids
        return attrs


class ExecHostDestroyFlowParamBuilder(builders.FlowParamBuilder):
    controller = BaseController.exec_host_destroy

    def pre_callback(self):
        exec_host_ids = collect_exec_host_ids(self.ticket.details)
        _, prev_status = lock_exec_hosts_for_destroy(exec_host_ids, updater=self.ticket.creator)
        merged = merge_exec_host_prev_status(self.ticket.details.get(PREV_STATUS_DETAIL_KEY), prev_status)
        self.ticket.update_details(**{PREV_STATUS_DETAIL_KEY: merged})

    def post_callback(self):
        flow = self.ticket.current_flow()
        flow_status = flow.status if flow else None
        if flow_status == TicketFlowStatus.SUCCEEDED.value:
            return
        ticket = Ticket.objects.filter(id=self.ticket.id).first() or self.ticket
        if flow_status == TicketFlowStatus.FAILED.value:
            # 节点失败仍可重试：保持 destroying，避免主机回到调度池后被重新占槽。
            return
        if flow_status in (TicketFlowStatus.TERMINATED.value, TicketFlowStatus.REVOKED.value):
            exec_host_ids = collect_exec_host_ids(ticket.details)
            unlock_exec_hosts_after_destroy_failure(
                exec_host_ids,
                updater=ticket.creator,
                prev_status=ticket.details.get(PREV_STATUS_DETAIL_KEY),
            )
            from backend.flow.plugins.components.collections.common.exec_host.destroy_meta import (
                rebuild_ticket_recycle_hosts,
            )

            destroyed = ticket.details.get("destroyed_exec_hosts") or []
            needed = {int(item["bk_host_id"]) for item in destroyed if item.get("bk_host_id")}
            existing = {host["bk_host_id"] for host in (ticket.details.get("recycle_hosts") or [])}
            if needed - existing:
                rebuild_ticket_recycle_hosts(ticket.id)


@builders.BuilderFactory.register(TicketType.EXEC_HOST_DESTROY, is_recycle=True, iam=ActionEnum.PLATFORM_MANAGE)
class ExecHostDestroyFlowBuilder(TicketFlowBuilder):
    serializer = ExecHostDestroyDetailSerializer
    inner_flow_builder = ExecHostDestroyFlowParamBuilder
    inner_flow_name = _("执行机下架")
    group = "common"
    cluster_types = [ClusterType.ExecHost.value]
    default_need_itsm = False
    default_need_manual_confirm = False
    editable_need_itsm = False
    editable_need_manual_confirm = False
