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

from typing import List, Optional

from django.db import transaction
from django.utils.translation import gettext as _

from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Cluster, Tag
from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpForbiddenException
from blue_krill.data_types.enum import EnumField, StrStructuredEnum


class ClusterTagMode(StrStructuredEnum):
    UPDATE = EnumField("update", _("覆盖"))
    ADD = EnumField("add", _("追加"))
    REMOVE = EnumField("remove", _("移除"))


def _create_cluster_tags(bk_biz_id: int, tags_input: list) -> list:
    tag_objs = []
    for tag_item in tags_input:
        (tag_key,) = tag_item.keys()
        (tag_value,) = tag_item.values()
        tag, _created = Tag.objects.update_or_create(
            bk_biz_id=bk_biz_id, key=tag_key, value=tag_value, type=TagType.CLUSTER
        )
        tag_objs.append(tag)
    return tag_objs


def _resolve_clusters(bk_biz_id: int, cluster_ids: Optional[List[int]], cluster_domains: Optional[List[str]]):
    if cluster_ids:
        clusters = list(Cluster.objects.filter(bk_biz_id=bk_biz_id, id__in=cluster_ids))
        found_ids = {c.id for c in clusters}
        missing = sorted(set(cluster_ids) - found_ids)
        if missing:
            raise DBMMcpForbiddenException(
                msg=_("clusters not found in bk_biz_id={bk_biz_id}: {missing}").format(
                    bk_biz_id=bk_biz_id, missing=missing
                )
            )
        return clusters

    domains = cluster_domains or []
    clusters = list(Cluster.objects.filter(bk_biz_id=bk_biz_id, immute_domain__in=domains))
    found_domains = {c.immute_domain for c in clusters}
    missing = sorted(set(domains) - found_domains)
    if missing:
        raise DBMMcpForbiddenException(
            msg=_("clusters not found in bk_biz_id={bk_biz_id}: {missing}").format(
                bk_biz_id=bk_biz_id, missing=missing
            )
        )
    return clusters


def set_cluster_tags(
    *,
    bk_biz_id: int,
    mode: str,
    tags: Optional[list] = None,
    keys: Optional[List[str]] = None,
    cluster_ids: Optional[List[int]] = None,
    cluster_domains: Optional[List[str]] = None,
) -> dict:
    clusters = _resolve_clusters(bk_biz_id, cluster_ids, cluster_domains)
    cluster_id_list = [c.id for c in clusters]

    with transaction.atomic():
        if mode == ClusterTagMode.UPDATE.value:
            tag_objs = _create_cluster_tags(bk_biz_id, tags or [])
            for cluster in clusters:
                cluster.tags.clear()
                if tag_objs:
                    cluster.tags.add(*tag_objs)
        elif mode == ClusterTagMode.ADD.value:
            tag_objs = _create_cluster_tags(bk_biz_id, tags or [])
            through = Cluster.tags.through
            for tag in tag_objs:
                add_clusters = Cluster.objects.filter(id__in=cluster_id_list).exclude(tags__key=tag.key)
                add_rows = [through(cluster_id=cluster.id, tag_id=tag.id) for cluster in add_clusters]
                if add_rows:
                    through.objects.bulk_create(add_rows)
        elif mode == ClusterTagMode.REMOVE.value:
            remove_keys = list(keys or [])
            tag_ids = list(
                Tag.objects.filter(bk_biz_id=bk_biz_id, type=TagType.CLUSTER, key__in=remove_keys).values_list(
                    "id", flat=True
                )
            )
            Cluster.tags.through.objects.filter(cluster_id__in=cluster_id_list, tag_id__in=tag_ids).delete()
        else:
            raise DBMMcpForbiddenException(msg=_("unsupported mode: {mode}").format(mode=mode))

    return {"updated_cluster_ids": cluster_id_list, "mode": mode}
