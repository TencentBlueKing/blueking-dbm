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

from typing import Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence

from django.utils.translation import gettext_lazy as _

from backend.db_meta.dataclass import DBModuleComponentVersion, LayerVersion, VersionInfo
from backend.db_meta.enums import AccessLayer, ClusterMachineAccessTypeDefine, MachineType
from backend.db_meta.exceptions import DBModuleVersionException, DBModuleVersionNotSetException
from backend.db_meta.models import DBModule
from backend.db_package.models import DBVersion, Package
from backend.flow.consts import MediumEnum

# 组件绑定的介质包类型。TenDBCluster 的存储/接入介质在发行版上挂的 db_type 也是 MySQL。
MODULE_COMPONENT_PKG_TYPE: Dict[str, str] = {
    MachineType.SINGLE.value: MediumEnum.MySQL.value,
    MachineType.BACKEND.value: MediumEnum.MySQL.value,
    MachineType.REMOTE.value: MediumEnum.MySQL.value,
    MachineType.PROXY.value: MediumEnum.MySQLProxy.value,
    MachineType.SPIDER.value: MediumEnum.Spider.value,
    MachineType.SQLSERVER_SINGLE.value: MediumEnum.Sqlserver.value,
    MachineType.SQLSERVER_HA.value: MediumEnum.Sqlserver.value,
}


class PackageOs(NamedTuple):
    """版本介质包支持的操作系统。os_names 为空列表表示不限制操作系统。"""

    os_type: str
    os_names: List[str]
    enable: bool


def version_package_os(db_version_ids: Iterable[int]) -> Dict[int, PackageOs]:
    """各版本介质包支持的操作系统，停用的介质包也算，没有介质包的版本不在结果里。

    一个版本只允许上传一个介质包，有多个时取最早上传的那个。
    """
    packages = (
        Package.objects.filter(db_version_id__in=set(db_version_ids))
        .order_by("id")
        .values_list("db_version_id", "permit_os_type", "permit_os", "enable")
    )
    result = {}
    for db_version_id, os_type, os_names, enable in packages:
        result.setdefault(db_version_id, PackageOs(os_type, list(os_names or []), enable))
    return result


def effective_permit_os(layer: DBModuleComponentVersion, package_os: Mapping[int, PackageOs]) -> Optional[List[str]]:
    """模块这一层实际允许的操作系统。

    指定范围时用模块上保存的列表；跟随版本包时用介质包的列表，空列表表示不限制。
    跟随版本包但查不到这个操作系统类型的介质包时返回 None。
    """
    if not layer.follow_package:
        return list(layer.permit_os)

    package = package_os.get(layer.db_version_id)
    if not package or package.os_type != layer.permit_os_type:
        return None
    return package.os_names


def resolve_layer_versions(
    bindings: Mapping[int, Mapping[str, DBModuleComponentVersion]], source: str
) -> Dict[int, Dict[str, LayerVersion]]:
    """批量把组件绑定展开成 LayerVersion，版本和介质包各查一次。

    bindings 的 key 由调用方决定，模块传模块 ID，集群快照传集群 ID，返回时原样保留。
    """
    version_ids = {binding.db_version_id for layers in bindings.values() for binding in layers.values()}
    versions = DBVersion.objects.select_related("version_series").in_bulk(version_ids)
    package_os = version_package_os(version_ids)

    result = {}
    for key, layers in bindings.items():
        result[key] = {}
        for component, binding in layers.items():
            db_version = versions.get(binding.db_version_id)
            result[key][component] = LayerVersion(
                component=component,
                binding=binding,
                effective_permit_os=effective_permit_os(binding, package_os),
                version=VersionInfo.from_db_version(db_version) if db_version else None,
                source=source,
            )
    return result


def get_modules_layer_versions(modules: Sequence[DBModule]) -> Dict[int, Dict[str, LayerVersion]]:
    """批量取模块各组件当前绑定的版本。

    返回 {模块ID: {组件名: LayerVersion}}，例如 {1: {"backend": LayerVersion, "proxy": LayerVersion}}。
    没设置版本的模块（存量模块、未接入版本管理的集群类型）对应空字典。
    """
    return resolve_layer_versions({module.db_module_id: module.current_db_version for module in modules}, "module")


def get_module_versions(db_module: DBModule) -> Dict[str, LayerVersion]:
    """单个模块各组件当前绑定的版本，返回 {组件名: LayerVersion}，没设置版本时为空字典。"""
    return get_modules_layer_versions([db_module])[db_module.db_module_id]


def get_module_layer_version(db_module: DBModule, access_layer: str) -> Optional[LayerVersion]:
    """模块某一层（AccessLayer.STORAGE / AccessLayer.PROXY）当前绑定的版本，这一层没设置版本时返回 None。"""
    component = layer_component(db_module.cluster_type, access_layer)
    return get_module_versions(db_module).get(component)


def get_layer_package(db_module_id: int, access_layer: str) -> Package:
    """部署时模块某一层要安装的介质包，即这一层绑定版本的介质包，版本或介质包已停用也照常使用。

    这一层还没绑定版本时抛 DBModuleVersionNotSetException，需要兼容存量模块时请用 get_layer_package_or_latest。
    绑定了版本但版本下没有介质包时抛 DBModuleVersionException。
    """
    db_module = DBModule.objects.get(db_module_id=db_module_id)
    component = layer_component(db_module.cluster_type, access_layer)
    layer = db_module.current_db_version.get(component)
    if not layer:
        raise DBModuleVersionNotSetException(message=_("模块 {} 的 {} 尚未设置版本").format(db_module_id, component))

    # 一个版本只允许上传一个介质包，有多个时取最早上传的那个
    package = Package.objects.filter(db_version_id=layer.db_version_id).order_by("id").first()
    if not package:
        raise DBModuleVersionException(
            message=_("模块 {} 的 {} 绑定的版本 {} 没有介质包").format(db_module_id, component, layer.db_version_id)
        )
    return package


