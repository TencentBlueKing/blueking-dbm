# -*- coding: utf-8 -*-
import pytest

from backend.configuration.constants import DBType
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.tests.mock_data.db_package.v2 import seed_redis_v2_release_packages

pytestmark = pytest.mark.django_db


def test_redis_keystat_package_returns_bkrepo_path():
    seed_redis_v2_release_packages()
    files = GetFileList(db_type=DBType.Redis).redis_keystat_package()
    assert files
    assert files[0].endswith("redis-keystat.tar.gz") or "redis-keystat" in files[0]
