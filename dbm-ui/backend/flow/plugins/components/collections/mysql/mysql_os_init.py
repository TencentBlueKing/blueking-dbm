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

import base64
import copy
import re

from django.utils.translation import gettext as _
from jinja2.sandbox import SandboxedEnvironment as Environment
from pipeline.component_framework.component import Component

from backend import env
from backend.components import DBPrivManagerApi, JobApi
from backend.db_meta.models import Machine
from backend.db_proxy.reverse_api.common.impl import list_nginx_addrs
from backend.flow.consts import DBA_ROOT_USER, DEFAULT_INSTANCE, MySQLPrivComponent, UserName
from backend.flow.plugins.components.collections.common.base_service import BkJobService
from backend.flow.utils.script_template import fast_execute_script_common_kwargs
from backend.utils.string import base64_encode

cpl = re.compile("<ctx>(?P<context>.+?)</ctx>")

cenos_script_content = """
    #/bin/bash
    FOUND=$(grep nofile /etc/security/limits.conf |grep -v "#")
    if [ ! -z "$FOUND" ]; then
        sed -i '/ nofile /s/^/#/' /etc/security/limits.conf
    fi
    PKGS=("perl" "perl-Digest-MD5" "perl-Test-Simple" "perl-DBI" "perl-DBD-MySQL" "perl-Data-Dumper" "perl-Encode" "perl-Time-HiRes" "perl-JSON")
    for pkg in  ${PKGS[@]}
    do
        if rpm -q ${pkg} &> /dev/null;then
            echo "$pkg already install"
            continue
        fi
        yum install -y ${pkg}
    done
    ret=`perldoc -l Digest::MD5`
    if [[  $ret =~ "No documentation found" ]]
    then
        echo "not not find Digest::MD5"
    fi
    ret=`perldoc -l Data::Dumper`
    if [[  $ret =~ "No documentation found" ]]
    then
        echo "not not find Data::Dumper"
    fi
    ret=`perldoc -l  JSON`
    if [[  $ret =~ "No documentation found" ]]
    then
        echo "not not find JSON"
    fi
    ret=`perldoc -l  DBD::mysql`
    if [[  $ret =~ "No documentation found" ]]
    then
        echo "not not find DBD::mysql"
    fi
    ret=`perldoc -l  DBI`
    if [[  $ret =~ "No documentation found" ]]
    then
        echo "not not find DBI"
    fi
    ret=`perldoc -l Encode`
    if [[  $ret =~ "No documentation found" ]]
    then
        echo "not not find Encode"
    fi
"""  # noqa


class MySQLOsInit(BkJobService):
    def __get_exec_ips(self, kwargs, trans_data) -> list:
        """
        获取需要执行的ip list
        """
        # 拼接节点执行ip所需要的信息，ip信息统一用list处理拼接
        if kwargs.get("get_trans_data_ip_var"):
            exec_ips = self.splice_exec_ips_list(pool_ips=getattr(trans_data, kwargs["get_trans_data_ip_var"]))
        else:
            exec_ips = self.splice_exec_ips_list(ticket_ips=kwargs["exec_ip"])

        return exec_ips

    def _execute(self, data, parent_data) -> bool:
        trans_data = data.get_one_of_inputs("trans_data")
        kwargs = data.get_one_of_inputs("kwargs")
        os_name = "centos"  # kwargs["os_name"]
        if re.search("centos", os_name, re.I) is not None:
            script_content = cenos_script_content
        else:
            # 待补充其他os的初始化脚本
            script_content = cenos_script_content

        exec_ips = self.__get_exec_ips(kwargs=kwargs, trans_data=trans_data)
        target_ip_info = [{"bk_cloud_id": kwargs["bk_cloud_id"], "ip": ip} for ip in exec_ips]
        body = {
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "task_name": "DBM_MySQL_OS_Init",
            "script_content": base64_encode(script_content),
            "script_language": 1,
            "target_server": {"ip_list": target_ip_info},
        }
        self.log_info("ready start task with body {}".format(body))

        common_kwargs = copy.deepcopy(fast_execute_script_common_kwargs)
        common_kwargs["account_alias"] = DBA_ROOT_USER

        resp = JobApi.fast_execute_script({**common_kwargs, **body}, raw=True)
        self.log_info(f"fast execute script response: {resp}")
        self.log_info(f"job url: {self.__url__(resp['data']['job_instance_id'])}")
        # 传入调用结果，并单调监听任务状态
        data.outputs.ext_result = resp
        data.outputs.exec_ips = exec_ips
        return True


