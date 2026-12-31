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

from backend.configuration.constants import DBType
from backend.db_services.ipchooser.constants import BkOsTypeCode
from backend.flow.consts import DBA_ROOT_USER, WINDOW_SYSTEM_JOB_USER

os_script_language_map = {BkOsTypeCode.LINUX: 1, BkOsTypeCode.WINDOWS: 5}

mysql_clear_machine_script = """
echo "clear mysql crontab...."
crontab -u mysql -r
echo "crontab completed"

echo "killing -9 mysql process ...."
ps uax | grep mysql-proxy | grep -v grep | awk -F ' ' '{print $2}' | xargs -i kill -9 {}
ps uax | grep mysql-crond | grep -v grep | awk -F ' ' '{print $2}' | xargs -i kill -9 {}
ps uax | grep mysqld | grep -v grep | awk -F ' ' '{print $2}' | xargs -i kill -9 {}
ps uax | grep exporter | grep -v grep | awk -F ' ' '{print $2}' | xargs -i kill -9 {}
echo "kill completed"

echo "rm home-mysql-dir ...."
if [ -d "/home/mysql" ]; then
    rm -rf /home/mysql/*
fi
echo "rm /home/mysql dir completed"

echo "rm data-dir ...."
if [ -d "/data" ]; then
    rm -rf /data/backup_stm/
    rm -rf /data/install/
    rm -rf /data/dbha/
    rm -rf /data/dbbak/
    rm -rf /data/mysqldata/
    rm -rf /data/mysqllog/
    rm -rf /data/mysqldata_*/
    rm -rf /data/mysqllog_*/
    rm -rf /data/mysql-proxy/
    rm -rf /data/idip_cache/
fi
echo "rm data-dir completed"

echo "rm data1-dir ...."
if [ -d "/data1" ]; then
    rm -rf /data1/mysqldata/
    rm -rf /data1/mysqllog/
    rm -rf /data1/mysqldata_*/
    rm -rf /data1/mysqllog_*/
    rm -rf /data1/dbbak/
    rm -rf /data1/dbha/
fi
echo "rm data1-dir completed"

echo "rm /etc/my.cnf* ...."
rm -f /etc/my.cnf*
echo "rm /etc/my.cnf* completed"
"""

sqlserver_clear_machine_script = """
echo 1
"""

es_clear_machine_script = """
source /etc/profile
echo "Step 1: [crontab -u mysql -r]"
crontab -u mysql -r
echo "Step 1 completed"

echo "Step 2: [supervisorctl stop all]"
supervisorctl stop all
echo "Step 2 completed"

echo "Step 3: [ps -ef|egrep 'java|supervisord|exporter|telegraf|x-pack-ml|node'|grep -v grep |awk {'print "kill -9 " $2'}|sh]"
ps -ef | egrep 'java|supervisord|exporter|telegraf|x-pack-ml|node'|grep -v grep |awk {'print "kill -9 " $2'}|sh
echo "Step 3 completed"

echo "Step 4: [rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java]"
rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java
echo "Step 4 completed"

echo "Step 5: [sed -i '/esprofile/d' /etc/profile]"
sed -i '/esprofile/d' /etc/profile
echo "Step 5 completed"

echo "Step 6: clear esenv/eslog/esdata"
rm -rf /data/esenv*
rm -rf /data*/esdata*
rm -rf /data*/eslog*
echo "Step 6 completed"
"""

kafka_clear_machine_script = """
source /etc/profile
echo "Step 1: [crontab -u mysql -r]"
crontab -u mysql -r
echo "Step 1 completed"

echo "Step 2: [supervisorctl stop all]"
supervisorctl stop all
echo "Step 2 completed"

echo "Step 3: [ps -ef|egrep 'supervisord|burrow|telegraf|java|exporter'|grep -v grep |awk {'print "kill -9 " $2'}|sh]"
ps -ef | egrep 'supervisord|burrow|telegraf|java|exporter'|grep -v grep |awk {'print "kill -9 " $2'}|sh
echo "Step 3 completed"

echo "Step 4: [rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java]"
rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java
echo "Step 4 completed"

echo "Step 5: [rm -f /etc/profile.d/kafka.sh]"
rm -f /etc/profile.d/kafka.sh
echo "Step 5 completed"

echo "Step 6: clear kafkaenv/kafkalog/kafkadata/zk"
rm -rf /data/kafkaenv*
rm -rf /data*/kafkadata*
rm -rf /data*/kafkalog*
rm -rf /data*/zklog*
echo "Step 6 completed"
"""

