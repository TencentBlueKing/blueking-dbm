# -*- coding: utf-8 -*-
import importlib

from backend.components import DBPrivManagerApi
from backend.flow.consts import DBM_MYSQL_JOB_TMP_USER_PREFIX, DBActuatorActionEnum, DBActuatorTypeEnum
from backend.flow.utils.mysql.act_payload.mysql import semantic_dump_schema as mod
from backend.flow.utils.mysql.act_payload.mysql.semantic_dump_schema import SemanticDumpSchemaPayload
from backend.flow.utils.mysql.mysql_act_playload import MysqlActPayload


def _sample_inputs():
    ticket_data = {
        "bk_biz_id": 100,
        "charset": "utf8mb4",
        "job_root_id": "root-semantic-001",
    }
    cluster = {
        "port": 20000,
        "dump_all": False,
        "parse_need_dump_dbs": ["db1"],
        "parse_create_dbs": ["db2"],
        "execute_objects": [{"sql_files": ["1.sql"]}],
        "just_dump_special_tbls": False,
        "special_tbls": [],
        "semantic_dump_schema_file_name": "root-semantic-001_semantic_dump_schema.sql",
        "semantic_dump_schema_file_name_suffix": "_semantic_dump_schema",
    }
    return ticket_data, cluster


def test_semantic_dump_schema_payload_skips_dbm_priv(monkeypatch):
    def _forbid_get_password(*args, **kwargs):
        raise AssertionError("DBPrivManagerApi.get_password should not be called")

    monkeypatch.setattr(DBPrivManagerApi, "get_password", _forbid_get_password)
    monkeypatch.setattr(mod.AsymmetricHandler, "encrypt", lambda **kwargs: "mock-token")
    monkeypatch.setattr(mod, "get_bk_repo_url", lambda bk_cloud_id: f"http://bkrepo/{bk_cloud_id}")

    ticket_data, cluster = _sample_inputs()
    payload_obj = SemanticDumpSchemaPayload(bk_cloud_id=0, ticket_data=ticket_data, cluster=cluster)
    result = payload_obj.get_semantic_dump_schema_payload(ip="127.0.0.1")

    assert result["db_type"] == DBActuatorTypeEnum.MySQL.value
    assert result["action"] == DBActuatorActionEnum.SemanticDumpSchema.value
    assert result["payload"]["general"]["runtime_account"] == {
        "admin_user": f"{DBM_MYSQL_JOB_TMP_USER_PREFIX}root-semantic-001",
        "admin_pwd": "root-semantic-001",
    }
    assert result["payload"]["extend"]["host"] == "127.0.0.1"
    assert result["payload"]["extend"]["port"] == 20000
    assert result["payload"]["extend"]["db_cloud_token"] == "mock-token"
    assert result["payload"]["extend"]["fileserver"]["url"] == "http://bkrepo/0"


def test_payload_class_path_dynamic_import():
    path = SemanticDumpSchemaPayload.payload_class_path()
    plist = path.split(".")
    module = importlib.import_module(".".join(plist[:-1]))
    cls = getattr(module, plist[-1])
    assert cls is SemanticDumpSchemaPayload


def test_legacy_mysql_act_payload_reuses_same_extend(monkeypatch):
    monkeypatch.setattr(mod.AsymmetricHandler, "encrypt", lambda **kwargs: "mock-token")
    monkeypatch.setattr(mod, "get_bk_repo_url", lambda bk_cloud_id: f"http://bkrepo/{bk_cloud_id}")

    ticket_data, cluster = _sample_inputs()
    new_result = SemanticDumpSchemaPayload(
        bk_cloud_id=0, ticket_data=ticket_data, cluster=cluster
    ).get_semantic_dump_schema_payload(ip="127.0.0.1")

    legacy = MysqlActPayload.__new__(MysqlActPayload)
    legacy.bk_cloud_id = 0
    legacy.ticket_data = ticket_data
    legacy.cluster = cluster
    legacy.account = {"admin_user": "legacy_admin", "admin_pwd": "legacy_pwd", "backup_user": "bak"}
    legacy_result = legacy.get_semantic_dump_schema_payload(ip="127.0.0.1")

    assert legacy_result["payload"]["extend"] == new_result["payload"]["extend"]
    assert legacy_result["payload"]["general"]["runtime_account"] == legacy.account