class MySQLOsInitComponent(Component):
    name = __name__
    code = "mysql_os_init"
    bound_service = MySQLOsInit


# 异步 I/O（AIO）操作的最大并发请求数
# fs.aio-max-nr=1024000
os_sysctl_init = """
    #/bin/bash
    egrep "^mysql" /etc/group >& /dev/null
    if [ $? -ne 0 ]
    then
    groupadd mysql -g 202
    fi
    id mysql >& /dev/null
    if [ $? -ne 0 ]
    then
            useradd -m -d /home/mysql -g 202 -G users -u 30019 mysql
            chage -M 99999 mysql
            if [ ! -d /home/mysql ];
            then
                    mkdir -p /home/mysql
            fi
            chmod 755 /home/mysql
            usermod -d /home/mysql mysql
    fi
    # if there is a mysql user an error will be reported in the previous step
    # and home mysql will not be created so make a judgment and create home mysql
    if [ ! -d /data ];
    then
        mkdir -p /data1/data/
        ln -s /data1/data/ /data
    fi
    if [ ! -d /data1 ];
    then
        mkdir -p /data/data1/
        ln -s /data/data1 /data1
    fi
    mkdir -p /data1/dbha
    chown -R mysql /data1/dbha
    mkdir -p /data/dbha
    chown -R mysql /data/dbha
    mkdir -p /data/install
    chown -R mysql /home/mysql
    chown -R mysql /data/install
    chmod -R a+rwx /data/install
    rm -rf /home/mysql/install
    ln -s /data/install /home/mysql/install
    chown -R mysql /home/mysql/install
    mkdir -p /home/mysql/common_config
    chown -R mysql /home/mysql/common_config
    echo "mysql:{{mysql_os_password}}" | chpasswd
    FOUND=$(grep 'ulimit -n' /etc/profile)
    if [ -z "$FOUND" ]; then
            echo 'ulimit -n {{max_open_file}}' >> /etc/profile
    fi
    FOUND=$(grep 'fs.aio-max-nr' /etc/sysctl.conf)
    if [ -z "$FOUND" ];then
        echo "fs.aio-max-nr={{aio_max_nr}}" >> /etc/sysctl.conf
        /sbin/sysctl -p
    fi
    FOUND=$(grep 'export LC_ALL=en_US' /etc/profile)
    if [ -z "$FOUND" ]; then
            echo 'export LC_ALL=en_US' >> /etc/profile
    fi
    FOUND=$(grep 'export PATH=/usr/local/mysql/bin/:$PATH' /etc/profile)
    if [ -z "$FOUND" ]; then
            echo 'export PATH=/usr/local/mysql/bin/:$PATH' >> /etc/profile
    fi
"""  # noqa