hdfs_clear_machine_script = """
source /etc/profile
echo "Step 1: [crontab -u mysql -r]"
crontab -u mysql -r ; crontab -u hadoop -r
userdel hadoop
echo "Step 1 completed"

echo "Step 2: [supervisorctl stop all]"
supervisorctl stop all
echo "Step 2 completed"

echo "Step 3: [ps -ef|egrep 'supervisord|telegraf|consul'|grep -v grep |awk {'print "kill -9 " $2'}|sh]"
ps -ef | egrep 'supervisord|telegraf|consul'|grep -v grep |awk {'print "kill -9 " $2'}|sh
echo "Step 3 completed"

echo "Step 4: [rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java]"
rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java
echo "Step 4 completed"

echo "Step 5: [sed -i '/hdfsProfile/d' /etc/profile]"
sed -i '/hdfsProfile/d' /etc/profile
echo "Step 5 completed"

echo "Step 6: clear hadoopenv/hadoopdata"
rm -rf /data/hadoopenv
df |grep data|grep -vw '/data'|awk '{print $NF}'|while read line;do mv $line/hadoopdata $line/bak_hadoopdata;done
echo "Step 6 completed"
"""

pulsar_clear_machine_script = """
source /etc/profile
echo "Step 1: [crontab -u mysql -r]"
crontab -u mysql -r
echo "Step 1 completed"

echo "Step 2: [supervisorctl stop all]"
supervisorctl stop all
echo "Step 2 completed"

echo "Step 3: [ps -ef|egrep 'java|supervisord|exporter'|grep -v grep |awk {'print "kill -9 " $2'}|sh]"
ps -ef | egrep 'java|supervisord|exporter'|grep -v grep |awk {'print "kill -9 " $2'}|sh
echo "Step 3 completed"

echo "Step 4: [rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java]"
rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java
echo "Step 4 completed"

echo "Step 5: [sed -i '/pulsarprofile/d' /etc/profile]"
sed -i '/pulsarprofile/d' /etc/profile
echo "Step 5 completed"

echo "Step 6: clear pulsarenv/pulsarlog/pulsardata"
rm -rf /data/pulsarenv*
rm -rf /data*/pulsar*
echo "Step 6 completed"
"""

doris_clear_machine_script = """
source /etc/profile
echo "Step 1: [crontab -u mysql -r]"
crontab -u mysql -r
echo "Step 1 completed"

echo "Step 2: [supervisorctl stop all]"
supervisorctl stop all
echo "Step 2 completed"

echo "Step 3: [ps -ef|egrep 'supervisord|java|exporter'|grep -v grep |awk {'print "kill -9 " $2'}|sh]"
ps -ef | egrep 'supervisord|java|exporter'|grep -v grep |awk {'print "kill -9 " $2'}|sh
echo "Step 3 completed"

echo "Step 4: [rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java]"
rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java
echo "Step 4 completed"

echo "Step 5: [sed -i '/dorisprofile/d' /etc/profile]"
sed -i '/dorisprofile/d' /etc/profile
echo "Step 5 completed"

echo "Step 6: clear doris dir"
rm -rf /data/doris*
df |grep data|grep -vw '/data'|awk '{print $NF}'|while read line;do rm -rf $line/dorisdata*;done
echo "Step 6 completed"
"""

vm_clear_machine_script = """
source /etc/profile
echo "Step 1: [crontab -u mysql -r]"
crontab -u mysql -r
echo "Step 1 completed"

echo "Step 2: [supervisorctl stop all]"
supervisorctl stop all
echo "Step 2 completed"

echo "Step 3: [ps -ef|egrep 'supervisord|exporter|vminsert|vmstorage|vmselect'|grep -v grep |awk {'print "kill -9 " $2'}|sh]"
ps -ef|egrep 'supervisord|node_exporter|telegraf|vminsert|vmstorage|vmselect'|grep -v grep|awk {'print "kill -9 " $2'}|sh
echo "Step 3 completed"

echo "Step 4: [rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java]"
rm -f /etc/supervisord.conf /usr/local/bin/supervisorctl /usr/local/bin/supervisord /usr/bin/java
echo "Step 4 completed"

echo "Step 5: [rm -f /etc/profile.d/vm.sh]"
rm -f /etc/profile.d/vm.sh
echo "Step 5 completed"

echo "Step 6: clear vm dir"
rm -rf /data/vmenv*
rm -rf /data*/vmd*
rm -rf /data*/vm*
echo "Step 6 completed"
"""

