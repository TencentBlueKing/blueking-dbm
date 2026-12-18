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
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.db_meta import api
from backend.db_meta.enums.cluster_type import ClusterType
from backend.db_meta.models import Cluster, Machine, StorageInstance, StorageInstanceTuple
from backend.db_services.dbbase.constants import IpSource
from backend.flow.utils.sqlserver.sqlserver_db_meta import SqlserverDBMeta
from backend.tests.mock_data.components.drs import DRSApiMock
from backend.tests.mock_data.constant import DB_MODULE_ID
from backend.tests.mock_data.ticket.sqlserver_flow import (
    BK_BIZ_ID,
    CLUSTER_ID,
    DBCONFIG_DATA,
    SQLSERVER_BACKUP_TICKET_DATA,
    SQLSERVER_CLEAR_DBS_TICKET_DATA,
    SQLSERVER_CLUSTER_DATA,
    SQLSERVER_DATA_MIGRATE_TICKET_DATA,
    SQLSERVER_DBRENAME_TICKET_DATA,
    SQLSERVER_DESTROY_TICKET_DATA,
    SQLSERVER_DISABLE_TICKET_DATA,
    SQLSERVER_ENABLE_TICKET_DATA,
    SQLSERVER_HA_APPLY_TICKET_DATA,
    SQLSERVER_HA_MANUAL_DATA,
    SQLSERVER_IMPORT_SQLFILE_TICKET_DATA,
    SQLSERVER_MACHINE_DATA,
    SQLSERVER_MASTER_FAIL_OVER_TICKET_DATA,
    SQLSERVER_MASTER_SLAVE_SWITCH_TICKET_DATA,
    SQLSERVER_RESET_TICKET_DATA,
    SQLSERVER_RESTORE_LOCAL_SLAVE_TICKET_DATA,
    SQLSERVER_RESTORE_SLAVE_SOURCE_TICKET_DATA,
    SQLSERVER_RESTORE_SLAVE_TICKET_DATA,
    SQLSERVER_ROLLBACK_LOCAL_TICKET_DATA,
    SQLSERVER_ROLLBACK_TICKET_DATA,
    SQLSERVER_SINGLE_APPLY_TICKET_DATA,
    SQLSERVER_SINGLE_MANUAL_DATA,
    SQLSERVER_STORAGE_INSTANCE_DATA,
)
from backend.tests.ticket.decorator import use_pipeline_mock
from backend.tests.ticket.server_base import BaseTicketTest
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.common.base import set_cloud_zone_list
from backend.ticket.builders.sqlserver.sqlserver_restore_slave import SQLServerRestoreSlaveResourceParamBuilder
from backend.ticket.constants import TicketType

logger = logging.getLogger("test")
pytestmark = pytest.mark.django_db


