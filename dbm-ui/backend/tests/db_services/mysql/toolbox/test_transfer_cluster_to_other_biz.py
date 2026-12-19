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
from unittest.mock import MagicMock, patch

import pytest
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory

from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterEntryRole, ClusterEntryType, ClusterType
from backend.db_meta.enums.extra_process_type import ExtraProcessType
from backend.db_meta.models import (
    AppCache,
    BKCity,
    Cluster,
    ClusterEntry,
    DBModule,
    ExtraProcessInstance,
    LogicalCity,
    Machine,
    StorageInstance,
)
from backend.db_services.cmdb.constants import MAX_DB_MODULE_LIMIT
from backend.db_services.mysql.toolbox.serializers import TendbhaTransferToOtherBizSerializer
from backend.db_services.mysql.toolbox.views import TendbhaTransferToOtherBizViewSet
from backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz import (
    TransferMySQLClusterToOtherBizFlow,
    _suggest_non_conflict_module_name,
    build_transfer_plan,
    find_other_relation_domains,
    format_transfer_plan_text,
    validate_transfer_dba_permission,
)
from backend.flow.plugins.components.collections.common.clone_config import CloneClusterConfigService
from backend.flow.plugins.components.collections.common.clone_priv_rules_to_other_biz import (
    ClonePrivRulesToOtherService,
)
from backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz import (
    CloneDBModuleToOtherBiz,
    TransferClusterMetaToOtherBiz,
    TransferPartitionConfigToOtherBiz,
)
from backend.ticket.constants import TicketType
from backend.ticket.models import Ticket

SOURCE_BIZ = 100339
TARGET_BIZ = 5017327
OTHER_BIZ = 999001


def _make_node_data(kwargs, trans_data=None):
    data = MagicMock()
    inputs = {"kwargs": kwargs, "trans_data": trans_data if trans_data is not None else {}}
    data.get_one_of_inputs.side_effect = lambda key, default=None: inputs.get(key, default)
    data.outputs = {}
    return data


def _mock_deploy_info_factory(module_map):
    def _query_conf_item(params, **kwargs):
        mod_id = int(params["level_value"])
        return {"content": module_map[mod_id]}

    return _query_conf_item


@pytest.fixture
def transfer_env(db):
    AppCache.objects.create(bk_biz_id=SOURCE_BIZ, db_app_abbr="srcgame", bk_biz_name="源业务")
    AppCache.objects.create(bk_biz_id=TARGET_BIZ, db_app_abbr="tgtgame", bk_biz_name="目标业务")

    ha_mod = DBModule.objects.create(
        bk_biz_id=SOURCE_BIZ,
        db_module_name="gamedb",
        alias_name="game",
        cluster_type=ClusterType.TenDBHA.value,
    )
    single_mod = DBModule.objects.create(
        bk_biz_id=SOURCE_BIZ,
        db_module_name="singledb",
        alias_name="",
        cluster_type=ClusterType.TenDBSingle.value,
    )
    spider_mod = DBModule.objects.create(
        bk_biz_id=SOURCE_BIZ,
        db_module_name="spiderdb",
        alias_name="game",
        cluster_type=ClusterType.TenDBCluster.value,
    )
    tgt_ha_mod = DBModule.objects.create(
        bk_biz_id=TARGET_BIZ,
        db_module_name="tgt_gamedb",
        alias_name="game",
        cluster_type=ClusterType.TenDBHA.value,
    )

    c_ha = Cluster.objects.create(
        bk_biz_id=SOURCE_BIZ,
        bk_cloud_id=0,
        cluster_type=ClusterType.TenDBHA.value,
        db_module_id=ha_mod.db_module_id,
        name="ha1",
        immute_domain="a.gamedb.db",
        major_version="MySQL-5.7",
    )
    ClusterEntry.objects.create(
        cluster=c_ha,
        cluster_entry_type=ClusterEntryType.DNS.value,
        entry="a.gamedb.dr",
        role=ClusterEntryRole.SLAVE_ENTRY.value,
    )
    ClusterEntry.objects.create(
        cluster=c_ha,
        cluster_entry_type=ClusterEntryType.CLBDNS.value,
        entry="clb.a.gamedb.db",
        role=ClusterEntryRole.MASTER_ENTRY.value,
    )

    c_single = Cluster.objects.create(
        bk_biz_id=SOURCE_BIZ,
        bk_cloud_id=0,
        cluster_type=ClusterType.TenDBSingle.value,
        db_module_id=single_mod.db_module_id,
        name="single1",
        immute_domain="s.singledb.db",
        major_version="MySQL-5.7",
    )

    c_spider = Cluster.objects.create(
        bk_biz_id=SOURCE_BIZ,
        bk_cloud_id=0,
        cluster_type=ClusterType.TenDBCluster.value,
        db_module_id=spider_mod.db_module_id,
        name="spider1",
        immute_domain="spider.xxx.db",
        major_version="MySQL-5.7",
    )

    c_other = Cluster.objects.create(
        bk_biz_id=OTHER_BIZ,
        bk_cloud_id=0,
        cluster_type=ClusterType.TenDBHA.value,
        db_module_id=ha_mod.db_module_id,
        name="other1",
        immute_domain="other.biz.db",
        major_version="MySQL-5.7",
    )

    deploy_map = {
        ha_mod.db_module_id: {"charset": "utf8mb4", "db_version": "MySQL-5.7"},
        single_mod.db_module_id: {"charset": "utf8mb4", "db_version": "MySQL-5.7"},
        spider_mod.db_module_id: {
            "charset": "utf8mb4",
            "db_version": "MySQL-5.7",
            "spider_version": "Spider-3.x",
        },
        tgt_ha_mod.db_module_id: {"charset": "utf8mb4", "db_version": "MySQL-5.7"},
    }
    return {
        "ha_mod": ha_mod,
        "single_mod": single_mod,
        "spider_mod": spider_mod,
        "tgt_ha_mod": tgt_ha_mod,
        "c_ha": c_ha,
        "c_single": c_single,
        "c_spider": c_spider,
        "c_other": c_other,
        "deploy_map": deploy_map,
    }


