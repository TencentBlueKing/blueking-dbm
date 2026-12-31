# -*- coding: utf-8 -*-
"""执行机 CMDB 拓扑：平台业务 db.manage.set / exechost.service.module。"""

from backend import env
from backend.db_meta.enums import ClusterType
from backend.db_services.cmdb.biz import get_or_create_cmdb_module_with_name, get_or_create_set_with_name
from backend.db_services.ipchooser.constants import DB_MANAGE_SET
from backend.flow.consts import CloudServiceModuleName
from backend.flow.utils.cc_manage import CcManage

EXEC_HOST_CC_SET = DB_MANAGE_SET
EXEC_HOST_CC_MODULE = CloudServiceModuleName.EXECHOST.value


def platform_bk_biz_id():
    """执行机作为平台级共用资源，CMDB 与元数据统一归属 DBM 平台业务。"""
    return int(env.DBA_APP_BK_BIZ_ID)


def get_or_create_exec_host_module():
    """获取或创建平台业务下的执行机 set/module，已存在时直接返回。"""
    bk_biz_id = platform_bk_biz_id()
    bk_set_id = get_or_create_set_with_name(bk_biz_id=bk_biz_id, bk_set_name=EXEC_HOST_CC_SET)
    bk_module_id = get_or_create_cmdb_module_with_name(
        bk_biz_id=bk_biz_id, bk_set_id=bk_set_id, bk_module_name=EXEC_HOST_CC_MODULE
    )
    return bk_biz_id, bk_set_id, bk_module_id


def transfer_exec_hosts_to_platform_module(bk_host_ids):
    """将主机转移到平台业务执行机模块。跨业务、已在目标模块、重试均走 CcManage 幂等转移。"""
    bk_host_ids = list(dict.fromkeys(int(host_id) for host_id in (bk_host_ids or []) if host_id))
    if not bk_host_ids:
        return platform_bk_biz_id(), 0
    bk_biz_id, _, bk_module_id = get_or_create_exec_host_module()
    CcManage(bk_biz_id, ClusterType.ExecHost.value).transfer_host_module(
        bk_host_ids=bk_host_ids,
        target_module_ids=[bk_module_id],
    )
    return bk_biz_id, bk_module_id