# tcp_tw_recycle 在内核 4.12 中被移除
# tcp_timestamps=1 为的是解决客户端连接偶发出现 1s time-wait 出发 tcp syn 重传的超时问题
#  但旧内核不能同时设置 tcp_timestamps=1,tcp_tw_recycle=1, 对 NAT 网络环境会连接不稳定
# 目标值由 python 侧 calc_tcp_sysctl_targets 计算, shell 只负责判断新机器内核版本并设置
# 值为空表示不设置该参数
# net.ipv4.tcp_wan_timestamps 为定制内核参数, 与老机器和内核版本无关, 只要存在就设置为 1, 不存在由 shell 跳过
tcp_sysctl_init = """
    set_sysctl_param() {
        key=$1
        val=$2
        if [ -z "$val" ]; then
            echo "skip set ${key}: empty value"
            return 0
        fi
        proc_path="/proc/sys/$(echo ${key} | tr '.' '/')"
        if [ ! -e "$proc_path" ]; then
            echo "skip set ${key}: ${proc_path} not exist"
            return 0
        fi
        sed -i "/^[[:space:]]*${key}[[:space:]]*=/d" /etc/sysctl.conf
        echo "${key}=${val}" >> /etc/sysctl.conf
        /sbin/sysctl -w "${key}=${val}"
    }
    set_sysctl_param net.ipv4.tcp_wan_timestamps "{{tcp_wan_timestamps}}"
    kernel_release=$(uname -r)
    kernel_major=$(echo "$kernel_release" | cut -d'.' -f1)
    kernel_minor=$(echo "$kernel_release" | cut -d'.' -f2 | grep -oE '^[0-9]+')
    if echo "$kernel_major" | grep -qE '^[0-9]+$' && echo "$kernel_minor" | grep -qE '^[0-9]+$'; then
        kernel_num=$((kernel_major * 1000 + kernel_minor))
        if [ "$kernel_num" -ge 4012 ]; then
            echo "kernel ${kernel_release} >= 4.12"
            set_sysctl_param net.ipv4.tcp_timestamps "{{ge_412_tcp_timestamps}}"
            set_sysctl_param net.ipv4.tcp_tw_recycle "{{ge_412_tcp_tw_recycle}}"
        else
            echo "kernel ${kernel_release} < 4.12"
            set_sysctl_param net.ipv4.tcp_timestamps "{{lt_412_tcp_timestamps}}"
            set_sysctl_param net.ipv4.tcp_tw_recycle "{{lt_412_tcp_tw_recycle}}"
            # fallback: if old machine params are not collected, nothing is set above,
            # make sure the new machine does not end up with tcp_timestamps=1 and tcp_tw_recycle=1
            cur_ts=$(/sbin/sysctl -n net.ipv4.tcp_timestamps 2>/dev/null)
            cur_rc=$(/sbin/sysctl -n net.ipv4.tcp_tw_recycle 2>/dev/null)
            if [ "$cur_ts" = "1" ] && [ "$cur_rc" = "1" ]; then
                echo "current tcp_timestamps=1 and tcp_tw_recycle=1, force tcp_tw_recycle=0"
                set_sysctl_param net.ipv4.tcp_tw_recycle 0
            fi
        fi
    else
        echo "parse kernel version failed: ${kernel_release}, skip tcp sysctl init"
    fi
"""  # noqa


def calc_tcp_sysctl_targets(old_tcp_timestamps: str, old_tcp_tw_recycle: str) -> dict:
    """
    根据老机器的 tcp 参数, 计算新机器在不同内核下的目标值, 空字符串表示不设置
    1. 新机器内核 >= 4.12: 无脑设置 tcp_timestamps=1 (tcp_tw_recycle 已被移除)
    2. 新机器内核 < 4.12: 与老机器保持一致, 允许 ts=0,rc=1, 但不允许 tcp_timestamps=1 且 tcp_tw_recycle=1
       - 老机器 tcp_timestamps=1 时强制 tcp_tw_recycle=0 (含老机器内核 >= 4.12, tcp_tw_recycle 不存在的情况)
       - 老机器 tcp_timestamps 未知(未采集到)时均不设置, 由 shell 兜底检查新机器当前值
    3. tcp_wan_timestamps: 定制内核参数, 与老机器和内核版本无关, 存在即设置为 1 (不存在时由 shell 跳过)
    @param old_tcp_timestamps: 老机器 net.ipv4.tcp_timestamps, 纯数字字符串或空
    @param old_tcp_tw_recycle: 老机器 net.ipv4.tcp_tw_recycle, 纯数字字符串或空
    """
    lt_412_tcp_timestamps = old_tcp_timestamps
    lt_412_tcp_tw_recycle = old_tcp_tw_recycle
    if not old_tcp_timestamps:
        lt_412_tcp_tw_recycle = ""
    elif old_tcp_timestamps == "1":
        lt_412_tcp_tw_recycle = "0"

    return {
        "ge_412_tcp_timestamps": "1",
        "ge_412_tcp_tw_recycle": "",
        "lt_412_tcp_timestamps": lt_412_tcp_timestamps,
        "lt_412_tcp_tw_recycle": lt_412_tcp_tw_recycle,
        "tcp_wan_timestamps": "1",  # 5.4 以上内核，默认是 1 了
    }


