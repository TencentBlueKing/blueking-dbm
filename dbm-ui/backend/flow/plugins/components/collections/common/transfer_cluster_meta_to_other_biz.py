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

import logging

from django.db.transaction import atomic
from django.utils.translation import gettext as _
from pipeline.component_framework.component import Component

from backend.components import DBConfigApi
from backend.components.dbconfig.constants import ConfType, FormatType, LevelName
from backend.components.dns.client import DnsApi
from backend.components.mysql_partition.client import DBPartitionApi
from backend.db_meta.api.db_module.apis import create as create_db_module
from backend.db_meta.enums import ClusterType
from backend.db_meta.exceptions import DbModuleExistException
from backend.db_meta.models import AppCache, Cluster, DBModule, Machine, ProxyInstance, StorageInstance
from backend.flow.plugins.components.collections.common.base_service import BaseService

logger = logging.getLogger("flow")


def _resolve_target_db_module_id(kwargs: dict, trans_data) -> int:
    """解析目标模块ID：优先 kwargs，其次 trans_data，最后按目标业务+集群类型+模块名反查。"""
    db_module_id = kwargs.get("db_module_id") or kwargs.get("target_module_id")
    if db_module_id:
        return int(db_module_id)

    if isinstance(trans_data, dict):
        target_module_key = kwargs.get("target_module_key") or "target_db_module_id"
        if trans_data.get(target_module_key):
            return int(trans_data[target_module_key])

    target_biz_id = kwargs.get("target_biz_id") or kwargs.get("target_bk_biz_id")
    cluster_type = kwargs.get("cluster_type") or kwargs.get("namespace")
    target_module_name = kwargs.get("target_module_name")
    if target_biz_id is not None and cluster_type and target_module_name:
        db_module = DBModule.objects.filter(
            bk_biz_id=target_biz_id,
            cluster_type=cluster_type,
            db_module_name=target_module_name,
        ).first()
        if db_module:
            return db_module.db_module_id

    raise ValueError(_("无法解析目标模块ID，请检查前置模块克隆节点或参数配置"))