# redis 机器清理脚本(主机数据清理与脏机清理共用), 关键步骤说明:
#   STEP 1: unlink 只删软链, /usr/local 下解压出来的实体目录(redis-xxx/twemproxy-xxx/predixy-xxx) 需单独清理
#   STEP 2: stop.sh 会自行摘除 mysql 用户 crontab 里的 bk-dbmon 拉起项, 因此需以 mysql 用户身份执行
#   STEP 8: 实例目录已 mv 到 /data/dbbak, 只剩空目录壳时用 rmdir 一并清掉
#   STEP 9: dbtools/redis_modules/install 是指向 dbbak、data 的软链, 目标已删, 这里清掉悬空软链
redis_clear_machine_script = """
force_tag="/tmp/FORCE_CLEAN_`date "+%F-%T"`_REDIS"
echo "begin : `date "+%F %T"`" > $force_tag
echo "`date "+%F %T"` : begin clean dirty machine 4 redis by Force."
source /etc/profile

redis_runnig=`ps -ef|grep -E 'redis-server|tendisplus'|grep -v grep|wc -l`
if [ $redis_runnig -ne 0 ];then
    echo "`date "+%F %T"` : redis is running ... by `ps -ef|grep -E 'redis-server|tendisplus'; ls -lhrt /usr/local/redis`"

    is_cache=`ls -lhrt /usr/local/redis|grep -v rocksdb|grep -v grep |wc -l`
    if [ $is_cache -eq 1 ];then
        echo "`date "+%F %T"` : [STEP 0] redis is running with cahce ; need do save before shutdown."
        for port in `ps -ef|grep redis-server|grep -v grep|awk '{print $9}'|awk -F ':' '{print $2}'|xargs`;do
            echo "`date "+%F %T"` : do save rdb 4 redis [$port]."
            /home/mysql/dbtools/redis-cmd.sh $port save
        done
    fi
fi


if [ -e /usr/local/redis ];then
    echo "`date "+%F %T"` : [STEP 1] unlink redis ==> `ls -lhrt /usr/local/redis`"
    unlink /usr/local/redis
fi

if [ -e /usr/local/twemproxy ];then
    echo "`date "+%F %T"` : [STEP 1] unlink twemproxy ==> `ls -lhrt /usr/local/twemproxy`"
    unlink /usr/local/twemproxy
fi

if [ -e /usr/local/predixy ];then
    echo "`date "+%F %T"` : [STEP 1] unlink predixy ==> `ls -lhrt /usr/local/predixy`"
    unlink /usr/local/predixy
fi

echo "`date "+%F %T"` : [STEP 1] remove redis shell prompt /etc/profile.d/dbm_redis_prompt.sh"
rm -f /etc/profile.d/dbm_redis_prompt.sh

echo "`date "+%F %T"` : [STEP 1] remove redis binary dirs under /usr/local"
# unlink only removes the soft link, the extracted dirs(redis-xxx/twemproxy-xxx/predixy-xxx) need to be removed here
rm -rf /usr/local/redis* /usr/local/twemproxy* /usr/local/predixy*

if [ -d "/home/mysql/bk-dbmon" ]; then
    echo "`date "+%F %T"` : [STEP 2] stop bk-dbmon and clean dir."
    # stop.sh removes the bk-dbmon entry from mysql user crontab by itself, so run it as mysql
    [ -x /home/mysql/bk-dbmon/stop.sh ] && su mysql -c "sh /home/mysql/bk-dbmon/stop.sh"
    rm -rf /home/mysql/bk-dbmon/
fi


echo "`date "+%F %T"` : [STEP 3] force kill all process `ps -ef|grep -E 'redis-server|tendiplus|predixy|nutcracker'`"
ps -ef|grep -E 'redis-server|tendisplus|predixy|nutcracker'|grep -v grep |awk '{print $2}'|xargs kill -9

echo "`date "+%F %T"` : [STEP 4] clean exporter configs `ls -lhrt /home/mysql/.exporter/`"
rm -rf /home/mysql/.exporter/

echo "`date "+%F %T"` : [STEP 5] clean /data/[dbha|dbbak|install|backup_stm|proxy]"
if [ -d "/data" ]; then
    rm -rf /data/twemproxy-0.2.4/
    rm -rf /data/backup_stm/
    rm -rf /data/install/
    rm -rf /data/dbha/
    rm -rf /data/predixy/
    rm -rf /data/dbbak/*
fi

echo "`date "+%F %T"` : [STEP 6] clean /data1/[dbha|dbbak|install|backup_stm|proxy]"
if [ -d "/data1" ]; then
    # pylint: disable=W291
    rm -rf /data1/twemproxy-0.2.4/
    rm -rf /data1/predixy/
    rm -rf /data1/install/
    rm -rf /data1/backup_stm/
    rm -rf /data1/dbbak/
    rm -rf /data1/dbha/
fi

echo "`date "+%F %T"` : [STEP 7] backup /data/[predixy|twemproxy|redis]"
mkdir -p /data/dbbak
if [ -d "/data1/redis" ]; then
    for  i in `ls /data1/redis`;do
        mv /data1/redis/$i /data/dbbak/force.shutdown.$i.`date "+%F-%T"`
    done
fi

if [ -d "/data/redis" ]; then
    for  i in `ls /data/redis`;do
        mv /data/redis/$i /data/dbbak/force.shutdown.$i.`date "+%F-%T"`
    done
fi

echo "`date "+%F %T"` : [STEP 8] clean empty /data/[redis] dirs"
# data has been moved to /data/dbbak, remove the empty dir shell if any
for d in /data/redis /data1/redis; do
    if [ -d "$d" ]; then
        rmdir "$d" 2>/dev/null && echo "removed empty dir $d" || echo "skip non-empty dir $d"
    fi
done

echo "`date "+%F %T"` : [STEP 9] clean /home/mysql redis links and redis env"
# dbtools/redis_modules/install are soft links to dbbak or data, their targets are removed above, clean the links
rm -rf /home/mysql/dbtools /home/mysql/redis_modules /home/mysql/install
sed -i -e '/^export REDIS_DATA_DIR=/d' -e '/^export REDIS_BACKUP_DIR=/d' /etc/profile

echo "end : `date "+%F %T"`" >> $force_tag
echo "`date "+%F %T"` : done clean dirty machine 4 redis by Force."
"""

