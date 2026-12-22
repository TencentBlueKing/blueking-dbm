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

import json
import logging

from django import forms
from django.contrib import admin, messages
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError as DRFValidationError

from backend import env
from backend.configuration.constants import AffinityEnum, DBType
from backend.db_meta.models import Spec
from backend.db_services.dbbase.constants import IpSource
from backend.db_services.dbresource.constants import RESOURCE_POOL_PUBLIC_TYPE
from backend.exec_host.models import ExecHost, ExecHostLease, ExecHostRegionGroup
from backend.iam_app.dataclass import ActionEnum
from backend.iam_app.handlers.permission import Permission
from backend.ticket.builders.common.exec_host import ExecHostApplyDetailSerializer, ExecHostDestroyDetailSerializer
from backend.ticket.constants import TicketType
from backend.ticket.exceptions import TicketBaseException
from backend.ticket.models import Ticket

logger = logging.getLogger("root")

EXEC_HOST_APPLY_ADMIN_URL_NAME = "exec_host_apply"


def _format_errors(errors):
    if not errors:
        return ""
    if isinstance(errors, str):
        return errors
    if isinstance(errors, (list, tuple)):
        return "; ".join(_format_errors(item) for item in errors if item)
    if isinstance(errors, dict):
        parts = []
        for key, value in errors.items():
            text = _format_errors(value)
            if not text:
                continue
            parts.append(text if key in ("non_field_errors", "__all__") else f"{key}: {text}")
        return "; ".join(parts)
    return str(errors)


def _ticket_success_message(ticket):
    return format_html(
        '{} <a href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
        _("单据已创建，单据号: {}").format(ticket.id),
        ticket.url,
        ticket.url,
    )


def _parse_labels(raw):
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return [item.strip() for item in text.split(",") if item.strip()]
        if isinstance(parsed, list):
            return parsed
        return [parsed]
    return [item.strip() for item in text.split(",") if item.strip()]


def _parse_sub_zone_ids(raw):
    text = (raw or "").strip()
    if not text:
        return []
    values = []
    for item in text.replace("，", ",").split(","):
        item = item.strip()
        if not item:
            continue
        values.append(int(item))
    return values


def platform_bk_biz_id():
    """DBM 平台业务 ID，执行机作为全业务共用资源统一归属该业务。"""
    return int(env.DBA_APP_BK_BIZ_ID)


def has_platform_manage(request):
    """与单据/API 一致：超级管理员放行，其余校验 IAM PLATFORM_MANAGE。"""
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    try:
        return Permission(request=request).is_allowed(action=ActionEnum.PLATFORM_MANAGE, resources=[])
    except Exception:  # pylint: disable=broad-except
        logger.exception("exec_host admin IAM PLATFORM_MANAGE check failed")
        return False


def _app_list_has_exec_host(app_list):
    return any((app or {}).get("app_label") == "exec_host" for app in app_list or [])


