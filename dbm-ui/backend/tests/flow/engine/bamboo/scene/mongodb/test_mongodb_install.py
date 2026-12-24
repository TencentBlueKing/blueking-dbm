# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

import pytest
from django.utils.translation import gettext as _

from backend.flow.engine.bamboo.scene.mongodb.mongodb_install import (
    MongoDBInstallFlow,
    mongodb_needs_sessions_balance,
    resolve_deploy_cluster_tags,
)
from backend.flow.plugins.components.collections.common.bind_cluster_tags import BindClusterTagsComponent
from backend.flow.plugins.components.collections.mongodb.mongodb_apply_summary import (
    MongoReplicaSetApplySummaryComponent,
    MongoShardApplySummaryComponent,
)
from backend.flow.utils.mongodb.mongodb_script_template import mongodb_grant_sessions_chunk_role_js_script


def _init_flow(payload):
    with patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.calculate_cluster",
        return_value=payload,
    ), patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.ActKwargs") as mock_act_kwargs_cls:
        mock_kwargs = MagicMock()
        mock_kwargs.payload = payload
        mock_kwargs.get_add_relationship_to_meta_kwargs.return_value = {}
        mock_kwargs.get_add_shard_to_cluster_kwargs.return_value = {}
        mock_kwargs.get_default_user_kwargs.return_value = {}
        mock_kwargs.get_save_default_pwd_kwargs.return_value = {}
        mock_kwargs.get_mongodb_cluster_init_kwargs.return_value = {}
        mock_kwargs.get_add_domain_to_dns_kwargs.return_value = {}
        mock_act_kwargs_cls.return_value = mock_kwargs
        flow = MongoDBInstallFlow(root_id="root-1", data=payload)
        flow.prepare_job = MagicMock()
        flow.install_dbmon = MagicMock()
        return flow, mock_kwargs


def test_multi_replicaset_install_appends_summary_after_dbmon():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "sets": [
            {"set_id": "app-rs1", "port": 27001, "nodes": [{"domain": "m1.rs1.app.db"}]},
            {"set_id": "app-rs2", "port": 27002, "nodes": [{"domain": "m1.rs2.app.db"}]},
        ],
    }
    fake_builder = MagicMock()
    flow = _init_flow(payload)[0]

    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ):
        flow.multi_replicaset_install_flow()

    summary_calls = [
        call
        for call in fake_builder.add_act.call_args_list
        if call.kwargs.get("act_component_code") == MongoReplicaSetApplySummaryComponent.code
    ]
    assert len(summary_calls) == 1
    assert summary_calls[0].kwargs["kwargs"]["items"] == [
        {"bk_biz_id": 3, "domain_name": "m1.rs1.app.db", "region": "sz", "port": 27001},
        {"bk_biz_id": 3, "domain_name": "m1.rs2.app.db", "region": "sz", "port": 27002},
    ]
    flow.install_dbmon.assert_called_once()
    fake_builder.run_pipeline.assert_called_once()


def test_cluster_install_appends_summary_after_dbmon():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "5.0.14",
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = MagicMock()
    flow, mock_kwargs = _init_flow(payload)

    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.mongos_install",
        return_value=MagicMock(),
    ):
        flow.cluster_install_flow()

    summary_calls = [
        call
        for call in fake_builder.add_act.call_args_list
        if call.kwargs.get("act_component_code") == MongoShardApplySummaryComponent.code
    ]
    assert len(summary_calls) == 1
    assert summary_calls[0].kwargs["kwargs"]["items"] == [
        {
            "bk_biz_id": 3,
            "domain_name": "mongos.cluster.app.db",
            "region": "sz",
            "port": 27021,
        }
    ]
    flow.install_dbmon.assert_called_once()
    fake_builder.run_pipeline.assert_called_once()
    mock_kwargs.get_grant_sessions_chunk_role_kwargs.assert_not_called()
    mock_kwargs.get_balance_sessions_kwargs.assert_not_called()


