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
import logging
from typing import Dict, List

from django.db import transaction

from backend.db_meta.enums.comm import TagType
from backend.db_meta.models import Cluster, Tag

logger = logging.getLogger("root")


def create_cluster_tags(bk_biz_id: int, tags: List[Dict[str, str]]) -> List[Tag]:
    """获取或创建业务下的集群标签，tags 的格式为 [{"env": "test"}]。

    返回成功创建的 Tag 对象列表。key 为空的标签项会被跳过，
    因此 len(返回值) 可能小于 len(tags)，调用方需据此判断入参是否合法。
    """
    tag_objs = []
    for item in tags:
        ((key, value),) = item.items()
        if key:
            tag, _ = Tag.objects.get_or_create(bk_biz_id=bk_biz_id, key=key, value=value, type=TagType.CLUSTER)
            tag_objs.append(tag)
        else:
            logger.warning(
                "[add_cluster_tag_keys] skip tag with empty key, bk_biz_id=%s, tag_item=%s", bk_biz_id, item
            )
    return tag_objs


@transaction.atomic
def add_cluster_tag_keys(bk_biz_id: int, cluster_ids: List[int], tags: List[Dict[str, str]]) -> bool:
    """为已创建的集群绑定标签，保留集群上已存在的同名标签键。

    Returns:
        True: 标签已全部绑定到目标集群（本次新建绑定，或集群上原本就有该标签键）
        False: 未绑定任何标签，调用方应视为失败。包括：
               - cluster_ids 或 tags 为空
               - 集群不属于该业务或不存在
               - 标签定义非法（key 为空）导致 create_cluster_tags 没有产出

    注意：集群上已存在同名标签键属于正常幂等场景（不重复插入，但标签确实生效），仍返回 True；
    只有「传了标签却一条都没落地」才返回 False，避免参数写错却静默成功。
    返回 False 的每个分支都会打 error 日志，便于排查是哪一环出的问题。
    """
    if not cluster_ids:
        logger.error("[add_cluster_tag_keys] failed: cluster_ids is empty, bk_biz_id=%s, tags=%s", bk_biz_id, tags)
        return False

    if not tags:
        logger.error(
            "[add_cluster_tag_keys] failed: tags is empty, bk_biz_id=%s, cluster_ids=%s", bk_biz_id, cluster_ids
        )
        return False

    target_cluster_ids = list(
        Cluster.objects.filter(bk_biz_id=bk_biz_id, id__in=cluster_ids)
        .select_for_update()
        .order_by("id")
        .values_list("id", flat=True)
    )
    if not target_cluster_ids:
        logger.error(
            "[add_cluster_tag_keys] failed: no cluster matched, bk_biz_id=%s, cluster_ids=%s",
            bk_biz_id,
            cluster_ids,
        )
        return False

    tag_objs = create_cluster_tags(bk_biz_id, tags)
    if not tag_objs:
        logger.error(
            "[add_cluster_tag_keys] failed: create_cluster_tags created nothing, bk_biz_id=%s, tags=%s",
            bk_biz_id,
            tags,
        )
        return False

    # 有标签项因为 key 为空被跳过，说明入参不合法
    if len(tag_objs) != len(tags):
        logger.error(
            "[add_cluster_tag_keys] failed: invalid tag item(s) skipped, bk_biz_id=%s, input_tags=%s, created_tags=%s",
            bk_biz_id,
            tags,
            [f"{tag.key}={tag.value}" for tag in tag_objs],
        )
        return False

    clusters = Cluster.objects.filter(bk_biz_id=bk_biz_id, id__in=target_cluster_ids)
    through = Cluster.tags.through
    for tag in tag_objs:
        add_ids = list(clusters.exclude(tags__key=tag.key).values_list("id", flat=True))
        if add_ids:
            through.objects.bulk_create([through(cluster_id=cluster_id, tag_id=tag.id) for cluster_id in add_ids])
            logger.info("[add_cluster_tag_keys] bind tag %s=%s to cluster_ids=%s", tag.key, tag.value, add_ids)
        else:
            logger.info(
                "[add_cluster_tag_keys] tag %s already exists on cluster_ids=%s, skip",
                tag.key,
                target_cluster_ids,
            )

    return True