class ExecHostApplyAdminForm(forms.Form):
    name_prefix = forms.CharField(
        label=_("名称前缀"),
        required=False,
        initial="exec-host",
        help_text=_("登记后的执行机名称前缀，默认 exec-host"),
    )
    resource_type = forms.ChoiceField(
        label=_("资源池类型"),
        choices=[],
        initial=RESOURCE_POOL_PUBLIC_TYPE,
        help_text=_("默认 PUBLIC，也可指定 mongodb / redis 等 DBType"),
    )
    bk_cloud_id = forms.IntegerField(label=_("云区域 ID"), initial=0, help_text=_("直连区域填 0"))
    spec_id = forms.ChoiceField(label=_("规格"), choices=[], help_text=_("资源池申请规格 spec_id"))
    count = forms.IntegerField(label=_("数量"), min_value=1, initial=1)
    max_slots = forms.IntegerField(label=_("最大并发槽位"), min_value=1, initial=4)
    affinity = forms.ChoiceField(
        label=_("亲和性"),
        choices=[],
        initial=AffinityEnum.NONE.value,
        required=False,
        help_text=_("资源申请亲和性，默认 NONE"),
    )
    city = forms.CharField(
        label=_("城市"),
        required=False,
        help_text=_("location_spec.city，例如南京；留空表示不限制"),
    )
    sub_zone_ids = forms.CharField(
        label=_("园区 ID"),
        required=False,
        help_text=_("location_spec.sub_zone_ids，多个园区用逗号分隔"),
    )
    region = forms.CharField(
        label=_("区域"),
        required=False,
        help_text=_("location_spec.region，可选"),
    )
    labels = forms.CharField(
        label=_("标签"),
        required=False,
        help_text=_('资源标签，逗号分隔，或 JSON 数组，例如 ["exec"]'),
    )
    remark = forms.CharField(label=_("备注"), required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["resource_type"].choices = [(RESOURCE_POOL_PUBLIC_TYPE, RESOURCE_POOL_PUBLIC_TYPE)] + [
            (value, f"{value} ({label})") for value, label in DBType.get_choices()
        ]
        spec_choices = [
            (str(spec.spec_id), f"[{spec.spec_id}] {spec.spec_cluster_type}-{spec.spec_machine_type}-{spec.spec_name}")
            for spec in Spec.objects.filter(enable=True).order_by("spec_id")
        ]
        self.fields["spec_id"].choices = spec_choices
        if spec_choices and not self.is_bound:
            self.fields["spec_id"].initial = spec_choices[0][0]
        self.fields["affinity"].choices = list(AffinityEnum.get_choices())

    def clean_spec_id(self):
        spec_id = self.cleaned_data.get("spec_id")
        if not spec_id:
            raise forms.ValidationError(_("申请资源的规格id不能为0或为空"))
        return int(spec_id)

    def clean_sub_zone_ids(self):
        try:
            return _parse_sub_zone_ids(self.cleaned_data.get("sub_zone_ids"))
        except (TypeError, ValueError):
            raise forms.ValidationError(_("园区 ID 必须是整数，多个值用逗号分隔"))

    def to_ticket_details(self):
        data = self.cleaned_data
        role_spec = {
            "spec_id": data["spec_id"],
            "count": data["count"],
            "affinity": data.get("affinity") or AffinityEnum.NONE.value,
            "labels": _parse_labels(data.get("labels")),
        }
        location_spec = {}
        if data.get("city"):
            location_spec["city"] = data["city"]
        if data.get("sub_zone_ids"):
            location_spec["sub_zone_ids"] = data["sub_zone_ids"]
        if data.get("region"):
            location_spec["region"] = data["region"]
        if location_spec:
            role_spec["location_spec"] = location_spec
        return {
            "bk_cloud_id": data["bk_cloud_id"],
            "ip_source": IpSource.RESOURCE_POOL.value,
            "resource_type": data.get("resource_type") or RESOURCE_POOL_PUBLIC_TYPE,
            "resource_spec": {"exechost": role_spec},
            "max_slots": data["max_slots"],
            "remark": data.get("remark") or "",
            "name_prefix": data.get("name_prefix") or "exec-host",
        }


def _create_exec_host_ticket(request, ticket_type, bk_biz_id, remark, details):
    return Ticket.create_ticket(
        ticket_type=ticket_type,
        creator=getattr(request.user, "username", "") or "admin",
        bk_biz_id=bk_biz_id,
        remark=remark,
        details=details,
    )


def _format_destroy_host_remark_item(host):
    item = f"{host.bk_cloud_id}:{host.ip}"
    name = (host.name or "").strip()
    if name:
        return f"{item}({name})"
    return item


def build_destroy_exec_host_remark(hosts):
    ordered_hosts = sorted(hosts, key=lambda host: host.id)
    total = len(ordered_hosts)
    prefix = str(_("Admin 执行机下架 (共{}台): ").format(total))
    items = [_format_destroy_host_remark_item(host) for host in ordered_hosts]
    remark = prefix + ", ".join(items)
    max_length = Ticket._meta.get_field("remark").max_length
    if len(remark) <= max_length:
        return remark

    suffix = str(_("...等共{}台").format(total))
    if len(prefix) + len(suffix) >= max_length:
        return (prefix + suffix)[:max_length]

    kept = []
    used = 0
    item_budget = max_length - len(prefix) - len(suffix)
    for item in items:
        extra = len(item) if not kept else len(", ") + len(item)
        if used + extra > item_budget:
            break
        kept.append(item)
        used += extra

    if kept:
        return prefix + ", ".join(kept) + suffix

    first_item = items[0][:item_budget] if items else ""
    return (prefix + first_item + suffix)[:max_length]


def exec_host_apply_view(request):
    if not has_platform_manage(request):
        return HttpResponseForbidden(_("无平台管理权限，禁止新增执行机"))
    form = ExecHostApplyAdminForm(request.POST) if request.method == "POST" else ExecHostApplyAdminForm()
    ticket = None
    if request.method == "POST":
        if not form.is_valid():
            messages.error(request, _("新增参数校验失败: {}").format(_format_errors(form.errors)))
        else:
            details = form.to_ticket_details()
            bk_biz_id = platform_bk_biz_id()
            serializer = ExecHostApplyDetailSerializer(
                data=details,
                context={"ticket_type": TicketType.EXEC_HOST_APPLY, "bk_biz_id": bk_biz_id},
            )
            try:
                serializer.is_valid(raise_exception=True)
                ticket = _create_exec_host_ticket(
                    request,
                    TicketType.EXEC_HOST_APPLY,
                    bk_biz_id,
                    form.cleaned_data.get("remark") or _("Admin 执行机新增"),
                    serializer.validated_data,
                )
            except DRFValidationError as err:
                messages.error(request, _("新增参数校验失败: {}").format(_format_errors(err.detail)))
            except TicketBaseException as err:
                messages.error(request, _("新增失败: {}").format(err))
            except Exception as err:  # pylint: disable=broad-except
                messages.error(request, _("新增失败: {}").format(err))
            else:
                messages.success(request, _ticket_success_message(ticket))
                form = ExecHostApplyAdminForm()
    context = {
        **admin.site.each_context(request),
        "title": _("执行机新增"),
        "form": form,
        "ticket": ticket,
        "opts": ExecHost._meta,
    }
    return render(request, "admin/exec_host/apply.html", context)


@admin.register(ExecHost)
class ExecHostAdmin(admin.ModelAdmin):
    change_list_template = "admin/exec_host/exechost/change_list.html"
    list_display = (
        "id",
        "name",
        "ip",
        "bk_cloud_id",
        "region",
        "status",
        "max_slots",
        "used_slots",
        "purpose",
        "creator",
        "create_at",
    )
    list_filter = ("status", "db_type", "purpose", "bk_cloud_id", "region")
    search_fields = ("name", "ip", "bk_host_id", "purpose", "region")
    readonly_fields = ("create_at", "update_at")
    actions = ("destroy_exec_hosts",)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        if not has_platform_manage(request):
            actions.pop("destroy_exec_hosts", None)
        return actions

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["show_exec_host_apply"] = has_platform_manage(request)
        return super().changelist_view(request, extra_context=extra_context)

    @admin.action(description=_("执行机删除（下架）"), permissions=["change"])
    def destroy_exec_hosts(self, request, queryset):
        if not has_platform_manage(request):
            self.message_user(request, _("无平台管理权限，禁止下架执行机"), level=messages.ERROR)
            return
        hosts = list(queryset.order_by("id"))
        exec_host_ids = [host.id for host in hosts]
        bk_biz_id = platform_bk_biz_id()
        serializer = ExecHostDestroyDetailSerializer(
            data={"exec_host_ids": exec_host_ids},
            context={"ticket_type": TicketType.EXEC_HOST_DESTROY, "bk_biz_id": bk_biz_id},
        )
        try:
            serializer.is_valid(raise_exception=True)
            ticket = _create_exec_host_ticket(
                request,
                TicketType.EXEC_HOST_DESTROY,
                bk_biz_id,
                build_destroy_exec_host_remark(hosts),
                serializer.validated_data,
            )
        except DRFValidationError as err:
            self.message_user(request, _("下架参数校验失败: {}").format(_format_errors(err.detail)), level=messages.ERROR)
            return
        except TicketBaseException as err:
            self.message_user(request, _("下架失败: {}").format(err), level=messages.ERROR)
            return
        except Exception as err:  # pylint: disable=broad-except
            self.message_user(request, _("下架失败: {}").format(err), level=messages.ERROR)
            return
        self.message_user(request, _ticket_success_message(ticket), level=messages.SUCCESS)


@admin.register(ExecHostRegionGroup)
class ExecHostRegionGroupAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "regions", "is_enabled")
    list_filter = ("is_enabled",)
    search_fields = ("name",)