class CloneDBModuleToOtherBiz(BaseService):
    """
    在目标业务克隆源 DBModule 及其 deploy_info 配置（幂等且防覆盖）。

    行为说明：
    - 若目标业务尚无同 (cluster_type, target_module_name) 模块，则新建模块（放行已下线组件版本）并写入 deploy_info；
    - 若目标模块已存在，则校验其现有 deploy_info 是否与源模块一致：一致则幂等跳过写入，不一致则拒绝覆盖并返回失败；
    - 最终将 target_db_module_id 写入 trans_data[target_module_key] 供后续子流使用。
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        trans_data = data.get_one_of_inputs("trans_data")
        if not isinstance(trans_data, dict):
            trans_data = {}

        source_biz_id = kwargs["source_biz_id"]
        target_biz_id = kwargs["target_biz_id"]
        source_db_module_id = kwargs["source_db_module_id"]
        cluster_type = kwargs["cluster_type"]
        target_module_name = kwargs["target_module_name"]
        target_alias_name = kwargs.get("target_alias_name") or "game"
        creator = kwargs.get("creator") or "admin"
        target_module_key = kwargs.get("target_module_key") or "target_db_module_id"

        try:
            source_module = DBModule.objects.get(bk_biz_id=source_biz_id, db_module_id=source_db_module_id)
            deploy_conf = DBConfigApi.query_conf_item(
                {
                    "bk_biz_id": str(source_biz_id),
                    "level_name": LevelName.MODULE,
                    "level_value": str(source_db_module_id),
                    "conf_file": "deploy_info",
                    "conf_type": ConfType.DEPLOY.value,
                    "namespace": cluster_type,
                    "format": FormatType.MAP,
                }
            )
            deploy_info = (deploy_conf or {}).get("content") or {}
            if not deploy_info.get("charset") or not deploy_info.get("db_version"):
                self.log_error(
                    _("源模块 {}({}) 缺少完整的 deploy_info 配置: {}").format(
                        source_module.db_module_name, source_db_module_id, deploy_info
                    )
                )
                return False
            if cluster_type == ClusterType.TenDBCluster.value and not deploy_info.get("spider_version"):
                self.log_error(
                    _("源 TenDBCluster 模块 {}({}) 缺少 spider_version 配置: {}").format(
                        source_module.db_module_name, source_db_module_id, deploy_info
                    )
                )
                return False

            existed_before = False
            target_module = DBModule.objects.filter(
                bk_biz_id=target_biz_id,
                cluster_type=cluster_type,
                db_module_name=target_module_name,
            ).first()
            if not target_module:
                try:
                    created = create_db_module(
                        bk_biz_id=target_biz_id,
                        name=target_module_name,
                        cluster_type=cluster_type,
                        alias=target_alias_name,
                        creator=creator,
                        db_versions=source_module.current_db_version or {},
                        allow_disabled_versions=True,
                    )
                    target_db_module_id = created["db_module_id"]
                except DbModuleExistException:
                    existed_before = True
                    target_module = DBModule.objects.get(
                        bk_biz_id=target_biz_id,
                        cluster_type=cluster_type,
                        db_module_name=target_module_name,
                    )
                    target_db_module_id = target_module.db_module_id
            else:
                existed_before = True
                target_db_module_id = target_module.db_module_id

            need_save_deploy_info = True
            if existed_before:
                try:
                    existing_conf = DBConfigApi.query_conf_item(
                        {
                            "bk_biz_id": str(target_biz_id),
                            "level_name": LevelName.MODULE,
                            "level_value": str(target_db_module_id),
                            "conf_file": "deploy_info",
                            "conf_type": ConfType.DEPLOY.value,
                            "namespace": cluster_type,
                            "format": FormatType.MAP,
                        }
                    )
                    existing_deploy_info = (existing_conf or {}).get("content") or {}
                except Exception:  # pylint: disable=broad-except
                    existing_deploy_info = {}

                if existing_deploy_info:
                    mismatch_keys = [
                        k
                        for k in ("charset", "db_version", "spider_version")
                        if (k != "spider_version" or cluster_type == ClusterType.TenDBCluster.value)
                        and existing_deploy_info.get(k) != deploy_info.get(k)
                    ]
                    if mismatch_keys:
                        self.log_error(
                            _("目标业务 {} 已存在同名模块 {}({}) 且 deploy_info 不一致（差异项: {}），拒绝覆盖").format(
                                target_biz_id, target_module_name, target_db_module_id, ", ".join(mismatch_keys)
                            )
                        )
                        return False
                    need_save_deploy_info = False

            if need_save_deploy_info:
                conf_items = [
                    {"conf_name": k, "conf_value": str(v), "op_type": "update"}
                    for k, v in deploy_info.items()
                    if v is not None and str(v) != ""
                ]
                DBConfigApi.save_conf_item(
                    {
                        "bk_biz_id": str(target_biz_id),
                        "conf_file_info": {
                            "conf_file": "deploy_info",
                            "conf_type": ConfType.DEPLOY.value,
                            "description": f"cloned from biz {source_biz_id} module {source_db_module_id}",
                            "namespace": cluster_type,
                        },
                        "conf_items": conf_items,
                        "level_name": LevelName.MODULE,
                        "level_value": str(target_db_module_id),
                    }
                )

            trans_data[target_module_key] = target_db_module_id
            data.outputs["trans_data"] = trans_data
            self.log_info(
                _("克隆模块成功: 源模块 {}({}) -> 目标业务 {} 模块 {}({})").format(
                    source_module.db_module_name,
                    source_db_module_id,
                    target_biz_id,
                    target_module_name,
                    target_db_module_id,
                )
            )
            return True
        except Exception as e:  # pylint: disable=broad-except
            self.log_error(_("克隆模块到目标业务失败: {}").format(e))
            return False


class CloneDBModuleToOtherBizComponent(Component):
    name = _("目标业务克隆DB模块")
    code = "clone_db_module_to_other_biz"
    bound_service = CloneDBModuleToOtherBiz


class TransferClusterMetaToOtherBiz(BaseService):
    """
    在单一事务内迁移集群元数据（StorageInstance / ProxyInstance / Machine / Cluster）到目标业务和目标模块。

    当传入 source_biz_id 时，所有 UPDATE 均附加 bk_biz_id=source_biz_id 过滤条件防止串改其他业务；
    db_module_id 支持从 kwargs、trans_data[target_module_key] 或目标业务 DBModule 反查解析。
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        trans_data = data.get_one_of_inputs("trans_data")
        source_biz_id = kwargs.get("source_biz_id")
        target_biz_id = kwargs.get("target_biz_id")
        cluster_domain_list = kwargs.get("cluster_domain_list")
        try:
            db_module_id = _resolve_target_db_module_id(kwargs, trans_data)
        except ValueError as e:
            self.log_error(str(e))
            return False

        biz_filter = {"bk_biz_id": source_biz_id} if source_biz_id is not None else {}
        with atomic():
            StorageInstance.objects.filter(cluster__immute_domain__in=cluster_domain_list, **biz_filter).update(
                bk_biz_id=target_biz_id, db_module_id=db_module_id
            )
            ProxyInstance.objects.filter(cluster__immute_domain__in=cluster_domain_list, **biz_filter).update(
                bk_biz_id=target_biz_id, db_module_id=db_module_id
            )
            Machine.objects.filter(
                storageinstance__cluster__immute_domain__in=cluster_domain_list, **biz_filter
            ).update(bk_biz_id=target_biz_id, db_module_id=db_module_id)
            Machine.objects.filter(proxyinstance__cluster__immute_domain__in=cluster_domain_list, **biz_filter).update(
                bk_biz_id=target_biz_id, db_module_id=db_module_id
            )
            Cluster.objects.filter(immute_domain__in=cluster_domain_list, **biz_filter).update(
                bk_biz_id=target_biz_id, db_module_id=db_module_id
            )
        self.log_info(_("迁移集群元数据成功: 集群 {} -> 业务 {}, 模块 {}").format(cluster_domain_list, target_biz_id, db_module_id))
        return True