mongo_clear_machine_script = """
rm -rf /data1/mongodata /data/mongodata /data/mongolog /data/dbbak/* /data/install
rm -rf /usr/local/mongodb /usr/local/mongodb-linux*
rm -rf /home/mysql/dbmon /home/mysql/filebeat-deploy /home/mysql/install /home/mysql/prometheus
rm -rf /home/mysql/log /home/mysql/bk-dbmon /home/mysql/dbtools /home/mysql/dbareport

# Only clean up boot entry and restore sysctl/THP settings when MongoDB 8.0 THP files exist
has_mongo_80_thp=0
if [ -f /etc/mongodb/mongo-80-thp.sh ] || [ -f /etc/sysctl.d/99-mongodb80.conf ] || [ -f /etc/mongodb/thp.orig ]; then
    has_mongo_80_thp=1
fi
if [ "$has_mongo_80_thp" -eq 1 ]; then
    for rc in /etc/rc.local /etc/rc.d/rc.local; do
        if [ -f "$rc" ]; then
            real_rc=$(readlink -f "$rc" 2>/dev/null || echo "$rc")
            [ -f "$real_rc" ] && sed -i '/mongo-80-thp\\.sh/d' "$real_rc"
        fi
    done

    THP_ENABLED_RESTORE="madvise"
    THP_DEFRAG_RESTORE="madvise"
    THP_MAX_PTES_NONE_RESTORE="511"
    VM_OVERCOMMIT_RESTORE="0"
    VM_MAX_MAP_COUNT_RESTORE=""
    if [ -f /etc/mongodb/thp.orig ]; then
        while IFS='=' read -r k v || [ -n "$k" ]; do
            case "$k" in
                THP_ENABLED) [ -n "$v" ] && THP_ENABLED_RESTORE="$v" ;;
                THP_DEFRAG) [ -n "$v" ] && THP_DEFRAG_RESTORE="$v" ;;
                THP_MAX_PTES_NONE) [ -n "$v" ] && THP_MAX_PTES_NONE_RESTORE="$v" ;;
                VM_OVERCOMMIT_MEMORY) [ -n "$v" ] && VM_OVERCOMMIT_RESTORE="$v" ;;
                VM_MAX_MAP_COUNT)
                    if [ -z "$VM_MAX_MAP_COUNT_RESTORE" ] && [ -n "$v" ]; then
                        VM_MAX_MAP_COUNT_RESTORE="$v"
                    fi
                    ;;
            esac
        done < /etc/mongodb/thp.orig
    fi

    rm -f /etc/mongodb/mongo-80-thp.sh /etc/mongodb/thp.orig /etc/mongodb/.thp.orig.lock /etc/sysctl.d/99-mongodb80.conf
    rmdir /etc/mongodb 2>/dev/null || true

    THP=/sys/kernel/mm/transparent_hugepage
    [ -d "$THP" ] || THP=/sys/kernel/mm/redhat_transparent_hugepage
    if [ -d "$THP" ]; then
        [ -w "$THP/enabled" ] && echo "$THP_ENABLED_RESTORE" > "$THP/enabled" || true
        [ -w "$THP/defrag" ] && echo "$THP_DEFRAG_RESTORE" > "$THP/defrag" || true
        [ -w "$THP/khugepaged/max_ptes_none" ] && echo "$THP_MAX_PTES_NONE_RESTORE" > "$THP/khugepaged/max_ptes_none" || true
    fi
    PATH="/usr/sbin:/sbin:$PATH" sysctl -w "vm.overcommit_memory=$VM_OVERCOMMIT_RESTORE" >/dev/null 2>&1 || true
    if [ -n "$VM_MAX_MAP_COUNT_RESTORE" ]; then
        if ! PATH="/usr/sbin:/sbin:$PATH" sysctl -w "vm.max_map_count=$VM_MAX_MAP_COUNT_RESTORE" >/dev/null 2>&1; then
            echo "WARN: failed to restore vm.max_map_count=$VM_MAX_MAP_COUNT_RESTORE" >&2
        fi
    fi
fi
"""

