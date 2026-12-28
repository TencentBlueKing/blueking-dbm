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
# local_tasks registers periodic tasks on import and touches DB; load submodules under django_db_blocker.
import importlib

import pytest


@pytest.fixture(scope="module")
def skew_config_mod(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return importlib.import_module("backend.db_periodic_task.local_tasks.redis_tasks.skew_check.config")


@pytest.fixture(scope="module")
def skew_evaluator_mod(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return importlib.import_module("backend.db_periodic_task.local_tasks.redis_tasks.skew_check.evaluator")


@pytest.fixture(scope="module")
def skew_selector_mod(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return importlib.import_module("backend.db_periodic_task.local_tasks.redis_tasks.skew_check.selector")


@pytest.fixture(scope="module")
def skew_fetcher_mod(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return importlib.import_module("backend.db_periodic_task.local_tasks.redis_tasks.skew_check.fetcher")


@pytest.fixture(scope="module")
def skew_task_mod(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return importlib.import_module("backend.db_periodic_task.local_tasks.redis_tasks.skew_check.task_impl")
