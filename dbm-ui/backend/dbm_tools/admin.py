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

from django import forms
from django.contrib import admin
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.translation import gettext_lazy as _

from backend.dbm_tools.deploy_exporter import deploy_exporter
from backend.dbm_tools.management.commands.remove_from_resource_idle_module import (
    parse_ips,
    remove_hosts_from_resource_idle_module,
)


class DeployExporterForm(forms.Form):
    ip = forms.CharField(label=_("目标 IP"), required=False, help_text=_("支持逗号分隔的 IP 列表，与集群域名互斥"))
    bk_cloud_id = forms.IntegerField(
        label=_("云区域 ID"),
        required=False,
        initial=0,
        help_text=_("仅按 IP 部署时生效，0 表示公有云"),
    )
    port = forms.IntegerField(label=_("端口"), required=False, initial=0, help_text=_("0 表示该范围内的全部实例"))
    cluster_domain = forms.CharField(
        label=_("集群域名"),
        required=False,
        help_text=_("集群 immute_domain，与 IP 互斥"),
    )

    def clean(self):
        cleaned = super().clean()
        ip = (cleaned.get("ip") or "").strip()
        cluster_domain = (cleaned.get("cluster_domain") or "").strip()
        cleaned["ip"] = ip
        cleaned["cluster_domain"] = cluster_domain
        if bool(ip) == bool(cluster_domain):
            raise forms.ValidationError(_("请填写 IP 或集群域名其中一项"))
        if cleaned.get("port") is None:
            cleaned["port"] = 0
        if cleaned.get("bk_cloud_id") is None:
            cleaned["bk_cloud_id"] = 0
        return cleaned


class RemoveFromResourceIdleModuleForm(forms.Form):
    ip = forms.CharField(
        label=_("目标 IP"),
        widget=forms.Textarea(attrs={"rows": 8, "cols": 60}),
        help_text=_("支持逗号、分号、空白或换行分隔的 IP 列表"),
    )
    bk_cloud_id = forms.IntegerField(
        label=_("云区域 ID"),
        required=False,
        initial=0,
        help_text=_("0 表示公有云"),
    )
    resource_module_id = forms.IntegerField(
        label=_("资源空闲模块 ID"),
        required=False,
        help_text=_("留空则读取系统配置中的 resource.idle.module"),
    )
    dry_run = forms.BooleanField(
        label=_("仅预览"),
        required=False,
        initial=True,
        help_text=_("勾选后只输出将要处理的主机，不实际转移模块"),
    )

    def clean(self):
        cleaned = super().clean()
        ips = parse_ips(raw_ips=[cleaned.get("ip") or ""])
        if not ips:
            raise forms.ValidationError(_("请填写至少一个 IP"))
        cleaned["ips"] = ips
        if cleaned.get("bk_cloud_id") is None:
            cleaned["bk_cloud_id"] = 0
        return cleaned


def _format_remove_result(result: dict) -> str:
    lines = [
        "removed={removed} skipped={skipped} not_found={not_found} failed={failed}".format(
            removed=len(result["removed"]),
            skipped=len(result["skipped"]),
            not_found=len(result["not_found"]),
            failed=len(result["failed"]),
        )
    ]
    for key in ("removed", "skipped", "not_found", "failed"):
        for item in result[key]:
            lines.append(f"{key}: {item}")
    return "\n".join(lines)


def deploy_exporter_view(request):
    logs = None
    if request.method == "POST":
        form = DeployExporterForm(request.POST)
        if form.is_valid():
            lines = deploy_exporter(
                ip=form.cleaned_data["ip"],
                port=form.cleaned_data["port"],
                bk_cloud_id=form.cleaned_data["bk_cloud_id"],
                cluster_domain=form.cleaned_data["cluster_domain"],
            )
            logs = "\n".join(lines)
    else:
        form = DeployExporterForm()

    context = {
        **admin.site.each_context(request),
        "title": _("部署 Exporter"),
        "form": form,
        "logs": logs,
    }
    return TemplateResponse(request, "admin/dbm_tools/deploy_exporter.html", context)


def remove_from_resource_idle_module_view(request):
    logs = None
    if request.method == "POST":
        form = RemoveFromResourceIdleModuleForm(request.POST)
        if form.is_valid():
            result = remove_hosts_from_resource_idle_module(
                ips=form.cleaned_data["ips"],
                bk_cloud_id=form.cleaned_data["bk_cloud_id"],
                resource_module_id=form.cleaned_data.get("resource_module_id"),
                dry_run=bool(form.cleaned_data.get("dry_run")),
            )
            logs = _format_remove_result(result)
    else:
        form = RemoveFromResourceIdleModuleForm()

    context = {
        **admin.site.each_context(request),
        "title": _("移除资源空闲模块"),
        "form": form,
        "logs": logs,
    }
    return TemplateResponse(request, "admin/dbm_tools/remove_from_resource_idle_module.html", context)


def _admin_tool(name, object_name, url_name):
    return {
        "name": str(name),
        "object_name": object_name,
        "perms": {"add": False, "change": True, "delete": False, "view": True},
        "admin_url": reverse(f"admin:{url_name}"),
        "add_url": None,
        "view_only": True,
    }


def _install_dbm_tools_admin():
    if getattr(admin.site, "_dbm_tools_admin_installed", False):
        return
    admin.site._dbm_tools_admin_installed = True
    original_get_urls = admin.site.get_urls
    original_get_app_list = admin.site.get_app_list

    def get_urls():
        custom_urls = [
            path(
                "dbm-tools/deploy-exporter/",
                admin.site.admin_view(deploy_exporter_view),
                name="deploy_exporter",
            ),
            path(
                "dbm-tools/remove-from-resource-idle-module/",
                admin.site.admin_view(remove_from_resource_idle_module_view),
                name="remove_from_resource_idle_module",
            ),
        ]
        return custom_urls + original_get_urls()

    def get_app_list(request, app_label=None):
        app_list = original_get_app_list(request, app_label)
        if app_label not in (None, "dbm_tools"):
            return app_list
        tools = [
            _admin_tool(_("部署 Exporter"), "DeployExporter", "deploy_exporter"),
            _admin_tool(
                _("移除资源空闲模块"),
                "RemoveFromResourceIdleModule",
                "remove_from_resource_idle_module",
            ),
        ]
        for app in app_list:
            if app["app_label"] == "dbm_tools":
                existing = {model["object_name"] for model in app["models"]}
                app["models"].extend(tool for tool in tools if tool["object_name"] not in existing)
                app["models"].sort(key=lambda model: model["name"])
                return app_list
        app_list.append(
            {
                "name": str(_("运维工具")),
                "app_label": "dbm_tools",
                "app_url": reverse("admin:deploy_exporter"),
                "has_module_perms": request.user.is_staff,
                "models": tools,
            }
        )
        app_list.sort(key=lambda app: app["name"].lower())
        return app_list

    admin.site.get_urls = get_urls
    admin.site.get_app_list = get_app_list


_install_dbm_tools_admin()
