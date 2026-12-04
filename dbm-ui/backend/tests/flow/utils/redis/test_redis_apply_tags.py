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
# 校验 Redis 部署的「绑定集群标签」独立节点：
# 1) 组件按 immute_domain 反查 cluster_id，并在写入前对 bk_biz_id / cluster_id 做类型转换；
# 2) 无标签时直接成功返回且不调用 add_cluster_tag_keys；
# 3) 各部署流程把该节点接在「建立集群 元数据」之后。纯 mock，不依赖数据库。
import importlib
import inspect
from unittest import mock

import pytest

from backend.flow.plugins.components.collections.common.bind_cluster_tags import BindClusterTagsService

_MODULE = "backend.flow.plugins.components.collections.common.bind_cluster_tags"

TAGS = [{"env": "test"}, {"team": "db"}]


class _FakeData:
    """模拟 bamboo 活动节点的 data 对象。"""

    def __init__(self, kwargs, global_data=None):
        self._inputs = {"kwargs": kwargs, "global_data": global_data or {}}

    def get_one_of_inputs(self, key):
        return self._inputs.get(key)


def _run(kwargs, global_data=None):
    service = BindClusterTagsService()
    service.log_info = lambda *a, **k: None
    service.log_error = lambda *a, **k: None
    data = _FakeData(kwargs, global_data)
    return service._execute(data, parent_data=None)


def _run_real_shape(cluster, global_data=None, **extra):
    """模拟流程真实下发结构：业务参数在 kwargs["cluster"] 里，由 asdict(act_kwargs) 产出。"""
    return _run({**extra, "cluster": cluster}, global_data)


@pytest.fixture
def patched():
    with mock.patch(f"{_MODULE}.Cluster") as cluster_model, mock.patch(
        f"{_MODULE}.add_cluster_tag_keys", return_value=True
    ) as add_tags:
        cluster_model.objects.filter.return_value.values_list.return_value = [7]
        yield cluster_model, add_tags


# ---- 真实下发结构：tags 在 kwargs["cluster"] 子字典里 ----
def test_reads_tags_from_cluster_subdict(patched):
    """流程用 asdict(act_kwargs) 下发，tags 在 cluster 里而不是顶层。"""
    cluster_model, add_tags = patched

    result = _run_real_shape(
        {"bk_biz_id": "3", "immute_domain": "cache.a.db", "tags": TAGS},
        exec_ip="127.0.0.1",
    )

    assert result is True
    cluster_model.objects.filter.assert_called_once_with(bk_biz_id=3, immute_domain="cache.a.db")
    add_tags.assert_called_once_with(bk_biz_id=3, cluster_ids=[7], tags=TAGS)


def test_cluster_subdict_takes_precedence_over_top_level(patched):
    """两处都有同名 key 时以 cluster 为准，避免顶层残留值覆盖真实参数。"""
    _cluster_model, add_tags = patched

    _run_real_shape({"bk_biz_id": 3, "immute_domain": "cache.a.db", "tags": TAGS}, tags=[{"other": "x"}])

    add_tags.assert_called_once_with(bk_biz_id=3, cluster_ids=[7], tags=TAGS)


def test_missing_tags_in_cluster_subdict_skips(patched):
    """cluster 里没有 tags 时跳过绑定并成功，不能报失败。"""
    _cluster_model, add_tags = patched

    assert _run_real_shape({"bk_biz_id": 3, "immute_domain": "cache.a.db"}) is True
    add_tags.assert_not_called()


# ---- 正常路径：按域名反查集群 ----
def test_bind_by_domain_converts_types(patched):
    cluster_model, add_tags = patched

    assert _run({"bk_biz_id": "3", "immute_domain": "cache.a.db", "tags": TAGS}) is True

    # 字符串业务ID必须转成 int，否则查不到集群
    cluster_model.objects.filter.assert_called_once_with(bk_biz_id=3, immute_domain="cache.a.db")
    add_tags.assert_called_once_with(bk_biz_id=3, cluster_ids=[7], tags=TAGS)


def test_returns_false_when_nothing_bound(patched):
    """传了标签但 add_cluster_tag_keys 返回 False（一条都没落地），节点必须失败。"""
    cluster_model, add_tags = patched
    add_tags.return_value = False

    assert _run({"bk_biz_id": 3, "immute_domain": "cache.a.db", "tags": TAGS}) is False
    add_tags.assert_called_once()


def test_returns_true_when_bound(patched):
    _cluster_model, add_tags = patched
    add_tags.return_value = True

    assert _run({"bk_biz_id": 3, "immute_domain": "cache.a.db", "tags": TAGS}) is True


