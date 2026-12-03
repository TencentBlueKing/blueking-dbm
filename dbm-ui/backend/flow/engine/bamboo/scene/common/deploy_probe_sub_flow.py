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
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, cast

from bamboo_engine.builder import SubProcess
from django.utils.translation import gettext as _

from backend import env
from backend.core.consts import BK_PKG_INSTALL_PATH
from backend.flow.consts import ExecuteShellScriptUser
from backend.flow.engine.bamboo.scene.common.builder import SubBuilder
from backend.flow.engine.bamboo.scene.common.get_file_list import GetFileList
from backend.flow.plugins.components.collections.common.exec_shell_script import ExecuteShellScriptComponent
from backend.flow.plugins.components.collections.common.probe_exec_shell_script import ProbeExecuteShellScriptComponent
from backend.flow.plugins.components.collections.mysql.trans_flies import TransFileComponent
from backend.flow.utils.mysql.mysql_act_dataclass import DownloadMediaKwargs

# 探针介质包统一下发到 /data/install，解压后目录为 /home/mysql/dbha-v2
_PROBE_INSTALL_DIR = BK_PKG_INSTALL_PATH
_HOME_MYSQL_DIR = "/home/mysql"
_PROBE_DIR = f"{_HOME_MYSQL_DIR}/dbha-v2"

# 探针变更操作的机器级互斥锁：脚本在目标机执行，锁文件在目标机 /tmp 下，
# 保证同一机器上的 stop/解压/gen-config/start 整体串行。锁文件不删除，
# 避免多进程锁不同 inode 导致互斥失效；进程退出时内核自动释放锁。
# fd 200：dbha-v2 的 start-probe.sh 使用 fd 8/9 作为 action lock，此处避开避免冲突。
_PROBE_LOCK_FILE = "/tmp/dbha-probe.lock"
_PROBE_LOCK_WAIT_SECONDS = 30
_PROBE_LOCK_FD = 200


def _probe_lock_script() -> str:
    """生成 flock 加锁脚本片段；调用方需把 stop+解压+gen-config+start 整体放在锁内。"""
    return f"""LOCK_FILE="{_PROBE_LOCK_FILE}"
exec {_PROBE_LOCK_FD}>"$LOCK_FILE"
if ! flock -w {_PROBE_LOCK_WAIT_SECONDS} {_PROBE_LOCK_FD}; then
    echo "ERROR: another probe operation holds the lock, timeout {_PROBE_LOCK_WAIT_SECONDS}s"
    exit 1
fi
"""


def _probe_extract_script(probe_pkg_name: str) -> str:
    """生成探针介质包解压脚本片段（rm -rf 旧目录 + tar 解压），调用方需保证已加锁。"""
    return f"""INSTALL_DIR="{_PROBE_INSTALL_DIR}"
PROBE_PACKAGE="${{INSTALL_DIR}}"'/{probe_pkg_name}'

if [ ! -f "$PROBE_PACKAGE" ]; then
    echo "ERROR: probe package not found: $PROBE_PACKAGE"
    exit 1
fi

if [ -d "{_PROBE_DIR}" ]; then
    echo "Removing existing probe directory: {_PROBE_DIR}"
    rm -rf "{_PROBE_DIR}"
fi

mkdir -p "{_PROBE_DIR}"
tar -xzf "$PROBE_PACKAGE" -C "{_PROBE_DIR}" --strip-components=1

if [ ! -d "{_PROBE_DIR}" ]; then
    echo "ERROR: Probe directory not found after extraction: {_PROBE_DIR}"
    exit 1
fi

echo "probe package extracted to {_PROBE_DIR}"
"""


def _probe_stop_commands() -> str:
    """生成停止旧探针的脚本片段（目录不存在时跳过）。"""
    return f"""if [ -d "{_PROBE_DIR}" ]; then
    cd "{_PROBE_DIR}"
    ./stop-probe.sh
fi
"""


def _probe_gen_config_start_commands(metadata_args: str = "") -> str:
    """生成 gen-config + start-probe.sh + health 脚本片段；metadata_args 非空时为指定元数据模式。"""
    # 子 shell 中关闭锁 fd，避免 start-probe.sh 启动的守护进程继承锁导致锁无法释放
    return f"""cd "{_PROBE_DIR}"

./bin/dbha-probe gen-config --admin-endpoints '${{ADMIN_ENDPOINTS}}'{metadata_args} -o etc/probe.yaml
( exec {_PROBE_LOCK_FD}>&-; ./start-probe.sh )

./bin/dbha-probe health
ps -ef | grep dbha-probe
"""