def test_cluster_install_balances_sessions_for_mongodb_6():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "6.0.4",
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = MagicMock()
    flow, mock_kwargs = _init_flow(payload)

    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.mongos_install",
        return_value=MagicMock(),
    ):
        flow.cluster_install_flow()

    names = [call.kwargs.get("act_name") for call in fake_builder.add_act.call_args_list]
    init_name = _("MongoDB--cluster初始化设置")
    grant_name = _("MongoDB--授予config.system.sessions均衡权限")
    balance_name = _("MongoDB--均衡config.system.sessions")
    assert names.index(grant_name) == names.index(init_name) + 1
    assert names.index(balance_name) == names.index(grant_name) + 1
    mock_kwargs.get_grant_sessions_chunk_role_kwargs.assert_called_once_with()
    mock_kwargs.get_balance_sessions_kwargs.assert_called_once_with()


def test_cluster_install_skips_sessions_balance_before_mongodb_6():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "5.0.14",
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = MagicMock()
    flow, mock_kwargs = _init_flow(payload)

    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.mongos_install",
        return_value=MagicMock(),
    ):
        flow.cluster_install_flow()

    names = [call.kwargs.get("act_name") for call in fake_builder.add_act.call_args_list]
    assert _("MongoDB--授予config.system.sessions均衡权限") not in names
    assert _("MongoDB--均衡config.system.sessions") not in names
    mock_kwargs.get_grant_sessions_chunk_role_kwargs.assert_not_called()
    mock_kwargs.get_balance_sessions_kwargs.assert_not_called()


def test_sessions_balance_version_gate():
    assert mongodb_needs_sessions_balance("6.0.4")
    assert mongodb_needs_sessions_balance("6.0")
    assert mongodb_needs_sessions_balance("mongodb-7.0.28")
    assert mongodb_needs_sessions_balance("MongoDB-8.0.32")
    assert not mongodb_needs_sessions_balance("5.0.14")
    assert not mongodb_needs_sessions_balance("4.4.29")
    with pytest.raises(ValueError):
        mongodb_needs_sessions_balance("")
    with pytest.raises(ValueError):
        mongodb_needs_sessions_balance("not-a-version")


def test_cluster_install_rejects_invalid_db_version():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "not-a-version",
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = MagicMock()
    flow, _ = _init_flow(payload)

    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.mongos_install",
        return_value=MagicMock(),
    ), pytest.raises(
        ValueError
    ):
        flow.cluster_install_flow()

    fake_builder.run_pipeline.assert_not_called()


def _run_replicaset_flow(payload):
    fake_builder = MagicMock()
    flow = _init_flow(payload)[0]
    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ):
        flow.multi_replicaset_install_flow()
    return fake_builder


def _run_cluster_flow(payload):
    fake_builder = MagicMock()
    flow = _init_flow(payload)[0]
    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.mongos_install",
        return_value=MagicMock(),
    ):
        flow.cluster_install_flow()
    return fake_builder


def _act_codes(fake_builder):
    return [call.kwargs.get("act_component_code") for call in fake_builder.add_act.call_args_list]


def test_replicaset_install_binds_tags_serially_after_summary():
    """相同新标签串行绑定，并且排在摘要之后，避免并行 get_or_create 挡住 dbmon。"""
    payload = {
        "bk_biz_id": "3",
        "city": "sz",
        "sets": [
            {
                "set_id": "app-rs1",
                "port": 27001,
                "nodes": [{"domain": "m1.rs1.app.db"}],
                "tags": [{"env": "test"}],
            },
            {
                "set_id": "app-rs2",
                "port": 27002,
                "nodes": [{"domain": "m1.rs2.app.db"}],
                "tags": [{"env": "test"}],
            },
        ],
    }
    fake_builder = _run_replicaset_flow(payload)

    fake_builder.add_parallel_acts.assert_not_called()
    codes = _act_codes(fake_builder)
    summary_pos = codes.index(MongoReplicaSetApplySummaryComponent.code)
    bind_positions = [index for index, code in enumerate(codes) if code == BindClusterTagsComponent.code]
    assert bind_positions == [summary_pos + 1, summary_pos + 2]
    bind_calls = [
        call
        for call in fake_builder.add_act.call_args_list
        if call.kwargs.get("act_component_code") == BindClusterTagsComponent.code
    ]
    assert [call.kwargs["kwargs"]["cluster"]["immute_domain"] for call in bind_calls] == [
        "m1.rs1.app.db",
        "m1.rs2.app.db",
    ]
    assert bind_calls[0].kwargs["kwargs"]["cluster"]["bk_biz_id"] == 3
    assert bind_calls[0].kwargs["kwargs"]["cluster"]["tags"] == [{"env": "test"}]


