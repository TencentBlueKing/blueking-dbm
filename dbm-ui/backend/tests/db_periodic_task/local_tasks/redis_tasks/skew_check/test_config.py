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

from backend.db_periodic_task.dispatch.config import IdempotenceMode


def test_default_config_values(skew_config_mod):
    cfg = skew_config_mod.RedisSkewCheckConfig.from_raw({})
    assert cfg.task_key == skew_config_mod.REDIS_SKEW_CHECK_TASK_KEY == "redis.skew_check"
    assert cfg.enabled is False
    assert cfg.idempotence_mode == IdempotenceMode.DEDUPE
    assert cfg.max_clusters_per_batch == 8
    assert cfg.max_instances_per_batch == 150
    assert cfg.lookback_days == 7
    assert cfg.query_window_hours == 24
    assert cfg.query_step_seconds == 600
    assert cfg.produce_spread_window_seconds == 3600


def test_validate_raw_accepts_defaults_and_valid_overrides(skew_config_mod):
    cfg_cls = skew_config_mod.RedisSkewCheckConfig
    cfg_cls.validate_raw({})
    cfg_cls.validate_raw(
        {
            "enabled": True,
            "max_clusters_per_batch": 12,
            "max_instances_per_batch": 200,
            "data_warning_ratio": 1.6,
            "data_abnormal_ratio": 2.4,
            "backend_load_warning_bucket_ratio": 0.15,
            "backend_load_abnormal_bucket_ratio": 0.25,
            "ignore_cluster_domains": ["ignore.test.db"],
            "cluster_types": ["TwemproxyRedisInstance"],
            "dry_run": True,
        }
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"unknown_field": 1},
        {"lookback_days": 0},
        {"max_clusters_per_batch": 0},
        {"max_instances_per_batch": 0},
        {"query_window_hours": 0},
        {"query_step_seconds": 0},
        {"produce_spread_window_seconds": -1},
        {"mad_z_threshold": 0},
        {"data_warning_ratio": 1.0},
        {"data_abnormal_ratio": 1.5, "data_warning_ratio": 1.8},
        {"data_abnormal_gap_gb": 1.0, "data_warning_gap_gb": 2.0},
        {"data_abnormal_util_pct": 40.0, "data_warning_util_pct": 50.0},
        {"data_warning_util_pct": 101.0},
        {"backend_load_warning_bucket_ratio": 0.0},
        {"backend_load_warning_bucket_ratio": 1.1},
        {"backend_load_warning_bucket_ratio": 0.3, "backend_load_abnormal_bucket_ratio": 0.2},
        {"proxy_load_warning_bucket_ratio": 0.3, "proxy_load_abnormal_bucket_ratio": 0.2},
        {"global_spread_p90_p10_warning": 2.5, "global_spread_p90_p10_abnormal": 2.0},
        {"data_steady_window_seconds": 25 * 3600, "query_window_hours": 24},
        {"backend_load_min_skewed_buckets": 0},
        {"proxy_load_min_skewed_buckets": 0},
    ],
)
def test_validate_raw_rejects_invalid_values(skew_config_mod, raw):
    with pytest.raises(ValidationError):
        skew_config_mod.RedisSkewCheckConfig.validate_raw(raw)
