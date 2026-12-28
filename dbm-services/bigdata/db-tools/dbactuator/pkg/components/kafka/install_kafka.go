package kafka

import (
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/user"
	"runtime"
	"strings"
	"time"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/components"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/rollback"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/esutil"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/kafkautil"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/osutil"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/pkg/errors"
)

// aclConfigKeys lists the ACL-related kafka config keys that must be removed on a no_security
// cluster: with authentication disabled every connection is ANONYMOUS, so leaving these configured
// triggers ACL's deny-by-default and rejects all traffic. Kept as a named list so it can be reused
// without retyping the three keys.
var aclConfigKeys = []string{"authorizer.class.name", "super.users", "allow.everyone.if.no.acl.found"}

// deleteConfigLines removes every "key=value" line (leading whitespace allowed) for each of keys
// from filePath. Implemented as a plain line filter rather than shell/sed so that keys containing
// regex metacharacters (all of ours contain ".") can't be mis-escaped, and so matches are anchored
// to the start of the line instead of matching any line containing "key=" as a substring.
func deleteConfigLines(filePath string, keys []string) error {
	if len(keys) == 0 {
		return nil
	}
	content, err := os.ReadFile(filePath)
	if err != nil {
		return fmt.Errorf("read %s failed: %w", filePath, err)
	}
	prefixes := make([]string, len(keys))
	for i, key := range keys {
		prefixes[i] = key + "="
	}
	lines := strings.Split(string(content), "\n")
	kept := make([]string, 0, len(lines))
	for _, line := range lines {
		trimmed := strings.TrimLeft(line, " \t")
		drop := false
		for _, prefix := range prefixes {
			if strings.HasPrefix(trimmed, prefix) {
				drop = true
				break
			}
		}
		if !drop {
			kept = append(kept, line)
		}
	}
	if err := os.WriteFile(filePath, []byte(strings.Join(kept, "\n")), 0644); err != nil {
		return fmt.Errorf("write %s failed: %w", filePath, err)
	}
	return nil
}

// appendSuperUser appends an extra principal to the rendered super.users line in filePath. Used to
// grant the controller-only listener's ANONYMOUS principal super-user trust — that listener
// (CONTROLLER://ip:port) is hardcoded PLAINTEXT regardless of security mode, and it's the identity
// every broker-forwarded Envelope request carries there — without granting that same trust on
// broker listeners, where ANONYMOUS means an unauthenticated, untrusted client.
func appendSuperUser(filePath, principal string) error {
	content, err := os.ReadFile(filePath)
	if err != nil {
		return fmt.Errorf("read %s failed: %w", filePath, err)
	}
	lines := strings.Split(string(content), "\n")
	found := false
	for i, line := range lines {
		if !strings.HasPrefix(strings.TrimLeft(line, " \t"), "super.users=") {
			continue
		}
		found = true
		value := strings.SplitN(line, "=", 2)[1]
		for _, existing := range strings.Split(value, ";") {
			if existing == principal {
				// already present (e.g. a hand-edited dbconfig template) — nothing to do
				return nil
			}
		}
		lines[i] = line + ";" + principal
		break
	}
	if !found {
		return fmt.Errorf("super.users line not found in %s", filePath)
	}
	if err := os.WriteFile(filePath, []byte(strings.Join(lines, "\n")), 0644); err != nil {
		return fmt.Errorf("write %s failed: %w", filePath, err)
	}
	return nil
}

// configHasKey reports whether filePath contains a top-level "key=" line (leading whitespace
// allowed, anchored to the start of the line so it can't match a comment or a longer key that
// merely contains this one as a substring). Used to detect whether a rendered config came from a
// dbconfig template old enough to predate a given config key entirely.
func configHasKey(filePath, key string) (bool, error) {
	content, err := os.ReadFile(filePath)
	if err != nil {
		return false, fmt.Errorf("read %s failed: %w", filePath, err)
	}
	prefix := key + "="
	for _, line := range strings.Split(string(content), "\n") {
		if strings.HasPrefix(strings.TrimLeft(line, " \t"), prefix) {
			return true, nil
		}
	}
	return false, nil
}

// readConfigValue returns the trimmed value of the top-level "key=" line in filePath. found reports
// whether the key is present at all; the value may still be empty. Same line-anchoring rule as
// configHasKey, so a commented-out line never matches.
func readConfigValue(filePath, key string) (value string, found bool, err error) {
	content, err := os.ReadFile(filePath)
	if err != nil {
		return "", false, fmt.Errorf("read %s failed: %w", filePath, err)
	}
	prefix := key + "="
	for _, line := range strings.Split(string(content), "\n") {
		trimmed := strings.TrimLeft(line, " \t")
		if strings.HasPrefix(trimmed, prefix) {
			return strings.TrimSpace(strings.TrimPrefix(trimmed, prefix)), true, nil
		}
	}
	return "", false, nil
}

// shellSingleQuote wraps s in single quotes for safe use in a sourced shell file, rewriting each
// embedded single quote as close-quote, escaped quote, reopen-quote so the value round-trips unchanged.
func shellSingleQuote(s string) string {
	return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'"
}

// kafkaUIClusterEnv renders the broker-derived kafka-ui env lines from the rendered broker config at
// filePath, so kafka-ui always follows what the broker actually runs with instead of a second copy:
//   - KAFKA_CLUSTERS_0_SUPERUSERS from super.users, for both ZK and KRaft. This is an extension of the
//     DBM-built kafka-ui (the upstream kafbat/provectus ClustersProperties has no such field); it drives
//     the hidden/protected super-user behaviour. Skipped (with a warning) when absent or empty, e.g. a
//     no-security cluster.
//   - KAFKA_CLUSTERS_0_ZOOKEEPERCONNECT from zookeeper.connect, ZK mode only. It switches kafka-ui's
//     SCRAM user management to ZooKeeper, so it must never be set for KRaft, where the address is
//     either absent or points at a ZooKeeper the brokers do not read. KRaft is told apart by
//     process.roles, which only a KRaft broker/controller config carries; if a KRaft config also has
//     zookeeper.connect (custom parameter, migration leftover) it is ignored with a warning.
func kafkaUIClusterEnv(filePath string) (string, error) {
	var sb strings.Builder

	superUsers, found, err := readConfigValue(filePath, "super.users")
	if err != nil {
		return "", err
	}
	switch {
	case !found:
		logger.Warn("super.users not found in %s, skip KAFKA_CLUSTERS_0_SUPERUSERS", filePath)
	case superUsers == "":
		logger.Warn("super.users is empty in %s, skip KAFKA_CLUSTERS_0_SUPERUSERS", filePath)
	default:
		fmt.Fprintf(&sb, "export KAFKA_CLUSTERS_0_SUPERUSERS=%s\n", shellSingleQuote(superUsers))
	}

	processRoles, isKRaft, err := readConfigValue(filePath, "process.roles")
	if err != nil {
		return "", err
	}
	isKRaft = isKRaft && processRoles != ""

	zkConnect, found, err := readConfigValue(filePath, "zookeeper.connect")
	if err != nil {
		return "", err
	}
	switch {
	case isKRaft && found:
		logger.Warn("%s has both process.roles and zookeeper.connect, treat as KRaft and skip "+
			"KAFKA_CLUSTERS_0_ZOOKEEPERCONNECT", filePath)
	case isKRaft:
		// KRaft: user management goes through the Admin API, nothing to set
	case !found:
		logger.Info("zookeeper.connect not found in %s, skip KAFKA_CLUSTERS_0_ZOOKEEPERCONNECT", filePath)
	case zkConnect == "":
		logger.Warn("zookeeper.connect is empty in %s, skip KAFKA_CLUSTERS_0_ZOOKEEPERCONNECT", filePath)
	default:
		fmt.Fprintf(&sb, "export KAFKA_CLUSTERS_0_ZOOKEEPERCONNECT=%s\n", shellSingleQuote(zkConnect))
	}
	return sb.String(), nil
}