def test_bk_biz_id_falls_back_to_global_data(patched):
    cluster_model, add_tags = patched

    assert _run({"immute_domain": "cache.a.db", "tags": TAGS}, global_data={"bk_biz_id": "5"}) is True

    cluster_model.objects.filter.assert_called_once_with(bk_biz_id=5, immute_domain="cache.a.db")
    assert add_tags.call_args.kwargs["bk_biz_id"] == 5


def test_explicit_cluster_ids_skip_domain_lookup(patched):
    cluster_model, add_tags = patched

    assert _run({"bk_biz_id": 3, "cluster_ids": ["11", "12"], "tags": TAGS}) is True

    cluster_model.objects.filter.assert_not_called()
    add_tags.assert_called_once_with(bk_biz_id=3, cluster_ids=[11, 12], tags=TAGS)


# ---- 边界与错误 ----
@pytest.mark.parametrize("tags", [[], None], ids=["empty", "none"])
def test_no_tags_is_noop(patched, tags):
    _cluster_model, add_tags = patched

    assert _run({"bk_biz_id": 3, "immute_domain": "cache.a.db", "tags": tags}) is True
    add_tags.assert_not_called()


def test_domain_not_found_returns_false(patched):
    cluster_model, add_tags = patched
    cluster_model.objects.filter.return_value.values_list.return_value = []

    assert _run({"bk_biz_id": 3, "immute_domain": "missing.db", "tags": TAGS}) is False
    add_tags.assert_not_called()


def test_missing_cluster_ids_and_domain_returns_false(patched):
    _cluster_model, add_tags = patched

    assert _run({"bk_biz_id": 3, "tags": TAGS}) is False
    add_tags.assert_not_called()


@pytest.mark.parametrize("bad_biz", ["", None, "abc"])
def test_invalid_bk_biz_id_returns_false(patched, bad_biz):
    _cluster_model, add_tags = patched

    # 业务ID非法时直接失败，避免拿 None/NaN 去过滤而静默绑不上
    assert _run({"bk_biz_id": bad_biz, "immute_domain": "cache.a.db", "tags": TAGS}) is False
    add_tags.assert_not_called()


def test_add_tags_exception_propagates(patched):
    _cluster_model, add_tags = patched
    add_tags.side_effect = RuntimeError("db down")

    with pytest.raises(RuntimeError):
        _run({"bk_biz_id": 3, "immute_domain": "cache.a.db", "tags": TAGS})


# ---- 流程接入：节点必须排在「建立集群 元数据」之后 ----
FLOWS = [
    "backend.flow.engine.bamboo.scene.redis.redis_twemproxy_cluster_apply_flow",
    "backend.flow.engine.bamboo.scene.redis.redis_predixy_cluster_apply_flow",
    "backend.flow.engine.bamboo.scene.redis.redis_predixy_tendisplus_ins_flow",
    "backend.flow.engine.bamboo.scene.redis.redis_instance_apply_flow",
]


@pytest.mark.parametrize("module_path", FLOWS, ids=[p.rsplit(".", 1)[-1] for p in FLOWS])
def test_flow_wires_bind_cluster_tags(module_path):
    source = inspect.getsource(importlib.import_module(module_path))

    assert "BindClusterTagsComponent" in source, f"{module_path} 未接入绑定标签节点"
    assert 'act_name=_("绑定集群标签")' in source or "绑定集群标签" in source


@pytest.mark.parametrize("module_path", FLOWS[:3], ids=[p.rsplit(".", 1)[-1] for p in FLOWS[:3]])
def test_cluster_flow_binds_after_meta(module_path):
    """集群版流程：绑定标签节点必须出现在「建立集群 元数据」之后。"""
    source = inspect.getsource(importlib.import_module(module_path))

    meta_pos = source.index('act_name=_("建立集群 元数据")')
    bind_pos = source.index("BindClusterTagsComponent.code")
    assert bind_pos > meta_pos


def test_instance_flow_binds_after_meta():
    """主从流程：绑定标签节点必须出现在写入元数据之后（否则域名还查不到集群）。"""
    source = inspect.getsource(
        importlib.import_module("backend.flow.engine.bamboo.scene.redis.redis_instance_apply_flow")
    )

    meta_pos = source.index("RedisDBMeta.redis_instance.__name__")
    bind_pos = source.index("BindClusterTagsComponent.code")
    assert bind_pos > meta_pos
    # 主从单据 tags 在 infos 子项，需回退顶层
    assert 'rule.get("tags") or self.data.get("tags")' in source