class SysInit(BkJobService):
    def __get_exec_ips(self, kwargs, trans_data) -> list:
        """
        获取需要执行的ip list
        """
        # 拼接节点执行ip所需要的信息，ip信息统一用list处理拼接
        if kwargs.get("get_trans_data_ip_var"):
            exec_ips = self.splice_exec_ips_list(pool_ips=getattr(trans_data, kwargs["get_trans_data_ip_var"]))
        else:
            exec_ips = self.splice_exec_ips_list(ticket_ips=kwargs["exec_ip"])

        return exec_ips

    def _execute(self, data, parent_data) -> bool:
        trans_data = data.get_one_of_inputs("trans_data")
        kwargs = data.get_one_of_inputs("kwargs")
        aio_max_nr = 1024000
        max_open_file = 204800
        if kwargs.get("aio_max_nr"):
            aio_max_nr = kwargs["aio_max_nr"]
        if kwargs.get("max_open_file"):
            max_open_file = kwargs["max_open_file"]

        # 如果从从老机器获取max_open_file成功，则使用老实例的值
        old_tcp_timestamps = ""
        old_tcp_tw_recycle = ""
        try:
            if trans_data is not None:
                old_os_system_info = trans_data.system_info
                if isinstance(old_os_system_info, dict):
                    if "sys_max_open_file" in old_os_system_info:
                        max_open_file = old_os_system_info["sys_max_open_file"]
                    # 老机器的 tcp 参数, 仅接受纯数字, 参数不存在时为空
                    old_tcp_timestamps = str(old_os_system_info.get("tcp_timestamps", "")).strip()
                    old_tcp_tw_recycle = str(old_os_system_info.get("tcp_tw_recycle", "")).strip()
                    if not old_tcp_timestamps.isdigit():
                        old_tcp_timestamps = ""
                    if not old_tcp_tw_recycle.isdigit():
                        old_tcp_tw_recycle = ""
        except Exception:
            self.log_warning("get old_os_system_info failed in trans_data.system_info")

        tcp_sysctl_targets = calc_tcp_sysctl_targets(old_tcp_timestamps, old_tcp_tw_recycle)
        self.log_info(
            "old machine tcp_timestamps=[{}], tcp_tw_recycle=[{}], tcp sysctl targets: {}".format(
                old_tcp_timestamps, old_tcp_tw_recycle, tcp_sysctl_targets
            )
        )

        nginx_addrs_init = """
        echo '{}' >> /home/mysql/common_config/nginx_proxy.list
        chown mysql /home/mysql/common_config/nginx_proxy.list
        """.format(
            "\n".join(list_nginx_addrs(kwargs["bk_cloud_id"]))
        )

        # 脚本内容
        jinja_env = Environment()
        template = jinja_env.from_string(os_sysctl_init + tcp_sysctl_init + nginx_addrs_init)
        script_content = template.render(
            max_open_file=max_open_file,
            aio_max_nr=aio_max_nr,
            mysql_os_password=self._get_os_mysql_password(),
            **tcp_sysctl_targets,
        )
        exec_ips = self.__get_exec_ips(kwargs=kwargs, trans_data=trans_data)
        target_ip_info = [{"bk_cloud_id": kwargs["bk_cloud_id"], "ip": ip} for ip in exec_ips]
        body = {
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "task_name": "DBM-Init-Mysql-Os",
            "script_content": base64_encode(script_content),
            "script_language": 1,
            "target_server": {"ip_list": target_ip_info},
        }
        self.log_info("ready start task with body {}".format(body))

        common_kwargs = copy.deepcopy(fast_execute_script_common_kwargs)
        common_kwargs["account_alias"] = DBA_ROOT_USER

        resp = JobApi.fast_execute_script({**common_kwargs, **body}, raw=True)
        self.log_info(f"fast execute script response: {resp}")
        self.log_info(f"job url: {self.__url__(resp['data']['job_instance_id'])}")
        data.outputs.ext_result = resp
        data.outputs.exec_ips = exec_ips
        return True

    def _get_os_mysql_password(self):
        """
        获取os_mysql密码
        """
        data = DBPrivManagerApi.get_password(
            {
                "instances": [DEFAULT_INSTANCE],
                "users": [{"username": UserName.OS_MYSQL.value, "component": MySQLPrivComponent.MYSQL.value}],
            }
        )["items"]
        self.log_info("get os_mysql success")
        return base64.b64decode(data[0]["password"]).decode("utf-8")