riak_clear_machine_script = """
echo 1
"""

# 执行机 / common 分组回收：清理通用残留目录，不绑定具体 DB 进程布局。
common_clear_machine_script = """
echo "clear common machine...."
ps uax | grep exporter | grep -v grep | awk -F ' ' '{print $2}' | xargs -i kill -9 {}
if [ -d "/data" ]; then
    rm -rf /data/install/ /data/dbbak/ /data/dbha/ /data/backup_stm/
fi
if [ -d "/data1" ]; then
    rm -rf /data1/install/ /data1/dbbak/ /data1/dbha/ /data1/backup_stm/
fi
rm -rf /home/mysql/dbmon /home/mysql/filebeat-deploy /home/mysql/install /home/mysql/prometheus
rm -rf /home/mysql/log /home/mysql/bk-dbmon /home/mysql/dbtools /home/mysql/dbareport
echo "clear common machine completed"
"""

# 回收单据 builder.group 固定为 common，父单据分组也会写入 ticket_data.group / db_type。
COMMON_DB_TYPE = "common"

db_type_script_map = {
    DBType.MySQL.value: mysql_clear_machine_script,
    DBType.TenDBCluster.value: mysql_clear_machine_script,
    DBType.Sqlserver.value: sqlserver_clear_machine_script,
    DBType.Es.value: es_clear_machine_script,
    DBType.Kafka.value: kafka_clear_machine_script,
    DBType.Hdfs.value: hdfs_clear_machine_script,
    DBType.Pulsar.value: pulsar_clear_machine_script,
    DBType.Doris.value: doris_clear_machine_script,
    DBType.Vm.value: vm_clear_machine_script,
    DBType.Redis.value: redis_clear_machine_script,
    DBType.MongoDB.value: mongo_clear_machine_script,
    DBType.Riak.value: riak_clear_machine_script,
    COMMON_DB_TYPE: common_clear_machine_script,
}

db_type_account_user_map = {
    DBType.MySQL.value: DBA_ROOT_USER,
    DBType.TenDBCluster.value: DBA_ROOT_USER,
    DBType.Sqlserver.value: WINDOW_SYSTEM_JOB_USER,
    DBType.Es.value: DBA_ROOT_USER,
    DBType.Kafka.value: DBA_ROOT_USER,
    DBType.Hdfs.value: DBA_ROOT_USER,
    DBType.Pulsar.value: DBA_ROOT_USER,
    DBType.Doris.value: DBA_ROOT_USER,
    DBType.Vm.value: DBA_ROOT_USER,
    DBType.Redis.value: DBA_ROOT_USER,
    DBType.MongoDB.value: DBA_ROOT_USER,
    DBType.Riak.value: DBA_ROOT_USER,
    COMMON_DB_TYPE: DBA_ROOT_USER,
}