def _add_probe_download_act(sp: SubBuilder, bk_cloud_id: int, ips: List[str]) -> str:
    """下发探针介质包（锁外，TransFileComponent 无法与 shell 脚本合并，且不触碰探针目录）。"""
    probe_file_list, probe_pkg_name = GetFileList.get_dbha_v2_probe_package()
    sp.add_act(
        act_name=_("下发探针介质包"),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(DownloadMediaKwargs(bk_cloud_id=bk_cloud_id, exec_ip=ips, file_list=probe_file_list)),
    )
    return probe_pkg_name


def _probe_passwd_env_name(index: int) -> str:
    """第 index 条 metadata 的密码环境变量名。"""
    return f"DBHA_META_PWD_{index}"


def _render_passwd_exports(metadata: List[ProbeInstanceMetadata]) -> str:
    """为每条 metadata 生成 export 行；值用单引号包裹并对内部单引号转义。"""
    lines = []
    for index, item in enumerate(metadata):
        quoted = "'" + item.passwd.replace("'", "'\\''") + "'"
        lines.append(f"export {_probe_passwd_env_name(index)}={quoted}")
    return "\n".join(lines)


def probe_install_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针安装子流程包含：下发介质包 + 解压到目标目录。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要安装探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    probe_file_list, probe_pkg_name = GetFileList.get_dbha_v2_probe_package()

    # 下发探针介质包到目标机器 /data/install/
    sp.add_act(
        act_name=_("下发探针介质包"),
        act_component_code=TransFileComponent.code,
        kwargs=asdict(
            DownloadMediaKwargs(
                bk_cloud_id=bk_cloud_id,
                exec_ip=ips,
                file_list=probe_file_list,
            )
        ),
    )

    # 解压介质包到 /home/mysql/dbha-v2
    install_script = f"""#!/bin/bash
set -e

INSTALL_DIR="{_PROBE_INSTALL_DIR}"
PROBE_PACKAGE="${{INSTALL_DIR}}"'/{probe_pkg_name}'

if [ ! -f "$PROBE_PACKAGE" ]; then
    echo "ERROR: probe package not found: $PROBE_PACKAGE"
    exit 1
fi

if [ -d "{_PROBE_DIR}" ]; then
    echo "Removing existing probe directory: {_PROBE_DIR}"
    rm -rf "{_PROBE_DIR}"
fi

mkdir -p "{_PROBE_DIR}"

tar -xzf "$PROBE_PACKAGE" -C "{_PROBE_DIR}" --strip-components=1

if [ ! -d "{_PROBE_DIR}" ]; then
    echo "ERROR: Probe directory not found after extraction: {_PROBE_DIR}"
    exit 1
fi

echo "probe package extracted to {_PROBE_DIR}"
"""

    sp.add_act(
        act_name=_("解压探针介质包"),
        act_component_code=ExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": install_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
    )

    return sp.build_sub_process(sub_name=_("探针安装"))


def probe_start_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
    error_ignorable: bool = False,
) -> SubProcess:
    """
    探针启动子流程包含：生成配置文件 + 启动探针 + 检查探针健康状态。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要启动探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    # 启动探针，ADMIN_ENDPOINTS 由探针专属执行组件(ProbeExecuteShellScriptComponent)
    # 在运行时动态查询并替换，避免部署流程较长导致编排期固化的端点过期
    start_script = f"""#!/bin/bash
set -e

if [ ! -d "{_PROBE_DIR}" ]; then
    echo "probe not deployed on this host, skip start"
    exit 0
fi

cd "{_PROBE_DIR}"

./bin/dbha-probe gen-config --admin-endpoints '${{ADMIN_ENDPOINTS}}' -o etc/probe.yaml

./start-probe.sh

./bin/dbha-probe health
ps -ef | grep dbha-probe
"""

    sp.add_act(
        act_name=_("生成配置并启动探针"),
        act_component_code=ProbeExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": start_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
        error_ignorable=error_ignorable,
    )

    return sp.build_sub_process(sub_name=_("探针启动"))


def probe_restart_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针重启子流程包含：停止探针 + 生成配置文件 + 启动探针 + 检查探针健康状态。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要重启探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    # 重启探针，ADMIN_ENDPOINTS 由探针专属执行组件(ProbeExecuteShellScriptComponent)
    # 在运行时动态查询并替换，避免部署流程较长导致编排期固化的端点过期
    restart_script = f"""#!/bin/bash
set -e

if [ ! -d "{_PROBE_DIR}" ]; then
    echo "probe not deployed on this host, skip restart"
    exit 0
fi

cd "{_PROBE_DIR}"

