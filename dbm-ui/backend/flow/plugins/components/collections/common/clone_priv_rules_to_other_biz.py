"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components.mysql_priv_manager.client import DBPrivManagerApi
from backend.configuration.constants import DBType
from backend.db_meta.enums import ClusterType
from backend.flow.plugins.components.collections.common.base_service import BaseService


class ClonePrivRulesToOtherService(BaseService):
    """
    克隆权限规则到其他业务。

    kwargs 参数：
    - source_biz: 源业务 ID
    - target_biz_id: 目标业务 ID
    - cluster_type: 集群类型（db-priv 仅接受 tendbha/tendbsingle/tendbcluster，传入 mysql 时自动归一化为 tendbha）
    - users: 待克隆账号列表；为 None 时保持老单据全量克隆行为，为空列表 [] 时跳过执行
    """

    def _execute(self, data, parent_data, callback=None) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        target_biz_id = kwargs.get("target_biz_id")
        source_biz = kwargs.get("source_biz")
        cluster_type = kwargs.get("cluster_type") or ClusterType.TenDBHA.value
        if cluster_type == DBType.MySQL.value:
            cluster_type = ClusterType.TenDBHA.value
        users = kwargs.get("users")

        if users is not None and len(users) == 0:
            self.log_info(_("源业务 {} ({}) 无需克隆权限账号，跳过").format(source_biz, cluster_type))
            return True

        param = {"source_biz": source_biz, "target_biz": target_biz_id, "cluster_type": cluster_type}
        if users is not None:
            param["users"] = users

        try:
            # 异步节点批量克隆权限规则，增大超时避免 30s 误超时触发 DataAPI 并发重试
            DBPrivManagerApi.clone_account_rule(param, timeout=180)
            self.log_info(
                _("从业务 {} 复制 {} 权限规则到业务 {} 成功, users={}").format(source_biz, cluster_type, target_biz_id, users)
            )
        except Exception as e:  # pylint: disable=broad-except
            self.log_error(_("复制权限规则异常，相关信息: {}").format(e))
            return False

        return True


class ClonePrivRulesToOtherComponent(Component):
    name = __name__
    code = "clone_priv_rules_to_other"
    bound_service = ClonePrivRulesToOtherService