class SysInitComponent(Component):
    name = __name__
    code = "sys_init"
    bound_service = SysInit


get_os_sys_param = """
#!/bin/bash
    sys_max_open_file=`cat /proc/sys/fs/file-max`
    user_max_open_file=`ulimit -n`
    glibc_version=$(ldd --version | head -n 1 | awk '{print $NF}')
    if [ -f /etc/os-release ]; then
        version_id=$(grep "^VERSION_ID=" /etc/os-release | cut -d'=' -f2 | tr -d '"')
        os_id=$(grep "^ID=" /etc/os-release | cut -d'=' -f2 | tr -d '"')
    else
        version_id=""
        os_id=""
    fi
    kernel_release=$(uname -r 2>/dev/null)
    tcp_timestamps=$(/sbin/sysctl -n net.ipv4.tcp_timestamps 2>/dev/null)
    tcp_tw_recycle=$(/sbin/sysctl -n net.ipv4.tcp_tw_recycle 2>/dev/null)
    printf "<ctx>{\\\"sys_max_open_file\\\":${sys_max_open_file},\\\"user_max_open_file\\\":${user_max_open_file},\\\"glibc_version\\\":${glibc_version},\\\"version_id\\\":\\\"${version_id}\\\",\\\"os_id\\\":\\\"${os_id}\\\",\\\"kernel_release\\\":\\\"${kernel_release}\\\",\\\"tcp_timestamps\\\":\\\"${tcp_timestamps}\\\",\\\"tcp_tw_recycle\\\":\\\"${tcp_tw_recycle}\\\"}</ctx>"
"""  # noqa