@admin.register(ExecHostLease)
class ExecHostLeaseAdmin(admin.ModelAdmin):
    list_display = ("id", "exec_host", "root_id", "ticket_id", "scene", "cluster_id", "status")
    list_filter = ("status", "scene")
    search_fields = ("root_id", "ticket_id")


def _inject_exec_host_apply_entry(app_list):
    apply_url = reverse(f"admin:{EXEC_HOST_APPLY_ADMIN_URL_NAME}")
    for app in app_list:
        if app.get("app_label") != "exec_host":
            continue
        if any(model.get("admin_url") == apply_url for model in app.get("models", [])):
            continue
        app.setdefault("models", []).append(
            {
                "name": _("执行机新增"),
                "object_name": "ExecHostApply",
                "perms": {"add": False, "change": False, "delete": False, "view": True},
                "admin_url": apply_url,
                "add_url": None,
                "view_only": True,
            }
        )
    return app_list


def _register_exec_host_apply_admin():
    if getattr(admin.site, "_exec_host_apply_registered", False):
        return

    original_get_urls = admin.site.get_urls
    original_get_app_list = admin.site.get_app_list

    def get_urls():
        custom = [
            path(
                "exec_host/apply/",
                admin.site.admin_view(exec_host_apply_view),
                name=EXEC_HOST_APPLY_ADMIN_URL_NAME,
            )
        ]
        return custom + original_get_urls()

    def get_app_list(request, app_label=None):
        app_list = original_get_app_list(request, app_label)
        if not _app_list_has_exec_host(app_list):
            return app_list
        try:
            allowed = has_platform_manage(request)
        except Exception:  # pylint: disable=broad-except
            logger.exception("exec_host admin menu IAM check failed")
            allowed = False
        if not allowed:
            return app_list
        return _inject_exec_host_apply_entry(app_list)

    admin.site.get_urls = get_urls
    admin.site.get_app_list = get_app_list
    admin.site._exec_host_apply_registered = True


_register_exec_host_apply_admin()
