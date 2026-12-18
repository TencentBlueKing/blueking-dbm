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
from typing import Dict, Iterable, List, Tuple

from django.db import models
from django.utils.translation import gettext_lazy as _

from backend.bk_web.constants import LEN_NORMAL, LEN_SHORT
from backend.configuration.constants import DEFAULT_DB_ADMINISTRATORS, PLAT_BIZ_ID, DBType
from backend.configuration.types import BusinessDBAdministrator


class DBAdministrator(models.Model):
    bk_biz_id = models.IntegerField(_("业务ID"))
    db_type = models.CharField(_("数据库类型"), choices=DBType.get_choices(), max_length=LEN_SHORT)
    users = models.JSONField(_("人员列表"))
    updater = models.CharField(_("修改人"), max_length=LEN_NORMAL, default="")
    update_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = _("DBA人员设置(DBAdministrator)")
        unique_together = ("bk_biz_id", "db_type")

    @classmethod
    def list_biz_admins(cls, bk_biz_id: int) -> List[BusinessDBAdministrator]:
        """获取业务DBA人员"""
        return cls.list_biz_admins_bulk([bk_biz_id])[bk_biz_id]

    @classmethod
    def list_biz_admins_bulk(cls, bk_biz_ids: Iterable[int]) -> Dict[int, List[BusinessDBAdministrator]]:
        """批量获取业务 DBA，平台配置与业务配置在同一次查询中加载。"""
        biz_ids = set(bk_biz_ids)
        if not biz_ids:
            return {}
        # DBA 人员获取优先级： 业务 > 平台 > 默认空值
        valid_db_types = DBType.get_values()
        configs = {}
        # 平台与所有目标业务合并为一次 SQL；仅取合并所需字段，避免加载完整模型。
        for config in cls.objects.filter(bk_biz_id__in=biz_ids | {PLAT_BIZ_ID}, db_type__in=valid_db_types).values(
            "bk_biz_id", "db_type", "users"
        ):
            configs.setdefault(config["bk_biz_id"], {})[config["db_type"]] = config["users"]
        platform_users = configs.get(PLAT_BIZ_ID, {})
        result: Dict[int, List[BusinessDBAdministrator]] = {}
        for biz_id in biz_ids:
            users_map = {**platform_users, **configs.get(biz_id, {})}
            result[biz_id] = [
                {
                    "db_type": db_type,
                    "db_type_display": DBType.get_choice_label(db_type),
                    "users": users_map.get(db_type) or ["admin"],
                    "is_show": db_type != DBType.Cloud.value,
                }
                for db_type in valid_db_types
            ]
        return result

    @classmethod
    def get_biz_db_type_admins(cls, bk_biz_id: int, db_type: str) -> List[str]:
        biz_admins = cls.list_biz_admins(bk_biz_id)
        for admin in biz_admins:
            if db_type == admin["db_type"]:
                return admin["users"] or DEFAULT_DB_ADMINISTRATORS
        return DEFAULT_DB_ADMINISTRATORS

    @classmethod
    def get_host_admins(cls, bk_biz_id: int, db_type: str) -> List[str]:
        """主机负责人：业务未配置或已清空时继承平台 DBA，不使用展示用的默认账号。"""
        admins = dict(
            cls.objects.filter(bk_biz_id__in=[bk_biz_id, PLAT_BIZ_ID], db_type=db_type).values_list(
                "bk_biz_id", "users"
            )
        )
        return admins.get(bk_biz_id) or admins.get(PLAT_BIZ_ID) or []

    @classmethod
    def get_dba_for_db_type(cls, bk_biz_id: int, db_type: str) -> Tuple[List[str], List[str], List[str]]:
        """获取主dba、备dba、二线dba人员"""
        dba_list = cls.list_biz_admins(bk_biz_id)
        dba_content = next((dba for dba in dba_list if dba["db_type"] == db_type), {"users": []})
        users = dba_content.get("users", [])
        return users[:1], users[1:2], users[2:]

    @classmethod
    def get_manage_bizs(cls, db_type: str, username: str) -> Tuple[List[str], List[str]]:
        """获取待我处理，待我协助的业务"""
        manage_biz = DBAdministrator.objects.filter(db_type=db_type, users__0=username).values_list(
            "bk_biz_id", flat=True
        )

        assist_bizs = (
            DBAdministrator.objects.filter(db_type=db_type, users__contains=username)
            .exclude(users__0=username)
            .values_list("bk_biz_id", flat=True)
        )

        return list(manage_biz), list(assist_bizs)

    @classmethod
    def is_dba(cls, username: str) -> bool:
        return DBAdministrator.objects.filter(users__contains=username).exists()