// InstallKafkaComp TODO
type InstallKafkaComp struct {
	GeneralParam *components.GeneralParam
	Params       *InstallKafkaParams
	KfConfig
	RollBackContext rollback.RollBackObjects
}

// InstallKafkaParams TODO
type InstallKafkaParams struct {
	KafkaConfigs      json.RawMessage `json:"kafka_configs" `  // server.properties
	Version           string          `json:"version" `        // 版本号eg
	Port              int             `json:"port" `           // 连接端口
	JmxPort           int             `json:"jmx_port" `       // 连接端口
	Retention         int             `json:"retention" `      // 保存时间
	Replication       int             `json:"replication" `    // 默认副本数
	Partition         int             `json:"partition" `      // 默认分区数
	Factor            int             `json:"factor" `         // __consumer_offsets副本数
	ZookeeperIP       string          `json:"zookeeper_ip" `   // zookeeper ip, eg: ip1,ip2,ip3
	ZookeeperConf     string          `json:"zookeeper_conf" ` // zookeeper ip, eg: ip1,ip2,ip3
	MyID              int             `json:"my_id" `          // 默认副本数
	JvmMem            string          `json:"jvm_mem"`         //  eg: 10g
	Host              string          `json:"host" `
	ClusterName       string          `json:"cluster_name" ` // 集群名
	Username          string          `json:"username" `
	Password          string          `json:"password" `
	BkBizID           int             `json:"bk_biz_id"`
	DbType            string          `json:"db_type"`
	ServiceType       string          `json:"service_type"`
	NoSecurity        int             `json:"no_security"`        // 兼容现有,0:有鉴权,1:无鉴权
	RetentionBytes    int             `json:"retention_bytes"`    // log.retention.bytes 默认-1
	Rack              string          `json:"rack"`               // 所属机架
	NodeID            int             `json:"node_id"`            // 节点ID
	Role              string          `json:"role"`               // 节点角色
	ControllerVoters  string          `json:"controller_voters"`  // 控制器选举节点列表
	ControllerServers string          `json:"controller_servers"` // 控制器节点列表
}

// InitDirs TODO
type InitDirs = []string

// Port TODO
type Port = int

// KfConfig 目录定义等
type KfConfig struct {
	InstallDir   string `json:"install_dir"`  // /data
	KafkaEnvDir  string `json:"kafkaenv_dir"` //  /data/kafkaenv
	KafkaDir     string
	ZookeeperDir string
}

// CmakConfig Kafka manager config
type CmakConfig struct {
	ZookeeperIP string
	ClusterName string
	Version     string
	Username    string
	Password    string
	NodeIP      string
	HTTPPath    string
}

// InitDefaultParam TODO
func (i *InstallKafkaComp) InitDefaultParam() (err error) {
	logger.Info("start InitDefaultParam")
	// var mountpoint string
	i.InstallDir = cst.DefaultPkgDir
	i.KafkaEnvDir = cst.DefaultKafkaEnv
	i.KafkaDir = cst.DefaultKafkaDir
	i.ZookeeperDir = cst.DefaultZookeeperDir

	return nil
}

// InitKafkaNode TODO
/*
创建实例相关的数据，日志目录以及修改权限
*/
func (i *InstallKafkaComp) InitKafkaNode() error {

	execUser := cst.DefaultExecUser
	logger.Info("检查用户[%s]是否存在", execUser)
	if _, err := user.Lookup(execUser); err != nil {
		logger.Info("用户[%s]不存在，开始创建", execUser)
		if output, err := osutil.ExecShellCommand(false,
			fmt.Sprintf("useradd %s -g root -s /bin/bash -d /home/mysql",
				execUser)); err != nil {
			logger.Error("创建系统用户[%s]失败,%s, %v", execUser, output, err.Error())
			return err
		}
		logger.Info("用户[%s]创建成功", execUser)
	} else {
		logger.Info("用户[%s]存在, 跳过创建", execUser)
	}

	// mkdir
	extraCmd := fmt.Sprintf("rm -rf %s", i.KafkaEnvDir)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}
	extraCmd = fmt.Sprintf("mkdir -p %s ; chown -R mysql %s", i.KafkaEnvDir, "/data/kafka*")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}

	// 假设此处能访问 i.Params.Port
	kafkaPort := fmt.Sprint(i.Params.Port) // 如果 Port 是 int 会转成字符串

	logger.Info("写入 /etc/profile.d/kafkaenv.sh")

	scriptFile := "/etc/profile.d/kafkaenv.sh"
	scripts := []byte(fmt.Sprintf(`# kafkaenv 设置
# 提高文件描述符限制
ulimit -n 512000

# Java 环境
export JAVA_HOME=/data/kafkaenv/jdk
export JRE=$JAVA_HOME/jre

# Kafka 端口
export KAFKA_PORT=%s

# PATH 优先包含 mysql 和 jdk/jre bin
export PATH=/usr/local/bin:/usr/local/mysql/bin:$JAVA_HOME/bin:$JRE/bin:$PATH

# 类路径
export CLASSPATH=".:$JAVA_HOME/lib:$JRE/lib:$CLASSPATH"
`, kafkaPort))

	if err := os.WriteFile(scriptFile, scripts, 0644); err != nil {
		logger.Error("write %s failed, %v", scriptFile, err)
		return err
	}

	// 设置权限并立即在当前 shell（子进程）中生效
	extraCmd = fmt.Sprintf("chmod 0755 %s && bash -c 'source %s || true'", scriptFile, scriptFile)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("修改系统参数失败:%s", err.Error())
		return err
	}

	// 1. 设置 Kafka 内核参数（内存映射上限 + 跨城/大流量 TCP 缓冲区与慢启动优化）
	logger.Info("写入 /etc/sysctl.d/99-kafka.conf")
	sysctlFile := "/etc/sysctl.d/99-kafka.conf"
	if err := os.WriteFile(sysctlFile, []byte(kafkaSysctlContent), 0644); err != nil {
		logger.Error("write %s failed, %v", sysctlFile, err)
		return err
	}
	// 立即生效
	extraCmd = fmt.Sprintf("sysctl -p %s", sysctlFile)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("apply sysctl config failed: %s", err.Error())
		return err
	}

	// 2. 如果版本 >= 4.0，写入 kafkaenv4.sh
	if kafkautil.CompareVersion(i.Params.Version, cst.Kafka400) >= 0 {
		logger.Info("版本 >= 4.0，写入 /etc/profile.d/kafkaenv4.sh")
		kafkaenv4File := "/etc/profile.d/kafkaenv4.sh"
		kafkaenv4Content := []byte(fmt.Sprintf(`# Kafka 4.0+ SASL 环境变量
export SASL_USERNAME="%s"
export SASL_PASSWORD="%s"
export SASL_MECHANISM=scram-sha512
export SASL_ENABLED=true
`, i.Params.Username, i.Params.Password))
		if err := os.WriteFile(kafkaenv4File, kafkaenv4Content, 0644); err != nil {
			logger.Error("write %s failed, %v", kafkaenv4File, err)
			return err
		}
		// 立即生效
		extraCmd = fmt.Sprintf("chmod 0755 %s && bash -c 'source %s || true'", kafkaenv4File, kafkaenv4File)
		if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
			logger.Error("apply kafkaenv4 failed: %s", err.Error())
			return err
		}
	}

	// 创建 java 软链接到 /usr/bin/java，解决 crontab 拉起 supervisord 时找不到 java 的问题
	extraCmd = ". /etc/profile; [ ! -e /usr/bin/java ] && ln -sf $JAVA_HOME/bin/java /usr/bin/java || true"
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("创建java软链接失败: %s", err.Error())
		return err
	}
	logger.Info("检查并创建java软链接完成")

	return nil
}