def test_replicaset_install_skips_bind_without_tags():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "sets": [{"set_id": "app-rs1", "port": 27001, "nodes": [{"domain": "m1.rs1.app.db"}]}],
    }
    fake_builder = _run_replicaset_flow(payload)
    assert BindClusterTagsComponent.code not in _act_codes(fake_builder)


def test_replicaset_install_falls_back_to_ticket_tags():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "tags": [{"team": "db"}],
        "sets": [{"set_id": "app-rs1", "port": 27001, "nodes": [{"domain": "m1.rs1.app.db"}]}],
    }
    fake_builder = _run_replicaset_flow(payload)
    bind_calls = [
        call
        for call in fake_builder.add_act.call_args_list
        if call.kwargs.get("act_component_code") == BindClusterTagsComponent.code
    ]
    assert bind_calls[0].kwargs["kwargs"]["cluster"]["tags"] == [{"team": "db"}]


def test_cluster_install_binds_tags_after_dns_and_summary():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "5.0.14",
        "tags": [{"env": "prod"}, {"team": "db"}],
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = _run_cluster_flow(payload)
    names = [call.kwargs.get("act_name") for call in fake_builder.add_act.call_args_list]
    bind_name = _("绑定集群标签")
    summary_name = _("{}-写入集群信息摘要").format("mongos.cluster.app.db")
    assert names[-1] == bind_name
    assert names.index(bind_name) > names.index(_("MongoDB--添加domain到dns"))
    assert names.index(bind_name) > names.index(summary_name)
    bind_call = fake_builder.add_act.call_args_list[-1]
    assert bind_call.kwargs["act_component_code"] == BindClusterTagsComponent.code
    assert bind_call.kwargs["kwargs"]["cluster"] == {
        "bk_biz_id": 3,
        "immute_domain": "mongos.cluster.app.db",
        "tags": [{"env": "prod"}, {"team": "db"}],
    }


def test_cluster_install_skips_bind_without_tags():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "5.0.14",
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = _run_cluster_flow(payload)
    names = [call.kwargs.get("act_name") for call in fake_builder.add_act.call_args_list]
    assert _("绑定集群标签") not in names


@pytest.mark.parametrize(
    "tags",
    [
        {"env": "test"},
        [{"env": "test", "team": "db"}],
        ["env"],
        [{"": "x"}],
        [{"env": 1}],
        [{"env": "a"}, {"env": "b"}],
        [{"k" * 65: "v"}],
    ],
)
def test_resolve_deploy_cluster_tags_rejects_bad_shape(tags):
    with pytest.raises(ValueError):
        resolve_deploy_cluster_tags(tags)


def test_resolve_deploy_cluster_tags_accepts_empty_and_valid():
    assert resolve_deploy_cluster_tags(None) == []
    assert resolve_deploy_cluster_tags([]) == []
    assert resolve_deploy_cluster_tags([{"env": "test"}]) == [{"env": "test"}]


def test_replicaset_install_rejects_bad_tags_before_pipeline_runs():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "tags": [{"env": "test", "team": "db"}],
        "sets": [{"set_id": "app-rs1", "port": 27001, "nodes": [{"domain": "m1.rs1.app.db"}]}],
    }
    fake_builder = MagicMock()
    flow = _init_flow(payload)[0]
    with patch("backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder", return_value=fake_builder,), patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.replicaset_install",
        return_value=MagicMock(),
    ), pytest.raises(ValueError):
        flow.multi_replicaset_install_flow()
    fake_builder.run_pipeline.assert_not_called()