def get_layer_package_or_latest(
    db_module_id: int,
    access_layer: str,
    version: Optional[str] = None,
    pkg_type: Optional[str] = None,
    db_type: Optional[str] = None,
) -> Package:
    """部署时模块某一层要安装的介质包，兼容还没设置版本的存量模块。

    这一层绑定了版本时同 get_layer_package；还没绑定版本时按老逻辑，
    取 version（部署配置里的版本系列，proxy 传 latest）、pkg_type、db_type 的最新介质包。
    这三个兜底参数有一个为空就不兜底，照常抛 DBModuleVersionNotSetException。
    """
    try:
        return get_layer_package(db_module_id, access_layer)
    except DBModuleVersionNotSetException:
        if not version or not pkg_type or not db_type:
            raise
        return Package.get_latest_package(version=version, pkg_type=pkg_type, db_type=db_type)


def check_deploy_package(db_module_id: int, access_layer: str, dbconfig_version: Optional[str] = None) -> None:
    """提单时校验模块这一层可以部署，存量模块这一层还没绑定版本时跳过。

    dbconfig_version 是部署配置里的版本（系列名）。安装时的配置仍按它从 dbconfig 读取，
    所以传入时要求与绑定版本介质包的系列一致。
    """
    try:
        package = get_layer_package(db_module_id, access_layer)
    except DBModuleVersionNotSetException:
        return

    if dbconfig_version is not None and package.version != dbconfig_version:
        raise DBModuleVersionException(
            message=_("模块 {} 绑定版本的系列 {} 与部署配置中的版本 {} 不一致").format(db_module_id, package.version, dbconfig_version)
        )


def validate_components(components: Mapping[str, DBModuleComponentVersion], allow_disabled: bool = False) -> None:
    """校验各组件绑定的版本可用、介质类型匹配、操作系统在介质包范围内。

    新增绑定要求版本和介质包都已启用；修改存量绑定时传 allow_disabled=True，停用的版本和介质包也允许。
    """
    version_ids = {layer.db_version_id for layer in components.values()}
    versions = DBVersion.objects.in_bulk(version_ids)
    package_os = version_package_os(version_ids)
    for component, layer in components.items():
        db_version, package = versions.get(layer.db_version_id), package_os.get(layer.db_version_id)
        _validate_layer(component, layer, db_version, package, allow_disabled)


def _validate_layer(
    component: str,
    layer: DBModuleComponentVersion,
    db_version: Optional[DBVersion],
    package: Optional[PackageOs],
    allow_disabled: bool,
) -> None:
    version_id = layer.db_version_id
    if not db_version:
        raise DBModuleVersionException(message=_("版本 {} 不存在").format(version_id))
    if not db_version.enable and not allow_disabled:
        raise DBModuleVersionException(message=_("版本 {} 未启用").format(version_id))

    pkg_type = (db_version.distribution_snapshot or {}).get("pkg_type", "")
    if pkg_type != MODULE_COMPONENT_PKG_TYPE.get(component):
        raise DBModuleVersionException(message=_("组件 {} 不能绑定介质类型 {} 的版本 {}").format(component, pkg_type, version_id))

    if not package or package.os_type != layer.permit_os_type:
        raise DBModuleVersionException(message=_("版本 {} 没有 {} 类型的介质包").format(version_id, layer.permit_os_type))
    if not package.enable and not allow_disabled:
        raise DBModuleVersionException(message=_("版本 {} 的介质包未启用").format(version_id))

    # 介质包不限制操作系统时，模块指定任意操作系统都允许
    if not package.os_names:
        return

    rejected = [name for name in layer.permit_os if name not in package.os_names]
    if rejected:
        raise DBModuleVersionException(message=_("操作系统 {} 不在版本 {} 介质包的范围内").format(",".join(rejected), version_id))


def storage_version_series(modules: Sequence) -> Dict[int, str]:
    """各模块存储层版本的系列名。这一层还没设置版本时为空字符串。"""
    layer_versions = get_modules_layer_versions(modules)
    series = {}
    for module in modules:
        storage = layer_versions[module.db_module_id].get(layer_component(module.cluster_type, AccessLayer.STORAGE))
        series[module.db_module_id] = storage.version.version_series if storage and storage.version else ""
    return series


def describe_module_version(module) -> Dict[str, Dict]:
    return describe_modules_version([module]).get(module.db_module_id, {})


def describe_modules_version(modules: Sequence) -> Dict[int, Dict[str, Dict]]:
    """批量展开模块各组件的版本信息，给接口展示用。

    返回示例: {模块ID: {"proxy": {...}, "backend": {...}}}，未设置版本的模块对应空字典。
    """
    return {
        module_id: {component: _describe_layer(layer) for component, layer in layers.items()}
        for module_id, layers in get_modules_layer_versions(modules).items()
    }


def _describe_layer(layer: LayerVersion) -> Dict:
    version = layer.version
    return {
        **layer.binding.to_dict(),
        "follow_package": layer.binding.follow_package,
        "effective_permit_os": layer.effective_permit_os,
        # 版本已被删除时只返回模块上保存的字段
        "distribution": version.distribution if version else "",
        "version_series": version.version_series if version else "",
        "version_name": version.version_name if version else "",
        "full_version": version.full_version if version else "",
    }


def layer_component(cluster_type: str, access_layer: str) -> Optional[str]:
    """模块某一层对应的组件名，例如主从的存储层是 backend、TenDBCluster 的接入层是 spider。"""
    return ClusterMachineAccessTypeDefine.get(cluster_type, {}).get(access_layer)
