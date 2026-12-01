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
from unittest.mock import patch

import pytest

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.db_meta.models import Cluster, Machine, ProxyInstance, Spec, StorageInstance, TenDBClusterSpiderExt
from backend.tests.mock_data.components.dbconfig import DBConfigApiMock
from backend.tests.mock_data.components.drs import DRSApiMock
from backend.tests.mock_data.ticket.tendbcluster_flow import (
    TBINLOGDUMPER_APPLY_DATA,
    TENDB_SPIDER_REDUCE_NODES_DATA,
    TENDBCLUSTER_APPLY_DATA,
    TENDBCLUSTER_CHECKSUM_DATA,
    TENDBCLUSTER_CLUSTER_DATA,
    TENDBCLUSTER_DB_TABLE_BACKUP_DATA,
    TENDBCLUSTER_FULL_BACKUP_DATA,
    TENDBCLUSTER_MACHINE_DATA,
    TENDBCLUSTER_PROXYINSTANCE_DATA,
    TENDBCLUSTER_ROLLBACK_CLUSTER_DATA,
    TENDBCLUSTER_SPEC_DATA,
    TENDBCLUSTER_SPIDER_SLAVE_APPLY_DATA,
    TENDBCLUSTER_SPIDER_SWITCH_NODES_DATA,
    TENDBCLUSTER_SPIDEREXT_DATA,
    TENDBCLUSTER_STORAGE_INSTANCE,
    MySQLFixPointRollbackDetailSerializerMock,
)
from backend.tests.ticket.decorator import use_pipeline_mock
from backend.tests.ticket.server_base import BaseTicketTest

logger = logging.getLogger("test")
pytestmark = pytest.mark.django_db


@pytest.fixture(scope="class", autouse=True)
def setup_tendbcluster_database(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        # 初始化集群数据
        cluster = Cluster.objects.create(**TENDBCLUSTER_CLUSTER_DATA)
        Machine.objects.bulk_create([Machine(**data) for data in TENDBCLUSTER_MACHINE_DATA])
        storage_instances = StorageInstance.objects.bulk_create(
            [StorageInstance(**data) for data in TENDBCLUSTER_STORAGE_INSTANCE]
        )
        proxy_instances = ProxyInstance.objects.bulk_create(
            [ProxyInstance(**data) for data in TENDBCLUSTER_PROXYINSTANCE_DATA]
        )
        storage_instances[0].cluster.add(cluster)
        for proxy in proxy_instances:
            proxy.cluster.add(cluster)
            proxy.storageinstance.add(storage_instances[0])
        Spec.objects.bulk_create([Spec(**data) for data in TENDBCLUSTER_SPEC_DATA])
        TenDBClusterSpiderExt.objects.bulk_create(
            [TenDBClusterSpiderExt(**data) for data in TENDBCLUSTER_SPIDEREXT_DATA]
        )
        yield
        tendbcluster_cluster_types = ClusterType.db_type_to_cluster_types(DBType.TenDBCluster)
        Cluster.objects.filter(cluster_type__in=tendbcluster_cluster_types).delete()
        TenDBClusterSpiderExt.objects.filter(spider_role="spider_master").delete()
        ProxyInstance.objects.filter(cluster_type__in=tendbcluster_cluster_types).delete()
        StorageInstance.objects.filter(cluster_type__in=tendbcluster_cluster_types).delete()
        Machine.objects.filter(cluster_type__in=tendbcluster_cluster_types).delete()
        Spec.objects.filter(spec_cluster_type=DBType.TenDBCluster).delete()


class TestTenDBClusterFlow(BaseTicketTest):
    """
    tendbcluster测试类
    """

    @classmethod
    def apply_patches(cls):
        cls.patches.extend(
            [
                patch("backend.db_services.mysql.remote_service.handlers.DRSApi", DRSApiMock),
                # 提单参数校验链路(pre_check_ctl_primary_routing_accessible)会真实调用 DRS:
                # - cluster.tendbcluster_ctl_primary_address 探测 ctl primary(tdbctl get primary)
                # - TenDBClusterRoutingValidator 查询/探活全部路由节点(含 remote)
                # pipeline 内的 DRS 调用因 run_pipeline 已 mock 不会执行,
                # 这两处按各自模块命名空间分别拦截(patch 只替换对应模块内的 DRSApi 名字)
                patch("backend.db_meta.models.cluster.DRSApi", DRSApiMock),
                patch("backend.flow.engine.validate.tendbcluster_routing_validate.DRSApi", DRSApiMock),
                patch("backend.flow.utils.spider.spider_bk_config.DBConfigApi", DBConfigApiMock),
                # spider 侧 calc_spider_max_count 现在经由 mysql_bk_config.get_mysql_config 间接调用
                # DBConfigApi.get_or_generate_instance_config，需要在 mysql_bk_config 模块内也拦截，
                # 否则 CI 环境下会真实发起 HTTP 请求（bk-dbm-dbconfig 无法解析）导致用例失败
                patch("backend.flow.utils.mysql.mysql_bk_config.DBConfigApi", DBConfigApiMock),
                patch("backend.ticket.builders.tendbcluster.tendb_apply.DBConfigApi", DBConfigApiMock),
                patch(
                    "backend.ticket.builders.tendbcluster.tendb_fixpoint_rollback.MySQLFixPointRollbackDetailSerializer",
                    MySQLFixPointRollbackDetailSerializerMock,
                ),
                patch(
                    "backend.ticket.builders.tendbcluster.tendb_spider_reduce_nodes.TendbSpiderReduceNodesDetailSerializer.validate_min_spider_count",  # noqa
                    return_value=None,
                ),
            ]
        )
        super().apply_patches()

    @use_pipeline_mock
    def test_tendbcluster_apply_flow(self):
        self.flow_test(TENDBCLUSTER_APPLY_DATA)

    @use_pipeline_mock
    def test_tendbcluster_full_backup_flow(self):
        # tendbcluster全库备份
        self.flow_test(TENDBCLUSTER_FULL_BACKUP_DATA)

    @use_pipeline_mock
    def test_tendbcluster_back_up_flow(self):
        self.flow_test(TENDBCLUSTER_DB_TABLE_BACKUP_DATA)

    @use_pipeline_mock
    def test_tendbcluster_checksum_flow(self):
        self.flow_test(TENDBCLUSTER_CHECKSUM_DATA)

    @use_pipeline_mock
    def test_tendbcluster_rollback_cluster_flow(self):
        self.flow_test(TENDBCLUSTER_ROLLBACK_CLUSTER_DATA)

    @use_pipeline_mock
    def test_tendbcluster_spider_slave_apply_flow(self):
        self.flow_test(TENDBCLUSTER_SPIDER_SLAVE_APPLY_DATA)

    @use_pipeline_mock
    def test_tendbcluster_spider_switch_nodes_flow(self):
        self.flow_test(TENDBCLUSTER_SPIDER_SWITCH_NODES_DATA)

    @use_pipeline_mock
    def test_tbinlogdumper_apply_flow(self):
        # Tbinlogdumper 部署: start --> itsm --> PAUSE --> INNER_FLOW --> end
        self.flow_test(TBINLOGDUMPER_APPLY_DATA)

    @use_pipeline_mock
    def test_spider_reduce_nodes_flow(self):
        # TenDB Spider 接入层缩容: start --> itsm --> PAUSE --> INNER_FLOW --> end
        self.flow_test(TENDB_SPIDER_REDUCE_NODES_DATA)