// DecompressKafkaPkg TODO
/**
 * @description:  校验、解压kafka安装包
 * @return {*}
 */
func (i *InstallKafkaComp) DecompressKafkaPkg() (err error) {

	pkgAbPath := "kafkapack-" + i.Params.Version + ".tar.gz"
	extraCmd := fmt.Sprintf("cp %s %s", i.InstallDir+"/"+pkgAbPath, i.KafkaEnvDir)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	if err = os.Chdir(i.KafkaEnvDir); err != nil {
		return fmt.Errorf("cd to dir %s failed, err:%w", i.KafkaEnvDir, err)
	}
	if output, err := osutil.ExecShellCommand(false, fmt.Sprintf("tar zxf %s", pkgAbPath)); err != nil {
		logger.Error("tar zxf %s error:%s,%s", pkgAbPath, output, err.Error())
		return err
	}

	logger.Info("kafka binary directory: %s", i.KafkaEnvDir)
	if _, err := os.Stat(i.KafkaEnvDir); err != nil {
		logger.Error("%s check failed, %v", i.KafkaEnvDir, err)
		return err
	}
	logger.Info("decompress kafka pkg successfully")
	return nil
}

// InstallSupervisor TODO
/**
 * @description:  安装supervisor
 * @return {*}
 */
func (i *InstallKafkaComp) InstallSupervisor() (err error) {
	// check supervisor exist
	if !util.FileExists(cst.DefaultKafkaSupervisorConf) {
		logger.Error("supervisor not exist, %v", err)
		return err
	}
	extraCmd := fmt.Sprintf("ln -sf %s %s", i.KafkaEnvDir+"/"+"pypy-5.9.0", i.KafkaEnvDir+"/"+"python")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("ln -sf %s %s", i.KafkaEnvDir+"/"+"supervisor/conf/supervisord.conf",
		"/etc/supervisord.conf")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("ln -sf %s %s", i.KafkaEnvDir+"/"+"supervisor/bin/supervisorctl",
		"/usr/local/bin/supervisorctl")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("ln -sf %s %s", i.KafkaEnvDir+"/"+"python/bin/supervisord",
		"/usr/local/bin/supervisord")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	if err = sedEsConfig(i.KafkaEnvDir); err != nil {
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s ", i.KafkaEnvDir)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = "ps -ef | grep supervisord | grep -v grep | awk {'print \"kill -9 \" $2'} | sh"
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	// crontab
	if err = configCrontab(); err != nil {
		return err
	}
	startCmd := `su - mysql -c "/usr/local/bin/supervisord -c /data/kafkaenv/supervisor/conf/supervisord.conf"`
	logger.Info(fmt.Sprintf("execute supervisor [%s] begin", startCmd))
	pid, err := osutil.RunInBG(false, startCmd)
	logger.Info(fmt.Sprintf("execute supervisor [%s] end, pid: %d", startCmd, pid))
	if err != nil {
		return err
	}
	return nil
}

func sedEsConfig(kafkaEnvDir string) (err error) {
	extraCmd := fmt.Sprintf("sed -i 's/esenv/kafkaenv/g' %s", kafkaEnvDir+"/supervisor/check_supervisord.sh")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("sed -i 's/esenv/kafkaenv/g' %s", kafkaEnvDir+"/supervisor/conf/supervisord.conf")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("sed -i 's/esenv/kafkaenv/g' %s", kafkaEnvDir+"/supervisor/bin/supervisorctl")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("sed -i 's/esenv/kafkaenv/g' %s", kafkaEnvDir+"/pypy-5.9.0/bin/supervisord")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("sed -i 's/esenv/kafkaenv/g' %s", kafkaEnvDir+"/python/bin/supervisorctl")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf("rm %s ", kafkaEnvDir+"/supervisor/conf/elasticsearch.ini")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	return nil
}

func configCrontab() (err error) {
	extraCmd := `crontab  -l -u mysql >/home/mysql/crontab.bak`
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
	}
	extraCmd = `sed -i '/check_supervisord.sh/d' /home/mysql/crontab.bak`
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = fmt.Sprintf(
		`echo '*/1 * * * *  source /etc/profile && %s >> /data/kafkaenv/supervisor/check_supervisord.err 2>&1' >>%s`,
		"/data/kafkaenv/supervisor/check_supervisord.sh", "/home/mysql/crontab.bak")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	extraCmd = `crontab -u mysql /home/mysql/crontab.bak`
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	return nil
}

// InstallZookeeper TODO
/**
 * @description: 安装zookeeper
 * @return {*}
 */
func (i *InstallKafkaComp) InstallZookeeper() error {

	var (
		nodeIP           = i.Params.Host
		myID             = i.Params.MyID
		zookeeperConf    = i.Params.ZookeeperConf
		username         = i.Params.Username
		password         = i.Params.Password
		noSecurity       = i.Params.NoSecurity
		version          = i.Params.Version
		ZookeeperBaseDir = fmt.Sprintf("%s/zookeeper-%s", cst.DefaultKafkaEnv, cst.DefaultZookeeperVersion)
	)

	if _, err := net.Dial("tcp", net.JoinHostPort(nodeIP, "2181")); err == nil {
		logger.Error("zookeeper process exist")
		return errors.New("zookeeper process exist")
	}

	zookeeperLink := fmt.Sprintf("%s/zk", cst.DefaultKafkaEnv)
	extraCmd := fmt.Sprintf("ln -s %s %s ", ZookeeperBaseDir, zookeeperLink)
	if output, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("link zookeeperLink failed, %s, %s", output, err.Error())
		return err
	}

	// mkdir
	extraCmd = fmt.Sprintf("mkdir -p %s ; mkdir -p %s ; mkdir -p %s ; mkdir -p %s ; chown -R mysql %s",
		cst.DefaultZookeeperLogsDir, cst.DefaultZookeeperDataDir, cst.DefaultZookeeperConfDir, cst.DefaultZookeeperLogDir,
		"/data/kafka*")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s", cst.DefaultZookeeperLogDir)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}

	if err := configZookeeper(username, password, zookeeperLink, zookeeperConf, myID); err != nil {
		return err
	}

	// 将expoter参数写入环境变量
	logger.Info("Wring exporter parameter to env...")
	if err := kafkautil.ExporterParam(noSecurity, username, password, version); err != nil {
		return err
	}

	logger.Info("生成zookeeper.ini文件")
	zookeeperini := esutil.GenZookeeperini()
	zookeeperiniFile := fmt.Sprintf("%s/zookeeper.ini", cst.DefaultKafkaSupervisorConf)
	if err := os.WriteFile(zookeeperiniFile, zookeeperini, 0); err != nil {
		logger.Error("write %s failed, %v", zookeeperiniFile, err)
	}

	extraCmd = fmt.Sprintf("chmod 777 %s/zookeeper.ini ", cst.DefaultKafkaSupervisorConf)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s ", i.KafkaEnvDir)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	if err := esutil.SupervisorctlUpdate(); err != nil {
		logger.Error("supervisort update failed %v", err)
	}

	// sleep 30
	time.Sleep(30 * time.Second)

	if _, err := net.Dial("tcp", net.JoinHostPort(nodeIP, "2181")); err != nil {
		logger.Error("zookeeper start failed %v", err)
		return err
	}

	return nil
}