@pytest.mark.django_db
class TestTransferValidationAndAuth:
    def test_dba_permission_requires_both_source_and_target_biz(self):
        normal_user = MagicMock(username="alice", is_superuser=False, is_authenticated=True)
        super_user = MagicMock(username="root", is_superuser=True, is_authenticated=True)

        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBAdministrator.get_biz_db_type_admins"
        ) as mock_admins:
            mock_admins.side_effect = lambda biz, db_type: ["alice"] if biz == SOURCE_BIZ else ["bob"]
            with pytest.raises(PermissionError, match="目标业务"):
                validate_transfer_dba_permission(normal_user, SOURCE_BIZ, TARGET_BIZ, [ClusterType.TenDBHA.value])

            mock_admins.side_effect = lambda biz, db_type: ["alice"]
            validate_transfer_dba_permission(normal_user, SOURCE_BIZ, TARGET_BIZ, [ClusterType.TenDBHA.value])

        # superuser 直接放行
        validate_transfer_dba_permission(super_user, SOURCE_BIZ, TARGET_BIZ, [ClusterType.TenDBCluster.value])

    def test_serializer_blocks_non_dba_and_wrong_biz_domains(self, transfer_env):
        req = MagicMock()
        req.user = MagicMock(username="nobody", is_superuser=False, is_authenticated=True)

        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ) as mock_query_conf, patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBAdministrator.get_biz_db_type_admins",
            return_value=["dba_user"],
        ):
            slz = TendbhaTransferToOtherBizSerializer(
                data={
                    "bk_biz_id": SOURCE_BIZ,
                    "target_biz_id": TARGET_BIZ,
                    "cluster_domain_list": ["a.gamedb.db"],
                },
                context={"request": req, "is_plan": False},
            )
            with pytest.raises(PermissionDenied):
                slz.is_valid(raise_exception=True)
            # 非 DBA 必须在调用 DBConfigApi 之前就被 403 拦截
            mock_query_conf.assert_not_called()

        # 混入其他业务域名或不存在域名时校验失败
        with pytest.raises(ValueError, match="不属于源业务"):
            build_transfer_plan(SOURCE_BIZ, TARGET_BIZ, cluster_domain_list=["a.gamedb.db", "other.biz.db"])
        with pytest.raises(ValueError, match="不存在"):
            build_transfer_plan(SOURCE_BIZ, TARGET_BIZ, cluster_domain_list=["missing.db"])

    def test_find_other_relation_domains_order_insensitive(self, transfer_env):
        # 即使不依赖顺序，单集群无混布返回空列表
        assert find_other_relation_domains(["a.gamedb.db", "spider.xxx.db"]) == []

    def test_cross_module_shared_machine_blocks_when_target_modules_differ(self, transfer_env):
        ha_mod2 = DBModule.objects.create(
            bk_biz_id=SOURCE_BIZ,
            db_module_name="gamedb_other",
            alias_name="game",
            cluster_type=ClusterType.TenDBHA.value,
        )
        c_ha2 = Cluster.objects.create(
            bk_biz_id=SOURCE_BIZ,
            bk_cloud_id=0,
            cluster_type=ClusterType.TenDBHA.value,
            db_module_id=ha_mod2.db_module_id,
            name="ha_shared",
            immute_domain="shared.gamedb.db",
            major_version="MySQL-5.7",
        )
        logical_city, unused = LogicalCity.objects.get_or_create(name="test_logical_city")
        bk_city, unused = BKCity.objects.get_or_create(
            bk_idc_city_id=99001,
            defaults={"bk_idc_city_name": "test_bk_city", "logical_city": logical_city},
        )
        shared_machine = Machine.objects.create(
            ip="1.1.1.1",
            bk_biz_id=SOURCE_BIZ,
            bk_cloud_id=0,
            bk_city=bk_city,
            db_module_id=transfer_env["ha_mod"].db_module_id,
            bk_host_id=88001,
        )
        s1 = StorageInstance.objects.create(
            machine=shared_machine,
            port=20000,
            bk_biz_id=SOURCE_BIZ,
            db_module_id=transfer_env["ha_mod"].db_module_id,
            cluster_type=ClusterType.TenDBHA.value,
        )
        s2 = StorageInstance.objects.create(
            machine=shared_machine,
            port=20001,
            bk_biz_id=SOURCE_BIZ,
            db_module_id=ha_mod2.db_module_id,
            cluster_type=ClusterType.TenDBHA.value,
        )
        transfer_env["c_ha"].storageinstance_set.add(s1)
        c_ha2.storageinstance_set.add(s2)

        deploy_map = {
            **transfer_env["deploy_map"],
            ha_mod2.db_module_id: {"charset": "utf8mb4", "db_version": "MySQL-5.7"},
        }
        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(deploy_map),
        ):
            # 自动模式：源模块不同且目标模块也不同 -> 必须阻断报错
            with pytest.raises(ValueError, match="跨模块同机混布"):
                build_transfer_plan(
                    SOURCE_BIZ,
                    TARGET_BIZ,
                    cluster_domain_list=["a.gamedb.db", "shared.gamedb.db"],
                    strict=True,
                )
            # 手动指定同一个目标模块 -> 目标模块一致，放行
            plan = build_transfer_plan(
                SOURCE_BIZ,
                TARGET_BIZ,
                cluster_domain_list=["a.gamedb.db", "shared.gamedb.db"],
                db_module_id=transfer_env["tgt_ha_mod"].db_module_id,
                strict=True,
            )
            assert plan["can_submit"] is True

    def test_tbinlogdumper_blocks_submit_but_shows_in_plan(self, transfer_env):
        ExtraProcessInstance.objects.create(
            bk_biz_id=SOURCE_BIZ,
            cluster_id=transfer_env["c_ha"].id,
            bk_cloud_id=0,
            ip="127.0.0.1",
            listen_port=33001,
            proc_type=ExtraProcessType.TBINLOGDUMPER.value,
            extra_config={"dumper_id": "sub_1"},
        )
        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ):
            plan = build_transfer_plan(
                SOURCE_BIZ,
                TARGET_BIZ,
                cluster_domain_list=["a.gamedb.db"],
                strict=False,
            )
            assert plan["can_submit"] is False
            assert any("tbinlogdumper" in b for b in plan["blockers"])
            assert len(plan["groups"][0]["dumpers"]) == 1

            with pytest.raises(ValueError, match="tbinlogdumper"):
                build_transfer_plan(
                    SOURCE_BIZ,
                    TARGET_BIZ,
                    cluster_domain_list=["a.gamedb.db"],
                    strict=True,
                )


