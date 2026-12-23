# -*- coding: utf-8 -*-
import os
from types import SimpleNamespace
from unittest import skip
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import SimpleTestCase

from backend.db_meta.enums import ClusterType, TenDBClusterSpiderRole
from backend.db_services.mysql.remote_service.exceptions import RemoteServiceBaseException
from backend.flow.signal.callback_map import TICKET_TYPE_HANDLERS
from backend.flow.utils.mysql.dts.constants import DtsLifecycleMode, FullLoadEngine, MigrateTopology, MigrateType
from backend.flow.utils.mysql.dts.migrate_plan import normalize_migrate_ticket_details
from backend.flow.utils.mysql.dts.task_name import TASK_NAME_MAX_LEN, build_migrate_task_name
from backend.ticket.builders import BuilderFactory
from backend.ticket.builders.mysql.dts.mysql_dts_tickets import (
    DtsMigrateFlowBuilder,
    DtsMigrateFlowParamBuilder,
    DtsMigratePrecheckFlowParamBuilder,
    MigrateTargetSerializer,
    MysqlDtsClusterDestroyDetailSerializer,
    MysqlDtsClusterDestroyFlowBuilder,
    MysqlDtsClusterReinstallDetailSerializer,
    MysqlDtsClusterReinstallFlowBuilder,
    MysqlDtsClusterReinstallFlowParamBuilder,
    MysqlHaToClusterMigrateDetailSerializer,
    MysqlHaToClusterMigrateFlowBuilder,
    MysqlHaToClusterMigrateFlowParamBuilder,
    MysqlMigrateBaseDetailSerializer,
    MysqlRenameMigrateDetailSerializer,
    MysqlRenameMigrateFlowBuilder,
    MysqlRenameMigrateFlowParamBuilder,
    MysqlToMysqlMigrateDetailSerializer,
    MysqlToMysqlMigrateFlowBuilder,
    MysqlToMysqlMigrateFlowParamBuilder,
    _has_related_destroy_for_clusters,
    _maybe_create_destroy_after_migrate,
    _patch_migrate_task_names,
    _related_destroy_ticket_ids,
    _validate_mysql_to_mysql_cluster_types,
)
from backend.ticket.constants import EXCLUSIVE_TICKET_EXCEL_PATH, FlowType, TicketFlowStatus, TicketStatus, TicketType
from backend.ticket.exceptions import TicketParamsVerifyException
from backend.ticket.flow_config import FlowNodeDescription
from backend.ticket.serializers import TicketDetailsSerializer
from backend.utils.excel import ExcelHandler


class DtsMigrateFlowDescriptionTest(SimpleTestCase):
    def test_precheck_description_is_a_flow_node(self):
        for builder in (
            MysqlToMysqlMigrateFlowBuilder,
            MysqlHaToClusterMigrateFlowBuilder,
            MysqlRenameMigrateFlowBuilder,
        ):
            for need_itsm in (False, True):
                with self.subTest(builder=builder.__name__, need_itsm=need_itsm):
                    config = {builder.ticket_type: {"need_itsm": need_itsm, "need_manual_confirm": False}}
                    nodes = builder.describe_ticket_flows(config)
                    self.assertTrue(all(isinstance(node, FlowNodeDescription) for node in nodes))
                    labels = [str(node.label) for node in nodes]
                    self.assertEqual(labels[int(need_itsm)], "MySQL DTS 迁移预检查")


def _minimal_deploy(**overrides):
    data = {
        "cluster_name": "dts-test",
        "bk_cloud_id": 0,
        "master_hosts": [{"ip": "127.0.0.2", "bk_cloud_id": 0}],
        "worker_hosts": [{"ip": "127.0.0.3", "bk_cloud_id": 0}],
    }
    data.update(overrides)
    return data


def _rename_sync_scope(**route_overrides):
    route = {
        "source_db": "db_old",
        "source_table": "*",
        "target_db": "db_new",
    }
    route.update(route_overrides)
    return {"table_routes": [route]}


def _rename_layered_details(*, src=100, dst=200, dts_cluster_id=1, **overrides):
    data = _minimal_layered_details(
        dts_resource={"dts_cluster_id": dts_cluster_id},
        migrate={
            "topology": MigrateTopology.ONE_TO_ONE.value,
            "one_to_one": {
                "source": {"cluster_id": src, "sync_scope": _rename_sync_scope()},
                "target": {"cluster_id": dst},
            },
        },
    )
    data.update(overrides)
    return data