def test_cluster_install_rejects_bad_tags_before_pipeline_runs():
    payload = {
        "bk_biz_id": 3,
        "city": "sz",
        "db_version": "5.0.14",
        "tags": [{"": "bad"}],
        "shards": [{"set_id": "s1"}],
        "config": {"set_id": "conf"},
        "mongos": {"domain": "mongos.cluster.app.db", "port": 27021},
    }
    fake_builder = MagicMock()
    flow = _init_flow(payload)[0]
    with patch(
        "backend.flow.engine.bamboo.scene.mongodb.mongodb_install.Builder",
        return_value=fake_builder,
    ), pytest.raises(ValueError):
        flow.cluster_install_flow()
    fake_builder.run_pipeline.assert_not_called()


def test_grant_sessions_chunk_role_uses_commands_supported_by_legacy_mongo_shell():
    script = mongodb_grant_sessions_chunk_role_js_script("dba")

    assert "admin.createRole(" not in script
    assert "admin.grantRolesToUser(" not in script
    assert "createRole: roleName" in script
    assert "grantRolesToUser: username" in script
    assert script.count("admin.runCommand(") == 2


def test_mongodb_pkg_excludes_dbtools_by_default():
    from backend import env
    from backend.configuration.constants import DBType
    from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList

    fake_actuator = MagicMock(path="mongodb/actuator/mongo-dbactuator")
    fake_mongo = MagicMock(path="mongodb/7.0/mongodb-linux-x86_64-7.0.28.tgz")

    with patch.object(GetFileList, "__init__", return_value=None), patch(
        "backend.flow.utils.mongodb.version_utils.lookup_mongodb_package",
        return_value=fake_mongo,
    ) as mock_lookup, patch(
        "backend.flow.utils.mongodb.version_utils.get_mongodb_package_v2_release",
    ) as mock_v2:
        gfl = GetFileList(db_type=DBType.MongoDB)
        gfl.actuator_pkg = fake_actuator
        files = gfl.mongodb_pkg(db_version="mongodb-7.0.28")

    mock_lookup.assert_called_once_with("mongodb-7.0.28")
    mock_v2.assert_not_called()
    prefix = f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}"
    assert files == [
        f"{prefix}/mongodb/actuator/mongo-dbactuator",
        f"{prefix}/mongodb/7.0/mongodb-linux-x86_64-7.0.28.tgz",
    ]


def test_mongodb_pkg_includes_dbtools_when_requested():
    from backend import env
    from backend.configuration.constants import DBType
    from backend.flow.consts import MediumEnum
    from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList

    fake_actuator = MagicMock(path="mongodb/actuator/mongo-dbactuator")
    fake_mongo = MagicMock(path="mongodb/7.0/mongodb-linux-x86_64-7.0.28.tgz")
    fake_dbtools = MagicMock(path="mongodb/dbtools/mongotools.tar.gz")

    with patch.object(GetFileList, "__init__", return_value=None), patch(
        "backend.flow.utils.mongodb.version_utils.lookup_mongodb_package",
        return_value=fake_mongo,
    ) as mock_lookup, patch(
        "backend.flow.utils.mongodb.version_utils.get_mongodb_package_v2_release",
        return_value=fake_dbtools,
    ) as mock_v2:
        gfl = GetFileList(db_type=DBType.MongoDB)
        gfl.actuator_pkg = fake_actuator
        files = gfl.mongodb_pkg(db_version="mongodb-7.0.28", include_dbtools=True)

    mock_lookup.assert_called_once_with("mongodb-7.0.28")
    mock_v2.assert_called_once_with(MediumEnum.DBTools.value)
    prefix = f"{env.BKREPO_PROJECT}/{env.BKREPO_BUCKET}"
    assert files == [
        f"{prefix}/mongodb/actuator/mongo-dbactuator",
        f"{prefix}/mongodb/7.0/mongodb-linux-x86_64-7.0.28.tgz",
        f"{prefix}/mongodb/dbtools/mongotools.tar.gz",
    ]


