#!/bin/bash

export PATH=/usr/local/mysql/bin:$PATH
scriptDir=$(dirname "$0")
scriptName=$(basename "$0")

if [ $scriptDir = "." ];then
  scriptDir=`pwd`
elif [[ ! "$scriptDir" =~ ^/.* ]];then
  echo "please run $scriptName in correct path"
  exit 1
fi

# work_dir
cd $scriptDir && mkdir -p logs || exit 1

logfile=${scriptDir}/logs/dbbackup.log
if [ -e $logfile ]
then
        SIZE=`stat $logfile -c %s`;
        if [ $SIZE -gt 100000000 ]
        then
                mv $logfile $logfile.old
        fi
fi

usage() {
  echo "Usage:"
  echo "./dbbackup_main.sh [-p 20000,20001] [-t your-backup-type] [-g schema,all] [-k your-backup-id] [-l your-bill-id]"
  echo -e "Description:\n"
  echo -e "  -p: port list to backup, comma separated. Will find backup config file by dbbackup.<port>.ini."
  echo "      find -regex '.*dbbackup\.[0-9]+\.ini' if -p not given"
  echo "  -k: set backup-id to dbbackup cmd, will overwrite Public.BackupId"
  echo "  -l: set bill-id to dbbackup cmd, will overwrite Public.BillId"
  echo "  -t: set backup-type to dbbackup cmd, will overwrite Public.BackupType"
  echo "  -g: set data-schema-grant to dbbackup cmd, will overwrite Public.DataSchemaGrant"
  echo ""
  exit 1
}

Ports=""
configFiles=""
dbbackupOpt=""
while getopts 'p:k:l:t:g:h' OPT; do
    case $OPT in
        p)
          Ports="$OPTARG"
          Ports=${Ports//,/ }
          ;;
        k)
          BackupId="$OPTARG"
          dbbackupOpt="$dbbackupOpt --backup-id=$BackupId"
          ;;
        l)
          BillId="$OPTARG"
          dbbackupOpt="$dbbackupOpt --bill-id=$BillId"
          ;;
        t)
          BackupType="$OPTARG"
          dbbackupOpt="$dbbackupOpt --backup-type=$BackupType"
          ;;
        g)
          DSG="$OPTARG"
          dbbackupOpt="$dbbackupOpt --data-schema-grant=$DSG"
          ;;
        h) usage;;
        ?) usage;;
    esac
done
#shift $((OPTIND-1))
#Ports="$@"

get_config_files() {
  if [ -z "$Ports" ];then
    configFiles=$(find $scriptDir -maxdepth 1 -regex ".*dbbackup\.[0-9]+\.ini")
  else
    for port in $Ports; do
      fname=dbbackup.${port}.ini
      if [ -e "${scriptDir}/${fname}" ];then
        configFiles="${configFiles} $fname"
      else
        echo "file $fname not found for port $port" >&2
        exit 1
      fi
    done
  fi
  if [ -z "$configFiles" ];then
    echo -e "Error: no config files found\n" >&2
    usage
  fi
}

get_config_files

echo "begin mutli dbbackup `date '+%Y-%m-%d %H:%M:%S'`" >>$logfile
errPorts=""
okPorts=""

# 等待 dbbackup 响应 TERM 退出的秒数，超时后强杀
KILL_WAIT_SECS=30
# 正在运行的 dbbackup 进程 pid，为空表示没有进行中的备份
backupPid=""

# 收到 INT(ctrl+c) / TERM(kill) 信号：结束当前端口的 dbbackup，后续端口不再启动
on_signal() {
  local signo=$1 i
  echo "dbbackup_main.sh got signal $signo, stop backing up remaining ports" >&2
  if [ -n "$backupPid" ];then
    errPorts="$errPorts $port"
    # dbbackup 收到 TERM 会自行清理退出，超时才强杀
    kill -TERM "$backupPid" 2>/dev/null
    for ((i = 0; i < KILL_WAIT_SECS; i++)); do
      kill -0 "$backupPid" 2>/dev/null || break
      sleep 1
    done
    if kill -0 "$backupPid" 2>/dev/null;then
      kill -KILL "$backupPid" 2>/dev/null
    fi
    wait "$backupPid" 2>/dev/null
  fi
  echo "okPorts:$okPorts, errPorts:$errPorts"
  echo "ports backup failed: $errPorts" >&2
  exit $((128 + signo))
}
trap 'on_signal 2' INT
trap 'on_signal 15' TERM

for conf_file in $configFiles
do
    iniFile=$(basename "$conf_file")
    if [[ ! $iniFile == dbbackup.*.ini ]];then
      continue
    fi
    port=$(grep -Ei 'MysqlPort|\[Public\]' $conf_file |grep -v '^#' | grep -A1 'Public' |grep 'MysqlPort')
    port=$(echo `echo $port |head -1 | cut -d= -f2`)
    echo "now doing dbbackup for config file=$conf_file port=$port"
    echo "${scriptDir}/dbbackup dumpbackup --config=$conf_file $dbbackupOpt 2>&1 >> $logfile"
    # 后台启动 + wait 等待：bash 在 wait 中才能立即响应信号；前台运行时 trap 会延迟到 dbbackup 结束才执行
    ${scriptDir}/dbbackup dumpbackup --config=$conf_file $dbbackupOpt 2>&1 >> $logfile &
    backupPid=$!
    wait $backupPid
    backupRc=$?
    backupPid=""
    if [ $backupRc -eq 0 ];then
      okPorts="$okPorts $port"
    else
      errPorts="$errPorts $port"
    fi
done
# 输出可用于判断哪些 ports 成功，哪些失败
echo "okPorts:$okPorts, errPorts:$errPorts"
if [ -n "$errPorts" ];then
  echo "ports backup failed: $errPorts" >&2
  exit 1
fi