./stop-probe.sh
./bin/dbha-probe gen-config --admin-endpoints '${{ADMIN_ENDPOINTS}}' -o etc/probe.yaml
./start-probe.sh

./bin/dbha-probe health
ps -ef | grep dbha-probe
"""

    sp.add_act(
        act_name=_("停止探针并再启动探针"),
        act_component_code=ProbeExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": restart_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
    )

    return sp.build_sub_process(sub_name=_("探针重启"))


def probe_stop_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针停止子流程包含：停止探针进程 + 检查探针健康状态。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要停止探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    # 停止探针
    stop_script = f"""#!/bin/bash
set -e

if [ ! -d "{_PROBE_DIR}" ]; then
    echo "probe not deployed on this host, skip stop"
    exit 0
fi

cd "{_PROBE_DIR}"

./stop-probe.sh

./bin/dbha-probe health
ps -ef | grep dbha-probe
"""

    sp.add_act(
        act_name=_("停止探针进程"),
        act_component_code=ExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": stop_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
    )

    return sp.build_sub_process(sub_name=_("探针停止"))


def probe_remove_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针目录清理子流程：删除探针安装目录，删除一并下发到 /data/install 的介质包。
    仅清理探针相关文件，不影响其它业务目录。
    当 ENABLE_DBHA_V2=False 时禁用该子流程。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要清理探针目录的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    remove_script = f"""#!/bin/bash
set -e

if [ -d "{_PROBE_DIR}" ]; then
    echo "Removing probe directory: {_PROBE_DIR}"
    rm -rf "{_PROBE_DIR}"
else
    echo "probe directory not found, skip remove: {_PROBE_DIR}"
fi