func configZookeeper(username string, password string, zookeeperLink string, zookeeperConf string,
	myID int) (err error) {
	extraCmd := fmt.Sprintf(`echo 'export USERNAME=%s
export PASSWORD=%s'>> /etc/profile`, username, password)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("zoo.cfg")
	extraCmd = fmt.Sprintf(zookeeperConfig, cst.DefaultZookeeperDataDir, cst.DefaultZookeeperLogsDir,
		cst.DefaultZookeeperDynamicConf, zookeeperLink+"/conf/zoo.cfg")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf(`echo "%s" > %s`, zookeeperConf, cst.DefaultZookeeperDynamicConf)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf(`echo %d > %s`, myID, cst.DefaultZookeeperDataDir+"/myid")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("配置jvm参数")
	extraCmd = fmt.Sprintf(`echo "export JVMFLAGS=\"-Xms1G -Xmx4G \$JVMFLAGS\"" > %s`,
		zookeeperLink+"/conf/java.env")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	return nil
}

const zookeeperConfig = `echo "tickTime=2000
initLimit=10
syncLimit=5
dataDir=%s
dataLogDir=%s
autopurge.snapRetainCount=3
autopurge.purgeInterval=1
reconfigEnabled=true
skipACL=yes
dynamicConfigFile=%s" > %s`

// InitKafkaUser TODO
func (i *InstallKafkaComp) InitKafkaUser() (err error) {

	var (
		zookeeperIP  = i.Params.ZookeeperIP
		version      = i.Params.Version
		username     = i.Params.Username
		password     = i.Params.Password
		kafkaBaseDir = fmt.Sprintf("%s/kafka-%s", cst.DefaultKafkaEnv, version)
	)
	zookeeperIPList := strings.Split(zookeeperIP, ",")
	extraCmd := fmt.Sprintf(
		"%s %s:2181,%s:2181,%s:2181/ %s \"%s=[iterations=8192,password=%s],%s=[password=%s]\" %s %s",
		kafkaBaseDir+"/bin/kafka-configs.sh --zookeeper",
		zookeeperIPList[0], zookeeperIPList[1], zookeeperIPList[2],
		"--alter --add-config",
		"SCRAM-SHA-256",
		password,
		"SCRAM-SHA-512",
		password,
		"--entity-type users --entity-name",
		username)
	if output, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("create user failed, %s, %s", output, err.Error())
	}

	extraCmd = fmt.Sprintf(
		"%s/bin/kafka-acls.sh --authorizer-properties zookeeper.connect=%s:2181 "+
			" --add --allow-principal User:%s --operation All "+
			" --topic '*' --group '*' --cluster",
		kafkaBaseDir,
		zookeeperIPList[0],
		username,
	)
	logger.Info(extraCmd)
	if output, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("kafka-acls.sh failed, %s, %s", output, err.Error())
	}

	return nil
}

// InstallBroker TODO
/**
 * @description: 安装broker
 * @return {*}
 */
