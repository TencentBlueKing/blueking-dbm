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
# 校验 Es 部署单据的 tags 链路：flow 层把 tags 透传给 api.cluster.es.create，
# 建集群元数据时用真实的 Cluster.id 绑定标签；没有 tags 时保持原有行为。纯 mock，不依赖数据库。
from contextlib import ExitStack, nullcontext
from unittest import mock

import pytest

from backend.db_meta.api.cluster.es.create import create as es_cluster_create
from backend.flow.engine.bamboo.scene.es.es_apply_flow import EsApplyFlow
from backend.flow.engine.bamboo.scene.es.es_fake_apply_flow import EsFakeApplyFlow
from backend.flow.utils.es.es_db_meta import EsDBMeta

_FLOW_MODULE = "backend.flow.utils.es.es_db_meta"
_API_MODULE = "backend.db_meta.api.cluster.es.create"

# 区分「调用方没传 tags」和「显式传了 tags=None」两种情况
_UNSET = object()


def _ticket_data(**extra) -> dict:
    data = {
        "bk_biz_id": 3,
        "bk_cloud_id": 0,
        "created_by": "admin",
        "cluster_name": "es01",
        "cluster_alias": "es01",
        "domain": "es.es01.demo.db",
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
            stack.enter_context(mock.patch.object(EsDBMeta, f"_EsDBMeta{private}", return_value=[], create=True))
        api.cluster.es.create.return_value = new_cluster
        yield api.cluster.es.create


def test_es_apply_forwards_tags_to_cluster_create(patched_flow):
    tags = [{"env": "test"}, {"team": "db"}]

    assert EsDBMeta(_ticket_data(tags=tags)).es_apply() is True

    patched_flow.assert_called_once()
    assert patched_flow.call_args.kwargs["tags"] == tags


def test_es_apply_without_tags_forwards_empty_list(patched_flow):
    assert EsDBMeta(_ticket_data()).es_apply() is True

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
        "EsCCTopoOperator",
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
        "name": "es01",
        "alias": "es01",
        "immute_domain": "es.es01.demo.db",
        "db_module_id": 123,
        "major_version": "1.0.0",
        "storages": [{"ip": "127.0.0.1", "port": 9200}],
    }
    kwargs.update(overrides)
    if tags is not _UNSET:
        kwargs["tags"] = tags
    # create 被 @transaction.atomic 包装，单测里直接调用未包装的实现，避免连库
    return es_cluster_create.__wrapped__(**kwargs)


@pytest.mark.parametrize(
    "location, expected_region, expected_cloud",
    [
        ({"bk_cloud_region": "ap-shanghai"}, "上海", "ap-shanghai"),
        ({"bk_cloud_region": "default"}, "default", "ap-shanghai"),
        ({"city_code": "深圳"}, "深圳", ""),
        ({"city_code": "default"}, "default", ""),
    ],
)
def test_deploy_writes_cloud_region_and_legacy_city(
    patched_flow, patched_create, location, expected_region, expected_cloud
):
    data = _ticket_data(ticket_type="ES_APPLY")
    data.pop("city_code")
    data.update(location)
    with mock.patch(
        "backend.flow.engine.bamboo.scene.es.es_flow.DBConfigApi.query_conf_item", return_value={"content": {}}
    ):
        flow = EsApplyFlow("root_id", data)
    EsDBMeta(flow._EsApplyFlow__get_flow_data()).es_apply()
    kwargs = patched_flow.call_args.kwargs
    machine = mock.Mock(bk_cloud_region="ap-shanghai")
    machine.bk_city.logical_city.name = "上海"
    with mock.patch(f"{_API_MODULE}.Machine.objects.filter") as machine_filter:
        machine_filter.return_value.select_related.return_value = [machine]
        _call_create(
            bk_cloud_region=kwargs["bk_cloud_region"],
            region=kwargs["region"],
            cloud_zone_list=kwargs["cloud_zone_list"],
        )
        machine_filter.assert_called_once_with(bk_cloud_id=0, ip__in={"127.0.0.1"})
    stored = patched_create[1].objects.create.call_args.kwargs
    assert (stored["bk_cloud_region"], stored["region"]) == (expected_cloud, expected_region)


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


# ---- flow 构造阶段：EsFlow.get_flow_base_data 是白名单构造，tags 必须显式写回 flow_data ----
@pytest.mark.parametrize(
    "flow_class, module_path",
    [
        (EsApplyFlow, "backend.flow.engine.bamboo.scene.es.es_apply_flow"),
        (EsFakeApplyFlow, "backend.flow.engine.bamboo.scene.es.es_fake_apply_flow"),
    ],
    ids=["apply", "fake_apply"],
)
@pytest.mark.parametrize("tags", [[{"env": "test"}], []], ids=["with_tags", "without_tags"])
def test_get_flow_data_keeps_tags(flow_class, module_path, tags):
    # 不走 __init__（依赖 dbconfig/密码服务），只验证 __get_flow_data 的合并逻辑
    flow = object.__new__(flow_class)
    flow.cluster_alias = "es01"
    flow.nodes = {}
    flow.tags = tags

    with mock.patch.object(flow_class, "get_flow_base_data", return_value={"bk_biz_id": 3, "ticket_type": "ES_APPLY"}):
        flow_data = getattr(flow, f"_{flow_class.__name__}__get_flow_data")()

    assert flow_data["tags"] == tags
    assert flow_data["cluster_alias"] == "es01"