if [ -d "{_PROBE_INSTALL_DIR}" ]; then
    echo "Removing probe packages under: {_PROBE_INSTALL_DIR}"
    rm -f "{_PROBE_INSTALL_DIR}"/*-probe.tar.gz
else
    echo "install directory not found, skip remove: {_PROBE_INSTALL_DIR}"
fi

echo "probe directory cleared"
"""

    sp.add_act(
        act_name=_("清理探针目录及介质包"),
        act_component_code=ExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": remove_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
    )

    return sp.build_sub_process(sub_name=_("探针目录清理"))


def probe_upgrade_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针升级合成子流程：stop + install + start（单 act + 机器锁串行）。

    下发介质包为独立 act（锁外，TransFileComponent 无法与 shell 合并）；
    stop → 解压 → gen-config → start 合并为一个 act，在同一把机器锁内执行，
    避免同一机器上多个流程并发时 rm -rf 与 start 交错导致目录损坏。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: 流程全局数据（global_data）
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要升级探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    # 下发最新介质包（锁外，不触碰探针目录）
    probe_pkg_name = _add_probe_download_act(sp, bk_cloud_id, ips)

    # 锁内一个 act：stop → 解压 → gen-config(admin) → start → health
    upgrade_script = f"""#!/bin/bash
set -e

{_probe_lock_script()}
{_probe_stop_commands()}
{_probe_extract_script(probe_pkg_name)}
{_probe_gen_config_start_commands()}
"""

    sp.add_act(
        act_name=_("升级探针"),
        act_component_code=ProbeExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": upgrade_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
    )

    return sp.build_sub_process(sub_name=_("探针升级"))


def deploy_probe_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针部署合成子流程：install + start（单 act + 机器锁串行）。

    下发介质包为独立 act（锁外）；解压 → gen-config(admin) → start 合并为一个 act，
    在同一把机器锁内执行，避免与同机其它探针流程并发时目录被交叉删除/覆盖。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要部署探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    # 下发介质包（锁外，不触碰探针目录）
    probe_pkg_name = _add_probe_download_act(sp, bk_cloud_id, ips)

    # 锁内一个 act：解压 → gen-config(admin) → start → health
    deploy_script = f"""#!/bin/bash
set -e

{_probe_lock_script()}
{_probe_extract_script(probe_pkg_name)}
{_probe_gen_config_start_commands()}
"""

    sp.add_act(
        act_name=_("部署探针"),
        act_component_code=ProbeExecuteShellScriptComponent.code,
        kwargs={
            "bk_cloud_id": bk_cloud_id,
            "exec_ip": ips,
            "cluster": {"shell_command": deploy_script},
            "account_alias": ExecuteShellScriptUser.Mysql.value,
        },
    )

    return sp.build_sub_process(sub_name=_("探针部署"))


def probe_clean_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ips: List[str],
) -> SubProcess:
    """
    探针清理合成子流程：stop + remove。
    用于在标准化集群子流程等场景中，一次性完成停止探针+探针目录和介质包目录清理。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ips: 需要清理探针的机器 IP 列表
    """
    if not env.ENABLE_DBHA_V2:
        return

    sp = SubBuilder(root_id=root_id, data=data)

    # 停止探针进程
    sp.add_sub_pipeline(
        sub_flow=probe_stop_sub_flow(
            root_id=root_id,
            data=data,
            bk_cloud_id=bk_cloud_id,
            ips=ips,
        )
    )

    # 清理探针目录与介质包
    sp.add_sub_pipeline(
        sub_flow=probe_remove_sub_flow(
            root_id=root_id,
            data=data,
            bk_cloud_id=bk_cloud_id,
            ips=ips,
        )
    )

    return sp.build_sub_process(sub_name=_("探针清理"))


# cloud_id/biz_id 允许为 0，不做值校验
_PROBE_METADATA_REQUIRED_STR_FIELDS = ("cluster_type", "machine_type", "access_layer", "ip", "passwd")


@dataclass
class ProbeInstanceMetadata:
    """
    探针实例元数据条目，由业务流程在编排期构造，通过指定元数据传入给相应子流程。
    """

    # 必填项
    cloud_id: int
    biz_id: int
    cluster_type: str
    machine_type: str
    access_layer: str
    ip: str
    port: int
    passwd: str

    # 选填项
    user: str = ""
    cluster_id: Optional[int] = None
    status: Optional[str] = None
    instance_role: Optional[str] = None
    spider_role: Optional[str] = None

    def __post_init__(self):
        for field_name in _PROBE_METADATA_REQUIRED_STR_FIELDS:
            if not getattr(self, field_name):
                raise ValueError(f"probe metadata field [{field_name}] must not be empty")
        if self.port <= 0:
            raise ValueError(f"probe metadata field [port] must be positive, ip: {self.ip}")


def _render_gen_config_metadata_args(metadata: List[ProbeInstanceMetadata]) -> str:
    """
    将元数据列表渲染为 gen-config 的命令行参数：每条元数据生成一个重复的 --instance 参数。

    gen-config 本地模式规则：只要定义了实例组，就会整体替换已有 groups，因此调用方
    必须一次性传入该机器的全量实例（禁止分批/增量）。

    参数值用单引号包裹并对内部单引号做 shell 转义，防止 passwd 含特殊字符时破坏脚本语法；
    单引号内的 $ 不会被 shell 展开。选填字段为空时不传入，由 gen-config 按空值处理。
    """
    if not metadata:
        return ""

    field_names = (
        "cloud_id",
        "biz_id",
        "cluster_id",
        "cluster_type",
        "machine_type",
        "access_layer",
        "ip",
        "port",
        "user",
        "status",
        "instance_role",
        "spider_role",
    )
    args = []
    for index, item in enumerate(metadata):
        pairs = [f"{name}={getattr(item, name)}" for name in field_names if getattr(item, name) not in (None, "")]
        # 密码不写入脚本，改为引用脚本中 export 的局部变量
        pairs.append(f"passwd_env={_probe_passwd_env_name(index)}")
        quoted = "'" + ",".join(pairs).replace("'", "'\\''") + "'"
        args.append(f" --instance {quoted}")
    return "".join(args)


def _validate_ip_metadata_map(
    ip_metadata_map: Dict[str, List[ProbeInstanceMetadata]],
) -> Dict[str, List[ProbeInstanceMetadata]]:
    """校验 ip -> metadata 组合：ip 非空、metadata 非空、每条元数据字段完整；返回规范化后的 map。"""
    if not ip_metadata_map:
        raise ValueError("probe ip_metadata_map must not be empty")
    normalized: Dict[str, List[ProbeInstanceMetadata]] = {}
    for ip, metadata_list in ip_metadata_map.items():
        if not ip:
            raise ValueError("probe ip_metadata_map contains empty ip")
        if not metadata_list:
            raise ValueError(f"probe metadata for ip [{ip}] must not be empty")
        normalized[ip] = [
            m if isinstance(m, ProbeInstanceMetadata) else ProbeInstanceMetadata(**cast(Dict, m))
            for m in metadata_list
        ]
        for item in normalized[ip]:
            if not item.ip:
                raise ValueError(f"probe metadata ip must not be empty, target ip: {ip}")
            if item.ip != ip:
                raise ValueError(f"probe metadata ip [{item.ip}] does not match target ip [{ip}]")
    return normalized


def probe_start_with_metadata_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ip_metadata_map: Dict[str, List[ProbeInstanceMetadata]],
    error_ignorable: bool = False,
) -> SubProcess:
    """
    指定元数据同步探针配置并启动子流程。
    适用场景：存量已部署探针机器的配置刷新，比如：扩容，迁移等。无需重新部署探针，只做配置同步。
    子流程步骤：停止探针 + 按指定元数据同步探针配置 + 启动探针 + 检查探针健康状态。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ip_metadata_map: {ip: 该机器的全量 ProbeInstanceMetadata}，一一对应、不可为空
    :param error_ignorable: 节点失败是否可忽略
    """
    if not env.ENABLE_DBHA_V2:
        return

    ip_metadata_map = _validate_ip_metadata_map(ip_metadata_map)

    sp = SubBuilder(root_id=root_id, data=data)
    acts_list = []
    for ip, metadata in ip_metadata_map.items():
        metadata_args = _render_gen_config_metadata_args(metadata)
        start_script = f"""#!/bin/bash
set -e

{_probe_lock_script()}
{_render_passwd_exports(metadata)}
if [ ! -d "{_PROBE_DIR}" ] || [ ! -x "{_PROBE_DIR}/bin/dbha-probe" ]; then
    echo "ERROR: probe not deployed on this host"
    exit 1
fi

cd "{_PROBE_DIR}"

./stop-probe.sh
./bin/dbha-probe gen-config --admin-endpoints '${{ADMIN_ENDPOINTS}}'{metadata_args} -o etc/probe.yaml
( exec {_PROBE_LOCK_FD}>&-; ./start-probe.sh )

./bin/dbha-probe health
ps -ef | grep dbha-probe
"""
        acts_list.append(
            {
                "act_name": _("启动探针并同步指定元数据-{}").format(ip),
                "act_component_code": ProbeExecuteShellScriptComponent.code,
                "kwargs": {
                    "bk_cloud_id": bk_cloud_id,
                    "exec_ip": [ip],
                    "cluster": {"shell_command": start_script},
                    "account_alias": ExecuteShellScriptUser.Mysql.value,
                },
                "error_ignorable": error_ignorable,
            }
        )
    sp.add_parallel_acts(acts_list=acts_list)

    return sp.build_sub_process(sub_name=_("启动探针（指定元数据）"))


def deploy_probe_with_metadata_sub_flow(
    root_id: str,
    data: Dict,
    bk_cloud_id: int,
    ip_metadata_map: Dict[str, List[ProbeInstanceMetadata]],
) -> SubProcess:
    """
    指定元数据部署探针子流程（单 act + 机器锁串行）。
    适用场景：不论是否部署过探针，都拉取最新介质包重新做一次部署，配置使用调用方指定的元数据。
    子流程步骤：下发介质包（锁外） + 锁内 stop → 解压 → gen-config(指定元数据) → start → health。
    当 ENABLE_DBHA_V2=False 时禁用该子流程，需要在调用处也增加该校验。

    :param root_id: 流程 root_id
    :param data: global_data
    :param bk_cloud_id: 云区域 ID
    :param ip_metadata_map: {ip: 该机器的全量 ProbeInstanceMetadata}，一一对应、不可为空
    """
    if not env.ENABLE_DBHA_V2:
        return

    ip_metadata_map = _validate_ip_metadata_map(ip_metadata_map)

    sp = SubBuilder(root_id=root_id, data=data)

    # 下发介质包（锁外，不触碰探针目录）
    probe_pkg_name = _add_probe_download_act(sp, bk_cloud_id, list(ip_metadata_map.keys()))

    # 按 IP 并行：每个机器的 act 脚本只含该机器 metadata
    acts_list = []
    for ip, metadata in ip_metadata_map.items():
        metadata_args = _render_gen_config_metadata_args(metadata)
        deploy_script = f"""#!/bin/bash
set -e

{_probe_lock_script()}
{_render_passwd_exports(metadata)}
{_probe_stop_commands()}
{_probe_extract_script(probe_pkg_name)}
{_probe_gen_config_start_commands(metadata_args)}
"""
        acts_list.append(
            {
                "act_name": _("部署探针（指定元数据）-{}").format(ip),
                "act_component_code": ProbeExecuteShellScriptComponent.code,
                "kwargs": {
                    "bk_cloud_id": bk_cloud_id,
                    "exec_ip": [ip],
                    "cluster": {"shell_command": deploy_script},
                    "account_alias": ExecuteShellScriptUser.Mysql.value,
                },
            }
        )
    sp.add_parallel_acts(acts_list=acts_list)

    return sp.build_sub_process(sub_name=_("部署探针（指定元数据）"))