class _LooseStorageQS:
    """空角色解析也能拿到一台存储实例，避免提单校验在假集群上 AttributeError。"""

    def __init__(self):
        self._ins = SimpleNamespace(
            id=1,
            machine=SimpleNamespace(ip="127.0.0.10"),
            port=20000,
            instance_role="backend_master",
            is_stand_by=True,
            status="running",
            version="5.7.20",
        )

    def filter(self, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._ins

    def get(self, **kwargs):
        return self._ins


def _healthy_replica_rpc(params):
    """假集群的主库和备库都是 127.0.0.10:20000，复制状态按这台回。"""
    return [
        {
            "error_msg": "",
            "cmd_results": [
                {
                    "table_data": [
                        {
                            "Master_Host": "127.0.0.10",
                            "Master_Port": 20000,
                            "Slave_IO_Running": "Yes",
                            "Slave_SQL_Running": "Yes",
                        }
                    ]
                }
            ],
        }
    ]


def _rename_cluster_filter_side_effect(*args, **kwargs):
    """重命名单：100/200=HA，201=Cluster，300=Cluster 源（用于拒单）。"""
    type_by_id = {
        100: ClusterType.TenDBHA.value,
        200: ClusterType.TenDBHA.value,
        201: ClusterType.TenDBCluster.value,
        300: ClusterType.TenDBCluster.value,
    }
    ids = list(kwargs.get("id__in") or [])
    return [
        SimpleNamespace(
            id=i,
            bk_cloud_id=0,
            major_version="MySQL-5.7",
            cluster_type=type_by_id.get(i, ClusterType.TenDBHA.value),
            storageinstance_set=_LooseStorageQS(),
        )
        for i in ids
    ]


def _pool_deploy(**overrides):
    """资源池部署不传主机，机器由 resource_spec 申请后回填。"""
    data = {
        "cluster_name": "dts-test",
        "bk_cloud_id": 0,
    }
    data.update(overrides)
    return data


def _pool_resource_spec():
    """本分支 deploy 要求 infos 行内同时给出 master 与 worker 规格。"""
    role = {"spec_id": 1, "count": 1}
    return {"master": dict(role), "worker": dict(role)}


def _deploy_infos_row(*, dts_resource=None, migrate=None):
    row = _minimal_layered_details(
        dts_resource=dts_resource if dts_resource is not None else {"deploy": _pool_deploy()},
    )
    if migrate is not None:
        row["migrate"] = migrate
    row["resource_spec"] = _pool_resource_spec()
    return row


def _minimal_layered_details(**overrides):
    data = {
        "dts_resource": {
            "dts_cluster_id": 1,
        },
        "migrate": {
            "topology": MigrateTopology.ONE_TO_ONE.value,
            "one_to_one": {
                "source": {"cluster_id": 100, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                "target": {"cluster_id": 200},
            },
        },
        "task": {
            "task_mode": "all",
            "full_load": {"engine": FullLoadEngine.BUILTIN.value},
        },
    }
    data.update(overrides)
    return data


def _one_to_one_migrate(src, dst, db_patterns=None, table_routes=None, table_patterns=None):
    source = {"cluster_id": src}
    sync_scope = {}
    if db_patterns is not None:
        sync_scope["db_patterns"] = list(db_patterns)
        sync_scope["table_patterns"] = list(table_patterns) if table_patterns is not None else ["*"]
    if table_routes is not None:
        sync_scope["table_routes"] = list(table_routes)
    if sync_scope:
        source["sync_scope"] = sync_scope
    return {
        "topology": MigrateTopology.ONE_TO_ONE.value,
        "one_to_one": {
            "source": source,
            "target": {"cluster_id": dst},
        },
    }


def _infos_ticket(*migrates):
    return {
        "infos": [
            _minimal_layered_details(
                dts_resource={"dts_cluster_id": idx + 1},
                migrate=migrate,
            )
            for idx, migrate in enumerate(migrates)
        ]
    }


def _grant_cluster_filter_side_effect(*args, **kwargs):
    """Serializer 版本校验用：按 id__in 返回带可解析 major_version 的假集群。"""
    ids = list(kwargs.get("id__in") or [])
    return [
        SimpleNamespace(
            id=i,
            bk_cloud_id=0,
            major_version="MySQL-5.7",
            cluster_type=ClusterType.TenDBHA.value,
            bk_biz_id=1,
            db_module_id=1,
            immute_domain="c{}.db".format(i),
            storageinstance_set=_LooseStorageQS(),
        )
        for i in ids
    ]


class MysqlDtsTicketSerializerTest(SimpleTestCase):
    def setUp(self):
        super().setUp()
        cluster_patcher = patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
            side_effect=_grant_cluster_filter_side_effect,
        )
        db_patcher = patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_database_with_pattern",
            return_value=["db_a"],
        )
        table_patcher = patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_table_with_pattern",
            return_value=["tb_a"],
        )
        validator_prefix = "backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator"
        structure_patchers = [
            patch(validator_prefix + ".query_source_charset_collations", return_value=[]),
            patch(validator_prefix + ".query_target_collations", return_value=[]),
            patch(validator_prefix + ".query_non_table_objects", return_value=[]),
            patch(
                validator_prefix + ".get_cluster_config",
                return_value={"mysqld": {"default_storage_engine": "innodb"}},
            ),
            patch(validator_prefix + ".DRSApi.rpc_mysql_replica_compat", side_effect=_healthy_replica_rpc),
        ]
        for patcher in (cluster_patcher, db_patcher, table_patcher, *structure_patchers):
            self.addCleanup(patcher.stop)
        cluster_patcher.start()
        self.mock_show_databases = db_patcher.start()
        self.mock_show_tables = table_patcher.start()
        for patcher in structure_patchers:
            patcher.start()

    def test_migrate_serializer_builds_plan(self):
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertNotIn("migrate_plan", slz.validated_data)
        self.assertIn("migrate_plan", slz.context)
        plan = slz.context["migrate_plan"]
        self.assertEqual(plan.dts_cluster_id, 1)
        self.assertEqual(plan.task_specs[0].sources[0].cluster_id, 100)
        self.assertEqual(plan.task_specs[0].target_cluster_id, 200)
        # validate 阶段无 ticket.id，允许空 task_name
        self.assertEqual(plan.task_specs[0].task_name, "")

    def test_same_name_omits_unspecified_scope_keys(self):
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        scope = slz.validated_data["migrate"]["one_to_one"]["source"]["sync_scope"]
        self.assertEqual(scope["db_patterns"], ["db_a"])
        self.assertEqual(scope["table_patterns"], ["*"])
        self.assertNotIn("table_routes", scope)
        self.assertNotIn("binlog_filters", scope)
        self.assertNotIn("ignore_dbs", scope)
        self.assertNotIn("ignore_tables", scope)

    def test_same_name_keeps_binlog_filters_when_provided(self):
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["source"]["sync_scope"]["binlog_filters"] = [
            {"name": "skip_ddl", "ignore_events": ["query"]}
        ]
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        scope = slz.validated_data["migrate"]["one_to_one"]["source"]["sync_scope"]
        self.assertEqual(scope["binlog_filters"], [{"name": "skip_ddl", "ignore_events": ["query"]}])

    def test_source_database_pattern_matches_nothing_rejected(self):
        self.mock_show_databases.return_value = []
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertFalse(slz.is_valid())
        self.assertIn("匹配不到任何业务库", str(slz.errors))
        self.mock_show_tables.assert_not_called()

    def test_source_table_pattern_matches_nothing_rejected(self):
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["source"]["sync_scope"]["table_patterns"] = ["tb%"]
        self.mock_show_tables.return_value = []
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        self.assertIn("匹配不到任何业务表", str(slz.errors))

    def test_source_database_and_table_patterns_match_valid(self):
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["source"]["sync_scope"]["table_patterns"] = ["tb?"]
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.mock_show_tables.assert_called_once_with(100, ["db_a"], ["tb?"], [])

    def test_whole_table_only_checks_database(self):
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        self.mock_show_tables.assert_not_called()

    def test_exact_test_database_is_queried_as_allowed_system_database(self):
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["source"]["sync_scope"]["db_patterns"] = ["test"]
        self.mock_show_databases.return_value = ["test"]
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.mock_show_databases.assert_called_once_with(100, ["test"], [], keep_system_dbs=["test"])

    def test_source_object_drs_failure_rejected(self):
        self.mock_show_databases.side_effect = RemoteServiceBaseException()
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertFalse(slz.is_valid())
        self.assertIn("查询源集群 100 的迁移对象失败", str(slz.errors))

    def test_migrate_serializer_without_task_name_valid(self):
        """AE6：无 task_name 入参、无 ticket.id 时结构校验可通过。"""
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_legacy_task_name_input_ignored(self):
        """AE5：旧客户端仍传 task_name 时允许字段存在；校验阶段原样保留，单据 patch 后覆盖为自动生成名。"""
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["task_name"] = "client-provided-name"
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["migrate"]["one_to_one"]["task_name"], "client-provided-name")
        self.assertEqual(slz.context["migrate_plan"].task_specs[0].task_name, "client-provided-name")

        ticket = SimpleNamespace(id=18801, details=slz.validated_data)
        _patch_migrate_task_names(ticket)
        self.assertEqual(
            ticket.details["migrate"]["one_to_one"]["task_name"],
            build_migrate_task_name(18801, [100], 200),
        )

    def test_migrate_serializer_requires_topology_block(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "dts_resource": {"dts_cluster_id": 1},
                "migrate": {"topology": MigrateTopology.ONE_TO_ONE.value},
            }
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("one_to_one", str(slz.errors))

    def test_resource_requires_id_or_deploy(self):
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details(dts_resource={}))
        self.assertFalse(slz.is_valid())
        self.assertIn("dts_cluster_id", str(slz.errors))

    def test_use_existing_old_cluster_id_key_ignored(self):
        """AE2：仅传旧键 cluster_id、不传 dts_cluster_id → 缺新键失败；旧键不顶替。"""
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details(dts_resource={"cluster_id": 1}))
        self.assertFalse(slz.is_valid())
        self.assertIn("dts_cluster_id", str(slz.errors))

    def test_resource_both_id_and_deploy_rejected(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data=_minimal_layered_details(
                dts_resource={"dts_cluster_id": 1, "deploy": _minimal_deploy()},
            )
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("deploy", str(slz.errors))

    def test_legacy_deploy_modes_rejected(self):
        for legacy_mode in ("deploy_ephemeral", "deploy_persistent"):
            slz = MysqlMigrateBaseDetailSerializer(
                data=_minimal_layered_details(
                    dts_resource={"mode": legacy_mode, "deploy": _minimal_deploy()},
                )
            )
            self.assertFalse(slz.is_valid(), legacy_mode)
            self.assertIn("mode", str(slz.errors))

    def test_no_mode_use_existing_does_not_write_mode(self):
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertFalse(slz.validated_data["dts_resource"].get("mode"))
        self.assertFalse(slz.context["migrate_plan"].auto_deploy_dts)
        self.assertFalse(slz.context["migrate_plan"].cleanup_after_migrate)

    def test_no_mode_deploy_defaults_destroy_true_cleanup_false(self):
        slz = MysqlMigrateBaseDetailSerializer(data={"infos": [_deploy_infos_row()]})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertFalse(slz.validated_data["infos"][0]["dts_resource"].get("mode"))
        self.assertTrue(slz.validated_data["destroy_after_migrate"])
        plan = slz.context["migrate_plan"]
        self.assertTrue(plan.auto_deploy_dts)
        self.assertFalse(plan.cleanup_after_migrate)
        self.assertEqual(plan.dts_lifecycle, DtsLifecycleMode.DEPLOY.value)

    def test_no_mode_deploy_cleanup_false(self):
        slz = MysqlMigrateBaseDetailSerializer(data={"infos": [_deploy_infos_row()], "cleanup_after_migrate": False})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertFalse(slz.context["migrate_plan"].cleanup_after_migrate)

    def test_grant_cluster_empty_major_version_rejected(self):
        """AE8：授权目标集群 major_version 为空 → 拒单。"""
        with patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
            side_effect=lambda *a, **kw: [
                SimpleNamespace(
                    id=i,
                    major_version="",
                    cluster_type=ClusterType.TenDBHA.value,
                    storageinstance_set=_LooseStorageQS(),
                )
                for i in (kw.get("id__in") or [])
            ],
        ):
            slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
            self.assertFalse(slz.is_valid())
            self.assertIn("major_version", str(slz.errors))

    def test_myloader_full_load_maps_to_plan(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data=_minimal_layered_details(
                task={
                    "task_mode": "all",
                    "full_load": {
                        "engine": FullLoadEngine.MYLOADER.value,
                        "myloader": {"threads": 12, "dest_worker_ip": "127.0.0.2"},
                    },
                }
            )
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertNotIn("migrate_plan", slz.validated_data)
        plan = slz.context["migrate_plan"]
        self.assertEqual(plan.dts_task_config.full_load_engine, FullLoadEngine.MYLOADER.value)
        self.assertEqual(plan.task_specs[0].sources[0].myloader.threads, 12)

    def test_destroy_after_migrate_defaults_true(self):
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["dts_resource"]["destroy_after_migrate"])

    def test_destroy_after_migrate_true_on_use_existing(self):
        """AE2 入参：use_existing + destroy_after_migrate=true 可通过。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_minimal_layered_details(
                dts_resource={
                    "dts_cluster_id": 1,
                    "destroy_after_migrate": True,
                }
            )
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["dts_resource"]["destroy_after_migrate"])

    def test_destroy_after_migrate_true_on_deploy(self):
        slz = MysqlMigrateBaseDetailSerializer(data={"infos": [_deploy_infos_row()], "destroy_after_migrate": True})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["destroy_after_migrate"])
        self.assertFalse(slz.context["migrate_plan"].cleanup_after_migrate)

    def test_destroy_and_cleanup_both_true_valid(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [_deploy_infos_row()],
                "destroy_after_migrate": True,
                "cleanup_after_migrate": True,
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["destroy_after_migrate"])
        self.assertTrue(slz.validated_data["cleanup_after_migrate"])
        self.assertTrue(slz.context["migrate_plan"].cleanup_after_migrate)

    def test_destroy_after_migrate_false_ok_on_deploy(self):
        slz = MysqlMigrateBaseDetailSerializer(data={"infos": [_deploy_infos_row()], "destroy_after_migrate": False})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertFalse(slz.validated_data["destroy_after_migrate"])

    def test_infos_two_one_to_one_valid(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 1},
                        migrate=_one_to_one_migrate(100, 200, ["db_a"]),
                    ),
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 2},
                        migrate=_one_to_one_migrate(101, 201, ["db_a"]),
                    ),
                ]
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(len(slz.context["migrate_plans"]), 2)
        self.assertEqual(slz.context["migrate_plans"][1].dts_cluster_id, 2)

    def test_infos_same_src_dst_different_objects_valid(self):
        """AE1：同源同目标但迁移对象不同：允许多行并行，不按 src/dst pair 拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 1},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {
                                    "cluster_id": 100,
                                    "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]},
                                },
                                "target": {"cluster_id": 200},
                            },
                        },
                    ),
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 2},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {
                                    "cluster_id": 100,
                                    "sync_scope": {"db_patterns": ["db_b"], "table_patterns": ["*"]},
                                },
                                "target": {"cluster_id": 200},
                            },
                        },
                    ),
                ]
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(len(slz.context["migrate_plans"]), 2)
        self.assertEqual(slz.context["migrate_plans"][0].task_specs[0].target_cluster_id, 200)
        self.assertEqual(slz.context["migrate_plans"][1].task_specs[0].sources[0].cluster_id, 100)

    def test_infos_with_top_level_migrate_rejected(self):
        data = _minimal_layered_details()
        data["infos"] = [_minimal_layered_details()]
        slz = MysqlMigrateBaseDetailSerializer(data=data)
        self.assertFalse(slz.is_valid())
        self.assertIn("infos", str(slz.errors).lower() + str(slz.errors))

    def test_infos_many_to_one_rejected(self):
        row = _minimal_layered_details(
            migrate={
                "topology": MigrateTopology.MANY_TO_ONE.value,
                "many_to_one": {
                    "sources": [{"cluster_id": 100}],
                    "target": {"cluster_id": 200},
                },
            }
        )
        slz = MysqlMigrateBaseDetailSerializer(data={"infos": [row]})
        self.assertFalse(slz.is_valid())
        self.assertIn("one_to_one", str(slz.errors))

    def test_infos_lifecycle_on_row_rejected(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 1, "destroy_after_migrate": True}),
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 2}),
                ]
            }
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("destroy_after_migrate", str(slz.errors))
        self.assertIn("单据顶层", str(slz.errors))

    def test_single_row_top_level_lifecycle_rejected(self):
        """P1-4：无 infos 时顶层生命周期会被静默忽略，改为拒单并提示写到 dts_resource。"""
        details = _minimal_layered_details()
        details["destroy_after_migrate"] = False
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        self.assertIn("destroy_after_migrate", str(slz.errors))
        self.assertIn("dts_resource", str(slz.errors))

    def test_single_row_all_top_level_lifecycle_rejected(self):
        details = _minimal_layered_details(
            destroy_after_migrate=False,
            recycle_hosts=False,
            cleanup_after_migrate=True,
        )
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        err = str(slz.errors)
        self.assertIn("dts_resource", err)
        self.assertIn("destroy_after_migrate", err)
        self.assertIn("recycle_hosts", err)
        self.assertIn("cleanup_after_migrate", err)

    def test_single_row_lifecycle_in_dts_resource_ok(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data=_minimal_layered_details(
                dts_resource={"dts_cluster_id": 1, "destroy_after_migrate": False, "recycle_hosts": False}
            )
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertFalse(slz.validated_data["dts_resource"]["destroy_after_migrate"])

    def test_single_row_top_level_lifecycle_via_ticket_create_path(self):
        details = _minimal_layered_details()
        details["destroy_after_migrate"] = False
        request = SimpleNamespace(
            data={
                "bk_biz_id": 1,
                "ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE.value,
                "details": details,
            }
        )
        slz = TicketDetailsSerializer(data=details, context={"request": request})
        self.assertFalse(slz.is_valid())
        self.assertIn("dts_resource", str(slz.errors))

    def test_infos_ticket_create_path_without_initial_data(self):
        """建单走 TicketDetailsSerializer.validate → exact.validate(attrs)，没有 Serializer(data=)。"""
        details = {
            "destroy_after_migrate": True,
            "recycle_hosts": True,
            "cleanup_after_migrate": False,
            "infos": [
                _minimal_layered_details(dts_resource={"dts_cluster_id": 1}),
                _minimal_layered_details(
                    dts_resource={"dts_cluster_id": 2},
                    migrate={
                        "topology": MigrateTopology.ONE_TO_ONE.value,
                        "one_to_one": {
                            "source": {
                                "cluster_id": 100,
                                "sync_scope": {"db_patterns": ["db_b"], "table_patterns": ["*"]},
                            },
                            "target": {"cluster_id": 200},
                        },
                    },
                ),
            ],
        }
        request = SimpleNamespace(
            data={
                "bk_biz_id": 1,
                "ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE.value,
                "details": details,
            }
        )
        slz = TicketDetailsSerializer(data=details, context={"request": request})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(len(slz.validated_data["infos"]), 2)

    def test_infos_lifecycle_leak_via_ticket_create_path(self):
        """建单路径下，行内 dts_resource 泄漏的生命周期仍从 request.data.details 检出。"""
        details = {
            "infos": [
                _minimal_layered_details(dts_resource={"dts_cluster_id": 1, "destroy_after_migrate": True}),
            ]
        }
        request = SimpleNamespace(
            data={
                "bk_biz_id": 1,
                "ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE.value,
                "details": details,
            }
        )
        slz = TicketDetailsSerializer(data=details, context={"request": request})
        self.assertFalse(slz.is_valid())
        self.assertIn("destroy_after_migrate", str(slz.errors))
        self.assertIn("单据顶层", str(slz.errors))

    def test_infos_top_level_lifecycle_defaults(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 1}),
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 2},
                        migrate=_one_to_one_migrate(101, 201, ["db_a"]),
                    ),
                ]
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["destroy_after_migrate"])
        self.assertTrue(slz.validated_data["recycle_hosts"])
        self.assertFalse(slz.validated_data["cleanup_after_migrate"])
        for plan in slz.context["migrate_plans"]:
            self.assertFalse(plan.cleanup_after_migrate)
            self.assertTrue(plan.recycle_dts_hosts)

    def test_infos_top_level_lifecycle_applied(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "destroy_after_migrate": False,
                "recycle_hosts": False,
                "cleanup_after_migrate": True,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 1}),
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 2},
                        migrate=_one_to_one_migrate(101, 201, ["db_a"]),
                    ),
                ],
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertFalse(slz.validated_data["destroy_after_migrate"])
        self.assertFalse(slz.validated_data["recycle_hosts"])
        self.assertTrue(slz.validated_data["cleanup_after_migrate"])
        for plan in slz.context["migrate_plans"]:
            self.assertTrue(plan.cleanup_after_migrate)
            self.assertFalse(plan.recycle_dts_hosts)

    def test_infos_top_level_destroy_and_cleanup_valid(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "destroy_after_migrate": True,
                "cleanup_after_migrate": True,
                "infos": [_minimal_layered_details()],
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["destroy_after_migrate"])
        self.assertTrue(slz.validated_data["cleanup_after_migrate"])
        self.assertTrue(slz.context["migrate_plan"].cleanup_after_migrate)

    def test_infos_overlapping_deploy_hosts_rejected(self):
        deploy = _minimal_deploy()
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [
                    _minimal_layered_details(dts_resource={"deploy": deploy}),
                    _minimal_layered_details(
                        dts_resource={"deploy": _minimal_deploy()},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {"cluster_id": 101},
                                "target": {"cluster_id": 201},
                            },
                        },
                    ),
                ]
            }
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("交叉", str(slz.errors))

    def test_infos_colocated_master_worker_same_row_ok(self):
        """资源池部署不传主机。两行 resource_spec 一致，不按交叉拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "infos": [
                    _deploy_infos_row(),
                    _deploy_infos_row(
                        dts_resource={"deploy": _pool_deploy(cluster_name="dts-test-b")},
                        migrate=_one_to_one_migrate(101, 201, ["db_a"]),
                    ),
                ]
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_infos_same_src_dst_same_db_rejected(self):
        """AE2：同源同目标同库 → 拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_infos_ticket(
                _one_to_one_migrate(100, 200, ["db_a"]),
                _one_to_one_migrate(100, 200, ["db_a"]),
            )
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("重叠", str(slz.errors))

    def test_infos_same_src_different_dst_same_db_valid(self):
        """AE3：同源不同目标同库 → 通过。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_infos_ticket(
                _one_to_one_migrate(100, 200, ["db_a"]),
                _one_to_one_migrate(100, 201, ["db_a"]),
            )
        )
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_infos_whole_db_covers_table_rejected(self):
        """AE4：一行整库覆盖另一行同源同目标的表 → 拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_infos_ticket(
                _one_to_one_migrate(100, 200, ["db_a"]),
                _one_to_one_migrate(100, 200, table_routes=[{"source_db": "db_a", "source_table": "t1"}]),
            )
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("重叠", str(slz.errors))

    def test_infos_star_db_covers_any_object_rejected(self):
        """AE5：db_patterns=['*'] 与同源同目标任意对象重叠 → 拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_infos_ticket(
                _one_to_one_migrate(100, 200, ["*"]),
                _one_to_one_migrate(100, 200, ["db_a"]),
            )
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("重叠", str(slz.errors))

    def test_empty_sync_scope_rejected(self):
        """AE6：空同步范围在单据校验失败，不等创建任务。"""
        slz = MysqlMigrateBaseDetailSerializer(data=_minimal_layered_details(migrate=_one_to_one_migrate(100, 200)))
        self.assertFalse(slz.is_valid())
        self.assertIn("同步范围为空", str(slz.errors))

    def test_same_name_old_do_dbs_rejected(self):
        data = _minimal_layered_details()
        data["migrate"]["one_to_one"]["source"]["sync_scope"] = {"do_dbs": ["db_a"]}
        slz = MysqlToMysqlMigrateDetailSerializer(data=data)
        self.assertFalse(slz.is_valid())
        self.assertIn("db_patterns", str(slz.errors))

    def test_same_name_old_do_tables_rejected(self):
        data = _minimal_layered_details()
        data["migrate"]["one_to_one"]["source"]["sync_scope"] = {
            "db_patterns": ["db_a"],
            "do_tables": [{"schema": "*", "table": "*"}],
        }
        slz = MysqlToMysqlMigrateDetailSerializer(data=data)
        self.assertFalse(slz.is_valid())
        self.assertIn("db_patterns", str(slz.errors))

    def test_same_name_empty_db_patterns_rejected(self):
        slz = MysqlToMysqlMigrateDetailSerializer(
            data=_minimal_layered_details(migrate=_one_to_one_migrate(100, 200, [], table_patterns=["*"]))
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("db_patterns", str(slz.errors))

    def test_same_name_empty_table_patterns_rejected(self):
        slz = MysqlToMysqlMigrateDetailSerializer(
            data=_minimal_layered_details(migrate=_one_to_one_migrate(100, 200, ["db_a"], table_patterns=[]))
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("table_patterns", str(slz.errors))

    def test_same_name_embedded_star_rejected(self):
        slz = MysqlToMysqlMigrateDetailSerializer(
            data=_minimal_layered_details(migrate=_one_to_one_migrate(100, 200, ["db*"]))
        )
        self.assertFalse(slz.is_valid())

    def test_same_name_percent_glob_ok(self):
        slz = MysqlToMysqlMigrateDetailSerializer(
            data=_minimal_layered_details(migrate=_one_to_one_migrate(100, 200, ["db%"], table_patterns=["tb%"]))
        )
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_src_equals_dst_rejected(self):
        """AE7：普通迁移源集群等于目标集群 → 拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_minimal_layered_details(migrate=_one_to_one_migrate(100, 100, ["db_a"]))
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("源集群与目标集群不能相同", str(slz.errors))

    def test_infos_different_src_same_dst_same_db_valid(self):
        """AE8：普通迁移不同源落到同一目标同名库 → 不因落地冲突拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data=_infos_ticket(
                _one_to_one_migrate(100, 200, ["db_a"]),
                _one_to_one_migrate(101, 200, ["db_a"]),
            )
        )
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_single_row_many_to_one_same_db_valid(self):
        """AE9：单行 many_to_one 多源同名库不因对象重叠拒单。"""
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "dts_resource": {"dts_cluster_id": 1},
                "migrate": {
                    "topology": MigrateTopology.MANY_TO_ONE.value,
                    "many_to_one": {
                        "sources": [
                            {"cluster_id": 100, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                            {"cluster_id": 101, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                        ],
                        "target": {"cluster_id": 200},
                    },
                },
                "task": {"full_load": {"engine": FullLoadEngine.BUILTIN.value}},
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_backup_locale_rejects_unknown_value(self):
        details = _minimal_layered_details()
        details["backup_locale"] = "primary"
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        self.assertIn("backup_locale", str(slz.errors))

    def test_blank_backup_locale_defaults_to_slave(self):
        details = _minimal_layered_details()
        details["backup_locale"] = "  "
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.context["migrate_plan"].task_specs[0].sources[0].backup_locale, "slave")

    def test_myloader_ignores_backup_locale(self):
        details = _minimal_layered_details()
        details["backup_locale"] = "slave"
        details["task"]["full_load"] = {"engine": FullLoadEngine.MYLOADER.value}
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.context["migrate_plan"].task_specs[0].sources[0].backup_locale, "slave")

    def test_many_to_one_slave_accepted_on_ticket(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "backup_locale": "slave",
                "dts_resource": {"dts_cluster_id": 1},
                "migrate": {
                    "topology": MigrateTopology.MANY_TO_ONE.value,
                    "many_to_one": {
                        "sources": [
                            {"cluster_id": 100, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                            {"cluster_id": 101, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                        ],
                        "target": {"cluster_id": 200},
                    },
                },
                "task": {"task_mode": "all", "full_load": {"engine": FullLoadEngine.BUILTIN.value}},
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        roles = [source.backup_locale for source in slz.context["migrate_plan"].task_specs[0].sources]
        self.assertEqual(roles, ["slave", "slave"])

    def test_many_to_one_masters_not_rejected_for_role(self):
        slz = MysqlMigrateBaseDetailSerializer(
            data={
                "backup_locale": "master",
                "dts_resource": {"dts_cluster_id": 1},
                "migrate": {
                    "topology": MigrateTopology.MANY_TO_ONE.value,
                    "many_to_one": {
                        "sources": [
                            {"cluster_id": 100, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                            {"cluster_id": 101, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                        ],
                        "target": {"cluster_id": 200},
                    },
                },
                "task": {"task_mode": "all", "full_load": {"engine": FullLoadEngine.BUILTIN.value}},
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        roles = [source.backup_locale for source in slz.context["migrate_plan"].task_specs[0].sources]
        self.assertEqual(roles, ["master", "master"])

    def test_one_source_slave_accepted_on_ticket(self):
        details = _minimal_layered_details()
        details["backup_locale"] = "slave"
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.context["migrate_plan"].task_specs[0].sources[0].backup_locale, "slave")

    def test_outer_slave_conflicts_with_infos_master(self):
        row = _minimal_layered_details()
        row["backup_locale"] = "master"
        slz = MysqlMigrateBaseDetailSerializer(data={"backup_locale": "slave", "infos": [row]})
        self.assertFalse(slz.is_valid())
        self.assertIn("不一致", str(slz.errors))

    def test_infos_row_backup_locale_reaches_plan(self):
        row = _minimal_layered_details()
        row["backup_locale"] = "slave"
        slz = MysqlMigrateBaseDetailSerializer(data={"infos": [row]})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["infos"][0]["backup_locale"], "slave")
        self.assertEqual(slz.context["migrate_plan"].task_specs[0].sources[0].backup_locale, "slave")
        self.assertNotIn("backup_locale", slz.validated_data["infos"][0]["migrate"]["one_to_one"]["source"])

    def test_source_backup_locale_rejected(self):
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["source"]["backup_locale"] = "slave"
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        self.assertIn("source", str(slz.errors))


def _mock_cluster(cluster_id: int, cluster_type: str, proxies=None):
    class _MockProxyQS:
        def __init__(self, proxy_list):
            self._proxies = list(proxy_list)

        def filter(self, **kwargs):
            items = self._proxies
            role = kwargs.get("tendbclusterspiderext__spider_role")
            if role is not None:
                role_val = getattr(role, "value", role)
                items = [p for p in items if p.spider_role == role_val]
            roles = kwargs.get("tendbclusterspiderext__spider_role__in")
            if roles is not None:
                role_vals = [getattr(r, "value", r) for r in roles]
                items = [p for p in items if p.spider_role in role_vals]
            ip = kwargs.get("machine__ip")
            if ip is not None:
                items = [p for p in items if p.machine.ip == ip]
            port = kwargs.get("port")
            if port is not None:
                items = [p for p in items if p.port == port]
            return _MockProxyQS(items)

        def first(self):
            return self._proxies[0] if self._proxies else None

        def exists(self):
            return bool(self._proxies)

        def __iter__(self):
            return iter(self._proxies)

    return SimpleNamespace(
        id=cluster_id,
        cluster_type=cluster_type,
        major_version="MySQL-5.7",
        proxyinstance_set=_MockProxyQS(proxies or []),
    )


def _mock_spider(ip: str, port: int, role=TenDBClusterSpiderRole.SPIDER_MASTER):
    return SimpleNamespace(
        machine=SimpleNamespace(ip=ip),
        port=port,
        spider_role=getattr(role, "value", role),
    )


class MigrateTargetSpiderSerializerTest(SimpleTestCase):
    """U1/U5：target_spider 字段校验。"""

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_valid_spider_master_normalized(self, mock_filter):
        cluster = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[_mock_spider("127.0.0.1", 25000)],
        )
        mock_filter.return_value.first.return_value = cluster

        slz = MigrateTargetSerializer(data={"cluster_id": 200, "target_spider": "127.0.0.1:25000"})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["target_spider"], "127.0.0.1:25000")

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_invalid_spider_endpoint_rejected(self, mock_filter):
        cluster = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[_mock_spider("127.0.0.1", 25000)],
        )
        mock_filter.return_value.first.return_value = cluster

        slz = MigrateTargetSerializer(data={"cluster_id": 200, "target_spider": "127.0.0.9:25000"})
        self.assertFalse(slz.is_valid())
        self.assertIn("target_spider", slz.errors)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_spider_slave_rejected(self, mock_filter):
        cluster = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[
                _mock_spider("127.0.0.1", 25000, TenDBClusterSpiderRole.SPIDER_MASTER),
                _mock_spider("127.0.0.2", 25000, TenDBClusterSpiderRole.SPIDER_SLAVE),
            ],
        )
        mock_filter.return_value.first.return_value = cluster

        slz = MigrateTargetSerializer(data={"cluster_id": 200, "target_spider": "127.0.0.2:25000"})
        self.assertFalse(slz.is_valid())
        self.assertIn("target_spider", slz.errors)

    def test_blank_target_spider_treated_as_unspecified(self):
        slz = MigrateTargetSerializer(data={"cluster_id": 200, "target_spider": "  "})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertIsNone(slz.validated_data["target_spider"])

    def test_shared_target_does_not_consume_spider_mnt(self):
        slz = MigrateTargetSerializer(data={"cluster_id": 200, "spider_mnt": "127.0.0.1"})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data, {"cluster_id": 200, "target_spider": None})

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_mysql_to_mysql_rejects_target_spider(self, mock_filter):
        cluster = _mock_cluster(200, ClusterType.TenDBHA.value)
        mock_filter.return_value.first.return_value = cluster

        slz = MigrateTargetSerializer(data={"cluster_id": 200, "target_spider": "127.0.0.1:25000"})
        self.assertFalse(slz.is_valid())
        self.assertIn("target_spider", slz.errors)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_ha_target_round_trip_keeps_spider_mnt_and_target_spider(self, mock_filter):
        from backend.ticket.builders.mysql.dts.mysql_dts_tickets import MysqlHaToClusterTargetSerializer

        cluster = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[_mock_spider("127.0.0.1", 25000, TenDBClusterSpiderRole.SPIDER_MNT)],
        )
        mock_filter.return_value.first.return_value = cluster
        first = MysqlHaToClusterTargetSerializer(data={"cluster_id": 200, "spider_mnt": "127.0.0.1"})
        self.assertTrue(first.is_valid(), first.errors)
        stored = dict(first.validated_data)
        self.assertEqual(stored["spider_mnt"], "127.0.0.1")
        self.assertEqual(stored["target_spider"], "127.0.0.1:25000")

        second = MysqlHaToClusterTargetSerializer(data=stored)
        self.assertTrue(second.is_valid(), second.errors)
        self.assertEqual(second.validated_data["target_spider"], "127.0.0.1:25000")

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_ha_target_same_ip_multi_mnt_accepts_target_spider(self, mock_filter):
        from backend.ticket.builders.mysql.dts.mysql_dts_tickets import MysqlHaToClusterTargetSerializer

        cluster = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[
                _mock_spider("127.0.0.1", 25000, TenDBClusterSpiderRole.SPIDER_MNT),
                _mock_spider("127.0.0.1", 25001, TenDBClusterSpiderRole.SPIDER_MNT),
            ],
        )
        mock_filter.return_value.first.return_value = cluster
        missing_port = MysqlHaToClusterTargetSerializer(data={"cluster_id": 200, "spider_mnt": "127.0.0.1"})
        self.assertFalse(missing_port.is_valid())
        self.assertIn("target_spider", str(missing_port.errors))

        chosen = MysqlHaToClusterTargetSerializer(
            data={"cluster_id": 200, "spider_mnt": "127.0.0.1", "target_spider": "127.0.0.1:25001"}
        )
        self.assertTrue(chosen.is_valid(), chosen.errors)
        self.assertEqual(chosen.validated_data["target_spider"], "127.0.0.1:25001")

    @patch(
        "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_database_with_pattern",
        return_value=["db_a"],
    )
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_ha_to_cluster_layered_plan_carries_target_spider(self, mock_filter, _mock_show_databases):
        cluster = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[_mock_spider("127.0.0.1", 25000)],
        )

        def _filter(**kwargs):
            if "id__in" in kwargs:
                # 版本校验：返回源 100 + 目标 200
                return [
                    SimpleNamespace(
                        id=100,
                        major_version="MySQL-5.7",
                        cluster_type=ClusterType.TenDBHA.value,
                        storageinstance_set=_LooseStorageQS(),
                    ),
                    cluster,
                ]
            return SimpleNamespace(first=lambda: cluster)

        mock_filter.side_effect = _filter

        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["target"]["target_spider"] = "127.0.0.1:25000"
        slz = MysqlMigrateBaseDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.context["migrate_plan"].task_specs[0].target_spider, "127.0.0.1:25000")


class MysqlToMysqlClusterTypeValidateTest(SimpleTestCase):
    def test_allows_ha_and_single(self):
        plan = SimpleNamespace(
            task_specs=[
                SimpleNamespace(
                    sources=[SimpleNamespace(cluster_id=1)],
                    target_cluster_id=2,
                )
            ]
        )
        clusters = [
            SimpleNamespace(id=1, cluster_type=ClusterType.TenDBSingle.value, major_version="MySQL-5.7"),
            SimpleNamespace(id=2, cluster_type=ClusterType.TenDBHA.value, major_version="MySQL-5.7"),
        ]
        with patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
            return_value=clusters,
        ):
            _validate_mysql_to_mysql_cluster_types(plan)

    def test_rejects_tendbcluster(self):
        plan = SimpleNamespace(
            task_specs=[
                SimpleNamespace(
                    sources=[SimpleNamespace(cluster_id=1)],
                    target_cluster_id=2,
                )
            ]
        )
        clusters = [
            SimpleNamespace(id=1, cluster_type=ClusterType.TenDBHA.value, major_version="MySQL-5.7"),
            SimpleNamespace(id=2, cluster_type=ClusterType.TenDBCluster.value, major_version="MySQL-5.7"),
        ]
        with patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
            return_value=clusters,
        ):
            with self.assertRaises(Exception) as ctx:
                _validate_mysql_to_mysql_cluster_types(plan)
            self.assertIn("TenDBHA/TenDBSingle", str(ctx.exception))

    def test_serializer_class_wired(self):
        self.assertTrue(issubclass(MysqlToMysqlMigrateDetailSerializer, MysqlMigrateBaseDetailSerializer))

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter")
    def test_mysql_to_mysql_serializer_rejects_target_spider(self, mock_cluster_filter):
        """U5：MYSQL_TO_MYSQL 传 target_spider 明确拒绝。"""
        ha_cluster = _mock_cluster(200, ClusterType.TenDBHA.value)

        def _filter(**kwargs):
            if "id__in" in kwargs:
                return [
                    SimpleNamespace(id=i, major_version="MySQL-5.7", cluster_type=ClusterType.TenDBHA.value)
                    for i in kwargs["id__in"]
                ]
            if kwargs.get("id") == 200:
                return SimpleNamespace(first=lambda: ha_cluster)
            return SimpleNamespace(first=lambda: None)

        mock_cluster_filter.side_effect = _filter

        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["target"]["target_spider"] = "127.0.0.1:25000"
        slz = MysqlToMysqlMigrateDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        self.assertIn("target_spider", str(slz.errors))


class MysqlMigrateFlowParamBuilderUidTest(SimpleTestCase):
    """单据进入 Flow 前 get_params 必须含 uid（add_common_params）与 ticket_id（format_ticket_data）。"""

    def _ticket(self, ticket_type: str):
        return SimpleNamespace(
            id=18801,
            details=_minimal_layered_details(),
            ticket_type=ticket_type,
            creator="tester",
            bk_biz_id=1,
        )

    def test_mysql_to_mysql_get_params_has_uid(self):
        builder = MysqlToMysqlMigrateFlowParamBuilder(self._ticket(TicketType.MYSQL_DTS_DATA_MIGRATE.value))
        params = builder.get_params()
        ticket_data = params["ticket_data"]
        self.assertEqual(ticket_data["uid"], 18801)
        self.assertEqual(ticket_data["ticket_id"], 18801)
        self.assertEqual(ticket_data["migrate_type"], "mysql_to_mysql")
        self.assertEqual(ticket_data["bk_biz_id"], 1)
        self.assertEqual(ticket_data["created_by"], "tester")
        self.assertNotIn("migrate_plan", ticket_data)

    def test_ha_to_cluster_get_params_has_uid(self):
        builder = MysqlHaToClusterMigrateFlowParamBuilder(self._ticket(TicketType.MYSQL_DTS_DATA_MIGRATE.value))
        params = builder.get_params()
        ticket_data = params["ticket_data"]
        self.assertEqual(ticket_data["uid"], 18801)
        self.assertEqual(ticket_data["ticket_id"], 18801)
        self.assertEqual(ticket_data["migrate_type"], "ha_to_cluster")
        self.assertEqual(ticket_data["created_by"], "tester")
        self.assertNotIn("migrate_plan", ticket_data)

    def test_ha_to_cluster_get_params_drops_target_schema_sql(self):
        ticket = self._ticket(TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value)
        ticket.details["target_schema_sql"] = "CREATE TABLE t(id int);"
        ticket.details["infos"] = [_minimal_layered_details(target_schema_sql="CREATE TABLE u(id int);")]
        params = MysqlHaToClusterMigrateFlowParamBuilder(ticket).get_params()
        ticket_data = params["ticket_data"]
        self.assertNotIn("target_schema_sql", ticket_data)
        self.assertNotIn("target_schema_sql", ticket_data["infos"][0])

    def test_schema_file_path_uses_context_bk_biz_id(self):
        from rest_framework import serializers as drf_serializers

        from backend.ticket.builders.mysql.dts.mysql_dts_tickets import (
            MysqlHaToClusterMigrateDetailSerializer,
            MysqlHaToClusterMigrateRowSerializer,
            TaskSpecSerializer,
        )

        class _Wrapper(drf_serializers.Serializer):
            task = TaskSpecSerializer()

        wrong_biz = _Wrapper(
            data={"task": {"schema_file_path": "mysql/dts_schema/9/a.sql"}},
            context={"bk_biz_id": 3},
        )
        self.assertFalse(wrong_biz.is_valid())
        same_biz = _Wrapper(
            data={"task": {"schema_file_path": "mysql/dts_schema/3/a.sql"}},
            context={"bk_biz_id": "3"},
        )
        self.assertTrue(same_biz.is_valid(), same_biz.errors)
        self.assertNotIn("target_schema_sql", MysqlHaToClusterMigrateDetailSerializer().fields)
        self.assertNotIn("target_schema_sql", MysqlHaToClusterMigrateRowSerializer().fields)

    def test_rename_get_params_does_not_pin_migrate_type(self):
        builder = MysqlRenameMigrateFlowParamBuilder(self._ticket(TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value))
        params = builder.get_params()
        ticket_data = params["ticket_data"]
        self.assertEqual(ticket_data["uid"], 18801)
        self.assertEqual(ticket_data["ticket_id"], 18801)
        self.assertNotIn("migrate_type", ticket_data)
        self.assertNotIn("migrate_plan", ticket_data)

    def test_precheck_get_params_keeps_ticket_type(self):
        builder = DtsMigratePrecheckFlowParamBuilder(self._ticket(TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value))
        ticket_data = builder.get_params()["ticket_data"]
        self.assertEqual(ticket_data["uid"], 18801)
        self.assertEqual(ticket_data["ticket_type"], TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value)
        self.assertEqual(ticket_data["created_by"], "tester")
        self.assertEqual(ticket_data["bk_biz_id"], 1)
        self.assertEqual(ticket_data["infos"][0]["migrate"]["one_to_one"]["source"]["cluster_id"], 100)


class MysqlHaToClusterValidateOrderTest(SimpleTestCase):
    """跨业务或错误源类型在 DRS / 表结构解析之前失败。"""

    def _filter(self, clusters):
        def _side(*args, **kwargs):
            if "id__in" in kwargs:
                return [clusters[cluster_id] for cluster_id in kwargs["id__in"] if cluster_id in clusters]
            return SimpleNamespace(first=lambda: clusters.get(kwargs.get("id")))

        return _side

    def _payload(self, source_type, source_biz):
        source = _mock_cluster(100, source_type)
        source.bk_biz_id = source_biz
        target = _mock_cluster(
            200,
            ClusterType.TenDBCluster.value,
            proxies=[_mock_spider("127.0.0.1", 25000, TenDBClusterSpiderRole.SPIDER_MNT)],
        )
        target.bk_biz_id = 3
        details = _minimal_layered_details()
        details["migrate"]["one_to_one"]["target"]["spider_mnt"] = "127.0.0.1"
        details["task"]["schema_file_path"] = "mysql/dts_schema/3/schema.sql"
        return {100: source, 200: target}, details

    def _assert_rejected_before_remote(self, source_type, source_biz, message):
        clusters, details = self._payload(source_type, source_biz)
        with patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
            side_effect=self._filter(clusters),
        ), patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler") as remote, patch(
            "backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator.parse_schema_tables"
        ) as parse_schema:
            slz = MysqlHaToClusterMigrateDetailSerializer(
                data=details,
                context={"bk_biz_id": 3, "ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value},
            )
            self.assertFalse(slz.is_valid())
        self.assertIn(message, str(slz.errors))
        remote.assert_not_called()
        parse_schema.assert_not_called()

    def test_cross_biz_source_skips_remote(self):
        self._assert_rejected_before_remote(ClusterType.TenDBHA.value, 9, "不属于当前业务")

    def test_wrong_source_type_skips_remote(self):
        self._assert_rejected_before_remote(ClusterType.TenDBCluster.value, 3, "仅支持 TenDBHA/TenDBSingle")


class MysqlRenameMigrateSerializerTest(SimpleTestCase):
    def setUp(self):
        super().setUp()
        cluster_patcher = patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
            side_effect=_rename_cluster_filter_side_effect,
        )
        db_patcher = patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_database_with_pattern",
            return_value=["db_old"],
        )
        table_patcher = patch(
            "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_table_with_pattern",
            return_value=["t_old"],
        )
        replica_patcher = patch(
            "backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator.DRSApi.rpc_mysql_replica_compat",
            side_effect=_healthy_replica_rpc,
        )
        for patcher in (cluster_patcher, db_patcher, table_patcher, replica_patcher):
            self.addCleanup(patcher.stop)
        cluster_patcher.start()
        self.mock_show_databases = db_patcher.start()
        self.mock_show_tables = table_patcher.start()
        replica_patcher.start()

    def test_db_rename_valid_writes_mysql_to_mysql(self):
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["migrate_type"], MigrateType.MYSQL_TO_MYSQL.value)

    def test_rename_omits_unspecified_route_and_scope_keys(self):
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)
        scope = slz.validated_data["migrate"]["one_to_one"]["source"]["sync_scope"]
        self.assertEqual(
            scope["table_routes"],
            [{"source_db": "db_old", "source_table": "*", "target_db": "db_new"}],
        )
        for key in (
            "source_name",
            "source_db_pattern",
            "source_table_pattern",
            "target_table",
        ):
            self.assertNotIn(key, scope["table_routes"][0])
        for key in (
            "db_patterns",
            "ignore_dbs",
            "table_patterns",
            "ignore_tables",
            "binlog_filters",
        ):
            self.assertNotIn(key, scope)

    def test_rename_keeps_binlog_filters_when_provided(self):
        details = _rename_layered_details()
        details["migrate"]["one_to_one"]["source"]["sync_scope"]["binlog_filters"] = [
            {"name": "skip_ddl", "ignore_events": ["query"]}
        ]
        slz = MysqlRenameMigrateDetailSerializer(data=details)
        self.assertTrue(slz.is_valid(), slz.errors)
        scope = slz.validated_data["migrate"]["one_to_one"]["source"]["sync_scope"]
        self.assertEqual(scope["binlog_filters"], [{"name": "skip_ddl", "ignore_events": ["query"]}])

    def test_table_rename_valid(self):
        slz = MysqlRenameMigrateDetailSerializer(
            data=_rename_layered_details(
                migrate={
                    "topology": MigrateTopology.ONE_TO_ONE.value,
                    "one_to_one": {
                        "source": {
                            "cluster_id": 100,
                            "sync_scope": _rename_sync_scope(
                                source_db="db_r",
                                source_table="t_old",
                                target_db="db_r",
                                target_table="t_new",
                            ),
                        },
                        "target": {"cluster_id": 200},
                    },
                }
            )
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["migrate_type"], MigrateType.MYSQL_TO_MYSQL.value)

    def test_rename_source_database_matches_nothing_rejected(self):
        self.mock_show_databases.return_value = []
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details())
        self.assertFalse(slz.is_valid())
        self.assertIn("匹配不到任何业务库", str(slz.errors))

    def test_rename_source_object_drs_failure_rejected(self):
        self.mock_show_databases.side_effect = RemoteServiceBaseException()
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details())
        self.assertFalse(slz.is_valid())
        self.assertIn("查询源集群 100 的迁移对象失败", str(slz.errors))

    def test_rename_source_table_matches_nothing_rejected(self):
        details = _rename_layered_details(
            migrate={
                "topology": MigrateTopology.ONE_TO_ONE.value,
                "one_to_one": {
                    "source": {
                        "cluster_id": 100,
                        "sync_scope": _rename_sync_scope(source_table="t_old", target_table="t_new"),
                    },
                    "target": {"cluster_id": 200},
                },
            }
        )
        self.mock_show_tables.return_value = []
        slz = MysqlRenameMigrateDetailSerializer(data=details)
        self.assertFalse(slz.is_valid())
        self.assertIn("匹配不到任何业务表", str(slz.errors))

    def test_do_dbs_only_rejected(self):
        slz = MysqlRenameMigrateDetailSerializer(data=_minimal_layered_details())
        self.assertFalse(slz.is_valid())
        self.assertIn("table_routes", str(slz.errors))

    def test_same_name_route_rejected(self):
        slz = MysqlRenameMigrateDetailSerializer(
            data=_rename_layered_details(
                migrate={
                    "topology": MigrateTopology.ONE_TO_ONE.value,
                    "one_to_one": {
                        "source": {
                            "cluster_id": 100,
                            "sync_scope": _rename_sync_scope(
                                source_db="db_a",
                                source_table="t1",
                                target_db="db_a",
                                target_table="t1",
                            ),
                        },
                        "target": {"cluster_id": 200},
                    },
                }
            )
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("target_db", str(slz.errors))

    def test_many_to_one_rejected(self):
        slz = MysqlRenameMigrateDetailSerializer(
            data=_rename_layered_details(
                migrate={
                    "topology": MigrateTopology.MANY_TO_ONE.value,
                    "many_to_one": {
                        "sources": [{"cluster_id": 100, "sync_scope": _rename_sync_scope()}],
                        "target": {"cluster_id": 200},
                    },
                }
            )
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("one_to_one", str(slz.errors))

    def test_cluster_source_rejected(self):
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details(src=300, dst=200))
        self.assertFalse(slz.is_valid())
        self.assertIn("TenDBHA", str(slz.errors))

    def test_ha_to_cluster_writes_ha_to_cluster(self):
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details(src=100, dst=201))
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["migrate_type"], MigrateType.HA_TO_CLUSTER.value)

    def test_infos_mixed_target_types(self):
        slz = MysqlRenameMigrateDetailSerializer(
            data={
                "infos": [
                    _rename_layered_details(src=100, dst=200, dts_cluster_id=1),
                    _rename_layered_details(src=100, dst=201, dts_cluster_id=2),
                ]
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["infos"][0]["migrate_type"], MigrateType.MYSQL_TO_MYSQL.value)
        self.assertEqual(slz.validated_data["infos"][1]["migrate_type"], MigrateType.HA_TO_CLUSTER.value)

    def test_src_equals_dst_rejected(self):
        """AE7：重命名迁移源集群等于目标集群 → 拒单。"""
        slz = MysqlRenameMigrateDetailSerializer(data=_rename_layered_details(src=100, dst=100))
        self.assertFalse(slz.is_valid())
        self.assertIn("源集群与目标集群不能相同", str(slz.errors))

    def test_infos_different_src_same_dest_landing_rejected(self):
        """AE8：重命名 infos 不同源落到同一目标库表 → 拒单。"""
        slz = MysqlRenameMigrateDetailSerializer(
            data={
                "infos": [
                    _rename_layered_details(src=100, dst=200, dts_cluster_id=1),
                    _rename_layered_details(src=101, dst=200, dts_cluster_id=2),
                ]
            }
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("落到目标集群", str(slz.errors))

    def test_builder_registered(self):
        self.assertIn(TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME, BuilderFactory.registry)
        self.assertEqual(MysqlRenameMigrateFlowBuilder.serializer, MysqlRenameMigrateDetailSerializer)
        self.assertEqual(MysqlRenameMigrateFlowBuilder.inner_flow_builder, MysqlRenameMigrateFlowParamBuilder)
        self.assertIsNotNone(TICKET_TYPE_HANDLERS.get(TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.lower()))

    def test_dts_iam_only_mysql(self):
        from backend.iam_app.dataclass.actions import ActionEnum
        from backend.iam_app.dataclass.resources import ResourceEnum

        resources = ActionEnum.MYSQL_DTS_DATA_MIGRATE.related_resource_types
        self.assertEqual(resources, [ResourceEnum.MYSQL])

    def test_rename_create_ticket_permission_is_mixed_not_more_resource(self):
        from backend.iam_app.handlers.drf_perm.ticket import (
            CreateTicketMoreResourcePermission,
            CreateTicketMysqlOrTendbclusterPermission,
            create_ticket_permission,
        )

        perms = create_ticket_permission(TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME)
        self.assertEqual(len(perms), 1)
        self.assertIsInstance(perms[0], CreateTicketMysqlOrTendbclusterPermission)
        self.assertNotIsInstance(perms[0], CreateTicketMoreResourcePermission)

    @patch("backend.iam_app.handlers.drf_perm.ticket.ResourceActionPermission")
    @patch("backend.iam_app.handlers.drf_perm.ticket.Cluster")
    def test_rename_permission_splits_mysql_and_tendbcluster(self, mock_cluster, mock_perm_cls):
        from backend.db_meta.enums import ClusterType
        from backend.iam_app.dataclass.resources import ResourceEnum
        from backend.iam_app.handlers.drf_perm.ticket import CreateTicketMysqlOrTendbclusterPermission

        mock_cluster.objects.filter.return_value.values_list.return_value = [
            (100, ClusterType.TenDBHA.value),
            (201, ClusterType.TenDBCluster.value),
        ]
        mysql_perm = MagicMock()
        mysql_perm.has_permission.return_value = True
        tendb_perm = MagicMock()
        tendb_perm.has_permission.return_value = True
        mock_perm_cls.side_effect = [mysql_perm, tendb_perm]

        request = SimpleNamespace(data={"details": {"cluster_ids": [100, 201]}})
        perm = CreateTicketMysqlOrTendbclusterPermission(TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME)
        self.assertTrue(perm.has_permission(request, view=None))

        self.assertEqual(mock_perm_cls.call_count, 2)
        mysql_meta = mock_perm_cls.call_args_list[0].args[1]
        tendb_meta = mock_perm_cls.call_args_list[1].args[1]
        self.assertIs(mysql_meta, ResourceEnum.MYSQL)
        self.assertIs(tendb_meta, ResourceEnum.TENDBCLUSTER)
        self.assertEqual(mock_perm_cls.call_args_list[0].kwargs["instance_ids_getter"](None, None), [100])
        self.assertEqual(mock_perm_cls.call_args_list[1].kwargs["instance_ids_getter"](None, None), [201])

    def test_hetero_action_is_two_resource_and(self):
        from iam import Resource

        from backend import env
        from backend.iam_app.dataclass.actions import ActionEnum
        from backend.iam_app.dataclass.resources import ResourceEnum
        from backend.iam_app.handlers.backends.v3 import IAMV3Backend
        from backend.iam_app.handlers.backends.v4 import IAMV4Backend
        from backend.iam_app.handlers.drf_perm.ticket import (
            CreateTicketMoreResourcePermission,
            CreateTicketMysqlOrTendbclusterPermission,
            create_ticket_permission,
        )
        from backend.iam_app.serializers import SimpleIamActionResourceRequestSerializer

        action = ActionEnum.MYSQL_DTS_DATA_MIGRATE_HETERO
        self.assertEqual(action.related_resource_types, [ResourceEnum.TENDBCLUSTER, ResourceEnum.MYSQL])
        self.assertIs(action.get_related_resource_type_v4(), ResourceEnum.TENDBCLUSTER)

        perms = create_ticket_permission(TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO)
        self.assertEqual(len(perms), 1)
        self.assertIsInstance(perms[0], CreateTicketMoreResourcePermission)
        self.assertNotIsInstance(perms[0], CreateTicketMysqlOrTendbclusterPermission)
        self.assertEqual(perms[0].resource_metes, [ResourceEnum.TENDBCLUSTER, ResourceEnum.MYSQL])
        self.assertEqual(
            perms[0].instance_ids_getters.__func__,
            CreateTicketMoreResourcePermission.instance_hetero_target_cluster_ids_getter,
        )

        request = SimpleNamespace(data={"details": _minimal_layered_details()})
        self.assertEqual(perms[0].instance_hetero_target_cluster_ids_getter(request, None), [(200, 100)])

        batch_perm = create_ticket_permission(TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO, batch=True)[0]
        batch_request = SimpleNamespace(
            data={
                "tickets": [
                    {"details": _minimal_layered_details()},
                    {"details": _minimal_layered_details(migrate=_one_to_one_migrate(101, 201))},
                    {"details": _minimal_layered_details(migrate=_one_to_one_migrate(102, "201"))},
                ]
            }
        )
        self.assertEqual(
            batch_perm.instance_hetero_target_cluster_ids_getter(batch_request, None),
            [(200, 100), (201, 101), (201, 102)],
        )

        # simple_* 接口只支持业务下一个动作关联一种资源，双资源动作需走 check_allowed/get_apply_data
        serializer = SimpleIamActionResourceRequestSerializer(
            data={"action_id": action.id, "bk_biz_id": 1, "resource_id": "201"}
        )
        self.assertFalse(serializer.is_valid())

        target = Resource(env.BK_IAM_SYSTEM_ID, ResourceEnum.TENDBCLUSTER.id, "201", {"name": "dst"})
        source = Resource(env.BK_IAM_SYSTEM_ID, ResourceEnum.MYSQL.id, "100", {"name": "src"})
        application = IAMV3Backend(None).make_application([action.id], [[target, source]])
        related = application.actions[0].related_resource_types
        self.assertEqual([r.type for r in related], [ResourceEnum.TENDBCLUSTER.id, ResourceEnum.MYSQL.id])
        self.assertEqual([len(r.instances) for r in related], [1, 1])

        auth_resource = IAMV4Backend.make_resource(action, [target])
        self.assertEqual(auth_resource, {"id": "201"})
        self.assertIsNone(IAMV4Backend.make_resource(action, [source]))

    @patch("backend.iam_app.handlers.drf_perm.base.IAMPermission.add_audit_event")
    @patch("backend.iam_app.handlers.drf_perm.base.Permission")
    def test_hetero_more_resource_permission_builds_target_source_pair(self, mock_permission_cls, _mock_audit):
        from backend.iam_app.dataclass.actions import ActionEnum
        from backend.iam_app.dataclass.resources import ResourceEnum
        from backend.iam_app.handlers.drf_perm.ticket import create_ticket_permission

        mock_permission_cls.return_value.is_allowed.return_value = True
        created = []

        def make_create(resource_type):
            return lambda instance_id: created.append((resource_type, instance_id)) or instance_id

        with patch.object(
            ResourceEnum.TENDBCLUSTER, "create_instance", side_effect=make_create("tendbcluster")
        ), patch.object(ResourceEnum.MYSQL, "create_instance", side_effect=make_create("mysql")):
            perm = create_ticket_permission(TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO)[0]
            request = SimpleNamespace(
                data={"details": _minimal_layered_details()}, user=SimpleNamespace(is_superuser=False)
            )
            self.assertTrue(perm.has_permission(request, view=None))

        self.assertEqual(created, [("tendbcluster", 200), ("mysql", 100)])
        self.assertEqual(perm.resources, [[200, 100]])
        mock_permission_cls.return_value.is_allowed.assert_called_once_with(
            action=ActionEnum.MYSQL_DTS_DATA_MIGRATE_HETERO, resources=[200, 100], is_raise_exception=True
        )

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_destroy_after_migrate_reads_top_level_lifecycle(self, mock_create):
        mock_create.return_value = SimpleNamespace(id=99020)
        ticket = SimpleNamespace(
            id=19943,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": True,
                "recycle_hosts": False,
                "infos": [
                    _rename_layered_details(src=100, dst=200, dts_cluster_id=9),
                    _rename_layered_details(src=100, dst=201, dts_cluster_id=10),
                ],
            },
        )
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        details = mock_create.call_args.kwargs["details"]
        self.assertEqual(details["dts_cluster_ids"], [9, 10])
        self.assertFalse(details["recycle_hosts"])


class MysqlMigrateTaskNamePatchTest(SimpleTestCase):
    """U3：patch_ticket_detail 回写三种拓扑的 task_name。"""

    def _ticket(self, details: dict, ticket_id: int = 18801):
        ticket = SimpleNamespace(id=ticket_id, details=details)
        ticket.save = MagicMock()
        return ticket

    def test_patch_one_to_one(self):
        ticket = self._ticket(_minimal_layered_details())
        _patch_migrate_task_names(ticket)
        expected = build_migrate_task_name(18801, [100], 200)
        self.assertEqual(ticket.details["migrate"]["one_to_one"]["task_name"], expected)

    def test_patch_infos_one_to_one_rows(self):
        details = {
            "infos": [
                _minimal_layered_details(),
                _minimal_layered_details(
                    dts_resource={"dts_cluster_id": 2},
                    migrate={
                        "topology": MigrateTopology.ONE_TO_ONE.value,
                        "one_to_one": {
                            "source": {"cluster_id": 101},
                            "target": {"cluster_id": 201},
                        },
                    },
                ),
            ]
        }
        ticket = self._ticket(details)
        _patch_migrate_task_names(ticket)
        name0 = ticket.details["infos"][0]["migrate"]["one_to_one"]["task_name"]
        name1 = ticket.details["infos"][1]["migrate"]["one_to_one"]["task_name"]
        self.assertRegex(name0, r"^mysql-dts-18801-100-200-[0-9a-f]{12}$")
        self.assertRegex(name1, r"^mysql-dts-18801-101-201-[0-9a-f]{12}$")
        self.assertNotEqual(name0, name1)
        _patch_migrate_task_names(ticket)
        self.assertEqual(ticket.details["infos"][0]["migrate"]["one_to_one"]["task_name"], name0)
        self.assertEqual(ticket.details["infos"][1]["migrate"]["one_to_one"]["task_name"], name1)

    def test_patch_infos_same_src_dst_different_objects(self):
        """同源同目标、迁移对象不同：task_name 仍须唯一。"""
        details = {
            "infos": [
                _minimal_layered_details(
                    migrate={
                        "topology": MigrateTopology.ONE_TO_ONE.value,
                        "one_to_one": {
                            "source": {
                                "cluster_id": 100,
                                "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]},
                            },
                            "target": {"cluster_id": 200},
                        },
                    }
                ),
                _minimal_layered_details(
                    dts_resource={"dts_cluster_id": 2},
                    migrate={
                        "topology": MigrateTopology.ONE_TO_ONE.value,
                        "one_to_one": {
                            "source": {
                                "cluster_id": 100,
                                "sync_scope": {"db_patterns": ["db_b"], "table_patterns": ["*"]},
                            },
                            "target": {"cluster_id": 200},
                        },
                    },
                ),
            ]
        }
        ticket = self._ticket(details)
        _patch_migrate_task_names(ticket)
        name0 = ticket.details["infos"][0]["migrate"]["one_to_one"]["task_name"]
        name1 = ticket.details["infos"][1]["migrate"]["one_to_one"]["task_name"]
        self.assertRegex(name0, r"^mysql-dts-18801-100-200-[0-9a-f]{12}$")
        self.assertRegex(name1, r"^mysql-dts-18801-100-200-[0-9a-f]{12}$")
        self.assertNotEqual(name0, name1)

    def test_patch_many_to_one(self):
        details = {
            "dts_resource": {"dts_cluster_id": 1},
            "migrate": {
                "topology": MigrateTopology.MANY_TO_ONE.value,
                "many_to_one": {
                    "sources": [{"cluster_id": 100}, {"cluster_id": 101}],
                    "target": {"cluster_id": 200},
                },
            },
            "task": {"full_load": {"engine": FullLoadEngine.BUILTIN.value}},
        }
        ticket = self._ticket(details)
        _patch_migrate_task_names(ticket)
        expected = build_migrate_task_name(18801, [100, 101], 200)
        self.assertEqual(ticket.details["migrate"]["many_to_one"]["task_name"], expected)

    def test_patch_one_to_many(self):
        details = {
            "dts_resource": {"dts_cluster_id": 1},
            "migrate": {
                "topology": MigrateTopology.ONE_TO_MANY.value,
                "one_to_many": {
                    "source": {"cluster_id": 100},
                    "targets": [{"cluster_id": 201}, {"cluster_id": 202}],
                },
            },
            "task": {"full_load": {"engine": FullLoadEngine.BUILTIN.value}},
        }
        ticket = self._ticket(details)
        _patch_migrate_task_names(ticket)
        targets = ticket.details["migrate"]["one_to_many"]["targets"]
        self.assertEqual(targets[0]["task_name"], build_migrate_task_name(18801, [100], 201))
        self.assertEqual(targets[1]["task_name"], build_migrate_task_name(18801, [100], 202))
        self.assertNotEqual(targets[0]["task_name"], targets[1]["task_name"])

    def test_patch_overlong_many_to_one_fits(self):
        srcs = [{"cluster_id": cid} for cid in range(1000, 1100)]
        details = {
            "dts_resource": {"dts_cluster_id": 1},
            "migrate": {
                "topology": MigrateTopology.MANY_TO_ONE.value,
                "many_to_one": {"sources": srcs, "target": {"cluster_id": 200}},
            },
            "task": {"full_load": {"engine": FullLoadEngine.BUILTIN.value}},
        }
        ticket = self._ticket(details, ticket_id=999999)
        _patch_migrate_task_names(ticket)
        name = ticket.details["migrate"]["many_to_one"]["task_name"]
        self.assertLessEqual(len(name), TASK_NAME_MAX_LEN)

    def test_builder_patch_ticket_detail_persists(self):
        ticket = self._ticket(_minimal_layered_details())
        builder = MysqlToMysqlMigrateFlowBuilder(ticket)
        with (
            patch.object(builder, "patch_cluster_details"),
            patch.object(builder, "patch_spec_details"),
        ):
            builder.patch_ticket_detail()
        self.assertEqual(
            ticket.details["migrate"]["one_to_one"]["task_name"],
            build_migrate_task_name(18801, [100], 200),
        )
        ticket.save.assert_called()

    def test_ha_builder_also_patches(self):
        ticket = self._ticket(_minimal_layered_details())
        builder = MysqlHaToClusterMigrateFlowBuilder(ticket)
        with (
            patch.object(builder, "patch_cluster_details"),
            patch.object(builder, "patch_spec_details"),
        ):
            builder.patch_ticket_detail()
        self.assertEqual(
            ticket.details["migrate"]["one_to_one"]["task_name"],
            build_migrate_task_name(18801, [100], 200),
        )
        ticket.save.assert_called()

    def test_three_builders_share_patch_ticket_detail(self):
        self.assertTrue(issubclass(MysqlToMysqlMigrateFlowBuilder, DtsMigrateFlowBuilder))
        self.assertTrue(issubclass(MysqlHaToClusterMigrateFlowBuilder, DtsMigrateFlowBuilder))
        self.assertTrue(issubclass(MysqlRenameMigrateFlowBuilder, DtsMigrateFlowBuilder))
        self.assertIs(MysqlToMysqlMigrateFlowBuilder.patch_ticket_detail, DtsMigrateFlowBuilder.patch_ticket_detail)
        self.assertIs(
            MysqlHaToClusterMigrateFlowBuilder.patch_ticket_detail, DtsMigrateFlowBuilder.patch_ticket_detail
        )
        self.assertIs(MysqlRenameMigrateFlowBuilder.patch_ticket_detail, DtsMigrateFlowBuilder.patch_ticket_detail)

    def test_param_builders_share_format_ticket_data(self):
        self.assertTrue(issubclass(MysqlToMysqlMigrateFlowParamBuilder, DtsMigrateFlowParamBuilder))
        self.assertTrue(issubclass(MysqlHaToClusterMigrateFlowParamBuilder, DtsMigrateFlowParamBuilder))
        self.assertTrue(issubclass(MysqlRenameMigrateFlowParamBuilder, DtsMigrateFlowParamBuilder))
        ticket = self._ticket(_minimal_layered_details())
        mysql_params = MysqlToMysqlMigrateFlowParamBuilder(ticket)
        mysql_params.format_ticket_data()
        self.assertEqual(mysql_params.ticket_data["ticket_id"], 18801)
        self.assertEqual(mysql_params.ticket_data["migrate_type"], "mysql_to_mysql")
        rename_params = MysqlRenameMigrateFlowParamBuilder(ticket)
        rename_params.format_ticket_data()
        self.assertEqual(rename_params.ticket_data["ticket_id"], 18801)
        self.assertNotIn("migrate_type", rename_params.ticket_data)

    def test_dead_destroy_helpers_removed(self):
        import backend.ticket.builders.mysql.dts.mysql_dts_tickets as tickets_mod

        self.assertFalse(hasattr(tickets_mod, "_resolve_destroy_dts_cluster_id"))
        self.assertFalse(hasattr(tickets_mod, "_has_related_destroy_for_cluster"))
        self.assertFalse(hasattr(tickets_mod, "_ticket_wants_destroy"))
        self.assertFalse(hasattr(tickets_mod, "_ticket_recycle_hosts"))
        self.assertFalse(hasattr(tickets_mod, "_resource_wants_destroy"))


class NormalizeMigrateTicketDetailsTest(SimpleTestCase):
    def test_normalize_use_existing(self):
        flat = normalize_migrate_ticket_details(_minimal_layered_details())
        self.assertEqual(flat["migrate_topology"], MigrateTopology.ONE_TO_ONE.value)
        self.assertEqual(flat["dts_cluster_id"], 1)
        self.assertFalse(flat["auto_deploy_dts"])
        self.assertEqual(flat["dts_lifecycle"], DtsLifecycleMode.USE_EXISTING.value)
        self.assertEqual(flat["one_to_one"]["src_info"]["cluster_id"], 100)
        self.assertEqual(flat["one_to_one"]["dst_info"]["cluster_id"], 200)
        self.assertEqual(flat["dts_task_config"]["full_load_engine"], FullLoadEngine.BUILTIN.value)

    def test_normalize_deploy(self):
        details = _minimal_layered_details(dts_resource={"deploy": _minimal_deploy()})
        flat = normalize_migrate_ticket_details(details)
        self.assertTrue(flat["auto_deploy_dts"])
        self.assertTrue(flat["cleanup_after_migrate"])
        self.assertEqual(flat["dts_lifecycle"], DtsLifecycleMode.DEPLOY.value)
        self.assertIsNone(flat["dts_cluster_id"])
        self.assertIn("deploy_subflow", flat)
        self.assertEqual(flat["deploy_subflow"]["cluster_name"], "dts-test")

    def test_normalize_deploy_cleanup_false(self):
        details = _minimal_layered_details(
            dts_resource={"deploy": _minimal_deploy(), "cleanup_after_migrate": False},
        )
        flat = normalize_migrate_ticket_details(details)
        self.assertTrue(flat["auto_deploy_dts"])
        self.assertFalse(flat["cleanup_after_migrate"])

    def test_normalize_many_to_one_sources(self):
        details = {
            "dts_resource": {"dts_cluster_id": 9},
            "migrate": {
                "topology": MigrateTopology.MANY_TO_ONE.value,
                "many_to_one": {
                    "sources": [{"cluster_id": 1}, {"cluster_id": 2}],
                    "target": {"cluster_id": 10},
                },
            },
            "task": {"full_load": {"engine": "builtin"}},
        }
        flat = normalize_migrate_ticket_details(details)
        self.assertEqual(len(flat["many_to_one"]["src_infos"]), 2)
        self.assertEqual(flat["many_to_one"]["dst_info"]["cluster_id"], 10)


def _make_destroy_builder(details: dict) -> MysqlDtsClusterDestroyFlowBuilder:
    ticket = SimpleNamespace(id=18801, details=details, ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY.value)
    ticket.save = MagicMock()
    return MysqlDtsClusterDestroyFlowBuilder(ticket)


class MysqlDtsClusterDestroyDetailSerializerTest(SimpleTestCase):
    """DESTROY 详情序列化：patch 后 recycle_hosts 为 list，retrieve 不可再走 BooleanField。"""

    def test_create_accepts_bool(self):
        slz = MysqlDtsClusterDestroyDetailSerializer(
            data={"dts_cluster_id": 9, "recycle_hosts": True, "force_destroy": False}
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["recycle_hosts"])

    def test_create_accepts_cluster_ids(self):
        slz = MysqlDtsClusterDestroyDetailSerializer(data={"dts_cluster_ids": [9, 10], "recycle_hosts": True})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["dts_cluster_ids"], [9, 10])

    def test_create_rejects_both_id_fields(self):
        slz = MysqlDtsClusterDestroyDetailSerializer(
            data={"dts_cluster_id": 9, "dts_cluster_ids": [9, 10], "recycle_hosts": True}
        )
        self.assertFalse(slz.is_valid())

    def test_create_rejects_list(self):
        slz = MysqlDtsClusterDestroyDetailSerializer(
            data={"dts_cluster_id": 9, "recycle_hosts": [{"bk_host_id": 1002}]}
        )
        self.assertFalse(slz.is_valid())
        self.assertIn("recycle_hosts", slz.errors)

    def test_to_representation_accepts_host_list(self):
        """复现单据详情 8700500：BooleanField 对 list 做 set 成员检测会 unhashable。"""
        hosts = [{"bk_host_id": 1002, "ip": "127.0.0.2"}, {"bk_host_id": 1003, "ip": "127.0.0.3"}]
        data = MysqlDtsClusterDestroyDetailSerializer().to_representation(
            {"dts_cluster_id": 9, "recycle_hosts": hosts, "force_destroy": False, "clean_data_dir": True}
        )
        self.assertEqual(data["recycle_hosts"], hosts)
        self.assertEqual(data["dts_cluster_id"], 9)

    def test_to_representation_accepts_empty_list(self):
        data = MysqlDtsClusterDestroyDetailSerializer().to_representation(
            {"dts_cluster_id": 9, "recycle_hosts": [], "force_destroy": False, "clean_data_dir": True}
        )
        self.assertEqual(data["recycle_hosts"], [])

    def test_to_representation_accepts_bool(self):
        data = MysqlDtsClusterDestroyDetailSerializer().to_representation(
            {"dts_cluster_id": 9, "recycle_hosts": False, "force_destroy": False, "clean_data_dir": True}
        )
        self.assertFalse(data["recycle_hosts"])


class MysqlDtsClusterDestroyRecyclePatchTest(SimpleTestCase):
    """DESTROY 建单 patch_recycle_dts_host_details：布尔开关 → 标准化主机列表。"""

    def _dts_cluster(self, master_nodes, worker_nodes, bk_cloud_id=0):
        return SimpleNamespace(
            id=9,
            bk_cloud_id=bk_cloud_id,
            deploy_path="/data/dts/dts-make-test",
            master_nodes=master_nodes,
            worker_nodes=worker_nodes,
        )

    def test_registered_as_recycle_ticket(self):
        self.assertIn(TicketType.MYSQL_DTS_CLUSTER_DESTROY, BuilderFactory.recycle_ticket_type)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.ResourceHandler.standardized_resource_host")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Machine.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsCluster.objects.filter")
    def test_patch_two_distinct_ips(self, mock_dts_filter, mock_machine_filter, mock_standardize):
        mock_dts_filter.return_value = [
            self._dts_cluster(
                master_nodes=[{"ip": "127.0.0.2", "bk_cloud_id": 0}],
                worker_nodes=[{"ip": "127.0.0.3", "bk_cloud_id": 0}],
            )
        ]
        machines = {
            ("127.0.0.2", 0): SimpleNamespace(bk_host_id=1002),
            ("127.0.0.3", 0): SimpleNamespace(bk_host_id=1003),
        }

        def _machine_filter(**kwargs):
            machine = machines.get((kwargs["ip"], kwargs["bk_cloud_id"]))
            return SimpleNamespace(first=lambda: machine)

        mock_machine_filter.side_effect = _machine_filter
        mock_standardize.side_effect = lambda hosts: [
            {"bk_host_id": h["bk_host_id"], "ip": f"127.0.0.{h['bk_host_id'] % 10}"} for h in hosts
        ]

        builder = _make_destroy_builder({"dts_cluster_id": 9, "recycle_hosts": True})
        builder.patch_recycle_dts_host_details()

        host_ids = {h["bk_host_id"] for h in builder.ticket.details["recycle_hosts"]}
        self.assertEqual(host_ids, {1002, 1003})
        self.assertEqual(builder.ticket.details["cluster_type"], ClusterType.MySQLDTS.value)
        self.assertEqual(builder.ticket.details["dts_deploy_path"], "/data/dts/dts-make-test")
        mock_standardize.assert_called_once()
        call_hosts = mock_standardize.call_args[0][0]
        self.assertEqual({h["bk_host_id"] for h in call_hosts}, {1002, 1003})

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.ResourceHandler.standardized_resource_host")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Machine.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsCluster.objects.filter")
    def test_patch_colocated_master_worker_dedupes(self, mock_dts_filter, mock_machine_filter, mock_standardize):
        mock_dts_filter.return_value = [
            self._dts_cluster(
                master_nodes=[{"ip": "127.0.0.2", "bk_cloud_id": 0}],
                worker_nodes=[{"ip": "127.0.0.2", "bk_cloud_id": 0}],
            )
        ]
        mock_machine_filter.return_value.first.return_value = SimpleNamespace(bk_host_id=2002)
        mock_standardize.side_effect = lambda hosts: list(hosts)

        builder = _make_destroy_builder({"dts_cluster_id": 9, "recycle_hosts": True})
        builder.patch_recycle_dts_host_details()

        self.assertEqual(len(builder.ticket.details["recycle_hosts"]), 1)
        self.assertEqual(builder.ticket.details["recycle_hosts"][0]["bk_host_id"], 2002)
        self.assertEqual(mock_machine_filter.call_count, 1)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.ResourceHandler.standardized_resource_host")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Machine.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsCluster.objects.filter")
    def test_patch_two_clusters_unions_hosts(self, mock_dts_filter, mock_machine_filter, mock_standardize):
        c1 = self._dts_cluster(
            master_nodes=[{"ip": "127.0.0.2", "bk_cloud_id": 0}],
            worker_nodes=[{"ip": "127.0.0.3", "bk_cloud_id": 0}],
        )
        c1.id = 9
        c1.deploy_path = "/data/dts/a"
        c2 = SimpleNamespace(
            id=10,
            bk_cloud_id=0,
            deploy_path="/data/dts/b",
            master_nodes=[{"ip": "127.0.0.4", "bk_cloud_id": 0}],
            worker_nodes=[{"ip": "127.0.0.5", "bk_cloud_id": 0}],
        )
        mock_dts_filter.return_value = [c1, c2]
        machines = {
            ("127.0.0.2", 0): SimpleNamespace(bk_host_id=1002),
            ("127.0.0.3", 0): SimpleNamespace(bk_host_id=1003),
            ("127.0.0.4", 0): SimpleNamespace(bk_host_id=1004),
            ("127.0.0.5", 0): SimpleNamespace(bk_host_id=1005),
        }

        def _machine_filter(**kwargs):
            machine = machines.get((kwargs["ip"], kwargs["bk_cloud_id"]))
            return SimpleNamespace(first=lambda: machine)

        mock_machine_filter.side_effect = _machine_filter
        mock_standardize.side_effect = lambda hosts: list(hosts)

        builder = _make_destroy_builder({"dts_cluster_ids": [9, 10], "recycle_hosts": True})
        builder.patch_recycle_dts_host_details()
        host_ids = {h["bk_host_id"] for h in builder.ticket.details["recycle_hosts"]}
        self.assertEqual(host_ids, {1002, 1003, 1004, 1005})
        self.assertEqual(
            builder.ticket.details["dts_deploy_path_by_host"],
            {"1002": "/data/dts/a", "1003": "/data/dts/a", "1004": "/data/dts/b", "1005": "/data/dts/b"},
        )

    def test_patch_recycle_hosts_false_writes_empty_list(self):
        builder = _make_destroy_builder({"dts_cluster_id": 9, "recycle_hosts": False})
        builder.patch_recycle_dts_host_details()
        self.assertEqual(builder.ticket.details["recycle_hosts"], [])
        self.assertEqual(builder.ticket.details["cluster_type"], ClusterType.MySQLDTS.value)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.ResourceHandler.standardized_resource_host")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Machine.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsCluster.objects.filter")
    def test_patch_missing_machine_skipped(self, mock_dts_filter, mock_machine_filter, mock_standardize):
        mock_dts_filter.return_value = [
            self._dts_cluster(
                master_nodes=[{"ip": "127.0.0.2", "bk_cloud_id": 0}],
                worker_nodes=[{"ip": "127.0.0.3", "bk_cloud_id": 0}],
            )
        ]

        def _machine_filter(**kwargs):
            if kwargs["ip"] == "127.0.0.2":
                return SimpleNamespace(first=lambda: SimpleNamespace(bk_host_id=1002))
            return SimpleNamespace(first=lambda: None)

        mock_machine_filter.side_effect = _machine_filter
        mock_standardize.side_effect = lambda hosts: list(hosts)

        builder = _make_destroy_builder({"dts_cluster_id": 9, "recycle_hosts": True})
        builder.patch_recycle_dts_host_details()

        self.assertEqual(builder.ticket.details["recycle_hosts"], [{"bk_host_id": 1002}])
        mock_standardize.assert_called_once_with([{"bk_host_id": 1002}])

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsCluster.objects.filter")
    def test_patch_missing_dts_cluster_writes_empty(self, mock_dts_filter):
        mock_dts_filter.return_value = []
        builder = _make_destroy_builder({"dts_cluster_id": 999, "recycle_hosts": True})
        builder.patch_recycle_dts_host_details()
        self.assertEqual(builder.ticket.details["recycle_hosts"], [])


class MysqlDtsDestroyAfterMigrateHookTest(SimpleTestCase):
    """AE1–AE6：迁移整单 SUCCEEDED 后串联 DESTROY（helper / ticket_status_trigger）。"""

    def _ticket(self, dts_resource: dict):
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details=_minimal_layered_details(dts_resource=dts_resource),
            ticket_type=TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            config={},
        )
        ticket.add_related_ticket = MagicMock()
        return ticket

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_succeeded_creates_destroy_and_relates(self, mock_create):
        """AE2：use_existing + true → create_ticket + add_related_ticket(done=True)。"""
        destroy = SimpleNamespace(id=99001, ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY.value)
        mock_create.return_value = destroy
        ticket = self._ticket(
            {
                "dts_cluster_id": 9,
                "destroy_after_migrate": True,
                "recycle_hosts": True,
            }
        )
        _maybe_create_destroy_after_migrate(ticket)

        mock_create.assert_called_once()
        kwargs = mock_create.call_args.kwargs
        self.assertEqual(kwargs["ticket_type"], TicketType.MYSQL_DTS_CLUSTER_DESTROY)
        self.assertTrue(kwargs["auto_execute"])
        self.assertEqual(kwargs["details"]["dts_cluster_id"], 9)
        self.assertTrue(kwargs["details"]["recycle_hosts"])
        ticket.add_related_ticket.assert_called_once_with(destroy, done=True)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_post_callback_does_not_create_destroy(self, mock_create):
        """销毁不再走 inner post_callback，避免校验 PENDING 时插 SUCCEEDED 节点。"""
        ticket = self._ticket(
            {
                "dts_cluster_id": 9,
                "destroy_after_migrate": True,
            }
        )
        MysqlToMysqlMigrateFlowParamBuilder(ticket).post_callback()
        mock_create.assert_not_called()
        ticket.add_related_ticket.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_recycle_hosts_false_inherited(self, mock_create):
        """AE3：recycle_hosts=false 原样传入 DESTROY details。"""
        mock_create.return_value = SimpleNamespace(id=99002)
        ticket = self._ticket(
            {
                "dts_cluster_id": 9,
                "destroy_after_migrate": True,
                "recycle_hosts": False,
            }
        )
        _maybe_create_destroy_after_migrate(ticket)
        self.assertFalse(mock_create.call_args.kwargs["details"]["recycle_hosts"])

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_destroy_flag_false_skips(self, mock_create):
        """AE1：destroy_after_migrate=false → 不创 DESTROY。"""
        ticket = self._ticket(
            {
                "dts_cluster_id": 9,
                "destroy_after_migrate": False,
            }
        )
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsInfo.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_deploy_without_info_skips_destroy(self, mock_create, mock_filter):
        """本单部署但尚未落 dts_cluster_id → 不创销毁单。"""
        mock_filter.return_value.values_list.return_value = []
        ticket = self._ticket(
            {
                "deploy": _minimal_deploy(),
                "destroy_after_migrate": True,
            }
        )
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsInfo.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_deploy_creates_destroy_from_dts_info(self, mock_create, mock_filter):
        """本单部署成功后从 MysqlDtsInfo 取 ID 串联销毁单。"""
        mock_filter.return_value.values_list.return_value = [13]
        mock_create.return_value = SimpleNamespace(id=99004)
        ticket = self._ticket(
            {
                "deploy": _minimal_deploy(),
                "destroy_after_migrate": True,
                "recycle_hosts": False,
            }
        )
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_called_once()
        self.assertEqual(mock_create.call_args.kwargs["details"]["dts_cluster_id"], 13)
        self.assertFalse(mock_create.call_args.kwargs["details"]["recycle_hosts"])
        ticket.add_related_ticket.assert_called_once()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsInfo.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_deploy_lookup_exception_aborts_destroy(self, mock_create, mock_filter):
        """P1-5：查 MysqlDtsInfo 失败不得吞异常后漏销毁，应中止本次创建。"""
        mock_filter.side_effect = RuntimeError("db down")
        ticket = self._ticket(
            {
                "deploy": _minimal_deploy(),
                "destroy_after_migrate": True,
            }
        )
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_not_called()
        ticket.add_related_ticket.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsInfo.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_mixed_reuse_and_deploy_lookup_exception_aborts_all(self, mock_create, mock_filter):
        """复用行已有 ID、deploy 行查库失败：整单中止，避免只销毁部分集群。"""
        mock_filter.side_effect = RuntimeError("db down")
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": True,
                "recycle_hosts": True,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 9}),
                    _minimal_layered_details(
                        dts_resource={"deploy": _minimal_deploy()},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {"cluster_id": 101},
                                "target": {"cluster_id": 201},
                            },
                        },
                    ),
                ],
            },
        )
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_not_called()
        ticket.add_related_ticket.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_ha_builder_also_creates_destroy(self, mock_create):
        """两个 ParamBuilder 均委托 helper；HA→Cluster 成功路径同样串联。"""
        destroy = SimpleNamespace(id=99003)
        mock_create.return_value = destroy
        ticket = self._ticket(
            {
                "dts_cluster_id": 11,
                "destroy_after_migrate": True,
                "recycle_hosts": True,
            }
        )
        ticket.ticket_type = TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_called_once()
        self.assertEqual(mock_create.call_args.kwargs["details"]["dts_cluster_id"], 11)
        ticket.add_related_ticket.assert_called_once_with(destroy, done=True)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_infos_two_rows_create_one_destroy(self, mock_create):
        mock_create.return_value = SimpleNamespace(id=99010)
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": True,
                "recycle_hosts": True,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 9}),
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 10},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {"cluster_id": 101},
                                "target": {"cluster_id": 201},
                            },
                        },
                    ),
                ],
            },
        )
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_called_once()
        details = mock_create.call_args.kwargs["details"]
        self.assertEqual(details["dts_cluster_ids"], [9, 10])
        self.assertNotIn("dts_cluster_id", details)
        ticket.add_related_ticket.assert_called_once()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_infos_top_level_destroy_false_skips(self, mock_create):
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": False,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 9}),
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 10}),
                ],
            },
        )
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_not_called()
        ticket.add_related_ticket.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_infos_top_level_recycle_false_inherited(self, mock_create):
        mock_create.return_value = SimpleNamespace(id=99014)
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": True,
                "recycle_hosts": False,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 9}),
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 10}),
                ],
            },
        )
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        self.assertFalse(mock_create.call_args.kwargs["details"]["recycle_hosts"])

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_infos_one_row_still_uses_single_cluster_id(self, mock_create):
        mock_create.return_value = SimpleNamespace(id=99011)
        ticket = self._ticket(
            {
                "dts_cluster_id": 9,
                "destroy_after_migrate": True,
                "recycle_hosts": True,
            }
        )
        ticket.details = {
            "destroy_after_migrate": True,
            "recycle_hosts": True,
            "infos": [_minimal_layered_details(dts_resource={"dts_cluster_id": 9})],
        }
        _maybe_create_destroy_after_migrate(ticket)
        details = mock_create.call_args.kwargs["details"]
        self.assertEqual(details["dts_cluster_id"], 9)
        self.assertNotIn("dts_cluster_ids", details)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.MysqlDtsInfo.objects.filter")
    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_infos_mixed_reuse_and_deploy_collects_all_ids(self, mock_create, mock_filter):
        mock_filter.return_value.values_list.return_value = [13]
        mock_create.return_value = SimpleNamespace(id=99012)
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": True,
                "recycle_hosts": True,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 9}),
                    _minimal_layered_details(
                        dts_resource={"deploy": _minimal_deploy()},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {"cluster_id": 101},
                                "target": {"cluster_id": 201},
                            },
                        },
                    ),
                ],
            },
        )
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        details = mock_create.call_args.kwargs["details"]
        self.assertEqual(details["dts_cluster_ids"], [9, 13])

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_ha_infos_two_rows_create_one_destroy(self, mock_create):
        destroy = SimpleNamespace(id=99013)
        mock_create.return_value = destroy
        ticket = SimpleNamespace(
            id=18801,
            creator="tester",
            bk_biz_id=1,
            details={
                "destroy_after_migrate": True,
                "recycle_hosts": True,
                "infos": [
                    _minimal_layered_details(dts_resource={"dts_cluster_id": 11}),
                    _minimal_layered_details(
                        dts_resource={"dts_cluster_id": 12},
                        migrate={
                            "topology": MigrateTopology.ONE_TO_ONE.value,
                            "one_to_one": {
                                "source": {"cluster_id": 101},
                                "target": {"cluster_id": 201},
                            },
                        },
                    ),
                ],
            },
            ticket_type=TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value,
        )
        ticket.current_flow = MagicMock(return_value=SimpleNamespace(status=TicketFlowStatus.SUCCEEDED))
        ticket.add_related_ticket = MagicMock()
        _maybe_create_destroy_after_migrate(ticket)
        mock_create.assert_called_once()
        self.assertEqual(mock_create.call_args.kwargs["details"]["dts_cluster_ids"], [11, 12])
        ticket.add_related_ticket.assert_called_once_with(destroy, done=True)

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.create_ticket")
    def test_create_exception_does_not_raise(self, mock_create):
        """串联失败只记日志，不抛出影响迁移成功态。"""
        mock_create.side_effect = RuntimeError("boom")
        ticket = self._ticket(
            {
                "dts_cluster_id": 9,
                "destroy_after_migrate": True,
            }
        )
        # 不应抛出
        _maybe_create_destroy_after_migrate(ticket)
        ticket.add_related_ticket.assert_not_called()


class RelatedDestroyTicketIdsTest(SimpleTestCase):
    """关联销毁单 ID 必须读 Ticket.flows（related_name），不能用默认 flow_set。"""

    def test_related_destroy_ids_reads_flows_related_name(self):
        checksum_flow = SimpleNamespace(flow_type=FlowType.DELIVERY.value, details={"related_ticket": 1268})
        destroy_flow = SimpleNamespace(flow_type=FlowType.DELIVERY.value, details={"related_ticket": 1270})
        inner_flow = SimpleNamespace(flow_type=FlowType.INNER_FLOW.value, details={})
        flows = MagicMock()
        flows.filter.return_value = [checksum_flow, destroy_flow, inner_flow]
        ticket = SimpleNamespace(flows=flows)

        self.assertEqual(_related_destroy_ticket_ids(ticket), [1268, 1270])
        flows.filter.assert_called_once_with(flow_type=FlowType.DELIVERY.value)

    def test_related_destroy_ids_empty_without_flows_attr(self):
        # 旧代码误用 flow_set，Ticket 上不存在该属性时应返回空而不是抛错
        ticket = SimpleNamespace()
        self.assertEqual(_related_destroy_ticket_ids(ticket), [])

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets.Ticket.objects.filter")
    def test_has_related_destroy_matches_cluster_ids(self, mock_filter):
        flows = MagicMock()
        flows.filter.return_value = [
            SimpleNamespace(flow_type=FlowType.DELIVERY.value, details={"related_ticket": 1270})
        ]
        ticket = SimpleNamespace(flows=flows)
        mock_filter.return_value = [
            SimpleNamespace(details={"dts_cluster_id": 45}, ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY)
        ]
        self.assertTrue(_has_related_destroy_for_clusters(ticket, [45]))


class MysqlDtsMigrateSucceededDestroyTriggerTest(SimpleTestCase):
    """迁移单据 SUCCEEDED 才异步挂销毁；失败不挂。"""

    def _manager(self, ticket_type):
        from backend.ticket.flow_manager.manager import TicketFlowManager

        ticket = SimpleNamespace(id=18801, ticket_type=ticket_type, details={}, config={})
        manager = TicketFlowManager.__new__(TicketFlowManager)
        manager.ticket = ticket
        return manager, ticket

    @patch("backend.ticket.flow_manager.manager.create_dts_destroy_after_migrate.apply_async")
    @patch("backend.ticket.flow_manager.manager.create_recycle_ticket.apply_async")
    @patch("backend.ticket.flow_manager.manager.notify.send_msg.apply_async")
    @patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async")
    def test_succeeded_triggers_destroy_task(self, _mock_audit, _mock_notify, mock_recycle, mock_destroy):
        manager, ticket = self._manager(TicketType.MYSQL_DTS_DATA_MIGRATE.value)
        manager.ticket_status_trigger(TicketStatus.RUNNING, TicketStatus.SUCCEEDED)
        mock_destroy.assert_called_once_with(args=(ticket.id,))
        mock_recycle.assert_not_called()

    @patch("backend.ticket.flow_manager.manager.create_dts_destroy_after_migrate.apply_async")
    @patch("backend.ticket.flow_manager.manager.notify.send_msg.apply_async")
    @patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async")
    def test_rename_succeeded_triggers_destroy_task(self, _mock_audit, _mock_notify, mock_destroy):
        manager, ticket = self._manager(TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value)
        manager.ticket_status_trigger(TicketStatus.RUNNING, TicketStatus.SUCCEEDED)
        mock_destroy.assert_called_once_with(args=(ticket.id,))

    @patch("backend.ticket.flow_manager.manager.create_dts_destroy_after_migrate.apply_async")
    @patch("backend.ticket.flow_manager.manager.notify.send_msg.apply_async")
    @patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async")
    def test_failed_does_not_trigger_destroy_task(self, _mock_audit, _mock_notify, mock_destroy):
        manager, _ticket = self._manager(TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value)
        manager.ticket_status_trigger(TicketStatus.RUNNING, TicketStatus.FAILED)
        mock_destroy.assert_not_called()

    @patch("backend.ticket.builders.mysql.dts.mysql_dts_tickets._maybe_create_destroy_after_migrate")
    @patch("backend.ticket.tasks.ticket_tasks.Ticket.objects.get")
    def test_destroy_task_delegates_to_helper(self, mock_get, mock_helper):
        from backend.ticket.tasks.ticket_tasks import create_dts_destroy_after_migrate

        ticket = object()
        mock_get.return_value = ticket
        create_dts_destroy_after_migrate.run(18801)
        mock_helper.assert_called_once_with(ticket)


class MysqlDtsMigrateTerminateRecycleTest(SimpleTestCase):
    """三种迁移单终止后建已申领主机退回单。标记打在各自登记上。"""

    def test_three_migrate_types_are_apply_tickets(self):
        apply_types = (
            TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value,
        )
        for ticket_type in apply_types:
            self.assertIn(ticket_type, BuilderFactory.apply_ticket_type)
        self.assertNotIn(TicketType.MYSQL_DTS_CLUSTER_DESTROY.value, BuilderFactory.apply_ticket_type)
        self.assertNotIn(TicketType.MYSQL_DTS_CLUSTER_REINSTALL.value, BuilderFactory.apply_ticket_type)
        self.assertNotIn(TicketType.MYSQL_DTS_CHECKSUM.value, BuilderFactory.apply_ticket_type)

    @patch("backend.ticket.flow_manager.manager.create_dts_destroy_after_migrate.apply_async")
    @patch("backend.ticket.flow_manager.manager.create_recycle_ticket.apply_async")
    @patch("backend.ticket.flow_manager.manager.notify.send_msg.apply_async")
    @patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async")
    def test_terminated_enqueues_recycle_apply_host(self, _mock_audit, _mock_notify, mock_recycle, mock_destroy):
        from backend.ticket.flow_manager.manager import TicketFlowManager

        for ticket_type in (
            TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value,
        ):
            mock_recycle.reset_mock()
            mock_destroy.reset_mock()
            ticket = SimpleNamespace(id=18811, ticket_type=ticket_type, details={}, config={})
            manager = TicketFlowManager.__new__(TicketFlowManager)
            manager.ticket = ticket
            manager.ticket_status_trigger(TicketStatus.RUNNING, TicketStatus.TERMINATED)
            mock_recycle.assert_called_once_with(args=(ticket.id, [], TicketType.RECYCLE_APPLY_HOST))
            mock_destroy.assert_not_called()


class MysqlDtsClusterDestroyRecycleSuccessHookTest(SimpleTestCase):
    """DESTROY 成功钩子：非空 recycle_hosts 触发 create_recycle_ticket；空列表 early-return。"""

    @patch("backend.ticket.flow_manager.manager.create_recycle_ticket.apply_async")
    @patch("backend.ticket.flow_manager.manager.notify.send_msg.apply_async")
    @patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async")
    def test_succeeded_with_hosts_calls_create_recycle_ticket(self, _mock_audit, _mock_notify, mock_apply_async):
        from backend.ticket.flow_manager.manager import TicketFlowManager

        hosts = [{"bk_host_id": 1002, "ip": "127.0.0.2"}, {"bk_host_id": 1003, "ip": "127.0.0.3"}]
        ticket = SimpleNamespace(
            id=18801,
            ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY.value,
            details={"dts_cluster_id": 9, "recycle_hosts": hosts},
            config={},
        )
        self.assertIn(ticket.ticket_type, BuilderFactory.recycle_ticket_type)

        manager = TicketFlowManager.__new__(TicketFlowManager)
        manager.ticket = ticket
        manager.ticket_status_trigger(TicketStatus.RUNNING, TicketStatus.SUCCEEDED)

        mock_apply_async.assert_called_once_with(args=(ticket.id, hosts, TicketType.RECYCLE_OLD_HOST))

    @patch("backend.ticket.models.ticket.Ticket.create_ticket")
    def test_create_recycle_ticket_skips_when_hosts_empty(self, mock_create_ticket):
        """空列表走 create_recycle_ticket 内部 early-return，不创建关联单。"""
        from backend.ticket.models.ticket import Ticket

        parent = SimpleNamespace(
            id=18801,
            details={},
            ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY.value,
            group="mysql",
            bk_biz_id=1,
            creator="tester",
        )
        with patch.object(Ticket.objects, "get", return_value=parent):
            Ticket.create_recycle_ticket(18801, [], TicketType.RECYCLE_OLD_HOST)

        mock_create_ticket.assert_not_called()

    @patch("backend.ticket.models.ticket.Ticket.create_ticket")
    def test_create_recycle_ticket_forwards_path_by_host(self, mock_create_ticket):
        from backend.ticket.models.ticket import Ticket

        hosts = [{"bk_host_id": 1002, "ip": "127.0.0.2"}]
        parent = SimpleNamespace(
            id=18801,
            details={
                "cluster_type": ClusterType.MySQLDTS.value,
                "dts_deploy_path": "/data/dts/a",
                "dts_deploy_path_by_host": {"1002": "/data/dts/a", "1004": "/data/dts/b"},
            },
            ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY.value,
            group="mysql",
            bk_biz_id=1,
            creator="tester",
        )
        parent.add_related_ticket = MagicMock()
        mock_create_ticket.return_value = SimpleNamespace(id=99099)
        with patch.object(Ticket, "objects") as mock_objects, patch(
            "backend.db_meta.models.Machine.objects"
        ) as mock_machine_objects, patch(
            "backend.ticket.models.ticket.DBAdministrator.get_dba_for_db_type",
            return_value=([], [], []),
        ):
            mock_objects.get.return_value = parent
            mock_machine_objects.filter.return_value.exists.return_value = False
            Ticket.create_recycle_ticket(18801, hosts, TicketType.RECYCLE_OLD_HOST)

        details = mock_create_ticket.call_args.kwargs["details"]
        self.assertEqual(details["dts_deploy_path"], "/data/dts/a")
        self.assertEqual(
            details["dts_deploy_path_by_host"],
            {"1002": "/data/dts/a", "1004": "/data/dts/b"},
        )
        parent.add_related_ticket.assert_called_once()

    @patch("backend.ticket.flow_manager.manager.create_recycle_ticket.apply_async")
    @patch("backend.ticket.flow_manager.manager.notify.send_msg.apply_async")
    @patch("backend.ticket.flow_manager.manager.add_ticket_audit_event.apply_async")
    def test_succeeded_with_empty_hosts_still_dispatches_task(self, _mock_audit, _mock_notify, mock_apply_async):
        """manager 仍会 apply_async；空列表由 create_recycle_ticket 内部跳过关联单。"""
        from backend.ticket.flow_manager.manager import TicketFlowManager

        ticket = SimpleNamespace(
            id=18802,
            ticket_type=TicketType.MYSQL_DTS_CLUSTER_DESTROY.value,
            details={"dts_cluster_id": 9, "recycle_hosts": []},
            config={},
        )
        manager = TicketFlowManager.__new__(TicketFlowManager)
        manager.ticket = ticket
        manager.ticket_status_trigger(TicketStatus.RUNNING, TicketStatus.SUCCEEDED)

        mock_apply_async.assert_called_once_with(args=(ticket.id, [], TicketType.RECYCLE_OLD_HOST))


class MysqlDtsExclusiveTicketMapTest(SimpleTestCase):
    """DTS 迁移单据与数据校验定时任务在互斥表中应可并行（Y）。"""

    @staticmethod
    def _exclusive_bool_map():
        """与 ClusterOperateRecordManager.get_exclusive_ticket_map 相同的 Excel→互斥布尔映射。"""
        path = os.path.join(settings.BASE_DIR, EXCLUSIVE_TICKET_EXCEL_PATH)
        exclusive_matrix = ExcelHandler.paser_matrix(path)
        label_value_map = {TicketType.get_choice_label(v): v for v in TicketType.get_values()}
        exclusive_map = {}
        for row_label, inner_dict in exclusive_matrix.items():
            row_key = label_value_map[row_label]
            exclusive_map.setdefault(row_key, {})
            for col_label, value in inner_dict.items():
                col_key = label_value_map[col_label]
                exclusive_map[row_key][col_key] = value == "N"
        return exclusive_map

    def test_dts_migrate_not_exclusive_with_mysql_checksum_cron(self):
        exclusive_map = self._exclusive_bool_map()
        # MYSQL_DTS_DATA_MIGRATE_HETERO 互斥关系由 exclusive_ticket.xlsx 补齐后再加回
        migrate_types = [
            TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value,
        ]
        checksum = TicketType.MYSQL_CHECKSUM_CRON.value
        for migrate in migrate_types:
            self.assertFalse(
                exclusive_map[checksum].get(migrate, True),
                msg=f"{checksum} should not be exclusive with active {migrate}",
            )
            self.assertFalse(
                exclusive_map[migrate].get(checksum, True),
                msg=f"{migrate} should not be exclusive with active {checksum}",
            )

    @skip("exclusive_ticket.xlsx 待补齐 MYSQL_DTS_DATA_MIGRATE_HETERO / 库改名迁移 与 TenDB Cluster 校验定时任务的并行关系")
    def test_ha_to_cluster_migrate_not_exclusive_with_tendbcluster_checksum_cron(self):
        exclusive_map = self._exclusive_bool_map()
        checksum = TicketType.TENDBCLUSTER_CHECKSUM_CRON.value
        for migrate in (
            TicketType.MYSQL_DTS_DATA_MIGRATE_HETERO.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value,
        ):
            self.assertFalse(exclusive_map[checksum].get(migrate, True))
            self.assertFalse(exclusive_map[migrate].get(checksum, True))

    def test_dts_migrate_types_exclusive_with_each_other(self):
        exclusive_map = self._exclusive_bool_map()
        types = [
            TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value,
        ]
        for a in types:
            for b in types:
                self.assertTrue(exclusive_map[a].get(b, True), msg=f"{a} should be exclusive with {b}")

    def test_dts_checksum_not_exclusive_with_dts_migrate(self):
        """附属 MYSQL_DTS_CHECKSUM 应可与迁移父单并行（Y）。"""
        exclusive_map = self._exclusive_bool_map()
        checksum = TicketType.MYSQL_DTS_CHECKSUM.value
        migrate_types = [
            TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            TicketType.MYSQL_DTS_DATA_MIGRATE_RENAME.value,
        ]
        for migrate in migrate_types:
            self.assertFalse(
                exclusive_map[checksum].get(migrate, True),
                msg=f"{checksum} should not be exclusive with active {migrate}",
            )
            self.assertFalse(
                exclusive_map[migrate].get(checksum, True),
                msg=f"{migrate} should not be exclusive with active {checksum}",
            )


class MysqlDtsClusterReinstallSerializerTest(SimpleTestCase):
    """REINSTALL 单据序列化测试。"""

    def test_dts_cluster_id_required(self):
        slz = MysqlDtsClusterReinstallDetailSerializer(data={})
        self.assertFalse(slz.is_valid())
        self.assertIn("dts_cluster_id", slz.errors)

    def test_minimal_input_valid(self):
        slz = MysqlDtsClusterReinstallDetailSerializer(data={"dts_cluster_id": 99})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["dts_cluster_id"], 99)
        self.assertFalse(slz.validated_data["force_reinstall"])
        self.assertIsNone(slz.validated_data.get("dts_pkg_id"))

    def test_force_reinstall_true(self):
        slz = MysqlDtsClusterReinstallDetailSerializer(data={"dts_cluster_id": 99, "force_reinstall": True})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertTrue(slz.validated_data["force_reinstall"])

    def test_dts_pkg_id_optional(self):
        slz = MysqlDtsClusterReinstallDetailSerializer(data={"dts_cluster_id": 99, "dts_pkg_id": 123})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["dts_pkg_id"], 123)

    def test_dts_pkg_id_allows_null(self):
        slz = MysqlDtsClusterReinstallDetailSerializer(data={"dts_cluster_id": 99, "dts_pkg_id": None})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertIsNone(slz.validated_data["dts_pkg_id"])


class MysqlDtsClusterReinstallBuilderTest(SimpleTestCase):
    """REINSTALL Builder 测试。"""

    def test_builder_registered(self):
        self.assertIn(TicketType.MYSQL_DTS_CLUSTER_REINSTALL, BuilderFactory.registry)

    def test_builder_serializer_wired(self):
        self.assertEqual(
            MysqlDtsClusterReinstallFlowBuilder.serializer,
            MysqlDtsClusterReinstallDetailSerializer,
        )

    def test_builder_inner_flow_wired(self):
        self.assertEqual(
            MysqlDtsClusterReinstallFlowBuilder.inner_flow_builder,
            MysqlDtsClusterReinstallFlowParamBuilder,
        )

    def test_flow_param_builder_controller(self):
        from backend.flow.engine.controller.mysql import MySQLController

        self.assertEqual(
            MysqlDtsClusterReinstallFlowParamBuilder.controller,
            MySQLController.mysql_dts_cluster_reinstall_scene,
        )


class MySQLDtsChecksumFlowBuilderTest(SimpleTestCase):
    def test_auto_spawned_checksum_skips_itsm(self):
        from backend.ticket.builders.mysql.mysql_checksum import MySQLChecksumFlowBuilder
        from backend.ticket.builders.mysql.mysql_dts_checksum import MySQLDtsChecksumFlowBuilder

        ticket = MagicMock()
        ticket.details = {"need_manual_confirm": False, "dts_mode": True}
        dts_builder = MySQLDtsChecksumFlowBuilder(ticket)
        base_builder = MySQLChecksumFlowBuilder(ticket)

        self.assertFalse(dts_builder.need_itsm)
        self.assertTrue(base_builder.need_itsm)
        self.assertTrue(dts_builder.need_timer)


def _structure_error_text(exc) -> str:
    return str(exc.errors)


class MysqlDtsMigrateStructurePrecheckTest(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.engines = {"c100.db": "innodb", "c200.db": "innodb"}
        self.source_collations = [("utf8mb4", "utf8mb4_general_ci", "db_a.tb_a")]
        self.target_collations = [("utf8mb4", "utf8mb4_general_ci")]
        self.non_table_objects = []
        prefix = "backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator"
        patchers = [
            patch(
                "backend.ticket.builders.mysql.dts.mysql_dts_tickets.Cluster.objects.filter",
                side_effect=_grant_cluster_filter_side_effect,
            ),
            patch(
                "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_database_with_pattern",
                return_value=["db_a"],
            ),
            patch(
                "backend.ticket.builders.mysql.dts.mysql_dts_tickets.RemoteServiceHandler.show_table_with_pattern",
                return_value=["tb_a"],
            ),
            patch(prefix + ".Cluster.objects.filter", side_effect=self._clusters),
            patch(prefix + ".query_source_charset_collations", side_effect=self._source_collations),
            patch(prefix + ".query_target_collations", side_effect=self._target_collations),
            patch(prefix + ".query_non_table_objects", side_effect=self._non_table),
            patch(prefix + ".get_cluster_config", side_effect=self._config),
            patch(prefix + ".DRSApi.rpc_mysql_replica_compat", side_effect=_healthy_replica_rpc),
        ]
        for patcher in patchers:
            self.addCleanup(patcher.stop)
            patcher.start()

    def _clusters(self, *args, **kwargs):
        ids = list(kwargs.get("id__in") or [])
        return [
            SimpleNamespace(
                id=cluster_id,
                bk_cloud_id=0,
                bk_biz_id=1,
                immute_domain="c{}.db".format(cluster_id),
                major_version="MySQL-5.7",
                db_module_id=1,
                cluster_type=ClusterType.TenDBHA.value,
                storageinstance_set=_LooseStorageQS(),
            )
            for cluster_id in ids
        ]

    def _config(self, domain_name, db_version, module_id, namespace, bk_biz_id):
        return {"mysqld": {"default_storage_engine": self.engines[domain_name]}}

    def _source_collations(self, cluster_id, sync_scope, bk_biz_id):
        return list(self.source_collations)

    def _target_collations(self, cluster_id, bk_biz_id):
        return list(self.target_collations)

    def _non_table(self, cluster_id, sync_scope, bk_biz_id):
        return list(self.non_table_objects)

    def _serializer(self, details):
        return MysqlToMysqlMigrateDetailSerializer(
            data=details,
            context={"ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE, "bk_biz_id": 1},
        )

    def _raise_text(self, details) -> str:
        slz = self._serializer(details)
        with self.assertRaises(TicketParamsVerifyException) as ctx:
            slz.is_valid()
        for item in ctx.exception.errors:
            self.assertEqual(item["field"], "cluster_id")
            self.assertIn("errors", item)
            self.assertNotIn("non_field_errors", item)
        return _structure_error_text(ctx.exception)

    def test_missing_source_collation_rejected(self):
        self.source_collations = [("utf8mb4", "utf8mb4_0900_ai_ci", "db_a.tb_a")]
        self.target_collations = [("utf8mb4", "utf8mb4_general_ci")]
        text = self._raise_text(_minimal_layered_details())
        self.assertIn("utf8mb4_0900_ai_ci", text)
        self.assertIn("db_a.tb_a", text)

    def test_collation_present_on_target_passes(self):
        self.source_collations = [("utf8mb4", "utf8mb4_0900_ai_ci", "db_a.tb_a")]
        self.target_collations = [("utf8mb4", "utf8mb4_0900_ai_ci")]
        slz = self._serializer(_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_engine_case_difference_passes(self):
        self.engines = {"c100.db": "InnoDB", "c200.db": "innodb"}
        slz = self._serializer(_minimal_layered_details())
        self.assertTrue(slz.is_valid(), slz.errors)

    def test_engine_mismatch_rejected(self):
        self.engines = {"c100.db": "innodb", "c200.db": "rocksdb"}
        text = self._raise_text(_minimal_layered_details())
        self.assertIn("innodb", text)
        self.assertIn("rocksdb", text)
        self.assertIn("100", text)
        self.assertIn("200", text)

    def test_non_table_objects_rejected(self):
        self.non_table_objects = [("PROCEDURE", "db_a.sp_demo"), ("FUNCTION", "db_a.fn_demo")]
        text = self._raise_text(_minimal_layered_details())
        self.assertIn("存储过程", text)
        self.assertIn("函数", text)
        self.assertIn("db_a.sp_demo", text)
        self.assertIn("db_a.fn_demo", text)
        self.assertIn("check_non_table_object", text)

    def test_check_non_table_object_false_keeps_charset_and_engine(self):
        self.non_table_objects = [("PROCEDURE", "db_a.sp_demo"), ("FUNCTION", "db_a.fn_demo")]
        self.source_collations = [("utf8mb4", "utf8mb4_0900_ai_ci", "db_a.tb_a")]
        self.target_collations = [("utf8mb4", "utf8mb4_general_ci")]
        self.engines = {"c100.db": "innodb", "c200.db": "rocksdb"}
        details = _minimal_layered_details()
        details["check_non_table_object"] = False
        text = self._raise_text(details)
        self.assertIn("utf8mb4_0900_ai_ci", text)
        self.assertIn("db_a.tb_a", text)
        self.assertIn("innodb", text)
        self.assertIn("rocksdb", text)
        self.assertNotIn("存储过程", text)
        self.assertNotIn("db_a.sp_demo", text)

    def test_three_builders_use_scene_validator(self):
        from backend.flow.engine.bamboo.scene.mysql.validate.mysql_dts_migrate_validator import (
            MysqlDtsMigrateFlowValidator,
        )
        from backend.flow.engine.controller.mysql import MySQLController

        scenes = (
            MySQLController.mysql_to_mysql_migrate_scene,
            MySQLController.mysql_ha_to_cluster_migrate_scene,
            MySQLController.mysql_rename_migrate_scene,
        )
        builders = (
            MysqlToMysqlMigrateFlowBuilder,
            MysqlHaToClusterMigrateFlowBuilder,
            MysqlRenameMigrateFlowBuilder,
        )
        for scene, builder in zip(scenes, builders):
            self.assertIs(scene.validator, MysqlDtsMigrateFlowValidator)
            self.assertIs(builder.validator, scene.validator)

    def test_collation_compatible_loose_skips_validator_charset_check(self):
        self.source_collations = [("utf8mb4", "utf8mb4_0900_ai_ci", "db_a.tb_a")]
        self.target_collations = [("utf8mb4", "utf8mb4_general_ci")]
        details = _minimal_layered_details(task={"collation_compatible": "loose"})
        slz = MysqlToMysqlMigrateDetailSerializer(
            data=details,
            context={"bk_biz_id": 1, "ticket_type": TicketType.MYSQL_DTS_DATA_MIGRATE.value},
        )
        self.assertTrue(slz.is_valid(), slz.errors)


class CollationCompatibleTicketTest(SimpleTestCase):
    def test_task_spec_serializer_default_and_validation(self):
        from backend.ticket.builders.mysql.dts.mysql_dts_tickets import TaskSpecSerializer

        slz = TaskSpecSerializer(data={})
        self.assertTrue(slz.is_valid(), slz.errors)
        self.assertEqual(slz.validated_data["collation_compatible"], "strict")

        loose = TaskSpecSerializer(data={"collation_compatible": "loose"})
        self.assertTrue(loose.is_valid(), loose.errors)
        self.assertEqual(loose.validated_data["collation_compatible"], "loose")

        bad = TaskSpecSerializer(data={"collation_compatible": "invalid"})
        self.assertFalse(bad.is_valid())
        self.assertIn("collation_compatible", bad.errors)

    def test_infos_inherits_top_task_and_row_overrides(self):
        from backend.flow.utils.mysql.dts.migrate_plan import build_migrate_plans

        row_base = {
            "dts_resource": {"dts_cluster_id": 9},
            "migrate": {
                "topology": "one_to_one",
                "one_to_one": {
                    "source": {"cluster_id": 100, "sync_scope": {"db_patterns": ["db_a"], "table_patterns": ["*"]}},
                    "target": {"cluster_id": 200},
                },
            },
        }
        details = {
            "task": {"collation_compatible": "loose", "on_duplicate": "replace"},
            "infos": [
                dict(row_base),
                {**row_base, "task": {"collation_compatible": "strict"}},
            ],
        }
        plans = build_migrate_plans(details, require_task_name=False)
        self.assertEqual(plans[0].dts_task_config.collation_compatible, "loose")
        self.assertEqual(plans[0].dts_task_config.on_duplicate, "replace")
        self.assertEqual(plans[1].dts_task_config.collation_compatible, "strict")
        self.assertEqual(plans[1].dts_task_config.on_duplicate, "replace")

    def test_precheck_param_builder_forwards_top_and_row_task(self):
        ticket = SimpleNamespace(
            id=1,
            bk_biz_id=1,
            creator="tester",
            ticket_type=TicketType.MYSQL_DTS_DATA_MIGRATE.value,
            details={
                "task": {"collation_compatible": "loose"},
                "infos": [
                    {"migrate": {"topology": "one_to_one"}},
                    {"migrate": {"topology": "one_to_one"}, "task": {"collation_compatible": "strict"}},
                ],
            },
        )
        params = DtsMigratePrecheckFlowParamBuilder(ticket).get_params()["ticket_data"]
        self.assertEqual(params["uid"], ticket.id)
        self.assertEqual(params["ticket_type"], ticket.ticket_type)
        self.assertEqual(params["created_by"], ticket.creator)
        self.assertEqual(params["task"], {"collation_compatible": "loose"})
        self.assertNotIn("task", params["infos"][0])
        self.assertEqual(params["infos"][1]["task"], {"collation_compatible": "strict"})
