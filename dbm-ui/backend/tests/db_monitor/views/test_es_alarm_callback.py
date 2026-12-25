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
import copy
from unittest import TestCase
from unittest.mock import MagicMock, patch

from backend.db_monitor.views.callbacks import es as es_callback

CLUSTER_DOMAIN = "es.test.db"
CALLBACK_DATA = {
    "appointees": ["admin"],
    "callback_message": {
        "labels": ["/DBM_ES_CALLBACK/"],
        "latest_anomaly_record": {
            "create_time": "2026-10-14 01:00:00",
            "origin_alarm": {
                "anomaly": {"1": {"anomaly_message": "cluster red", "anomaly_time": "2026-10-14 01:00:00"}}
            },
        },
        "event": {
            "begin_time": "2026-10-14 00:55:00",
            "create_time": "2026-10-14 00:55:00",
            "dimensions": {"cluster_domain": CLUSTER_DOMAIN},
        },
    },
}


class TestESAlarmCallback(TestCase):
    def setUp(self):
        self.handler = MagicMock()
        self.logger = MagicMock()
        handler_patch = patch.dict(
            es_callback.__dict__, {"call_es_alarm_analyzer": self.handler, "logger": self.logger}
        )
        handler_patch.start()
        self.addCleanup(handler_patch.stop)
        rate_limit_patch = patch.object(es_callback.ESAlarm, "check_rate_limit", return_value=True)
        self.rate_limit = rate_limit_patch.start()
        self.addCleanup(rate_limit_patch.stop)

    def test_missing_required_fields(self):
        for path in (
            ("callback_message",),
            ("callback_message", "event"),
            ("callback_message", "latest_anomaly_record"),
        ):
            with self.subTest(path=path):
                data = copy.deepcopy(CALLBACK_DATA)
                parent = data
                for key in path[:-1]:
                    parent = parent[key]
                del parent[path[-1]]
                self.logger.reset_mock()

                es_callback.ESAlarm.callback(data)

                self.logger.warning.assert_called_once()
                self.assertIsInstance(self.logger.warning.call_args[0][-1], KeyError)
                self.rate_limit.assert_not_called()
                self.handler.delay.assert_not_called()

    def test_invalid_event_time(self):
        for value in (None, "", "invalid", "9999-12-31 23:59:59"):
            with self.subTest(value=value):
                data = copy.deepcopy(CALLBACK_DATA)
                data["callback_message"]["event"]["begin_time"] = value
                self.logger.reset_mock()

                es_callback.ESAlarm.callback(data)

                self.logger.warning.assert_called_once()
                self.rate_limit.assert_not_called()
                self.handler.delay.assert_not_called()

    def test_valid_callback(self):
        data = copy.deepcopy(CALLBACK_DATA)

        es_callback.ESAlarm.callback(data)

        self.rate_limit.assert_called_once_with(CLUSTER_DOMAIN, es_callback.LOG_TAG, keyword="", ratelimit="1 / 2")
        self.handler.delay.assert_called_once()
        user_prompt, cluster_domain = self.handler.delay.call_args[0]
        self.assertEqual(cluster_domain, CLUSTER_DOMAIN)
        self.assertEqual(user_prompt["callback_message"]["event"]["begin_time"], "2026-10-14 08:55:00+0800")
        self.assertEqual(
            user_prompt["callback_message"]["latest_anomaly_record"]["create_time"], "2026-10-14 09:00:00+0800"
        )
        self.assertEqual(data, CALLBACK_DATA)
        self.logger.warning.assert_not_called()

    def test_unmatched_label(self):
        data = copy.deepcopy(CALLBACK_DATA)
        data["callback_message"]["labels"] = ["/OTHER_CALLBACK/"]

        es_callback.ESAlarm.callback(data)

        self.rate_limit.assert_not_called()
        self.handler.delay.assert_not_called()
        self.logger.warning.assert_not_called()

    def test_rate_limited(self):
        self.rate_limit.return_value = False

        es_callback.ESAlarm.callback(copy.deepcopy(CALLBACK_DATA))

        self.rate_limit.assert_called_once()
        self.handler.delay.assert_not_called()
