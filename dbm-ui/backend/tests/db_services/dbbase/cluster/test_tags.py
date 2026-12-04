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
# add_cluster_tag_keys / create_cluster_tags 的返回值契约：
# 「传了标签却一条都没落地」必须返回 False，让调用方判失败；幂等（集群上已有同名键）仍返回 True。
from unittest import mock

import pytest

from backend.db_services.dbbase.cluster.tags import add_cluster_tag_keys, create_cluster_tags

_MODULE = "backend.db_services.dbbase.cluster.tags"

TAGS = [{"env": "test"}, {"team": "db"}]


def _add(bk_biz_id, cluster_ids, tags):
    """add_cluster_tag_keys 被 @transaction.atomic 装饰，单测里 patch 掉 atomic 避免连库。"""
    with mock.patch(f"{_MODULE}.transaction.atomic"):
        return add_cluster_tag_keys.__wrapped__(bk_biz_id=bk_biz_id, cluster_ids=cluster_ids, tags=tags)


class _Tag:
    def __init__(self, key, tag_id, value="v"):
        self.key = key
        self.id = tag_id
        self.value = value


def _make_cluster_qs(cluster_ids):
    """Cluster.objects.filter(...) 的返回值，只支持本函数用到的链式调用。"""
    qs = mock.MagicMock()
    qs.select_for_update.return_value.order_by.return_value.values_list.return_value = cluster_ids
    qs.exclude.return_value.values_list.return_value = cluster_ids
    return qs


@pytest.fixture
def patched():
    with mock.patch(f"{_MODULE}.Cluster") as cluster_model, mock.patch(f"{_MODULE}.Tag") as tag_model, mock.patch(
        f"{_MODULE}.create_cluster_tags"
    ) as create_tags:
        cluster_model.objects.filter.return_value = _make_cluster_qs([7])
        yield cluster_model, tag_model, create_tags


def test_returns_true_when_tags_bound(patched):
    _cluster_model, _tag_model, create_tags = patched
    create_tags.return_value = [_Tag("env", 1), _Tag("team", 2)]

    assert _add(bk_biz_id=3, cluster_ids=[7], tags=TAGS) is True


def test_returns_false_when_tags_empty(patched):
    _cluster_model, _tag_model, create_tags = patched

    assert _add(bk_biz_id=3, cluster_ids=[7], tags=[]) is False
    create_tags.assert_not_called()


def test_returns_false_when_cluster_ids_empty(patched):
    _cluster_model, _tag_model, create_tags = patched

    assert _add(bk_biz_id=3, cluster_ids=[], tags=TAGS) is False
    create_tags.assert_not_called()


def test_returns_false_when_cluster_not_in_biz(patched):
    """集群不属于该业务：查不到集群，必须失败而不是静默跳过。"""
    cluster_model, _tag_model, create_tags = patched
    cluster_model.objects.filter.return_value = _make_cluster_qs([])

    assert _add(bk_biz_id=3, cluster_ids=[99], tags=TAGS) is False
    create_tags.assert_not_called()


def test_returns_false_when_no_tag_created(patched):
    """传了标签但 create_cluster_tags 一条都没产出（如 key 为空），必须失败。"""
    _cluster_model, _tag_model, create_tags = patched
    create_tags.return_value = []

    assert _add(bk_biz_id=3, cluster_ids=[7], tags=TAGS) is False


def test_returns_false_when_part_of_tags_invalid(patched):
    """部分标签项因 key 为空被跳过（数量对不上），视为入参非法。"""
    _cluster_model, _tag_model, create_tags = patched
    create_tags.return_value = [_Tag("env", 1)]  # 传了 2 个，只产出 1 个

    assert _add(bk_biz_id=3, cluster_ids=[7], tags=TAGS) is False


def test_idempotent_when_cluster_already_has_tag(patched):
    """集群上已有同名标签键：不重复插入，但标签确实生效，仍返回 True。"""
    cluster_model, _tag_model, create_tags = patched
    create_tags.return_value = [_Tag("env", 1)]
    # 第一次 filter 取目标集群（命中），第二次 filter 取需要新增的集群（已存在该 key，为空）
    cluster_model.objects.filter.side_effect = [_make_cluster_qs([7]), _make_cluster_qs([])]

    assert _add(bk_biz_id=3, cluster_ids=[7], tags=[{"env": "test"}]) is True


# ---- create_cluster_tags ----
def test_create_cluster_tags_skips_empty_key(patched):
    _cluster_model, tag_model, _create_tags = patched
    tag_model.objects.get_or_create.return_value = (_Tag("env", 1), True)

    result = create_cluster_tags(3, [{"env": "test"}, {"": "bad"}])

    assert len(result) == 1
    tag_model.objects.get_or_create.assert_called_once()


def test_create_cluster_tags_returns_empty_for_empty_input(patched):
    _cluster_model, tag_model, _create_tags = patched

    assert create_cluster_tags(3, []) == []
    tag_model.objects.get_or_create.assert_not_called()


# ---- 失败必须留日志，方便排查是哪一环出的问题 ----
CASE_HINT = {
    "cluster_ids_empty": "cluster_ids is empty",
    "tags_empty": "tags is empty",
    "cluster_not_found": "no cluster matched",
    "no_tag_created": "created nothing",
    "partial_invalid": "invalid tag item(s) skipped",
}


@pytest.mark.parametrize("case", list(CASE_HINT), ids=list(CASE_HINT))
def test_returns_false_writes_error_log(patched, caplog, case):
    cluster_model, _tag_model, create_tags = patched
    kwargs = {"bk_biz_id": 3, "cluster_ids": [7], "tags": TAGS}

    if case == "cluster_ids_empty":
        kwargs["cluster_ids"] = []
    elif case == "tags_empty":
        kwargs["tags"] = []
    elif case == "cluster_not_found":
        cluster_model.objects.filter.return_value = _make_cluster_qs([])
    elif case == "no_tag_created":
        create_tags.return_value = []
    elif case == "partial_invalid":
        create_tags.return_value = [_Tag("env", 1)]

    with caplog.at_level("ERROR", logger="root"):
        assert _add(**kwargs) is False

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert errors, f"{case} 返回 False 但没有 error 日志"
    assert "add_cluster_tag_keys" in errors[0].getMessage()
    # 具体原因要能从日志里读出来
    assert CASE_HINT[case] in errors[0].getMessage()


def test_success_writes_bind_log(patched, caplog):
    _cluster_model, _tag_model, create_tags = patched
    create_tags.return_value = [_Tag("env", 1, "test")]

    with caplog.at_level("INFO", logger="root"):
        assert _add(bk_biz_id=3, cluster_ids=[7], tags=[{"env": "test"}]) is True

    assert any("bind tag env=test" in r.getMessage() for r in caplog.records)


def test_empty_key_writes_warning(patched, caplog):
    _cluster_model, tag_model, _create_tags = patched
    tag_model.objects.get_or_create.return_value = (_Tag("env", 1), True)

    with caplog.at_level("WARNING", logger="root"):
        create_cluster_tags(3, [{"": "bad"}])

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert warnings and "empty key" in warnings[0].getMessage()