@pytest.mark.django_db
class TestTransferPlanAndModes:
    def test_auto_mode_groups_mixed_types_and_includes_clbdns_and_text_format(self, transfer_env):
        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ):
            plan = build_transfer_plan(
                SOURCE_BIZ,
                TARGET_BIZ,
                cluster_domain_list=["a.gamedb.db", "s.singledb.db", "spider.xxx.db"],
                strict=False,
            )
            assert plan["can_submit"] is True
            assert plan["mode"] == "auto_clone_module"
            assert plan["total_clusters"] == 3
            assert plan["total_groups"] == 3

            ha_grp = next(g for g in plan["groups"] if g["cluster_type"] == ClusterType.TenDBHA.value)
            assert "clb.a.gamedb.db" in ha_grp["dns_domains"]
            assert "a.gamedb.dr" in ha_grp["dns_domains"]
            assert ha_grp["target_module"]["alias_name"] == "game"

            single_grp = next(g for g in plan["groups"] if g["cluster_type"] == ClusterType.TenDBSingle.value)
            # 源模块 alias_name 为空时默认 game
            assert single_grp["target_module"]["alias_name"] == "game"

            text = format_transfer_plan_text(plan)
            assert "clb.a.gamedb.db" in text
            assert "Spider-3.x" in text
            assert len(plan["submit_payload"]["transfer_groups"]) == 3

    def test_auto_mode_name_conflict_blocks_with_suggested_name(self, transfer_env):
        DBModule.objects.create(
            bk_biz_id=TARGET_BIZ,
            db_module_name="gamedb",
            alias_name="game",
            cluster_type=ClusterType.TenDBHA.value,
        )
        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ):
            plan = build_transfer_plan(SOURCE_BIZ, TARGET_BIZ, cluster_domain_list=["a.gamedb.db"], strict=False)
            assert plan["can_submit"] is False
            assert plan["groups"][0]["target_module"]["action"] == "conflict"
            suggested = plan["groups"][0]["target_module"]["suggested_module_name"]
            assert suggested == "gamedb_mig"
            assert len(suggested) <= MAX_DB_MODULE_LIMIT

        long_name = "a" * MAX_DB_MODULE_LIMIT
        suggested_long = _suggest_non_conflict_module_name(long_name, {long_name})
        assert len(suggested_long) <= MAX_DB_MODULE_LIMIT
        assert suggested_long != long_name

    def test_transfer_groups_validation_and_manual_module_version_mismatch(self, transfer_env):
        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ):
            # 跨组重复域名拦截
            with pytest.raises(ValueError, match="重复集群域名"):
                build_transfer_plan(
                    SOURCE_BIZ,
                    TARGET_BIZ,
                    transfer_groups=[
                        {
                            "cluster_domain_list": ["a.gamedb.db"],
                            "target_module_id": transfer_env["tgt_ha_mod"].db_module_id,
                        },
                        {"cluster_domain_list": ["a.gamedb.db"], "target_module_name": "new_mod"},
                    ],
                )

            # 跨源模块合并新建模块拦截
            ha_mod2 = DBModule.objects.create(
                bk_biz_id=SOURCE_BIZ,
                db_module_name="gamedb2",
                alias_name="game",
                cluster_type=ClusterType.TenDBHA.value,
            )
            Cluster.objects.create(
                bk_biz_id=SOURCE_BIZ,
                bk_cloud_id=0,
                cluster_type=ClusterType.TenDBHA.value,
                db_module_id=ha_mod2.db_module_id,
                name="ha2",
                immute_domain="b.gamedb.db",
                major_version="MySQL-5.7",
            )
            with pytest.raises(ValueError, match="同一个源模块"):
                build_transfer_plan(
                    SOURCE_BIZ,
                    TARGET_BIZ,
                    transfer_groups=[
                        {"cluster_domain_list": ["a.gamedb.db", "b.gamedb.db"], "target_module_name": "merged_mod"}
                    ],
                )

        # 手动单一模块版本/字符集不匹配拦截
        mismatch_map = {
            **transfer_env["deploy_map"],
            transfer_env["tgt_ha_mod"].db_module_id: {"charset": "utf8", "db_version": "MySQL-8.0"},
        }
        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(mismatch_map),
        ):
            with pytest.raises(ValueError, match="版本或字符集不一致"):
                build_transfer_plan(
                    SOURCE_BIZ,
                    TARGET_BIZ,
                    cluster_domain_list=["a.gamedb.db"],
                    db_module_id=transfer_env["tgt_ha_mod"].db_module_id,
                )

    def test_plan_view_returns_text_when_format_text(self, transfer_env):
        factory = APIRequestFactory()
        view = TendbhaTransferToOtherBizViewSet.as_view({"post": "transfer_tendbha_to_other_biz_plan"})
        request = factory.post(
            "/toolbox/transfer_tendbha_to_other_biz_plan/?format=text",
            {"bk_biz_id": SOURCE_BIZ, "target_biz_id": TARGET_BIZ, "cluster_domain_list": ["a.gamedb.db"]},
            format="json",
        )
        request.user = MagicMock(username="dba", is_superuser=True, is_authenticated=True)

        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ), patch.object(TendbhaTransferToOtherBizViewSet, "check_permissions", return_value=None):
            resp = view(request)
            assert resp.status_code == 200
            assert "text/plain" in resp["Content-Type"]
            assert "a.gamedb.db" in resp.content.decode("utf-8")


