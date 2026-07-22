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

drs_env_template = """
# 将证书移动到指定文件
mkdir -p /home/mysql/db-remote-service/
cp /data/install/server.crt /data/install/server.key /home/mysql/db-remote-service/

# 写入域名解析器的nameserver
# TODO: 后续需要把配置记录落库
tmp_new=$(mktemp)
trap 'rm -f "$tmp_new"' EXIT

# 拆开历史版本写坏的 "nameserver a.b.c.dnameserver e.f.g.h" 行
sed -i -E ':a;s/^(nameserver [0-9.]+)(nameserver )/\\1\\n\\2/M;ta' /etc/resolv.conf

echo "{{ dns_nameserver }}" | while IFS= read -r ns; do
    if ! grep -Fxq "$ns" /etc/resolv.conf; then
        echo "$ns" >> "$tmp_new"
    fi
done

if [ -s "$tmp_new" ]; then
    backup_dir="/usr/local/bkdb/drs_bak"
    mkdir -p "$backup_dir"
    backup_file="$backup_dir/resolv.conf.drs_bak.$(date +%Y%m%d%H%M%S)"
    cp -p /etc/resolv.conf "$backup_file"
    cat "$tmp_new" /etc/resolv.conf > /etc/resolv.conf.new && mv /etc/resolv.conf.new /etc/resolv.conf
fi

# 以下为默认值
export DRS_TLS=true
export DRS_CONCURRENT=500
export DRS_MYSQL_ADMIN_PASSWORD="{{drs_password}}"
export DRS_MYSQL_ADMIN_USER="{{drs_user}}"
export SQLSERVER_ADMIN_PASSWORD="{{drs_password}}"
export SQLSERVER_ADMIN_USER="mssql_drs"
export DRS_PROXY_ADMIN_USER="proxy"
export DRS_PROXY_ADMIN_PASSWORD="{{proxy_password}}"
export DRS_WEBCONSOLE_USER="{{drs_webconsole_user}}"
export DRS_WEBCONSOLE_PASSWORD="{{drs_webconsole_password}}"
export DRS_PORT={{drs_port}}
export DRS_LOG_JSON=true # 是否使用 json 格式日志
export DRS_LOG_CONSOLE=false # 是否在 stdout 打印日志
export DRS_LOG_DEBUG=true # 启用 debug 日志级别
export DRS_KEY_FILE="/home/mysql/db-remote-service/server.key"
export SQLSERVER_DATA_READ_USER="mssql_data_read_drs"
export SQLSERVER_DATA_READ_PASSWORD="{{drs_password}}"
export SQLSERVER_SYS_READ_USER="mssql_sys_read_drs"
export SQLSERVER_SYS_READ_PASSWORD="{{drs_password}}"
export ORACLE_SYS_READ_USER="oracle_sys_read_drs"
export ORACLE_SYS_READ_PASSWORD="{{drs_password}}"



# 容器环境不要使用
export DRS_TMYSQLPARSER_BIN="tmysqlparse"
export DRS_LOG_FILE=test.log # 是否在文件打印日志, 文件路径
export DRS_LOG_FILE_ROTATE_SIZE=20 # rotate 大小, MB
export DRS_LOG_FILE_MAX_BACKUP=5 # 旧日志保留数
export DRS_LOG_FILE_MAX_AGE=5 # 过期天数
export DRS_CA_FILE=/home/mysql/db-remote-service/server.crt
export DRS_CERT_FILE=/home/mysql/db-remote-service/server.crt
export DRS_LOG_FILE_DIR=logs

# 下载SQL以及Parse临时结果存放处
export WORKDIR="/data"
"""

start_drs_service_template = """
path=/usr/local/bkdb;
mkdir -p $path

# ---- 备份现有文件（用于回滚） ----
if [ -d "$path/drs" ]; then
    backup_dir="$path/drs_bak"
    mkdir -p "$backup_dir"
    timestamp=$(date +%Y%m%d%H%M%S)
    [ -f "$path/drs/drs.env" ] && cp "$path/drs/drs.env" "$backup_dir/drs.env.$timestamp"
    [ -f "$path/drs/db-remote-service" ] && cp "$path/drs/db-remote-service" "$backup_dir/db-remote-service.$timestamp"
fi

# 清除过时的drs相关文件
rm -rf $path/drs;
mkdir -p $path/drs;
cp /data/install/drs.env $path/drs;
cp /data/install/db-remote-service /data/install/tmysqlparse $path/drs;
cd $path/drs;

# 清理drs服务进程
drs_pid=`ps -aux | grep db-remote-service | grep -v grep | awk '{print $2}'`;
if [ "$drs_pid" != "" ]; then
    kill -9 $drs_pid;
fi

# 部署drs服务
chmod -R 777 $path/drs;
source drs.env;
nohup ./db-remote-service -> db-remote-service-apply.log 2>&1 &

# 等待drs服务启动
sleep 5;

# 验证部署是否成功
pid=$(lsof -i:$DRS_PORT | awk '{print $2}' | tail -n 1);
if [[ "$pid" != "" ]]; then
    echo "--------------------------drs process info---------------------";
    ps -ef | grep db-remote-service;
    echo "----------------------------------------------------------------";
    echo "DRS service deploys successfully!";
else
    echo "DRS service deployment encountered an error, Please check db-remote-service-apply.log";
    cat db-remote-service-apply.log
    exit 1
fi

# 增加对drs进程自动重启
monitor_script_path="$path/drs/monitor.sh";
echo -e "
#!/bin/bash

DRS_BIN="$path/drs"
LOG_PATH="$path/drs/monitor.log"

# 检测进程是否存在
check_drs() {
    pgrep -f 'db-remote-service' >/dev/null 2>&1
    return \$?
}

# 重启drs服务
restart_drs() {
    now=\$(date +'%Y-%m-%d %H:%M:%S')
    echo "[\$now]检测到DRS未运行，尝试重启DRS..." >> \$LOG_PATH
    cd \$DRS_BIN && source drs.env && nohup ./db-remote-service -> db-remote-service-apply.log 2>&1 &
}

if ! check_drs; then
    restart_drs
    exit \$?
fi
" > $monitor_script_path;

chmod +x $monitor_script_path;

# 每分钟定时探测执行
(crontab -l ; echo "* * * * * /bin/bash $monitor_script_path") 2>&1 | grep -v "no crontab" | sort | uniq | crontab -
"""  # noqa

stop_drs_service_template = """
path=/usr/local/bkdb;

# 清理drs服务进程
drs_pid=`ps -aux | grep db-remote-service | grep -v grep | awk '{print $2}'`;
if [ "$drs_pid" != "" ]; then
    kill -9 $drs_pid;
fi

# 清理drs相关文件
rm -rf $path/drs;

# 清理crontab相关定时任务
crontab -l | grep -v '/usr/local/bkdb/drs/monitor.sh' | crontab -
"""
