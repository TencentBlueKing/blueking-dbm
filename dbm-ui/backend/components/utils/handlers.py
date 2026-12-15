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
import json
import logging
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

import requests
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from backend import env
from backend.components.domains import USER_MANAGE_APIGW_DOMAIN
from backend.components.exception import DataAPIException
from backend.exceptions import ValidationError

logger = logging.getLogger("root")

# 进程内缓存（同一租户下的 user_id 不会变更，永久缓存），格式: {(tenant_id, login_name): bk_username}
_USER_ID_LOCAL_CACHE: Dict[Tuple[str, str], str] = {}
_USER_ID_LOCAL_CACHE_LOCK = threading.Lock()
_USER_ID_REQUEST_TIMEOUT = 10


def clear_user_id_local_cache() -> None:
    """清空进程内 login_name -> user_id 缓存（主要用于测试或强制刷新）"""
    with _USER_ID_LOCAL_CACHE_LOCK:
        _USER_ID_LOCAL_CACHE.clear()


def get_first_item_from_list(resp: Dict[str, Union[Any, List[Any]]]) -> Any:
    """获取列表中的第一个元素"""
    try:
        resp["data"] = resp["data"][0]
    except IndexError:
        raise DataAPIException(resp, _("接口返回数据为空，请检查接口数据是否正常"))
    return resp


def get_user_id_by_login_name(login_name: str) -> str:
    """
    将登录名（login_name）解析为当前环境对应的真实 bk_username（user_id）：
    - 无租户环境（BK_TENANT_ID 为空，如现网/sg 等）：login_name 本身即为真实用户名，直接返回；
    - 开启租户环境（BK_TENANT_ID 不为空）：通过用户管理接口查询对应的真实 user_id 并永久缓存（进程内存 + Redis）。
    """
    if not env.BK_TENANT_ID:
        return login_name

    tenant_id = env.BK_TENANT_ID
    local_key = (tenant_id, login_name)
    with _USER_ID_LOCAL_CACHE_LOCK:
        cached = _USER_ID_LOCAL_CACHE.get(local_key)
        if cached:
            return cached

    cache_key = f"dbm:tenant_user_id:{tenant_id}:{login_name}"
    bk_username = cache.get(cache_key, "")
    if not bk_username:
        try:
            auth_data = {"bk_app_code": env.APP_CODE, "bk_app_secret": env.SECRET_KEY}
            auth_headers = {"X-Bkapi-Authorization": json.dumps(auth_data), "X-Bk-Tenant-Id": tenant_id}
            params = {"lookup_field": "login_name", "lookups": login_name}
            response = requests.get(
                USER_MANAGE_APIGW_DOMAIN.strip("/") + "/" + "tenant/virtual-users/-/lookup/",
                headers=auth_headers,
                params=params,
                timeout=_USER_ID_REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            result = response.json()
            data = result.get("data")
            if isinstance(data, list) and data:
                bk_username = data[0].get("bk_username") or data[0].get("username")
            elif isinstance(data, dict) and data:
                bk_username = data.get("bk_username") or data.get("username")
            if bk_username:
                # 同一租户下用户的 user_id 不会变更，Redis 永久缓存
                cache.set(cache_key, bk_username, timeout=None)
            else:
                raise ValidationError(_("获取租户用户ID失败: 未能从响应中获取用户名"))
        except ValidationError:
            raise
        except Exception as e:
            error_msg = _("获取租户用户ID失败: {error}").format(error=str(e))
            logger.error(error_msg)
            raise ValidationError(error_msg)

    with _USER_ID_LOCAL_CACHE_LOCK:
        _USER_ID_LOCAL_CACHE[local_key] = bk_username

    return bk_username


def get_admin_user() -> str:
    """
    获取当前环境下蓝鲸平台默认管理员的真实用户名：
    - 无租户环境（BK_TENANT_ID 为空）：返回配置的管理员登录名（默认 admin）；
    - 开启租户环境（BK_TENANT_ID 不为空）：返回管理员登录名经用户管理接口解析后的真实 user_id。
    业务代码应统一通过本函数获取平台默认管理员，禁止直接使用 env._BK_ADMIN_LOGIN_NAME。
    """
    return get_user_id_by_login_name(env._BK_ADMIN_LOGIN_NAME)


def is_admin_user(username: Optional[str]) -> bool:
    """
    判断给定用户名是否为平台默认管理员：
    兼容历史硬编码 "admin"、配置的管理员登录名以及租户模式下解析后的真实 user_id。
    """
    if not username:
        return False
    return username in {"admin", env._BK_ADMIN_LOGIN_NAME, get_admin_user()}


def resolve_admin_usernames(usernames: Iterable[str]) -> List[str]:
    """
    将管理员配置列表（如 BK_APIGW_MANAGER_MAINTAINERS / BK_IAM_V4_MANAGERS）中的
    默认管理员登录名解析为真实 user_id：
    - 无租户环境原样返回；
    - 开启租户环境仅转换等于 env._BK_ADMIN_LOGIN_NAME 的项，避免误伤额外配置的真实用户 ID。
    """
    names = list(usernames)
    if not env.BK_TENANT_ID:
        return names
    return [get_admin_user() if name == env._BK_ADMIN_LOGIN_NAME else name for name in names]