@pytest.mark.django_db
class TestPrivilegeScanAndComponents:
    def test_scan_priv_accounts_merges_ha_single_and_filters_conflicts(self, transfer_env):
        Ticket.objects.create(
            bk_biz_id=SOURCE_BIZ,
            ticket_type=TicketType.MYSQL_AUTHORIZE_RULES.value,
            details={"rules_set": [{"user": "u_ha", "cluster_ids": [transfer_env["c_ha"].id]}]},
        )
        Ticket.objects.create(
            bk_biz_id=SOURCE_BIZ,
            ticket_type=TicketType.MYSQL_EXCEL_AUTHORIZE_RULES.value,
            details={"authorize_data_list": [{"user": "u_conflict", "target_instances": ["s.singledb.db"]}]},
        )
        Ticket.objects.create(
            bk_biz_id=SOURCE_BIZ,
            ticket_type=TicketType.TENDBCLUSTER_AUTHORIZE_RULES.value,
            details={"authorize_data": {"user": "u_spider", "cluster_ids": [transfer_env["c_spider"].id]}},
        )

        def _mock_get_account(params, **kwargs):
            biz = params["bk_biz_id"]
            ctype = params["cluster_type"]
            if biz == SOURCE_BIZ and ctype == DBType.MySQL.value:
                return {"results": [{"user": "u_ha"}, {"user": "u_conflict"}]}
            if biz == TARGET_BIZ and ctype == DBType.MySQL.value:
                return {"results": [{"user": "u_conflict"}]}
            if biz == SOURCE_BIZ and ctype == ClusterType.TenDBCluster.value:
                return {"results": [{"user": "u_spider"}]}
            return {"results": []}

        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBPrivManagerApi.get_account",
            side_effect=_mock_get_account,
        ):
            plan = build_transfer_plan(
                SOURCE_BIZ,
                TARGET_BIZ,
                cluster_domain_list=["a.gamedb.db", "s.singledb.db", "spider.xxx.db"],
                need_clone_priv_rules=True,
                strict=True,
            )
            priv = plan["priv_clone_plan"]
            assert set(priv.keys()) == {DBType.MySQL.value, ClusterType.TenDBCluster.value}
            assert priv[DBType.MySQL.value]["to_clone"] == ["u_ha"]
            assert priv[DBType.MySQL.value]["skipped_conflicts"] == ["u_conflict"]
            assert priv[ClusterType.TenDBCluster.value]["to_clone"] == ["u_spider"]
            # 混迁 mysql + tendbcluster 时，submit_payload 按引擎分组隔离，防止同名账号跨引擎串克隆
            assert plan["submit_payload"]["clone_priv_users"] == {
                DBType.MySQL.value: ["u_ha"],
                ClusterType.TenDBCluster.value: ["u_spider"],
            }

    def test_manual_clone_priv_users_skips_ticket_scan(self, transfer_env):
        def _mock_get_account(params, **kwargs):
            if params["bk_biz_id"] == SOURCE_BIZ:
                return {"results": [{"user": "u_manual"}, {"user": "u_conflict"}, {"user": "u_shared"}]}
            return {"results": [{"user": "u_conflict"}]}

        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBPrivManagerApi.get_account",
            side_effect=_mock_get_account,
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.Ticket.objects.filter"
        ) as mock_ticket_filter:
            # 1. 扁平列表模式
            plan = build_transfer_plan(
                SOURCE_BIZ,
                TARGET_BIZ,
                cluster_domain_list=["a.gamedb.db"],
                need_clone_priv_rules=True,
                clone_priv_users=["u_manual", "u_conflict", "u_not_exist"],
                strict=True,
            )
            mock_ticket_filter.assert_not_called()
            mysql_priv = plan["priv_clone_plan"][DBType.MySQL.value]
            assert mysql_priv["source"] == "manual"
            assert mysql_priv["to_clone"] == ["u_manual"]
            assert mysql_priv["skipped_conflicts"] == ["u_conflict"]
            assert mysql_priv["missing_in_source"] == ["u_not_exist"]
            assert plan["submit_payload"]["clone_priv_users"] == ["u_manual"]
            assert "来源: 指定账号" in format_transfer_plan_text(plan)

            # 2. 按引擎分组字典模式：即使两套引擎都有同名账号 u_shared，也不互相串克隆
            mixed_plan = build_transfer_plan(
                SOURCE_BIZ,
                TARGET_BIZ,
                cluster_domain_list=["a.gamedb.db", "spider.xxx.db"],
                need_clone_priv_rules=True,
                clone_priv_users={
                    DBType.MySQL.value: ["u_shared"],
                    ClusterType.TenDBCluster.value: [],
                },
                strict=True,
            )
            mock_ticket_filter.assert_not_called()
            assert mixed_plan["priv_clone_plan"][DBType.MySQL.value]["to_clone"] == ["u_shared"]
            assert mixed_plan["priv_clone_plan"][ClusterType.TenDBCluster.value]["to_clone"] == []

    def test_clone_priv_service_skips_empty_users_and_passes_dynamic_cluster_type(self):
        svc = ClonePrivRulesToOtherService()
        svc.log_info = MagicMock()
        svc.log_error = MagicMock()

        priv_target = (
            "backend.flow.plugins.components.collections.common."
            "clone_priv_rules_to_other_biz.DBPrivManagerApi.clone_account_rule"
        )
        with patch(priv_target) as mock_clone:
            assert svc._execute(
                _make_node_data(
                    {
                        "source_biz": SOURCE_BIZ,
                        "target_biz_id": TARGET_BIZ,
                        "cluster_type": "tendbcluster",
                        "users": [],
                    }
                ),
                None,
            )
            mock_clone.assert_not_called()

            assert svc._execute(
                _make_node_data(
                    {
                        "source_biz": SOURCE_BIZ,
                        "target_biz_id": TARGET_BIZ,
                        "cluster_type": "tendbcluster",
                        "users": ["u_spider"],
                    }
                ),
                None,
            )
            mock_clone.assert_called_once_with(
                {
                    "source_biz": SOURCE_BIZ,
                    "target_biz": TARGET_BIZ,
                    "cluster_type": "tendbcluster",
                    "users": ["u_spider"],
                },
                timeout=180,
            )

            # 传入 mysql 时自动归一化为 db-priv 支持的 tendbha
            mock_clone.reset_mock()
            assert svc._execute(
                _make_node_data(
                    {
                        "source_biz": SOURCE_BIZ,
                        "target_biz_id": TARGET_BIZ,
                        "cluster_type": DBType.MySQL.value,
                        "users": ["u_ha"],
                    }
                ),
                None,
            )
            mock_clone.assert_called_once_with(
                {
                    "source_biz": SOURCE_BIZ,
                    "target_biz": TARGET_BIZ,
                    "cluster_type": ClusterType.TenDBHA.value,
                    "users": ["u_ha"],
                },
                timeout=180,
            )

    def test_clone_module_meta_config_and_partition_components(self, transfer_env):
        # 1. CloneDBModuleToOtherBiz 创建目标模块并写 deploy_info
        clone_mod_svc = CloneDBModuleToOtherBiz()
        clone_mod_svc.log_info = MagicMock()
        clone_mod_svc.log_error = MagicMock()
        node_data = _make_node_data(
            {
                "source_biz_id": SOURCE_BIZ,
                "target_biz_id": TARGET_BIZ,
                "source_db_module_id": transfer_env["ha_mod"].db_module_id,
                "cluster_type": ClusterType.TenDBHA.value,
                "target_module_name": "gamedb_cloned",
                "target_alias_name": "game",
                "creator": "dba",
                "target_module_key": "k_ha",
            }
        )
        with patch(
            "backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ), patch(
            "backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz.DBConfigApi.save_conf_item"
        ) as mock_save:
            assert clone_mod_svc._execute(node_data, None) is True
            mock_save.assert_called_once()
            new_mod_id = node_data.outputs["trans_data"]["k_ha"]
            assert DBModule.objects.filter(bk_biz_id=TARGET_BIZ, db_module_id=new_mod_id).exists()

        # 1b. CloneDBModuleToOtherBiz 遇到已有同名模块且 deploy_info 不一致时拒绝覆盖
        existing_tgt_mod = DBModule.objects.create(
            bk_biz_id=TARGET_BIZ,
            db_module_name="gamedb_conflict",
            alias_name="game",
            cluster_type=ClusterType.TenDBHA.value,
        )
        conflict_deploy_map = {
            **transfer_env["deploy_map"],
            existing_tgt_mod.db_module_id: {"charset": "utf8", "db_version": "MySQL-8.0"},
        }
        with patch(
            "backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(conflict_deploy_map),
        ), patch(
            "backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz.DBConfigApi.save_conf_item"
        ) as mock_save_conflict:
            assert (
                clone_mod_svc._execute(
                    _make_node_data(
                        {
                            "source_biz_id": SOURCE_BIZ,
                            "target_biz_id": TARGET_BIZ,
                            "source_db_module_id": transfer_env["ha_mod"].db_module_id,
                            "cluster_type": ClusterType.TenDBHA.value,
                            "target_module_name": "gamedb_conflict",
                            "target_alias_name": "game",
                            "creator": "dba",
                            "target_module_key": "k_conflict",
                        }
                    ),
                    None,
                )
                is False
            )
            mock_save_conflict.assert_not_called()

        # 2. TransferClusterMetaToOtherBiz 从 trans_data 读取动态模块并仅更新源业务集群
        meta_svc = TransferClusterMetaToOtherBiz()
        meta_svc.log_info = MagicMock()
        meta_svc.log_error = MagicMock()
        assert (
            meta_svc._execute(
                _make_node_data(
                    {
                        "source_biz_id": SOURCE_BIZ,
                        "target_biz_id": TARGET_BIZ,
                        "cluster_domain_list": ["a.gamedb.db"],
                        "db_module_id": None,
                        "target_module_key": "missing_key",
                    },
                    trans_data={},
                ),
                None,
            )
            is False
        )
        meta_svc.log_error.assert_called_once()
        assert meta_svc._execute(
            _make_node_data(
                {
                    "source_biz_id": SOURCE_BIZ,
                    "target_biz_id": TARGET_BIZ,
                    "cluster_domain_list": ["a.gamedb.db", "other.biz.db"],
                    "db_module_id": None,
                    "target_module_key": "k_ha",
                },
                trans_data={"k_ha": new_mod_id},
            ),
            None,
        )
        transfer_env["c_ha"].refresh_from_db()
        transfer_env["c_other"].refresh_from_db()
        assert transfer_env["c_ha"].bk_biz_id == TARGET_BIZ
        assert transfer_env["c_ha"].db_module_id == new_mod_id
        # 其他业务的集群未被串改
        assert transfer_env["c_other"].bk_biz_id == OTHER_BIZ

        # 3. CloneClusterConfigService 从 trans_data 读取动态 target_module_id
        cfg_svc = CloneClusterConfigService()
        cfg_svc.log_info = MagicMock()
        cfg_svc.log_error = MagicMock()
        with patch(
            "backend.flow.plugins.components.collections.common.clone_config.DBConfigApi.clone_cluster_config",
            return_value={},
        ) as mock_clone_cfg:
            assert cfg_svc._execute(
                _make_node_data(
                    {
                        "source_module_id": transfer_env["ha_mod"].db_module_id,
                        "target_module_id": None,
                        "target_module_key": "k_ha",
                        "source_bk_biz_id": SOURCE_BIZ,
                        "target_bk_biz_id": TARGET_BIZ,
                        "source_conf_file": "MySQL-5.7",
                        "target_conf_file": "MySQL-5.7",
                        "namespace": ClusterType.TenDBHA.value,
                        "cluster_domains": ["a.gamedb.db"],
                    },
                    trans_data={"k_ha": new_mod_id},
                ),
                None,
            )
            assert mock_clone_cfg.call_args[0][0]["target_module_id"] == str(new_mod_id)

        # 4. TransferPartitionConfigToOtherBiz 调用 DBPartitionApi.migrate_biz_v2
        part_svc = TransferPartitionConfigToOtherBiz()
        part_svc.log_info = MagicMock()
        part_svc.log_error = MagicMock()
        with patch(
            "backend.flow.plugins.components.collections.common.transfer_cluster_meta_to_other_biz.DBPartitionApi.migrate_biz_v2"
        ) as mock_part:
            assert part_svc._execute(
                _make_node_data(
                    {
                        "source_biz_id": SOURCE_BIZ,
                        "target_biz_id": TARGET_BIZ,
                        "clusters": [
                            {
                                "cluster_id": transfer_env["c_ha"].id,
                                "immute_domain": "a.gamedb.db",
                                "cluster_type": ClusterType.TenDBHA.value,
                            }
                        ],
                    }
                ),
                None,
            )
            mock_part.assert_called_once_with(
                {
                    "cluster_type": ClusterType.TenDBHA.value,
                    "old_bk_biz_id": SOURCE_BIZ,
                    "immute_domain": "a.gamedb.db",
                    "cluster_id": transfer_env["c_ha"].id,
                    "bk_biz_id": TARGET_BIZ,
                    "db_app_abbr": "tgtgame",
                    "bk_biz_name": "目标业务",
                }
            )