def test_get_send_media_kwargs_all_includes_dbtools():
    from backend.flow.utils.mongodb.mongodb_dataclass import ActKwargs

    ak = ActKwargs()
    ak.file_path = "/data"
    ak.db_release_version = "mongodb-7.0.28"
    ak.payload = {"hosts": [{"ip": "1.1.1.1", "bk_cloud_id": 0}]}

    expected_files = [
        "proj/bucket/mongodb/actuator/mongo-dbactuator",
        "proj/bucket/mongodb/7.0/mongodb-linux-x86_64-7.0.28.tgz",
        "proj/bucket/mongodb/dbtools/mongotools.tar.gz",
    ]
    fake_gfl = MagicMock()
    fake_gfl.mongodb_pkg.return_value = expected_files

    with patch.object(ak, "ensure_flow_version_context"), patch(
        "backend.flow.utils.mongodb.mongodb_dataclass.GetFileList",
        return_value=fake_gfl,
    ):
        kwargs = ak.get_send_media_kwargs(media_type="all")

    fake_gfl.mongodb_pkg.assert_called_once_with(db_version="mongodb-7.0.28", include_dbtools=True)
    assert kwargs["file_list"] == expected_files
    assert kwargs["file_target_path"] == "/data/install"


def test_get_install_mongod_kwargs_includes_dbtools_pkg():
    from backend.flow.utils.mongodb.mongodb_dataclass import ActKwargs

    ak = ActKwargs()
    ak.file_path = "/data"
    ak.db_release_version = "mongodb-7.0.28"
    ak.payload = {"db_version": "7.0.28", "key_file": "cluster-key"}
    ak.replicaset_info = {
        "set_id": "rs1",
        "port": 27001,
        "cacheSizeGB": 2,
        "oplogSizeMB": 1024,
        "key_file": "rs-key",
    }
    fake_mongo = MagicMock(path="mongodb/7.0/mongodb-linux-x86_64-7.0.28.tgz", md5="1" * 32)
    fake_dbtools = MagicMock(path="mongodb/dbtools/mongotools.tar.gz", md5="2" * 32)

    def _fake_get_mongodb_conf():
        ak.db_conf = {"slowOpThresholdMs": 100}

    with patch("backend.flow.utils.mongodb.version_utils.lookup_mongodb_package", return_value=fake_mongo,), patch(
        "backend.flow.utils.mongodb.version_utils.get_mongodb_package_v2_release",
        return_value=fake_dbtools,
    ), patch.object(ak, "get_mongodb_conf", side_effect=_fake_get_mongodb_conf):
        kwargs = ak.get_install_mongod_kwargs(node={"ip": "127.0.0.1", "bk_cloud_id": 0}, cluster_role="")

    payload = kwargs["db_act_template"]["payload"]
    assert payload["mediapkg"] == {
        "pkg": "mongodb-linux-x86_64-7.0.28.tgz",
        "pkg_md5": "1" * 32,
    }
    assert payload["dbtools_pkg"] == {
        "pkg": "mongotools.tar.gz",
        "pkg_md5": "2" * 32,
    }