func (i *InstallKafkaComp) InstallBroker() error {
	var (
		retentionHours    = i.Params.Retention
		replicationNum    = i.Params.Replication
		partitionNum      = i.Params.Partition
		factor            = i.Params.Factor
		nodeIP            = i.Params.Host
		port              = i.Params.Port
		jmxPort           = i.Params.JmxPort
		version           = i.Params.Version
		processors        = runtime.NumCPU()
		zookeeperIP       = i.Params.ZookeeperIP
		kafkaBaseDir      = fmt.Sprintf("%s/kafka-%s", cst.DefaultKafkaEnv, version)
		username          = i.Params.Username
		password          = i.Params.Password
		noSecurity        = i.Params.NoSecurity
		brokerConfig      = i.Params.KafkaConfigs
		retentionBytes    = i.Params.RetentionBytes
		rack              = i.Params.Rack
		nodeID            = i.Params.NodeID
		processRoles      = i.Params.Role
		controllerServers = i.Params.ControllerServers
	)

	if retentionBytes == 0 {
		retentionBytes = -1
	}
	// controller指定端口2181
	if processRoles == cst.KafkaRoleController {
		port = cst.KafkaControllerPort
	}
	listeners := fmt.Sprintf("%s:%d", nodeIP, port)

	// ln -s /data/kafkaenv/kafka-$version /data/kafkaenv/kafka
	kafkaLink := fmt.Sprintf("%s/kafka", cst.DefaultKafkaEnv)
	extraCmd := fmt.Sprintf("ln -s %s %s ", kafkaBaseDir, kafkaLink)
	if output, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("copy basedir failed, %s, %s", output, err.Error())
		return err
	}

	extraCmd = fmt.Sprintf("mkdir -p %s ; chown -R mysql %s", cst.DefaultKafkaLogDir, "/data/kafka*")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}

	// 多磁盘判断逻辑
	kafkaDataDir := cst.DefaultKafkaDataDir
	localDisks := esutil.GetPath()
	diskCount := len(localDisks)
	if diskCount != 0 {
		var paths []string
		for _, disk := range localDisks {
			path := disk + "/kafkadata"
			extraCmd = fmt.Sprintf("mkdir -p %s ; chown -R mysql %s", path, path)
			if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
				logger.Error("初始化实例目录失败:%s", err.Error())
				return err
			}
			paths = append(paths, path)
		}
		kafkaDataDir = strings.Join(paths, ",")
	} else {
		extraCmd = fmt.Sprintf("mkdir -p %s ; chown -R mysql %s", kafkaDataDir, kafkaDataDir)
		if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
			logger.Error("初始化实例目录失败:%s", err.Error())
			return err
		}
	}

	zookeeperIPList := strings.Split(zookeeperIP, ",")
	ipWithPorts := make([]string, len(zookeeperIPList))
	for i, ip := range zookeeperIPList {
		ipWithPorts[i] = fmt.Sprintf("%s:%d", ip, cst.KafkaZKPort)
	}
	zookeeperConnect := strings.Join(ipWithPorts, ",") + "/"

	networkThreads, ioThreads, replicaFetchers := calcKafkaThreadCounts(processors)
	instMem, err := esutil.GetInstMem()
	if err != nil {
		logger.Error("获取实例内存失败, err: %v", err)
		return fmt.Errorf("获取实例内存失败, err: %w", err)
	}
	replicaFetchMaxBytes, replicaFetchResponseMaxBytes := calcKafkaReplicaFetchBytes(instMem)

	// 兼容老的配置文件方式
	if !strings.Contains(string(brokerConfig), "log.retention.hours") {
		extraCmd = fmt.Sprintf(kafkaConfig, retentionHours, replicationNum, partitionNum, networkThreads, factor, replicationNum, ioThreads,
			replicaFetchers, replicaFetchMaxBytes, replicaFetchResponseMaxBytes,
			kafkaDataDir, listeners, listeners, zookeeperIPList[0], zookeeperIPList[1], zookeeperIPList[2],
			kafkaLink+"/config/server.properties")
		if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
			logger.Error("%s execute failed, %v", extraCmd, err)
			return err
		}
	} else {
		templateData := kafkautil.TemplateData{
			NumNetWorkThreads:                networkThreads,
			LogRetentionHours:                retentionHours,
			DefaultReplicationFactor:         replicationNum,
			NumPartitions:                    partitionNum,
			NumIOThreads:                     ioThreads,
			NumReplicaFetchers:               replicaFetchers,
			ReplicaFetchMaxBytes:             replicaFetchMaxBytes,
			ReplicaFetchResponseMaxBytes:     replicaFetchResponseMaxBytes,
			LogDirs:                          kafkaDataDir,
			Listeners:                        listeners,
			ZookeeperConnect:                 zookeeperConnect,
			LogRetentionBytes:                retentionBytes,
			BrokerRack:                       rack,
			ControllerQuorumBootstrapServers: controllerServers,
			NodeId:                           nodeID,
			ProcessRoles:                     processRoles,
			UpperProcessRoles:                strings.ToUpper(processRoles),
			Username:                         username,
		}
		if err := kafkautil.CreateServerPropertiesFile(brokerConfig, templateData, cst.KafkaTmpConfig); err != nil {
			return err
		}
		if processRoles == cst.KafkaRoleController {
			// controller节点只有一个listener（CONTROLLER://ip:port），且
			// listener.security.protocol.map里固定是PLAINTEXT，不随no_security渲染，所以这里的
			// sasl/inter-broker配置删除跟ACL无关，是controller-only节点一直以来都需要的处理，
			// 必须无条件执行——不能挂在下面的authorizer.class.name判断里，否则老dbconfig（没有
			// authorizer.class.name）渲染出来的controller会残留这些不适用的broker配置。
			logger.Info("controller mode, 去掉sasl配置")
			if err := deleteConfigLines(cst.KafkaTmpConfig, []string{
				"sasl.enabled.mechanisms",
				"sasl.mechanism.inter.broker.protocol",
				"inter.broker.listener.name",
			}); err != nil {
				logger.Error("%v", err)
				return err
			}

			// authorizer.class.name完全不存在，说明这份配置来自ACL功能上线之前的dbconfig模板
			// （这个集群还没启用ACL）。这个检查是为了让dbactuator新版本兼容老python/dbconfig：
			// 二者独立发布时，dbactuator先上线的这段时间里，老单据（包括老单据的重试）渲染出来的
			// 配置不会有下面用到的super.users这一行，如果无条件执行会直接报错装不起来。
			hasAuthorizer, err := configHasKey(cst.KafkaTmpConfig, "authorizer.class.name")
			if err != nil {
				logger.Error("%v", err)
				return err
			}
			if !hasAuthorizer {
				logger.Info("authorizer.class.name not found, skip appending ANONYMOUS to super.users (pre-ACL dbconfig)")
			} else {
				// broker把客户端请求通过Envelope转发给controller时，controller在这条连接上看到的
				// 身份是ANONYMOUS，而不是原始客户端。Kafka官方要求controller也必须配置authorizer
				// （集群级管理请求、ACL管理请求都是controller侧校验的），所以不能像no_security那样
				// 把ACL配置整体删掉——只把ANONYMOUS单独加入controller自己的super.users，放行broker
				// 转发的Envelope请求；broker自己的super.users不受影响，broker listener上的ANONYMOUS
				// 仍然是不可信身份，正常走ACL校验。
				logger.Info("放行controller listener上的ANONYMOUS转发身份")
				if err := appendSuperUser(cst.KafkaTmpConfig, "User:ANONYMOUS"); err != nil {
					logger.Error("%v", err)
					return err
				}
			}
		}
		// copy to server.properties
		extraCmd = fmt.Sprintf("cp %s %s", cst.KafkaTmpConfig, cst.KafkaConfigFile)
		logger.Info("Exec cmd [%s]", extraCmd)
		if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
			logger.Error("%s execute failed, %v", extraCmd, err)
			return err
		}
	}

	//  not enabled security
	if noSecurity == 1 {
		// remove sasl config, and authorizer.class.name/super.users/allow.everyone.if.no.acl.found
		// so ACL is never half-configured on a cluster with authentication disabled
		serverPropertiesFile := kafkaLink + "/config/server.properties"
		keys := append([]string{
			"sasl.enabled.mechanisms",
			"sasl.mechanism.inter.broker.protocol",
			"security.inter.broker.protocol",
		}, aclConfigKeys...)
		if err := deleteConfigLines(serverPropertiesFile, keys); err != nil {
			logger.Error("%v", err)
			return err
		}
		extraCmd := fmt.Sprintf(`sed -i "s/SASL_PLAINTEXT/PLAINTEXT/g" %s`, serverPropertiesFile)
		if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
			logger.Error("%s execute failed, %v", extraCmd, err)
			return err
		}
	}

	if kafkautil.CompareVersion(version, cst.Kafka400) >= 0 {
		if err := i.FormatDir(); err != nil {
			return err
		}
	}

	if err := configKafka(username, password, kafkaLink, jmxPort); err != nil {
		return err
	}

	if err := startKafka(i.KafkaEnvDir, noSecurity, processRoles); err != nil {
		return err
	}

	// sleep 60s for wating kafka up
	time.Sleep(30 * time.Second)

	if _, err := net.Dial("tcp", net.JoinHostPort(nodeIP, fmt.Sprintf("%d", port))); err != nil {
		logger.Error("broker start failed %v", err)
		return err
	}
	return nil
}

func configKafka(username string, password string, kafkaLink string, jmxPort int) error {
	logger.Info("配置jaas")
	extraCmd := fmt.Sprintf(`echo 'KafkaServer {
  org.apache.kafka.common.security.scram.ScramLoginModule required
  username="%s"
  password="%s";
};' > %s`, username, password, kafkaLink+"/config/kafka_server_scram_jaas.conf")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("配置run-class.sh")
	extraCmd = fmt.Sprintf("sed -i 's/esenv/kafkaenv/g' %s", kafkaLink+"/bin/kafka-run-class.sh")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("配置start.sh")
	extraCmd = fmt.Sprintf("sed -i '/export KAFKA_HEAP_OPTS=\"-Xmx1G -Xms1G\"/a\\    export JMX_PORT=\"%d\"' %s",
		jmxPort,
		kafkaLink+"/bin/kafka-server-start.sh")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	// 配置jvm参数
	if err := configJVM(kafkaLink); err != nil {
		return err
	}

	extraCmd = fmt.Sprintf(
		"echo \"export KAFKA_OPTS=\\\"\\${KAFKA_OPTS} -javaagent:%s=7071:%s/kafka-2_0_0.yml\\\"\" > %s",
		kafkaLink+"/libs/jmx_prometheus_javaagent-0.17.2.jar", kafkaLink+"/config", "insert.txt")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("sed -i '23 r insert.txt' %s", kafkaLink+"/bin/kafka-server-start.sh")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("cp %s %s", kafkaLink+"/bin/kafka-server-start.sh", kafkaLink+
		"/bin/kafka-server-scram-start.sh")
	if output, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("copy start.sh failed, %s, %s", output, err.Error())
		return err
	}

	extraCmd = fmt.Sprintf("sed -i '$d' %s", kafkaLink+"/bin/kafka-server-scram-start.sh")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf(
		"echo 'exec $base_dir/kafka-run-class.sh $EXTRA_ARGS %s=$base_dir/../%s  kafka.Kafka \"$@\"' >> %s",
		"-Djava.security.auth.login.config",
		"config/kafka_server_scram_jaas.conf",
		kafkaLink+"/bin/kafka-server-scram-start.sh")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	return nil
}

func configJVM(kafkaLink string) (err error) {
	var instMem uint64

	if instMem, err = esutil.GetInstMem(); err != nil {
		logger.Error("获取实例内存失败, err: %w", err)
		return fmt.Errorf("获取实例内存失败, err: %w", err)
	}
	jvmSize := instMem
	if jvmSize > uint64(cst.Kafka64GB) {
		jvmSize = uint64(cst.KafkaMaxHeap)
	} else {
		jvmSize = jvmSize / 2
	}
	extraCmd := fmt.Sprintf("sed -i 's/-Xmx1G -Xms1G/-Xmx%dM -Xms%dM/g' %s", jvmSize, jvmSize,
		kafkaLink+"/bin/kafka-server-start.sh")
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	return nil
}