@pytest.mark.django_db
class TestTransferFlowOrchestration:
    def test_flow_builds_parallel_subflows_with_spider_config(self, transfer_env):
        flow = TransferMySQLClusterToOtherBizFlow(
            root_id="root_transfer_test",
            data={
                "uid": "1001",
                "created_by": "dba",
                "bk_biz_id": SOURCE_BIZ,
                "target_biz_id": TARGET_BIZ,
                "cluster_domain_list": ["a.gamedb.db", "spider.xxx.db"],
                "need_clone_priv_rules": False,
            },
        )
        mock_builder = MagicMock()
        mock_sub = MagicMock()
        mock_sub.build_sub_process.return_value = "sub_proc"

        with patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.DBConfigApi.query_conf_item",
            side_effect=_mock_deploy_info_factory(transfer_env["deploy_map"]),
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.Builder",
            return_value=mock_builder,
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.SubBuilder",
            return_value=mock_sub,
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.standardize_mysql_cluster_by_cluster_subflow",
            return_value="std_sub",
        ), patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.add_clone_cluster_storage_config_act"
        ) as mock_storage_cfg, patch(
            "backend.flow.engine.bamboo.scene.common.transfer_cluster_to_other_biz.add_clone_cluster_spider_config_act"
        ) as mock_spider_cfg:
            flow.transfer_to_other_biz_flow()

            # 2 个分组 -> 2 次新建模块 act + 2 个并行子流
            assert mock_builder.add_act.call_count == 2
            mock_builder.add_parallel_sub_pipeline.assert_called_once_with(sub_flow_list=["sub_proc", "sub_proc"])
            assert mock_storage_cfg.call_count == 2
            # 仅 tendbcluster 分组额外调用一次 Spider 配置克隆
            assert mock_spider_cfg.call_count == 1
            mock_builder.run_pipeline.assert_called_once_with(init_trans_data_class={}, is_drop_random_user=False)