def test_mongo_clear_machine_script_cleans_mongo_80_thp(tmp_path):
    import subprocess

    from backend.flow.utils.clear_machine_script import mongo_clear_machine_script

    assert "has_mongo_80_thp" in mongo_clear_machine_script
    assert "mongo-80-thp\\.sh" in mongo_clear_machine_script
    assert "/etc/mongodb/mongo-80-thp.sh" in mongo_clear_machine_script
    assert "/etc/mongodb/thp.orig" in mongo_clear_machine_script
    assert "/etc/sysctl.d/99-mongodb80.conf" in mongo_clear_machine_script
    assert "vm.max_map_count" in mongo_clear_machine_script
    assert 'VM_MAX_MAP_COUNT_RESTORE=""' in mongo_clear_machine_script

    # 提取 THP 清理片段，用临时目录替换系统路径，实际用 bash 验证 8.0 与非 8.0 两种场景
    marker = "has_mongo_80_thp=0"
    snippet = mongo_clear_machine_script[mongo_clear_machine_script.index(marker) :]

    def _run_snippet(root):
        etc_dir = root / "etc"
        sys_thp = root / "sys_thp"
        fake_bin = root / "bin"
        sysctl_log = root / "sysctl.log"
        (etc_dir / "rc.d").mkdir(parents=True, exist_ok=True)
        (etc_dir / "sysctl.d").mkdir(parents=True, exist_ok=True)
        (sys_thp / "khugepaged").mkdir(parents=True, exist_ok=True)
        fake_bin.mkdir(parents=True, exist_ok=True)
        rc_real = etc_dir / "rc.d" / "rc.local"
        rc_link = etc_dir / "rc.local"
        rc_link.symlink_to(rc_real)
        (sys_thp / "enabled").write_text("always\n")
        (sys_thp / "defrag").write_text("defer+madvise\n")
        (sys_thp / "khugepaged" / "max_ptes_none").write_text("0\n")
        fake_sysctl = fake_bin / "sysctl"
        fake_sysctl.write_text(f'#!/bin/sh\necho "$@" >> "{sysctl_log}"\n')
        fake_sysctl.chmod(0o755)

        patched = (
            snippet.replace("/etc/mongodb", str(etc_dir / "mongodb"))
            .replace("/etc/rc.local", str(rc_link))
            .replace("/etc/rc.d/rc.local", str(rc_real))
            .replace("/etc/sysctl.d/99-mongodb80.conf", str(etc_dir / "sysctl.d" / "99-mongodb80.conf"))
            .replace("/sys/kernel/mm/transparent_hugepage", str(sys_thp))
            .replace('PATH="/usr/sbin:/sbin:$PATH"', f'PATH="{fake_bin}:$PATH"')
        )
        return etc_dir, sys_thp, rc_real, rc_link, patched, sysctl_log

    def _sysctl_log(sysctl_log):
        if not sysctl_log.exists():
            return ""
        return sysctl_log.read_text()

    # 1. 非 8.0 机器：无脚本/配置时不得修改 THP 和 rc.local
    etc_dir, sys_thp, rc_real, rc_link, patched, sysctl_log = _run_snippet(tmp_path / "non80")
    rc_real.write_text("#!/bin/bash\necho keep\nexit 0\n")
    subprocess.run(["bash", "-c", patched], check=True)
    assert (sys_thp / "enabled").read_text().strip() == "always"
    assert (sys_thp / "defrag").read_text().strip() == "defer+madvise"
    assert (sys_thp / "khugepaged" / "max_ptes_none").read_text().strip() == "0"
    assert rc_link.is_symlink()
    assert _sysctl_log(sysctl_log) == ""

    # 2. 8.0 机器：有脚本和 thp.orig 时，清理启动项、删除文件、按 thp.orig 恢复原值且保留 rc.local 软链
    etc_dir, sys_thp, rc_real, rc_link, patched, sysctl_log = _run_snippet(tmp_path / "is80")
    (etc_dir / "mongodb").mkdir(parents=True, exist_ok=True)
    (etc_dir / "mongodb" / "mongo-80-thp.sh").write_text("#!/bin/sh\n")
    (etc_dir / "mongodb" / "thp.orig").write_text(
        "THP_ENABLED=always\nTHP_DEFRAG=madvise\nTHP_MAX_PTES_NONE=511\n"
        "VM_OVERCOMMIT_MEMORY=0\nVM_MAX_MAP_COUNT=65530\nVM_MAX_MAP_COUNT=262144\n"
    )
    (etc_dir / "sysctl.d" / "99-mongodb80.conf").write_text("vm.overcommit_memory = 1\nvm.max_map_count = 262144\n")
    rc_real.write_text(
        "#!/bin/bash\necho keep\n/bin/sh /etc/mongodb/mongo-80-thp.sh >>/var/log/mongo-80-thp.log 2>&1 || true\nexit 0\n"
    )
    subprocess.run(["bash", "-c", patched], check=True)
    assert rc_link.is_symlink()
    assert "mongo-80-thp.sh" not in rc_real.read_text()
    assert "echo keep" in rc_real.read_text()
    assert not (etc_dir / "mongodb").exists()
    assert not (etc_dir / "sysctl.d" / "99-mongodb80.conf").exists()
    assert (sys_thp / "enabled").read_text().strip() == "always"
    assert (sys_thp / "defrag").read_text().strip() == "madvise"
    assert (sys_thp / "khugepaged" / "max_ptes_none").read_text().strip() == "511"
    sysctl_output = _sysctl_log(sysctl_log)
    assert "-w vm.overcommit_memory=0" in sysctl_output
    assert "-w vm.max_map_count=65530" in sysctl_output
    assert "-w vm.max_map_count=262144" not in sysctl_output

    # 3. 旧版 thp.orig 未记录 VM_MAX_MAP_COUNT 时，不得改写当前 max_map_count
    etc_dir, sys_thp, rc_real, rc_link, patched, sysctl_log = _run_snippet(tmp_path / "legacy80")
    (etc_dir / "mongodb").mkdir(parents=True, exist_ok=True)
    (etc_dir / "mongodb" / "mongo-80-thp.sh").write_text("#!/bin/sh\n")
    (etc_dir / "mongodb" / "thp.orig").write_text(
        "THP_ENABLED=always\nTHP_DEFRAG=madvise\nTHP_MAX_PTES_NONE=511\nVM_OVERCOMMIT_MEMORY=0"
    )
    (etc_dir / "sysctl.d" / "99-mongodb80.conf").write_text("vm.overcommit_memory = 1\n")
    rc_real.write_text("#!/bin/bash\nexit 0\n")
    subprocess.run(["bash", "-c", patched], check=True)
    sysctl_output = _sysctl_log(sysctl_log)
    assert "-w vm.overcommit_memory=0" in sysctl_output
    assert "vm.max_map_count" not in sysctl_output