func startKafka(kafkaEnvDir string, noSecurity int, role string) (err error) {
	logger.Info("生成kafka.ini文件")
	kafkaini := esutil.GenKafkaini()
	kafkainiFile := fmt.Sprintf("%s/kafka.ini", cst.DefaultKafkaSupervisorConf)
	if err = os.WriteFile(kafkainiFile, kafkaini, 0); err != nil {
		logger.Error("write %s failed, %v", kafkainiFile, err)
	}

	extraCmd := fmt.Sprintf("chmod 777 %s/kafka.ini ", cst.DefaultKafkaSupervisorConf)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s ", kafkaEnvDir)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	// Security related
	if noSecurity == 1 || role == cst.KafkaRoleController {
		extraCmd = fmt.Sprintf("sed -i 's/kafka-server-scram-start.sh/kafka-server-start.sh/' %s/kafka.ini",
			cst.DefaultKafkaSupervisorConf)
		if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
			logger.Error("%s execute failed, %v", extraCmd, err)
			return err
		}
	}

	if err = esutil.SupervisorctlUpdate(); err != nil {
		logger.Error("supervisort update failed %v", err)
		return err
	}
	return nil
}

const (
	kafkaSmallMemThresholdMB               uint64 = 16384
	kafkaSmallReplicaFetchMaxBytes                = 16777216  // 16 MiB (<= 16G)
	kafkaSmallReplicaFetchResponseMaxBytes        = 33554432  // 32 MiB (<= 16G)
	kafkaLargeReplicaFetchMaxBytes                = 33554432  // 32 MiB (> 16G)
	kafkaLargeReplicaFetchResponseMaxBytes        = 104857600 // 100 MiB (> 16G)
)

const kafkaSysctlContent = `# Kafka kernel parameters
vm.max_map_count = 262144
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.ipv4.tcp_window_scaling = 1
net.ipv4.tcp_rmem = 4096 87380 16777216
net.ipv4.tcp_wmem = 4096 16384 16777216
net.ipv4.tcp_slow_start_after_idle = 0
`

// calcKafkaThreadCounts 按宿主机 CPU 核数计算 Kafka 线程数（4C/8C/16C/24C/32C/64C 阶梯收敛）
func calcKafkaThreadCounts(cpu int) (networkThreads, ioThreads, replicaFetchers int) {
	if cpu < 1 {
		cpu = 1
	}
	networkThreads = min(cpu, max(8, cpu/2))
	ioThreads = max(cpu, min(16, cpu*2))
	replicaFetchers = max(1, min(cpu/2, max(4, cpu/4)))
	return networkThreads, ioThreads, replicaFetchers
}

// calcKafkaReplicaFetchBytes 按宿主机内存（MiB）分档计算副本拉取批次大小：
// 小内存档（<=16G）：16MB / 32MB；大内存档（>16G）：32MB / 100MB。
func calcKafkaReplicaFetchBytes(memMB uint64) (fetchMaxBytes, responseMaxBytes int) {
	if memMB <= kafkaSmallMemThresholdMB {
		return kafkaSmallReplicaFetchMaxBytes, kafkaSmallReplicaFetchResponseMaxBytes
	}
	return kafkaLargeReplicaFetchMaxBytes, kafkaLargeReplicaFetchResponseMaxBytes
}

const kafkaConfig = `echo "log.retention.hours=%d
default.replication.factor=%d
num.partitions=%d
num.network.threads=%d
num.recovery.threads.per.data.dir=2
offsets.topic.replication.factor=%d
transaction.state.log.replication.factor=%d
transaction.state.log.min.isr=1
group.initial.rebalance.delay.ms=3000
num.io.threads=%d
num.replica.fetchers=%d
replica.fetch.max.bytes=%d
replica.fetch.response.max.bytes=%d
replica.lag.time.max.ms=30000
unclean.leader.election.enable=true
delete.topic.enable=true
auto.leader.rebalance.enable=true
auto.create.topics.enable=true
replica.socket.receive.buffer.bytes=-1
socket.send.buffer.bytes=-1
socket.receive.buffer.bytes=-1
socket.request.max.bytes=104857600
message.max.bytes=104857600
log.flush.interval.messages=9223372036854775807
log.flush.interval.ms=9223372036854775807
log.cleanup.policy=delete
log.segment.bytes=1073741824
log.retention.check.interval.ms=300000
zookeeper.connection.timeout.ms=6000
log.dirs=%s
listeners=SASL_PLAINTEXT://%s
advertised.listeners=SASL_PLAINTEXT://%s
zookeeper.connect=%s:2181,%s:2181,%s:2181/
# List of enabled mechanisms, can be more than one
sasl.enabled.mechanisms=SCRAM-SHA-512

# Specify one of of the SASL mechanisms
sasl.mechanism.inter.broker.protocol=SCRAM-SHA-512
security.inter.broker.protocol=SASL_PLAINTEXT" > %s`

// InstallManager TODO
/**
 * @description: 安装kafka manager
 * @return {*}
 */
func (i *InstallKafkaComp) InstallManager() error {

	var (
		nodeIP           = i.Params.Host
		port             = cst.KafkaUIPort
		clusterName      = i.Params.ClusterName
		zookeeperIP      = i.Params.ZookeeperIP
		version          = i.Params.Version
		username         = i.Params.Username
		password         = i.Params.Password
		ZookeeperBaseDir = fmt.Sprintf("%s/zookeeper-%s", cst.DefaultKafkaEnv, cst.DefaultZookeeperVersion)
		bkBizID          = i.Params.BkBizID
		dbType           = i.Params.DbType
		serviceType      = i.Params.ServiceType
		noSecurity       = i.Params.NoSecurity
	)

	if err := installZookeeper(ZookeeperBaseDir, i.KafkaEnvDir); err != nil {
		return err
	}

	// 0.10.2版本默认不开启鉴权
	if version == cst.Kafka0102 {
		noSecurity = 1
	}

	// Sleep 10 secs
	time.Sleep(10 * time.Second)

	cmakConfPath := i.KafkaEnvDir + "/cmak-3.0.0.5/conf/application.conf"
	extraCmd := fmt.Sprintf("sed -i 's/kafka-manager-zookeeper/%s/g' %s", nodeIP, cmakConfPath)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	// 修改 play.http.contex="/{bkid}/{dbtype}/{cluster}/kafka_manager"
	httpPath := fmt.Sprintf("/%d/%s/%s/%s", bkBizID, dbType, clusterName, serviceType)
	extraCmd = fmt.Sprintf("sed -i '/play.http.context/s#/#%s#' %s", httpPath, cmakConfPath)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	/* 配置账号密码
	basicAuthentication.enabled=true
	*/
	extraCmd = fmt.Sprintf(`sed -i -e  '/basicAuthentication.enabled/s/false/true/' \
	-e '/basicAuthentication.username=/d' \
	-e '/basicAuthentication.password=/d' \
	-e '$a\basicAuthentication.username="%s"' \
	-e '$a\basicAuthentication.password="%s"'   %s `, username, password,
		i.KafkaEnvDir+"/cmak-3.0.0.5/conf/application.conf")

	logger.Info("Exec: [%s]", extraCmd)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	portConf := fmt.Sprintf("play.server.http.port=%d", port)
	extraCmd = fmt.Sprintf(`grep -qxF '%s' %s || echo '%s' >> %s`, portConf, cmakConfPath, portConf, cmakConfPath)
	if _, err := osutil.ExecShellCommandJ(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}
	if err := startManager(i.KafkaEnvDir); err != nil {
		return err
	}

	for i := 0; i < 30; i++ {
		time.Sleep(10 * time.Second)
		if _, err := net.Dial("tcp", net.JoinHostPort(nodeIP, fmt.Sprintf("%d", port))); err == nil {
			break
		}
	}
	cmak := CmakConfig{
		ZookeeperIP: zookeeperIP,
		ClusterName: clusterName,
		Version:     kafkautil.KfVersionMap(version),
		Username:    username,
		Password:    password,
		NodeIP:      nodeIP,
		HTTPPath:    httpPath,
	}
	if err := configCluster(cmak, noSecurity); err != nil {
		return err
	}

	path := "/data/kafkaenv/kafkaui"
	if osutil.FileExist(path) {
		i.InstallKafkaUI()
	} else {
		logger.Info("kafkaui not exist, skip install kafkaui")
	}

	return nil
}

