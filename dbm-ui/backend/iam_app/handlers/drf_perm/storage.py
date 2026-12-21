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

from typing import List

from django.utils.functional import cached_property
from django.utils.translation import gettext as _

from backend.configuration.constants import DBType, SystemSettingsEnum
from backend.configuration.models import SystemSettings
from backend.core.storages.constants import STAGING_PREFIX
from backend.db_package.constants import INIT_DB_PKG_SETTINGS
from backend.exceptions import PermissionDeniedError
from backend.flow.consts import MediumEnum
from backend.iam_app.dataclass.actions import ActionEnum, ActionMeta
from backend.iam_app.dataclass.resources import ResourceEnum, ResourceMeta
from backend.iam_app.handlers.drf_perm.base import ResourceActionPermission
from backend.ticket.models import Ticket


class StoragePermission(ResourceActionPermission):
    """
    制品库相关鉴权。制品库的路径分为两种：
    1. {db_type}/{pkg_type}/{distribution}/{version}/{filename} -- 表示版本介质文件
        鉴权根据db_type
    2. {db_type}/{file_type}/{bk_biz_id}/... -- 表示业务临时文件(sql文件，dump文件等)
        鉴权根据bk_biz_id
    暂存区路径为上述路径加上 /staging 前缀，鉴权时按剔除前缀后的正式路径判定。
    """

    def __init__(self, actions: List[ActionMeta] = None, resource_meta: ResourceMeta = None) -> None:
        instance_ids_getter = self.instance_id_getter
        super().__init__(actions, resource_meta, instance_ids_getter)

    @staticmethod
    def trim_staging_prefix(path: str) -> str:
        """剔除暂存区前缀，使暂存区路径与正式路径的段位对齐"""
        segments = path.strip("/").split("/")
        if segments and segments[0] == STAGING_PREFIX.strip("/"):
            segments = segments[1:]
        return "/".join(segments)

    @cached_property
    def configured_packages(self):
        settings = SystemSettings.get_setting_value(
            key=SystemSettingsEnum.DB_PACKAGE_SETTINGS, default=INIT_DB_PKG_SETTINGS
        )
        return {(db_type, item["value"]) for db_type, items in settings.items() for item in items}

    def _is_package_path(self, parts):
        db_type, pkg_type = parts[:2]
        is_builtin = pkg_type in MediumEnum.get_values()
        valid_db_type = db_type in DBType.get_values()

        if is_builtin and not valid_db_type:
            raise PermissionDeniedError(_("介质所属 DB 类型不合法"))
        if not valid_db_type:
            return False
        if not is_builtin and (db_type, pkg_type) not in self.configured_packages:
            return False
        # 自定义介质目录与业务路径重名时，不能把业务 ID 当成发行版。
        if not is_builtin and len(parts) > 2 and parts[2].isdigit():
            raise PermissionDeniedError(_("自定义介质路径与业务文件路径冲突"))
        return True

    def instance_id_getter(self, request, view):
        # 按当前接口的序列化器取路径，保证鉴权和实际操作使用同一字段。
        data = view.params_validate(view.get_serializer_class())
        file_path_list = data.get("file_path_list") or [data["file_path"]]
        # 暂存区文件与正式文件的权限语义一致，统一按正式路径解析
        paths = [self.trim_staging_prefix(path).split("/") for path in file_path_list]
        if any(len(parts) < 2 or ".." in parts or parts[0] == STAGING_PREFIX.strip("/") for parts in paths):
            raise PermissionDeniedError(_("文件操作路径不合法，请联系管理员"))

        # 判断是否为介质文件
        is_all_pkg = {self._is_package_path(parts) for parts in paths}
        if len(is_all_pkg) > 1:
            raise PermissionDeniedError(_("不允许同时操作业务临时文件和介质文件"))
        if is_all_pkg.pop():
            self.actions = [ActionEnum.PACKAGE_VIEW]
            self.resource_meta = ResourceEnum.DBTYPE
            return list({parts[0] for parts in paths})

        # 判断是否为业务临时文件
        self.actions = [ActionEnum.DB_MANAGE]
        self.resource_meta = ResourceEnum.BUSINESS
        try:
            return self._get_biz_ids_with_legacy_paths(paths)
        except (IndexError, ValueError, Ticket.DoesNotExist):
            raise PermissionDeniedError(_("文件操作路径不合法，请联系管理员"))

    @staticmethod
    def _get_biz_ids_with_legacy_paths(paths: List[List[str]]) -> List[int]:
        # TODO: 临时兼容历史文件，存量过期后统一取第三段业务 ID。
        #  1. data_export/{bk_biz_id} -- 表示业务临时文件(sql文件，dump文件等)
        #  2. mongodb-data-export/{bk_biz_id} -- 表示业务临时文件(sql文件，dump文件等)
        #  3. mongodb/script_result/{ticket_id}.{cluster_name} -- 表示脚本结果文件
        bk_biz_ids = set()
        for parts in paths:
            if parts[0] in ("data_export", "mongodb-data-export"):
                bk_biz_ids.add(int(parts[1]))
            elif len(parts) == 3 and parts[:2] == ["mongodb", "script_result"] and "." in parts[2]:
                ticket_id = int(parts[2].split(".", 1)[0])
                ticket = Ticket.objects.only("bk_biz_id").get(id=ticket_id)
                bk_biz_ids.add(ticket.bk_biz_id)
            else:
                bk_biz_ids.add(int(parts[2]))
        return list(bk_biz_ids)
