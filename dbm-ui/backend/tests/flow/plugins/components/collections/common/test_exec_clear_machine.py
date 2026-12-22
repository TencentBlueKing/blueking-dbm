# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from backend.db_services.ipchooser.constants import BkOsTypeCode
from backend.flow.consts import DBA_ROOT_USER
from backend.flow.plugins.components.collections.common.exec_clear_machine import ClearMachineScriptService
from backend.flow.utils.clear_machine_script import (
    COMMON_DB_TYPE,
    common_clear_machine_script,
    db_type_account_user_map,
    db_type_script_map,
)
from backend.utils.string import base64_decode

CLEAR_MACHINE = "backend.flow.plugins.components.collections.common.exec_clear_machine"


def _service():
    service = ClearMachineScriptService()
    service.log_debug = MagicMock()
    service.log_info = MagicMock()
    service.log_error = MagicMock()
    return service


def _data(db_type, exec_ips=None):
    kwargs = {
        "root_id": "root-1",
        "node_name": "清理机器",
        "node_id": "node-1",
        "exec_ips": exec_ips or [{"ip": "127.0.0.11", "bk_cloud_id": 0}],
    }
    global_data = {"db_type": db_type, "os_type": BkOsTypeCode.LINUX.value}
    return SimpleNamespace(
        get_one_of_inputs=lambda key: {"kwargs": kwargs, "global_data": global_data}.get(key),
        outputs=SimpleNamespace(),
    )


class ClearMachineCommonGroupTest(SimpleTestCase):
    def test_common_maps_use_root_and_generic_script(self):
        self.assertEqual(db_type_account_user_map[COMMON_DB_TYPE], DBA_ROOT_USER)
        self.assertEqual(db_type_script_map[COMMON_DB_TYPE], common_clear_machine_script)
        self.assertIn("clear common machine", common_clear_machine_script)

    def test_execute_common_group_does_not_keyerror(self):
        service = _service()
        data = _data("common")
        with patch(f"{CLEAR_MACHINE}.FlowNode") as mock_flow_node, patch(f"{CLEAR_MACHINE}.JobApi") as mock_job:
            mock_flow_node.objects.filter.return_value.update.return_value = 1
            mock_job.fast_execute_script.return_value = {"data": {"job_instance_id": 9}}
            self.assertTrue(service._execute(data, None))
        body = mock_job.fast_execute_script.call_args.args[0]
        self.assertEqual(body["account_alias"], DBA_ROOT_USER)
        self.assertEqual(base64_decode(body["script_content"]), common_clear_machine_script)
        self.assertEqual(body["target_server"]["ip_list"][0]["ip"], "127.0.0.11")