func installZookeeper(zookeeperBaseDir string, kafkaEnvDir string) error {
	zookeeperLink := fmt.Sprintf("%s/zk", cst.DefaultKafkaEnv)
	extraCmd := fmt.Sprintf("ln -s %s %s ", zookeeperBaseDir, zookeeperLink)
	if output, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("link zookeeperLink failed, %s, %s", output, err.Error())
		return err
	}

	// mkdir
	extraCmd = fmt.Sprintf("mkdir -p %s ; mkdir -p %s ; mkdir -p %s ; chown -R mysql %s",
		cst.DefaultZookeeperLogsDir, cst.DefaultZookeeperDataDir, cst.DefaultZookeeperLogDir, "/data/kafka*")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s", cst.DefaultZookeeperLogDir)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("初始化实例目录失败:%s", err.Error())
		return err
	}

	logger.Info("zoo.cfg")
	extraCmd = fmt.Sprintf(`cp %s %s`, zookeeperLink+"/conf/zoo_sample.cfg", zookeeperLink+"/conf/zoo.cfg")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("sed -i 's#dataDir=/tmp/zookeeper#dataDir=%s/zookeeper/data#g' %s", cst.DefaultKafkaEnv,
		zookeeperLink+"/conf/zoo.cfg")
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("生成zookeeper.ini文件")
	zookeeperini := esutil.GenZookeeperini()
	zookeeperiniFile := fmt.Sprintf("%s/zookeeper.ini", cst.DefaultKafkaSupervisorConf)
	if err := os.WriteFile(zookeeperiniFile, zookeeperini, 0); err != nil {
		logger.Error("write %s failed, %v", zookeeperiniFile, err)
	}

	extraCmd = fmt.Sprintf("chmod 777 %s/zookeeper.ini ", cst.DefaultKafkaSupervisorConf)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s ", kafkaEnvDir)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("启动zk")
	if err := esutil.SupervisorctlUpdate(); err != nil {
		logger.Error("supervisort update failed %v", err)
	}
	return nil
}

func startManager(kafkaEnvDir string) (err error) {
	logger.Info("生成manager.ini文件")
	managerini := esutil.GenManagerini()
	manageriniFile := fmt.Sprintf("%s/manager.ini", cst.DefaultKafkaSupervisorConf)
	if err = os.WriteFile(manageriniFile, managerini, 0); err != nil {
		logger.Error("write %s failed, %v", manageriniFile, err)
	}

	extraCmd := fmt.Sprintf("chmod 777 %s/manager.ini ", cst.DefaultKafkaSupervisorConf)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = fmt.Sprintf("chown -R mysql %s ", kafkaEnvDir)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("%s execute failed, %v", extraCmd, err)
		return err
	}

	logger.Info("启动manager")
	if err = esutil.SupervisorctlUpdate(); err != nil {
		logger.Error("supervisort update failed %v", err)
	}
	return nil
}

func configCluster(cmak CmakConfig, noSecurity int) (err error) {
	extraCmd := fmt.Sprintf(`%s/zk/bin/zkCli.sh create /kafka-manager/mutex ""`, cst.DefaultKafkaEnv)
	_, _ = osutil.ExecShellCommand(false, extraCmd)
	extraCmd = fmt.Sprintf(`%s/zk/bin/zkCli.sh create /kafka-manager/mutex/locks ""`, cst.DefaultKafkaEnv)
	_, _ = osutil.ExecShellCommand(false, extraCmd)
	extraCmd = fmt.Sprintf(`%s/zk/bin/zkCli.sh create /kafka-manager/mutex/leases ""`, cst.DefaultKafkaEnv)
	_, _ = osutil.ExecShellCommand(false, extraCmd)

	zookeeperIPList := strings.Split(cmak.ZookeeperIP, ",")
	zkHosts := fmt.Sprintf("%s:2181,%s:2181,%s:2181/", zookeeperIPList[0], zookeeperIPList[1], zookeeperIPList[2])
	jaasConfig := fmt.Sprintf(
		`org.apache.kafka.common.security.scram.ScramLoginModule required username="%s" password="%s" ;`, cmak.Username,
		cmak.Password)
	postData := url.Values{}
	postData.Add("name", cmak.ClusterName)
	postData.Add("zkHosts", zkHosts)
	postData.Add("kafkaVersion", cmak.Version)
	postData.Add("jmxEnabled", "true")
	postData.Add("jmxUser", "")
	postData.Add("jmxPass", "")
	postData.Add("logkafkaEnabled", "true")
	postData.Add("pollConsumers", "true")
	postData.Add("filterConsumers", "true")
	postData.Add("activeOffsetCacheEnabled", "true")
	postData.Add("displaySizeEnabled", "true")
	postData.Add("tuning.brokerViewUpdatePeriodSeconds", "30")
	postData.Add("tuning.clusterManagerThreadPoolSize", "2")
	postData.Add("tuning.clusterManagerThreadPoolQueueSize", "100")
	postData.Add("tuning.kafkaCommandThreadPoolSize", "2")
	postData.Add("tuning.kafkaCommandThreadPoolQueueSize", "100")
	postData.Add("tuning.logkafkaCommandThreadPoolSize", "2")
	postData.Add("tuning.logkafkaCommandThreadPoolQueueSize", "100")
	postData.Add("tuning.logkafkaUpdatePeriodSeconds", "30")
	postData.Add("tuning.partitionOffsetCacheTimeoutSecs", "5")
	postData.Add("tuning.brokerViewThreadPoolSize", "17")
	postData.Add("tuning.brokerViewThreadPoolQueueSize", "1000")
	postData.Add("tuning.offsetCacheThreadPoolSize", "17")
	postData.Add("tuning.offsetCacheThreadPoolQueueSize", "1000")
	postData.Add("tuning.kafkaAdminClientThreadPoolSize", "17")
	postData.Add("tuning.kafkaAdminClientThreadPoolQueueSize", "1000")
	postData.Add("tuning.kafkaManagedOffsetMetadataCheckMillis", "30000")
	postData.Add("tuning.kafkaManagedOffsetGroupCacheSize", "1000000")
	postData.Add("tuning.kafkaManagedOffsetGroupExpireDays", "7")
	if noSecurity == 0 {
		postData.Add("securityProtocol", "SASL_PLAINTEXT")
		postData.Add("saslMechanism", "SCRAM-SHA-512")
		postData.Add("jaasConfig", jaasConfig)
	}
	if noSecurity == 1 {
		postData.Add("securityProtocol", "PLAINTEXT")
		postData.Add("saslMechanism", "DEFAULT")
		postData.Add("jaasConfig", "")
	}
	// http://localhost:9000/{prefix}/clusters
	url := fmt.Sprintf("http://%s:%d/%s/clusters", cmak.NodeIP, cst.KafkaUIPort, cmak.HTTPPath)
	req, err := http.NewRequest("POST", url, strings.NewReader(postData.Encode()))
	if err != nil {
		return err
	}
	req.SetBasicAuth(cmak.Username, cmak.Password)
	contentType := "application/x-www-form-urlencoded"
	req.Header.Add("Content-Type", contentType)
	client := &http.Client{}
	if _, err = client.Do(req); err != nil {
		logger.Error("post manager failed, %v", err)
		return err
	}
	return nil
}

