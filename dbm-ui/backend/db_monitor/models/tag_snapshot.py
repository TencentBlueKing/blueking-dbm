# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from django.db import models
from django.utils.translation import gettext_lazy as _

from backend.bk_web.constants import LEN_NORMAL
from backend.bk_web.models import AuditedModel


class ClusterTagSnapshot(AuditedModel):
    """集群标签快照

    仅用于「按集群标签」配置的告警子策略：定时任务通过比对该表的标签指纹，
    找出新增/标签变更/已删除的集群，只重算受影响的策略。

    集群卸载后 Cluster 记录不再存在，因此 cluster_type 必须落库，
    否则无法反推它属于哪个组件(db_type)，也就不知道该重算哪些策略。
    """

    cluster_id = models.IntegerField(verbose_name=_("集群ID"), unique=True)
    bk_biz_id = models.IntegerField(verbose_name=_("业务ID"), db_index=True)
    cluster_type = models.CharField(verbose_name=_("集群类型"), max_length=LEN_NORMAL, default="")
    immute_domain = models.CharField(verbose_name=_("集群域名"), max_length=255, default="")
    tag_digest = models.CharField(verbose_name=_("标签指纹"), max_length=LEN_NORMAL, default="")

    class Meta:
        verbose_name = _("集群标签快照(ClusterTagSnapshot)")
