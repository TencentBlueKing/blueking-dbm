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
import pytest
from django.core.exceptions import ValidationError

from backend.db_periodic_task import dispatch_queues
from backend.db_periodic_task.dispatch.bkmonitor_queue import BKMONITOR_NAMESPACE, BKMonitorQueue, BKMonitorQueueConfig
from backend.db_periodic_task.dispatch.outcomes import DispatchOutcomeType
from backend.db_periodic_task.dispatch.queue import DispatchQueue


def test_default_config_values():
    config = BKMonitorQueueConfig.from_raw({})
    assert config.namespace == "bkmonitor"
    assert config.max_reserved == 10
    assert config.max_admitted_jobs == 2000


def test_from_raw_allows_tuning_max_reserved_and_max_admitted_jobs():
    config = BKMonitorQueueConfig.from_raw({"max_reserved": 16, "max_admitted_jobs": 4000})
    assert config.max_reserved == 16
    assert config.max_admitted_jobs == 4000


def test_validate_raw_accepts_positive_tuning():
    BKMonitorQueueConfig.validate_raw({"max_reserved": 5, "max_admitted_jobs": 1500})
    BKMonitorQueueConfig.validate_raw({})


@pytest.mark.parametrize(
    "raw",
    [
        {"max_reserved": 0},
        {"max_reserved": -1},
        {"max_admitted_jobs": 0},
        {"unknown_key": 1},
    ],
)
def test_validate_raw_rejects_invalid_values(raw):
    with pytest.raises(ValidationError):
        BKMonitorQueueConfig.validate_raw(raw)


def test_queue_registered_and_exported():
    assert BKMonitorQueue.namespace == BKMONITOR_NAMESPACE == "bkmonitor"
    assert DispatchQueue.queue_for_namespace(BKMONITOR_NAMESPACE) is BKMonitorQueue
    assert dispatch_queues.BKMonitorQueue is BKMonitorQueue
    assert "BKMonitorQueue" in dispatch_queues.__all__


@pytest.mark.parametrize(
    "outcome,expected",
    [
        (DispatchOutcomeType.REQUEUED, True),
        (DispatchOutcomeType.REQUEUE_EXHAUSTED, True),
        (DispatchOutcomeType.SUCCESS, False),
        (DispatchOutcomeType.TIMEOUT, False),
        (DispatchOutcomeType.ERROR, False),
        (DispatchOutcomeType.SKIPPED, False),
    ],
)
def test_is_congestion_outcome(outcome, expected):
    assert BKMonitorQueue.is_congestion_outcome(outcome) is expected