class GetOsSysParam(BkJobService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        script_content = get_os_sys_param
        exec_ips = self.splice_exec_ips_list(ticket_ips=kwargs["exec_ip"])
        target_ip_info = [{"bk_cloud_id": kwargs["bk_cloud_id"], "ip": ip} for ip in exec_ips]
        body = {
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "task_name": "DBM-Get-Os-Sys-Param",
            "script_content": base64_encode(script_content),
            "script_language": 1,
            "target_server": {"ip_list": target_ip_info},
        }
        common_kwargs = copy.deepcopy(fast_execute_script_common_kwargs)
        common_kwargs["account_alias"] = DBA_ROOT_USER
        resp = JobApi.fast_execute_script({**common_kwargs, **body}, raw=True)
        self.log_info(f"fast execute script response: {resp}")
        self.log_info(f"job url: {self.__url__(resp['data']['job_instance_id'])}")
        # data.outputs.ext_result = resp
        # result = json.loads(re.search(cpl, resp["data"]["log_content"]).group("context"))
        # setattr(trans_data, "max_open_file", copy.deepcopy(result))
        # data.outputs["trans_data"] = trans_data
        data.inputs.write_payload_var = "system_info"
        data.outputs.ext_result = resp
        data.outputs.exec_ips = exec_ips
        return True


class GetOsSysParamComponent(Component):
    name = __name__
    code = "get_os_sys_param"
    bound_service = GetOsSysParam


def _reject_if_instances_remain(exec_ips, bk_cloud_id, log_info):
    """
    下发清理作业前校验目标机器在 DBMeta 中已无关联实例。
    仅 Machine 表残留而无实例记录时，视为下架遗留的脏数据，不拦截。
    """
    for ip in exec_ips:
        machine = (
            Machine.objects.filter(ip=ip, bk_cloud_id=bk_cloud_id)
            .prefetch_related("proxyinstance_set", "storageinstance_set")
            .first()
        )
        if machine is None:
            continue

        storage_instances = list(machine.storageinstance_set.all())
        proxy_instances = list(machine.proxyinstance_set.all())
        if not storage_instances and not proxy_instances:
            continue

        instance_desc = []
        for ins in storage_instances[:10]:
            instance_desc.append(_("存储实例端口 {}").format(ins.port))
        for ins in proxy_instances[:10]:
            instance_desc.append(_("接入实例端口 {}").format(ins.port))
        raise Exception(_("机器 {}（云区域 {}）仍存在关联实例，拒绝执行备份目录清理，实例信息：{}").format(ip, bk_cloud_id, ",".join(instance_desc)))

    log_info(_("已确认目标机器在 DBMeta 中无关联实例，允许清理：{}").format(",".join(exec_ips)))


def _submit_root_script(service, data, exec_ips, bk_cloud_id, script_content, task_name):
    target_ip_info = [{"bk_cloud_id": bk_cloud_id, "ip": ip} for ip in exec_ips]
    body = {
        "bk_scope_type": "biz_set",
        "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
        "task_name": task_name,
        "script_content": base64_encode(script_content),
        "script_language": 1,
        "target_server": {"ip_list": target_ip_info},
    }
    common_kwargs = copy.deepcopy(fast_execute_script_common_kwargs)
    common_kwargs["account_alias"] = DBA_ROOT_USER
    resp = JobApi.fast_execute_script({**common_kwargs, **body}, raw=True)
    service.log_info("fast execute script response: {}".format(resp))
    service.log_info("job url: {}".format(service.__url__(resp["data"]["job_instance_id"])))
    data.outputs.ext_result = resp
    data.outputs.exec_ips = exec_ips
    return True


CLEAN_DB_EXPORTER_SCRIPT = r"""
set -u

# Clean leftover db exporters on the exercise host; fail the job if anything remains.
EXPORTER_EXE_PATTERN='db.*exporter'
EXPORTER_DIR_RE='^/usr/local/gse[^/]*/external_plugins/sub_[0-9]+_service_[0-9]+/dbm_[A-Za-z0-9_]+_exporter$'

list_exporter_pids() {
    for exe_link in /proc/[0-9]*/exe; do
        [ -L "${exe_link}" ] || continue
        pid="${exe_link#/proc/}"
        pid="${pid%/exe}"
        exe_path=$(readlink "${exe_link}" 2>/dev/null) || continue
        exe_path="${exe_path%% (deleted)}"
        echo "${exe_path##*/}" | grep -Eq "${EXPORTER_EXE_PATTERN}" || continue
        echo "${pid}"
    done
}

list_exporter_dirs() {
    for dir_path in /usr/local/gse*/external_plugins/sub_*_service_*/dbm_*_exporter; do
        [ -d "${dir_path}" ] || continue
        echo "${dir_path}"
    done
}

clean_once() {
    list_exporter_pids | while IFS= read -r pid; do
        # Re-check /proc/<pid>/exe before kill to avoid PID reuse.
        exe_path=$(readlink "/proc/${pid}/exe" 2>/dev/null) || continue
        echo "${exe_path##*/}" | grep -Eq "${EXPORTER_EXE_PATTERN}" || continue
        cwd=$(readlink "/proc/${pid}/cwd" 2>/dev/null) || cwd=""
        cwd="${cwd%% (deleted)}"
        kill -9 "${pid}" 2>/dev/null || true
        # Only remove dirs under the GSE external_plugins layout to avoid bad cwd.
        if echo "${cwd}" | grep -Eq "${EXPORTER_DIR_RE}"; then
            rm -rf -- "${cwd}" || true
        else
            echo "skip unsafe exporter cwd: pid=${pid} cwd=${cwd}"
        fi
    done
    # Leftover dirs can be re-launched by bkmonitorbeat / GSE; remove them too.
    list_exporter_dirs | while IFS= read -r dir_path; do
        rm -rf -- "${dir_path}" || true
    done
}

# Repeat to cover re-launches by the daemon during this script.
for round in 1 2 3 4 5; do
    clean_once
    sleep 2
done

sleep 2
remain_pids=$(list_exporter_pids)
remain_dirs=$(list_exporter_dirs)
if [ -n "${remain_pids}" ] || [ -n "${remain_dirs}" ]; then
    echo "clean db exporter failed, remain pids: ${remain_pids}, remain dirs: ${remain_dirs}"
    exit 1
fi
echo "clean db exporter done"
"""


class CleanDataBakDirSvr(BkJobService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        exec_ips = self.splice_exec_ips_list(ticket_ips=kwargs["exec_ip"])
        _reject_if_instances_remain(exec_ips, kwargs["bk_cloud_id"], self.log_info)

        clean_root_id_dir = ""
        root_id = str(kwargs.get("root_id", ""))
        if re.fullmatch(r"[0-9a-zA-Z_-]{1,64}", root_id):
            clean_root_id_dir = "rm -rf /data/mysqldata/{0} /data1/mysqldata/{0} 2>/dev/null || true".format(root_id)
        else:
            self.log_info(_("root_id 格式不合法，跳过本次演练目录清理：{}").format(root_id))

        script_content = r"""
        echo "clean mysqllog bak dir"
        if pgrep -x mysqld >/dev/null 2>&1; then
            echo "__MYSQLD_RUNNING_REFUSE_CLEAN__"
            pgrep -ax mysqld || true
            exit 1
        fi
        find /data/ -type d -name "mysqllog_2*_bak_*"  -exec rm -rf {} + || true
        find /data/dbbak -type f ! \( -name "*.log" -o -name "*.err" \) -delete 2>/dev/null || true
        find /data/dbbak -depth -type d -empty -delete 2>/dev/null || true
        find /data1/dbbak -type f ! \( -name "*.log" -o -name "*.err" \) -delete 2>/dev/null || true
        find /data1/dbbak -depth -type d -empty -delete 2>/dev/null || true
        find /data/dbbak -mindepth 1 -maxdepth 1 -type d -ctime +3 -exec rm -rf {} + 2>/dev/null || true
        find /data1/dbbak -mindepth 1 -maxdepth 1 -type d -ctime +3 -exec rm -rf {} + 2>/dev/null || true
        __CLEAN_ROOT_ID_DIR__
        """.replace(
            "__MYSQLD_RUNNING_REFUSE_CLEAN__",
            _("检测到 mysqld 进程，拒绝清理备份目录"),
        ).replace(
            "__CLEAN_ROOT_ID_DIR__", clean_root_id_dir
        )
        return _submit_root_script(self, data, exec_ips, kwargs["bk_cloud_id"], script_content, "Clean-DataBak-Dir")


class CleanDataBakDirComponent(Component):
    name = __name__
    code = "clean_data_bak_dir"
    bound_service = CleanDataBakDirSvr


class CleanDbExporterSvr(BkJobService):
    def _execute(self, data, parent_data) -> bool:
        kwargs = data.get_one_of_inputs("kwargs")
        exec_ips = self.splice_exec_ips_list(ticket_ips=kwargs["exec_ip"])
        _reject_if_instances_remain(exec_ips, kwargs["bk_cloud_id"], self.log_info)
        return _submit_root_script(
            self, data, exec_ips, kwargs["bk_cloud_id"], CLEAN_DB_EXPORTER_SCRIPT, "Clean-Db-Exporter"
        )


class CleanDbExporterComponent(Component):
    name = _("清理 db exporter")
    code = "clean_db_exporter"
    bound_service = CleanDbExporterSvr


tlinux4_dependencies_script = """
    echo "install tlinux4 dependencies"
    if [ -f /etc/os-release ]; then
        ID=$(grep "^ID=" /etc/os-release | cut -d'=' -f2 | tr -d '"' | xargs)
        ID_LOWER=$(echo "$ID" | tr '[:upper:]' '[:lower:]' | xargs)

        if [ "$ID_LOWER" = "tlinux" ] || [ "$ID_LOWER" = "tencentos" ]; then
            VERSION_ID=$(grep "^VERSION_ID=" /etc/os-release | cut -d'=' -f2 | tr -d '"' | xargs)
            MAJOR_VERSION=$(echo $VERSION_ID | cut -d'.' -f1)

            if [ "$MAJOR_VERSION" -ge 4 ]; then
                echo "OS version check passed: ID=$ID, VERSION_ID=$VERSION_ID"
                mkdir -p /data/install
                {% for pkg, download_url in pkg_list %}
                PKG="{{pkg}}"
                DOWNLOAD_URL="{{download_url}}"
                echo "Processing package: $PKG"
                if [ -n "$DOWNLOAD_URL" ] && [ ! -f /data/install/$PKG ]; then
                    cd /data/install/ && wget --header "Host:{{domain}}" --user="{{bk_repo_username}}" --password="{{bk_repo_password}}" --tries=10 "$DOWNLOAD_URL" -O "$PKG"
                    if [ $? -ne 0 ]; then
                        echo "Failed to download $PKG, exit"
                        exit 1
                    fi
                fi
                if [ ! -f /data/install/$PKG ]; then
                    echo "Package file /data/install/$PKG not found, exit"
                    exit 1
                fi
                PKG_NAME=$(rpm -qp --queryformat '%{NAME}' /data/install/$PKG 2>/dev/null)
                if [ -z "$PKG_NAME" ]; then
                    echo "Failed to query package name from $PKG, exit"
                    exit 1
                fi
                if rpm -q "$PKG_NAME" &> /dev/null; then
                    echo "Package $PKG_NAME is already installed, skip installation"
                else
                    echo "Installing package $PKG_NAME..."
                    rpm -ivh /data/install/$PKG
                    if [ $? -ne 0 ]; then
                        echo "Failed to install $PKG, exit"
                        exit 1
                    fi
                fi
                {% endfor %}
            else
                echo "Skip installation: ID=$ID, VERSION_ID=$VERSION_ID (requires version 4.x+)"
                exit 0
            fi
        else
            echo "Skip installation: ID=$ID (requires tlinux or tencentos)"
            exit 0
        fi
    else
        echo "Warning: /etc/os-release not found, skip installation"
        exit 0
    fi
"""  # noqa


class AdaptTLinux4DependenciesSvr(BkJobService):
    def __get_exec_ips(self, kwargs, trans_data) -> list:
        """
        获取需要执行的ip list
        """
        # 拼接节点执行ip所需要的信息，ip信息统一用list处理拼接
        if kwargs.get("get_trans_data_ip_var"):
            exec_ips = self.splice_exec_ips_list(pool_ips=getattr(trans_data, kwargs["get_trans_data_ip_var"]))
        else:
            exec_ips = self.splice_exec_ips_list(ticket_ips=kwargs.get("exec_ip"))

        return exec_ips

    def _execute(self, data, parent_data) -> bool:
        trans_data = data.get_one_of_inputs("trans_data")
        kwargs = data.get_one_of_inputs("kwargs")
        pkg_list = kwargs.get("pkg_list", [])
        bk_repo_username = kwargs.get("bk_repo_username", "")
        bk_repo_password = kwargs.get("bk_repo_password", "")

        # 参数校验
        if not pkg_list:
            self.log_error("pkg_list parameter is required")
            return False

        if not kwargs.get("exec_ip"):
            self.log_error("exec_ip parameter is required")
            return False

        if not env.BKREPO_ENDPOINT_URL:
            self.log_error("BKREPO_ENDPOINT_URL is not configured")
            return False

        domain = env.BKREPO_ENDPOINT_URL.replace("https://", "").replace("http://", "").rstrip("/")

        # 脚本内容
        jinja_env = Environment()
        template = jinja_env.from_string(tlinux4_dependencies_script)
        script_content = template.render(
            pkg_list=pkg_list,
            domain=domain,
            bk_repo_username=bk_repo_username,
            bk_repo_password=bk_repo_password,
        )

        exec_ips = self.__get_exec_ips(kwargs=kwargs, trans_data=trans_data)
        if not exec_ips:
            self.log_error("No execution IPs found")
            return False

        target_ip_info = [{"bk_cloud_id": kwargs["bk_cloud_id"], "ip": ip} for ip in exec_ips]
        body = {
            "bk_scope_type": "biz_set",
            "bk_scope_id": env.JOB_BLUEKING_BIZ_ID,
            "task_name": "Adapt-TLinux4-Dependencies",
            "script_content": base64_encode(script_content),
            "script_language": 1,
            "target_server": {"ip_list": target_ip_info},
        }
        self.log_info("ready start task with body {}".format(body))

        common_kwargs = copy.deepcopy(fast_execute_script_common_kwargs)
        common_kwargs["account_alias"] = DBA_ROOT_USER
        resp = JobApi.fast_execute_script({**common_kwargs, **body}, raw=True)
        self.log_info(f"fast execute script response: {resp}")

        # 检查响应结果
        if not resp.get("result") or not resp.get("data") or not resp["data"].get("job_instance_id"):
            self.log_error(f"Failed to execute script: {resp}")
            return False

        self.log_info(f"job url: {self.__url__(resp['data']['job_instance_id'])}")
        data.outputs.ext_result = resp
        data.outputs.exec_ips = exec_ips
        return True


class AdaptTLinux4DependenciesComponent(Component):
    name = __name__
    code = "adapt_tlinux4_dependencies"
    bound_service = AdaptTLinux4DependenciesSvr