// InstallKafkaUI TODO
func (i *InstallKafkaComp) InstallKafkaUI() error {
	var (
		servicePort      = i.Params.Port
		clusterName      = i.Params.ClusterName
		bootstrapServers = fmt.Sprintf("%s:%s", i.Params.Host, getenvOr("KAFKA_PORT", "9092"))
		username         = i.Params.Username
		password         = i.Params.Password
		jaasConfig       = fmt.Sprintf(
			`org.apache.kafka.common.security.scram.ScramLoginModule required username="%s" password="%s";`, username, password)
		bkBizID        = i.Params.BkBizID
		dbType         = i.Params.DbType
		serviceType    = i.Params.ServiceType
		httpPath       = fmt.Sprintf("/%d/%s/%s/%s", bkBizID, dbType, clusterName, serviceType)
		kafkaEnvDir    = i.KafkaEnvDir
		supervisorConf = cst.DefaultKafkaSupervisorConf + "/kafkaui.ini"
		envFile        = "/etc/profile.d/kafkaui.sh"
	)

	// 1. 生成 kafkaui.sh
	logger.Info("生成 kafkaui.sh")
	envContent := fmt.Sprintf(`export KAFKA_CLUSTERS_0_NAME=%s
export KAFKA_CLUSTERS_0_BOOTSTRAPSERVERS=%s
export KAFKA_CLUSTERS_0_PROPERTIES_SECURITY_PROTOCOL='SASL_PLAINTEXT'
export KAFKA_CLUSTERS_0_PROPERTIES_SASL_MECHANISM='SCRAM-SHA-512'
export KAFKA_CLUSTERS_0_PROPERTIES_SASL_JAAS_CONFIG=%s
export AUTH_TYPE='LOGIN_FORM'
export SPRING_SECURITY_USER_NAME=%s
export SPRING_SECURITY_USER_PASSWORD=%s
export SERVER_SERVLET_CONTEXT_PATH=%s
export DYNAMIC_CONFIG_ENABLED='true'
export SERVER_PORT='%d'
`, shellSingleQuote(clusterName), shellSingleQuote(bootstrapServers), shellSingleQuote(jaasConfig),
		shellSingleQuote(username), shellSingleQuote(password), shellSingleQuote(httpPath), servicePort)

	// Broker-derived lines are best effort: an unreadable broker config must not fail the kafka-ui
	// install (it never depended on that file before), but the super-user protection and ZK user
	// management are then off, so say so loudly.
	clusterEnv, err := kafkaUIClusterEnv(cst.KafkaConfigFile)
	if err != nil {
		logger.Error("render kafkaui SUPERUSERS/ZOOKEEPERCONNECT from broker config failed, "+
			"kafkaui will start without them: %v", err)
		clusterEnv = ""
	}
	envContent += clusterEnv

	if err := os.WriteFile(envFile, []byte(envContent), 0644); err != nil {
		logger.Error("write kafkaui.sh failed: %v", err)
		return err
	}

	// 2. 生成 supervisor 配置
	logger.Info("生成 supervisor 配置")
	supervisorContent := fmt.Sprintf(`[program:kafkaui]
command=/data/kafkaenv/kafkaui/start-kafkaui.sh ;
numprocs=1 ;
autostart=true ;
autorestart=true ;
startretries=99 ;
exitcodes=0 ;
stopsignal=TERM ;
stopasgroup=true ;
killasgroup=true ;
user=mysql ;
redirect_stderr=true ;
stdout_logfile=%s/kafkaui/kafkaui.log ;
stdout_logfile_maxbytes=50MB ;
stdout_logfile_backups=10 ;
`, kafkaEnvDir)

	if err := os.WriteFile(supervisorConf, []byte(supervisorContent), 0644); err != nil {
		logger.Error("write supervisor conf failed: %v", err)
		return err
	}

	extraCmd := fmt.Sprintf("chown -R mysql %s ", kafkaEnvDir)
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("[%s] execute failed, %v", extraCmd, err)
		return err
	}

	extraCmd = "mkdir -p /etc/kafkaui && chown -R mysql /etc/kafkaui"
	if _, err := osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("[%s] execute failed, %v", extraCmd, err)
		return err
	}

	// 3. 重载supervisor并启动
	logger.Info("重载 supervisor 并启动 kafkaui")
	if _, err := osutil.ExecShellCommand(false, "supervisorctl update"); err != nil {
		logger.Error("supervisorctl update failed: %v", err)
		return err
	}

	// 4. 检查端口
	var lastErr error
	for range 10 {
		time.Sleep(10 * time.Second)
		_, err := net.Dial("tcp", net.JoinHostPort(i.Params.Host, fmt.Sprintf("%d", servicePort)))
		if err == nil {
			lastErr = nil
			break
		}
		lastErr = err
	}
	if lastErr != nil {
		return fmt.Errorf("service start failed: cannot connect to %s:%d after 5 minutes, last error: %v",
			i.Params.Host, servicePort, lastErr)
	}

	logger.Info("KafkaUI deployed successfully")
	return nil
}

func getenvOr(key, def string) string {
	if v, ok := os.LookupEnv(key); ok {
		return v
	}
	return def
}

// FormatDir TODO
func (i *InstallKafkaComp) FormatDir() error {
	clusterName := i.Params.ClusterName
	username := i.Params.Username
	password := i.Params.Password
	role := i.Params.Role
	controllerQuorumVoters := i.Params.ControllerVoters

	// bin/kafka-storage.sh format -t cluster -c config/server.properties --no-initial-controllers  \
	// --add-scram "SCRAM-SHA-512=[name=***,password=***]"
	extraCmd := fmt.Sprintf(
		`%s format -t %s -c %s --no-initial-controllers --add-scram "SCRAM-SHA-512=[name=%s,password=%s]"`,
		cst.KafkaStorageBin,
		clusterName, cst.KafkaConfigFile, username, password)

	if role == cst.KafkaRoleController {
		// bin/kafka-storage.sh format -t cluster -c config/server.properties --initial-controllers ""  \
		// --add-scram "SCRAM-SHA-512=[name=***,password=***]"
		extraCmd = fmt.Sprintf(
			`%s format -t %s -c %s --initial-controllers "%s" --add-scram "SCRAM-SHA-512=[name=%s,password=%s]"`,
			cst.KafkaStorageBin,
			clusterName,
			cst.KafkaConfigFile,
			controllerQuorumVoters,
			username,
			password)
	}

	logger.Info("Format dir: [%s]", extraCmd)
	if output, err := osutil.ExecShellCommandJ(false, extraCmd); err != nil {
		logger.Error("Format dir failed, %s, %s", output, err.Error())
		return err
	}
	dataDir, err := kafkautil.ReadDataDirs(cst.KafkaConfigFile)
	if err != nil {
		logger.Error("Read data dir from config failed, %s", err.Error())
		return err
	}
	for _, dir := range dataDir {
		extraCmd = fmt.Sprintf("chown -R mysql %s", dir)
		if _, err := osutil.ExecShellCommandJ(false, extraCmd); err != nil {
			logger.Error("%s execute failed, %v", extraCmd, err)
			return err
		}
	}
	return nil
}
