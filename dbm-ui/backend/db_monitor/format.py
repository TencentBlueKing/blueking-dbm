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
from typing import Dict
from urllib.parse import urljoin

from backend import env
from backend.components import CCApi
from backend.configuration.constants import DBType
from backend.db_meta.enums import MachineType
from backend.db_meta.models import AppMonitorTopo
from backend.db_services.cmdb.biz import get_resource_biz
from backend.utils.basic import distinct_dict_list


class JsonConfigFormat:
    """
    用于格式化json的配置文件
    格式函数的命名规则: format_{file_name}
    """

    @classmethod
    def get_db_set_ctx(cls, db_type: str, **filters):
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "target_nodes": distinct_dict_list(
                [
                    {
                        "bk_biz_id": bk_set["bk_biz_id"],
                        "bk_inst_id": bk_set["bk_set_id"],
                        "bk_obj_id": "set",
                    }
                    for bk_set in AppMonitorTopo.get_set_by_dbtype(db_type, **filters)
                ]
            ),
        }

    @classmethod
    def format(cls, params: Dict, get_context_method_name: str) -> Dict:
        """
        格式化json配置文件
        :param params: 配置文件的参数
        :param get_context_method_name: 获取上下文的方法名
        """
        context = getattr(cls, get_context_method_name)()
        params.update(context)
        return params

    @classmethod
    def custom_modify(cls, params: Dict, custom_modify_method_name: str) -> Dict:
        # 针对一些复杂的数据结构，需自定义方法来修改请求参数
        modify_method = getattr(cls, custom_modify_method_name, None)
        if modify_method:
            params = modify_method(params)
        return params

    @classmethod
    def format_dbm_dbactuator(cls):
        # 如 dbm_dbactuator 这类需要对 DBM 管理的所有机器进行日志采集
        # DBM 业务
        target_nodes = [{"bk_obj_id": "biz", "bk_inst_id": env.DBA_APP_BK_BIZ_ID}]
        # 管控业务(排除sqlserver)
        app_topos = AppMonitorTopo.objects.exclude(bk_biz_id=env.DBA_APP_BK_BIZ_ID).exclude(db_type=DBType.Sqlserver)
        target_nodes.extend(
            [{"bk_obj_id": "set", "bk_inst_id": topo.bk_set_id, "bk_biz_id": topo.bk_biz_id} for topo in app_topos]
        )
        # 资源池业务
        target_nodes.append({"bk_inst_id": get_resource_biz(), "bk_obj_id": "biz"})
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "target_nodes": distinct_dict_list(target_nodes),
        }

    @classmethod
    def format_dbm_win_dbactuator(cls):
        """windows 机器采集格式化目标，目前需要支持空闲机，资源池和 sqlserver set"""
        # sqlserver set
        target_nodes = [
            {
                "bk_biz_id": bk_set["bk_biz_id"],
                "bk_inst_id": bk_set["bk_set_id"],
                "bk_obj_id": "set",
            }
            for bk_set in AppMonitorTopo.get_set_by_dbtype(DBType.Sqlserver.value)
        ]
        # 资源池业务
        target_nodes.append({"bk_inst_id": get_resource_biz(), "bk_obj_id": "biz"})
        # 空闲机
        internal_set_info = CCApi.get_biz_internal_module({"bk_biz_id": env.DBA_APP_BK_BIZ_ID}, use_admin=True)
        target_nodes.append(
            {
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                "bk_inst_id": internal_set_info["bk_set_id"],
                "bk_obj_id": "set",
            }
        )
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "target_nodes": distinct_dict_list(target_nodes),
        }

    @classmethod
    def format_backup_stm_log(cls):
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "target_nodes": (
                cls.get_db_set_ctx(DBType.Redis.value)["target_nodes"]
                + cls.get_db_set_ctx(DBType.MySQL.value)["target_nodes"]
            ),
        }

    @classmethod
    def format_mixed_report(cls):
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            # 暂时只下发 mysql
            "target_nodes": cls.get_db_set_ctx(DBType.MySQL.value)["target_nodes"],
        }

    @classmethod
    def format_dbm_retry_event(cls):
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "target_nodes": (
                cls.get_db_set_ctx(DBType.Sqlserver.value)["target_nodes"]
                + cls.get_db_set_ctx(DBType.MySQL.value)["target_nodes"]
                + cls.get_db_set_ctx(DBType.Redis.value)["target_nodes"]
            ),
        }

    @classmethod
    def format_mysql_proxy_connlog(cls):
        proxy_filter = {"machine_type": MachineType.PROXY}
        return {
            "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            "target_nodes": cls.get_db_set_ctx(DBType.MySQL.value, **proxy_filter)["target_nodes"],
        }

    @classmethod
    def format_mysql(cls):
        return cls.get_db_set_ctx(DBType.MySQL.value)

    @classmethod
    def format_redis(cls):
        return cls.get_db_set_ctx(DBType.Redis.value)

    @classmethod
    def format_mssql(cls):
        return cls.get_db_set_ctx(DBType.Sqlserver.value)

    @classmethod
    def format_mongo(cls):
        return cls.get_db_set_ctx(DBType.MongoDB.value)

    @classmethod
    def custom_modify_mysql_slowlog(cls, params):
        return cls.__patch_sql_text_field(params)

    @classmethod
    def custom_modify_mysql_slowquery(cls, params):
        return cls.__patch_sql_text_field(params)

    @classmethod
    def __patch_sql_text_field(cls, params):
        """
        mysql 慢查询日志，需要添加 option 进行清洗
        """
        params["fields"].append(
            {
                "value": "",
                "option": {
                    "dbm_enabled": True,
                    "dbm_url": urljoin(env.SLOW_QUERY_PARSER_DOMAIN, "mysql/"),
                    "dbm_field": "slow_query",
                },
                "is_time": False,
                "verdict": True,
                "is_delete": False,
                "alias_name": "",
                "field_name": "sql_text",
                "field_type": "string",
                "description": "",
                "field_index": 10,
                "is_analyzed": False,
                "is_built_in": False,
                "is_dimension": False,
                "previous_type": "string",
            }
        )
        return params