class TransferClusterMetaToOtherBizComponent(Component):
    name = _("迁移集群元数据")
    code = "transfer_cluster_meta_to_other_biz"
    bound_service = TransferClusterMetaToOtherBiz


class UpdateClusterDnsBelongApp(BaseService):
    """
    更新集群所有 DNS 与 CLBDNS 域名的归属业务（调用 DnsApi.update_domain_belong_app）。
    """

    def _execute(self, data, parent_data, callback=None) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        target_biz_id = kwargs.get("target_biz_id")
        source_biz_id = kwargs.get("source_biz_id")
        domain_list = kwargs.get("cluster_domain_list") or []
        bk_cloud_id = kwargs.get("bk_cloud_id")
        param = {"app": str(source_biz_id), "new_app": str(target_biz_id), "bk_cloud_id": bk_cloud_id}

        for domain_name in domain_list:
            param["domain_name"] = domain_name
            try:
                DnsApi.update_domain_belong_app(param)
                self.log_info(_("更新dns记录成功: {} ({} -> {})").format(domain_name, source_biz_id, target_biz_id))
            except Exception as e:  # pylint: disable=broad-except
                self.log_error(_("更新dns记录异常，域名: {}, 相关信息: {}").format(domain_name, e))
                return False

        return True


class UpdateClusterDnsBelongAppComponent(Component):
    name = _("更新dns记录")
    code = "update_cluster_dns_belong_app"
    bound_service = UpdateClusterDnsBelongApp


class TransferPartitionConfigToOtherBiz(BaseService):
    """
    迁移集群分区配置（v2）到目标业务。

    从 AppCache 获取目标业务的 db_app_abbr 与 bk_biz_name，逐集群调用 DBPartitionApi.migrate_biz_v2；
    服务端对无分区配置或已迁移集群天然幂等返回成功。
    """

    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        source_biz_id = kwargs["source_biz_id"]
        target_biz_id = kwargs["target_biz_id"]
        clusters = kwargs.get("clusters") or []
        if not clusters:
            self.log_info(_("无待迁移分区配置的集群，跳过"))
            return True

        app = AppCache.objects.filter(bk_biz_id=target_biz_id).first()
        if not app or not app.db_app_abbr or not app.bk_biz_name:
            self.log_error(_("目标业务 {} 在 AppCache 中缺少 db_app_abbr 或 bk_biz_name，无法迁移分区配置").format(target_biz_id))
            return False

        for item in clusters:
            param = {
                "cluster_type": item["cluster_type"],
                "old_bk_biz_id": source_biz_id,
                "immute_domain": item["immute_domain"],
                "cluster_id": item["cluster_id"],
                "bk_biz_id": target_biz_id,
                "db_app_abbr": app.db_app_abbr,
                "bk_biz_name": app.bk_biz_name,
            }
            try:
                DBPartitionApi.migrate_biz_v2(param)
                self.log_info(
                    _("迁移集群分区配置成功: {}({}) {} -> {}").format(
                        item["immute_domain"], item["cluster_id"], source_biz_id, target_biz_id
                    )
                )
            except Exception as e:  # pylint: disable=broad-except
                self.log_error(_("迁移集群分区配置失败: {}, 错误: {}").format(item["immute_domain"], e))
                return False

        return True


class TransferPartitionConfigToOtherBizComponent(Component):
    name = _("迁移分区配置")
    code = "transfer_partition_config_to_other_biz"
    bound_service = TransferPartitionConfigToOtherBiz
