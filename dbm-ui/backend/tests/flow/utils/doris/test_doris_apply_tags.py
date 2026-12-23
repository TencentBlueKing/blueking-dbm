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
# 校验 Doris 部署单据的 tags 链路：flow 层把 tags 透传给 api.cluster.doris.create，
# 建集群元数据时用真实的 Cluster.id 绑定标签；没有 tags 时保持原有行为。纯 mock，不依赖数据库。
from contextlib import ExitStack, nullcontext
from unittest import mock

import pytest

from backend.db_meta.api.cluster.doris.create import create as doris_cluster_create
from backend.flow.utils.doris.doris_db_meta import DorisDBMeta

_FLOW_MODULE = "backend.flow.utils.doris.doris_db_meta"
_API_MODULE = "backend.db_meta.api.cluster.doris.create"

# 区分「调用方没传 tags」和「显式传了 tags=None」两种情况
_UNSET = object()


def _ticket_data(**extra) -> dict:
    data = {
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "created_by": "admin",
        "cluster_name": "doris01",
        "cluster_alias": "doris01",
        "domain": "doris.doris01.demo.db",
        "db_version": "1.0.0",
        "city_code": "sz",
        "disaster_tolerance_level": "NONE",
    }
    data.update(extra)
    return data


@pytest.fixture
def patched_flow():
    new_cluster = mock.MagicMock(id=1001, bk_biz_id=3)
    with ExitStack() as stack:
        stack.enter_context(mock.patch(f"{_FLOW_MODULE}.atomic", return_value=nullcontext()))
        api = stack.enter_context(mock.patch(f"{_FLOW_MODULE}.api"))
        # 机器/实例的组装依赖节点数据，与 tags 无关，直接打桩
        for private in ("__generate_machine", "__generate_storage_instance"):
            stack.enter_context(mock.patch.object(DorisDBMeta, f"_DorisDBMeta{private}", return_value=[], create=True))
        api.cluster.doris.create.return_value = new_cluster
        yield api.cluster.doris.create


def test_doris_apply_forwards_tags_to_cluster_create(patched_flow):
    tags = [{"env": "test"}, {"team": "db"}]

    assert DorisDBMeta(_ticket_data(tags=tags)).doris_apply() is True

    patched_flow.assert_called_once()
    assert patched_flow.call_args.kwargs["tags"] == tags


def test_doris_apply_without_tags_forwards_empty_list(patched_flow):
    assert DorisDBMeta(_ticket_data()).doris_apply() is True

    patched_flow.assert_called_once()
    assert patched_flow.call_args.kwargs["tags"] == []


@pytest.fixture
def patched_create():
    cluster_obj = mock.MagicMock(id=1001)
    names = (
        "request_validator",
        "common",
        "Cluster",
        "ClusterEntry",
        "StorageInstance",
        "add_cluster_tag_keys",
        "DorisCCTopoOperator",
        "Machine",
    )
    with ExitStack() as stack:
        patched = {name: stack.enter_context(mock.patch(f"{_API_MODULE}.{name}")) for name in names}
        validator = patched["request_validator"]
        validator.validated_integer.side_effect = lambda value: value
        validator.validated_domain.side_effect = lambda value: value
        validator.validated_storage_list.side_effect = lambda value, **kwargs: value
        patched["Cluster"].objects.create.return_value = cluster_obj
        yield patched["add_cluster_tag_keys"], patched["Cluster"]


def _call_create(tags=_UNSET, **overrides):
    kwargs = {
        "bk_cloud_id": 0,
        "bk_biz_id": 3,
        "name": "doris01",
        "alias": "doris01",
        "immute_domain": "doris.doris01.demo.db",
        "db_module_id": 123,
        "major_version": "1.0.0",
        "storages": [],
    }
    kwargs.update(overrides)
    if tags is not _UNSET:
        kwargs["tags"] = tags
    # create 被 @transaction.atomic 包装，单测里直接调用未包装的实现，避免连库
    return doris_cluster_create.__wrapped__(**kwargs)


def test_create_binds_tags_with_real_cluster_id(patched_create):
    add_tags, _ = patched_create
    tags = [{"env": "test"}, {"team": "db"}]

    _call_create(tags=tags)

    add_tags.assert_called_once_with(bk_biz_id=3, cluster_ids=[1001], tags=tags)


@pytest.mark.parametrize("tags", [_UNSET, None, []], ids=["omitted", "explicit_none", "empty_list"])
def test_create_without_tags_binds_empty_list(patched_create, tags):
    add_tags, _ = patched_create

    _call_create(tags=tags)

    add_tags.assert_called_once_with(bk_biz_id=3, cluster_ids=[1001], tags=[])


def test_create_binds_tags_right_after_cluster_created(patched_create):
    add_tags, cluster_model = patched_create
    calls = []
    cluster_model.objects.create.side_effect = lambda **kwargs: calls.append("create") or mock.MagicMock(id=1001)
    add_tags.side_effect = lambda **kwargs: calls.append("bind")

    _call_create(tags=[{"env": "test"}])

    assert calls == ["create", "bind"]


# ---- flow 构造阶段：DorisBaseFlow.get_flow_base_data 是白名单构造，tags 必须显式写回 flow_data ----
@pytest.mark.parametrize("tags", [[{"env": "test"}], []], ids=["with_tags", "without_tags"])
def test_get_flow_data_keeps_tags(tags):
    from backend.flow.engine.bamboo.scene.doris import doris_apply_flow as module

    # 不走 __init__（依赖集群元数据/密码服务），只验证 __get_flow_data 的合并逻辑
    flow = object.__new__(module.DorisApplyFlow)
    flow.cluster_alias = "doris01"
    flow.nodes = {"follower": [{"ip": "127.0.0.1"}]}
    flow.tags = tags

    with ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(module.DorisApplyFlow, "get_flow_base_data", return_value={"bk_biz_id": 3})
        )
        stack.enter_context(mock.patch.object(module, "DBPasswordHandler"))
        stack.enter_context(mock.patch.object(module, "make_meta_host_map", return_value={}))
        flow_data = getattr(flow, "_DorisApplyFlow__get_flow_data")()

    assert flow_data["tags"] == tags
    assert flow_data["cluster_alias"] == "doris01"
    assert flow_data["master_fe_ip"] == "127.0.0.1"