def test_get_os_init_kwargs_passes_db_version():
    from backend.flow.utils.mongodb.mongodb_dataclass import ActKwargs

    def _build(db_release_version, payload_db_version):
        ak = ActKwargs()
        ak.file_path = "/data"
        ak.db_release_version = db_release_version
        ak.payload = {"hosts": [{"ip": "1.1.1.1", "bk_cloud_id": 0}]}
        if payload_db_version is not None:
            ak.payload["db_version"] = payload_db_version
        ak.os_conf = {"user": "mysql", "group": "mysql", "install_dir": "/data", "backup_dir": "/data"}
        with patch.object(ak, "get_mongodb_os_conf"), patch.object(ak, "get_password", return_value="pwd"):
            return ak.get_os_init_kwargs()["db_act_template"]["payload"]["dbVersion"]

    assert _build("mongodb-8.0.4", "8.0") == "mongodb-8.0.4"
    assert _build(None, "8.0.4") == "mongodb-8.0.4"
    assert _build(None, None) == ""


def test_migrate_get_os_init_info_passes_db_version():
    from backend.flow.utils.mongodb.mongodb_migrate_dataclass import MigrateActKwargs

    def _build(payload, source_cluster_info):
        ak = MigrateActKwargs.__new__(MigrateActKwargs)
        ak.bk_cloud_id = 0
        ak.hosts = [{"ip": "1.1.1.1", "bk_cloud_id": 0}]
        ak.payload = payload
        ak.source_cluster_info = source_cluster_info
        ak.os_conf = {
            "user": "mysql",
            "group": "mysql",
            "file_path": "/data",
            "install_dir": "/data",
            "backup_dir": "/data",
        }
        with patch(
            "backend.flow.utils.mongodb.mongodb_migrate_dataclass.MongoDBPassword.get_password_from_db",
            return_value={"password": "pwd"},
        ):
            return ak.get_os_init_info()["db_act_template"]["payload"]["dbVersion"]

    assert _build({"db_version": "mongodb-8.0.4"}, {"major_version": "mongodb-7.0"}) == "mongodb-8.0.4"
    assert _build({}, {"major_version": "mongodb-8.0"}) == "mongodb-8.0"
    assert _build({}, {}) == ""