@pytest.fixture(scope="class", autouse=True)
def setup_sqlserver_database(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        # 创建外部用户和内外部用户映射
        Machine.objects.bulk_create([Machine(**data) for data in SQLSERVER_MACHINE_DATA])
        Cluster.objects.bulk_create([Cluster(**data) for data in SQLSERVER_CLUSTER_DATA])
        StorageInstance.objects.bulk_create([StorageInstance(**data) for data in SQLSERVER_STORAGE_INSTANCE_DATA])
        cluster_single = Cluster.objects.get(cluster_type=ClusterType.SqlserverSingle.value)
        cluster_ha = Cluster.objects.get(cluster_type=ClusterType.SqlserverHA.value)
        storage_instance_single = StorageInstance.objects.get(cluster_type=ClusterType.SqlserverSingle.value)
        storage_instances = StorageInstance.objects.filter(cluster_type=ClusterType.SqlserverHA.value)
        StorageInstanceTuple.objects.create(ejector=storage_instances[0], receiver=storage_instances[1])
        storage_instance_single.cluster.add(cluster_single)
        for storageinstance in storage_instances:
            storageinstance.cluster.add(cluster_ha)
        yield
        Cluster.objects.filter(cluster_type__in=[ClusterType.SqlserverHA, ClusterType.SqlserverSingle]).delete()
        StorageInstance.objects.filter(
            cluster_type__in=[ClusterType.SqlserverHA, ClusterType.SqlserverSingle]
        ).delete()
        Machine.objects.filter(cluster_type__in=[ClusterType.SqlserverHA, ClusterType.SqlserverSingle]).delete()


class TestSqlServerApplyFlow(BaseTicketTest):
    """
    SQLSERVER APPLY测试类。
    """

    # SQLSERVER single部署: start --> itsm --> PAUSE --> RESOURC --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_single_apply_flow(self):
        self.flow_test(SQLSERVER_SINGLE_APPLY_TICKET_DATA)

    # SQLSERVER single手动输入部署: start --> itsm --> PAUSE --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_single_manual_apply_flow(self):
        self.flow_test(SQLSERVER_SINGLE_MANUAL_DATA)

    # SQLSERVER ha部署: start --> itsm --> PAUSE --> RESOURC --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_ha_apply_flow(self):
        self.flow_test(SQLSERVER_HA_APPLY_TICKET_DATA)

    # SQLSERVER ha手动部署: start --> itsm --> PAUSE --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_ha_manual_apply_flow(self):
        self.flow_test(SQLSERVER_HA_MANUAL_DATA)

    # SQLSERVER disable: start --> itsm --> PAUSE --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_disable_flow(self):
        self.flow_test(SQLSERVER_DISABLE_TICKET_DATA)

    # SQLSERVER enable: start --> itsm --> PAUSE --> INNER_FLOW --> end
    def test_sqlserver_enable_flow(self):
        self.flow_test(SQLSERVER_ENABLE_TICKET_DATA)

    # SQLSERVER destroy: start --> itsm --> PAUSE --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_destroy_flow(self):
        self.flow_test(SQLSERVER_DESTROY_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER dbrename: start --> itsm --> PAUSE --> INNER_FLOW --> end
    def test_sqlserver_dbrename_flow(self):
        self.flow_test(SQLSERVER_DBRENAME_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER backup: start --> itsm --> PAUSE --> INNER_FLOW --> end
    def test_sqlserver_backup_flow(self):
        self.flow_test(SQLSERVER_BACKUP_TICKET_DATA)

    # SQLSERVER data_migrate: start --> itsm --> PAUSE --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_data_migrate_flow(self):
        self.flow_test(SQLSERVER_DATA_MIGRATE_TICKET_DATA)

    # SQLSERVER clear: start --> itsm --> PAUSE --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_clear_flow(self):
        self.flow_test(SQLSERVER_CLEAR_DBS_TICKET_DATA)

    # SQLSERVER import_sqlfile: start --> itsm --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_sqlserver_import_sqlfile_flow(self):
        self.flow_test(SQLSERVER_IMPORT_SQLFILE_TICKET_DATA)

    # SQLSERVER master_slave_switch: start --> itsm --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_master_slave_switch_flow(self):
        self.flow_test(SQLSERVER_MASTER_SLAVE_SWITCH_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER master_fail_over: start --> itsm --> INNER_FLOW --> end
    def test_master_fail_over_flow(self):
        self.flow_test(SQLSERVER_MASTER_FAIL_OVER_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER reset: start --> itsm --> INNER_FLOW --> end
    def test_sqlserver_reset_flow(self):
        self.flow_test(SQLSERVER_RESET_TICKET_DATA)

    # SQLSERVER restore_local_slave: start --> itsm --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_restore_local_slave_flow(self):
        self.flow_test(SQLSERVER_RESTORE_LOCAL_SLAVE_TICKET_DATA)

    # SQLSERVER restore_slave: start --> itsm --> INNER_FLOW --> end
    @use_pipeline_mock
    def test_restore_slave_flow(self):
        self.flow_test(SQLSERVER_RESTORE_SLAVE_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER restore_slave_source: start --> itsm --> INNER_FLOW --> end
    def test_restore_slave_source_flow(self):
        self.flow_test(SQLSERVER_RESTORE_SLAVE_SOURCE_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER rollback (远程构造): start --> itsm --> INNER_FLOW --> end
    def test_sqlserver_rollback_flow(self):
        """测试 SQLServer 远程定点构造流程"""
        self.flow_test(SQLSERVER_ROLLBACK_TICKET_DATA)

    @use_pipeline_mock
    # SQLSERVER rollback_local (原地构造): start --> itsm --> INNER_FLOW --> end
    def test_sqlserver_rollback_local_flow(self):
        """测试 SQLServer 原地定点构造流程"""
        self.flow_test(SQLSERVER_ROLLBACK_LOCAL_TICKET_DATA)

    @classmethod
    def apply_patches(cls):
        # 扩展基类的apply_patches方法来包括新的patch
        # 定义并启动新的patch
        mock_get_drs_api_patch = patch(
            "backend.flow.utils.sqlserver.sqlserver_db_function.DRSApi", new_callable=lambda: DRSApiMock()
        )
        mock_clear_drs_api_patch = patch(
            "backend.db_services.sqlserver.handlers.DRSApi", new_callable=lambda: DRSApiMock()
        )
        mock_single_module_infos_patch = patch(
            "backend.ticket.builders.sqlserver.sqlserver_single_apply.get_module_infos",
            return_value=DBCONFIG_DATA,
        )
        mock_restore_slave_module_infos_patch = patch(
            "backend.ticket.builders.sqlserver.sqlserver_restore_slave.get_module_infos",
            return_value=DBCONFIG_DATA,
        )
        mock_validate_sqlserver_table_selector_patch = patch(
            "backend.ticket.builders.common.base.CommonValidate.validate_sqlserver_table_selector",
            lambda *args, **kwargs: (True, ""),
        )
        # 启动新的patch并添加到self.mocks列表中以便随后可以停止它
        cls.patches.extend(
            [
                mock_get_drs_api_patch,
                mock_clear_drs_api_patch,
                mock_single_module_infos_patch,
                mock_restore_slave_module_infos_patch,
                mock_validate_sqlserver_table_selector_patch,
            ]
        )
        super().apply_patches()


class TestSqlServerApplyV2(object):
    """SQLServer 申请新机器的单据接入资源池 V2（云地域 + 云可用区）"""

    # 需要申请新机器、应全部登记为 V2 的 SQLServer 单据
    SQLSERVER_APPLY_TICKET_TYPES = [
        TicketType.SQLSERVER_SINGLE_APPLY,
        TicketType.SQLSERVER_HA_APPLY,
        TicketType.SQLSERVER_ADD_SLAVE,
        TicketType.SQLSERVER_RESTORE_SLAVE,
        TicketType.SQLSERVER_HOST_MIGRATE,
        TicketType.SQLSERVER_CLUSTER_MIGRATE,
    ]

    def test_sqlserver_apply_tickets_registered_as_v2(self):
        """6 种申请新机器的 SQLServer 单据都登记为资源池 V2"""
        for ticket_type in self.SQLSERVER_APPLY_TICKET_TYPES:
            assert BuilderFactory.need_resource_apply_v2(ticket_type) is True

    def test_deploy_apply_writes_cloud_zone_list(self):
        """部署类单据：云可用区从资源规格的 location_spec 提取到 ticket_data 顶层"""
        ticket_data = {
            "ip_source": IpSource.RESOURCE_POOL,
            "resource_spec": {
                "backend_group": {
                    "location_spec": {"bk_cloud_region": "ap-shenzhen", "bk_cloud_zone_list": ["ap-shenzhen-1"]}
                }
            },
        }

        set_cloud_zone_list(ticket_data, "backend_group", TicketType.SQLSERVER_HA_APPLY)

        assert ticket_data["bk_cloud_zone_list"] == ["ap-shenzhen-1"]
        # V1 的园区列表不再由部署单据推出
        assert ticket_data["zone_list"] == []

    def test_deploy_apply_manual_input_has_empty_cloud_zone_list(self):
        """部署类单据手动录入主机时，不限定云可用区"""
        ticket_data = {"ip_source": IpSource.MANUAL_INPUT, "resource_spec": {}}

        set_cloud_zone_list(ticket_data, "backend", TicketType.SQLSERVER_SINGLE_APPLY)

        assert ticket_data["bk_cloud_zone_list"] == []
        assert ticket_data["zone_list"] == []

    def test_restore_slave_location_spec_uses_cloud_location(self):
        """新机重建：位置参数按源集群的云地域 + 云可用区生成，master 作为互斥主机"""
        cluster_id = CLUSTER_ID + 1
        Cluster.objects.filter(id=cluster_id).update(
            bk_cloud_region="ap-shenzhen", cloud_zone_list=["ap-shenzhen-1", "ap-shenzhen-2"]
        )
        Machine.objects.filter(bk_host_id=1002).update(bk_cloud_zone="ap-shenzhen-1")

        builder = object.__new__(SQLServerRestoreSlaveResourceParamBuilder)
        builder.ticket = SimpleNamespace(bk_biz_id=BK_BIZ_ID, ticket_type=TicketType.SQLSERVER_RESTORE_SLAVE)
        builder.ticket_data = {
            "infos": [
                {
                    "cluster_ids": [cluster_id],
                    "old_nodes": {"old_slave_host": [{"ip": "2.2.2.3", "bk_cloud_id": 0, "bk_host_id": 1003}]},
                    "resource_spec": {"sqlserver_ha": {"spec_id": 2, "count": 1}},
                    "system_version": ["Windows Server 2012"],
                }
            ]
        }

        builder.format()

        role_spec = builder.ticket_data["infos"][0]["resource_spec"]["sqlserver_ha"]
        assert role_spec["location_spec"] == {
            "bk_cloud_region": "ap-shenzhen",
            "bk_cloud_zone_list": ["ap-shenzhen-1", "ap-shenzhen-2"],
        }
        assert role_spec["affinity"] == "NONE"
        # master 机器带上云可用区参与亲和性计算
        assert role_spec["current_hosts"][0]["bk_cloud_zone"] == "ap-shenzhen-1"
        # 操作系统过滤保持不变
        assert role_spec["os_names"] == ["Windows Server 2012"]

    @patch("backend.flow.utils.sqlserver.sqlserver_db_function.get_instance_time_zone", return_value="+08:00")
    def test_ha_apply_meta_writes_cloud_location(self, mock_time_zone):
        """部署类元数据录入：集群写入云地域 + 云可用区，园区列表固定为空"""
        # 铺底数据已存在 master(1002) -> slave(1003) 的同步关系，复用同一对实例录入前先清掉，否则唯一键冲突
        StorageInstanceTuple.objects.all().delete()
        immute_domain = "sqlserverha-cloud.dba-test.db"
        api.cluster.sqlserverha.create(
            bk_biz_id=BK_BIZ_ID,
            name="sqlserverha-cloud",
            immute_domain=immute_domain,
            major_version="MSSQL_Enterprise_2016",
            db_module_id=DB_MODULE_ID,
            bk_cloud_id=0,
            sync_type="mirror",
            disaster_tolerance_level="CROS_SUBZONE",
            slave_domain="sqlserverha-cloud-slave.dba-test.db",
            storages=[{"ip": "2.2.2.2", "port": 10000}, {"ip": "2.2.2.3", "port": 10000}],
            creator="admin",
            bk_cloud_region="ap-shenzhen",
            cloud_zone_list=["ap-shenzhen-1"],
        )

        cluster = Cluster.objects.get(immute_domain=immute_domain)
        assert cluster.bk_cloud_region == "ap-shenzhen"
        assert cluster.cloud_zone_list == ["ap-shenzhen-1"]
        assert cluster.zone_list == []

    def test_cloud_location_is_required_in_meta(self):
        """云地域和云可用区是元数据录入的必填项，ticket_data 未携带时直接报错，不做兜底"""
        db_meta = SqlserverDBMeta(global_data={}, trans_data={})

        with pytest.raises(KeyError):
            db_meta.sqlserver_ha_apply()
