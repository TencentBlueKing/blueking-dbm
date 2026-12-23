package kafka

import (
	"fmt"
	"os"
	"strings"
	"time"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/components"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/rollback"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/kafkautil"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/osutil"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/go-zookeeper/zk"
)

// BrokerIsEmptyComp 检查broker是否可以安全移除
type BrokerIsEmptyComp struct {
	GeneralParam    *components.GeneralParam
	Params          *BrokerIsEmptyParams
	RollBackContext rollback.RollBackObjects
	CheckResult     *CheckResult // 检查结果
}

// BrokerIsEmptyParams 检查broker是否为空的参数
type BrokerIsEmptyParams struct {
	Host string `json:"host" validate:"required"` // 要检查的broker主机IP
}

// CheckResult 检查结果
type CheckResult struct {
	IsEmpty        bool              `json:"is_empty"`        // 数据目录是否为空
	PartitionCount int               `json:"partition_count"` // 分区数量
	SafeToRemove   bool              `json:"safe_to_remove"`  // 是否可以安全移除
	Reason         string            `json:"reason"`          // 原因说明
	Details        map[string]string `json:"details"`         // 详细信息
}

// Init 初始化
func (c *BrokerIsEmptyComp) Init() (err error) {
	logger.Info("BrokerIsEmptyComp Init")
	return nil
}

// BrokerIsEmpty 执行检查
func (c *BrokerIsEmptyComp) BrokerIsEmpty() (err error) {
	result := &CheckResult{
		Details: make(map[string]string),
	}

	// 1. 获取Kafka版本，区分「集群是否为 KRaft 模式」与「kafka-topics.sh 是否支持 --zookeeper」
	// 例如 Kafka 3.8 仍跑 ZK 模式（broker ID 从 ZK 取），但 kafka-topics.sh 已移除 --zookeeper，必须走 --bootstrap-server
	version, verErr := kafkautil.GetKafkaVersion(cst.DefaultTopicBin)
	if verErr != nil {
		logger.Warn("Failed to get Kafka version: %v, assuming ZK mode", verErr)
		version = "2.4.0" // 默认使用较低版本，走ZK模式
	}
	logger.Info("Detected Kafka version: %s", version)
	result.Details["kafka_version"] = version

	isKRaft := isKRaftCluster(cst.KafkaConfigFile, version)
	topicBinHasZk, _ := supportsZookeeper(cst.DefaultTopicBin)
	useBootstrapForTopics := shouldUseBootstrapForTopics(isKRaft, topicBinHasZk)

	// 只要 KRaft 查 broker ID 或 kafka-topics.sh 需要走 --bootstrap-server，就提前准备好 bootstrapServer 与 client.properties
	var bootstrapServer string
	var hasClientProps bool
	if isKRaft || useBootstrapForTopics {
		bootstrapServer, err = kafkautil.GetBootstrapServers(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get bootstrap servers: %w", err)
		}
		hasClientProps, err = prepareClientProperties(
			cst.KafkaConfigFile, cst.KafkaJaasFilePath, cst.KafkaClientProperties,
		)
		if err != nil {
			return fmt.Errorf("failed to get client properties: %w", err)
		}
	}

	// 2. 获取broker ID
	brokerID := ""
	if isKRaft {
		// KRaft模式：通过 kafka-cluster.sh list-endpoints --include-fenced-brokers 获取
		out, listErr := listKraftEndpoints(bootstrapServer, hasClientProps, cst.KafkaClientProperties)
		if listErr != nil {
			return fmt.Errorf("failed to exec list-endpoints: %w; output: %s", listErr, out)
		}
		brokerID, err = kafkautil.KraftBrokerIDByIP(out, c.Params.Host)
		if err != nil {
			return fmt.Errorf("failed to get broker ID for IP %s: %w", c.Params.Host, err)
		}
	} else {
		// ZK模式：通过ZK获取
		zkHost, zkPath, err := kafkautil.GetZookeeperConnect(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get zookeeper connection: %w", err)
		}
		conn, _, err := zk.Connect([]string{zkHost}, 10*time.Second)
		if err != nil {
			return fmt.Errorf("failed to connect to zookeeper: %w", err)
		}
		defer conn.Close()
		brokerID, err = kafkautil.GetBrokerIDByHost(conn, c.Params.Host, zkPath)
		if err != nil {
			return fmt.Errorf("failed to get broker ID for IP %s: %w", c.Params.Host, err)
		}
	}
	result.Details["broker_id"] = brokerID
	result.Details["broker_ip"] = c.Params.Host

	// 3. 先检查分区数量（若有分区直接快速失败，避免无谓等待；也压短 drain -> stop 窗口期）
	var partitionCounts map[string]int
	if useBootstrapForTopics {
		// KRaft 或 Kafka 3.0+（kafka-topics.sh 不支持 --zookeeper）：使用 bootstrap-server
		endpoint := buildBootstrapEndpoint(bootstrapServer, hasClientProps, "--command-config", cst.KafkaClientProperties)
		partitionCounts, err = kafkautil.GetBrokerPartitionCounts(endpoint)
		if err != nil {
			return fmt.Errorf("failed to get broker partition counts: %w", err)
		}
	} else {
		// 旧版 ZK 模式（如 2.4.0）：使用 zookeeper
		zkHost, zkPath, err := kafkautil.GetZookeeperConnect(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get zookeeper connection: %w", err)
		}
		endpoint := fmt.Sprintf("--zookeeper %s", zkHost+zkPath)
		partitionCounts, err = kafkautil.GetBrokerPartitionCounts(endpoint)
		if err != nil {
			return fmt.Errorf("failed to get broker partition counts: %w", err)
		}
	}

	partitionCount := partitionCounts[brokerID]
	result.PartitionCount = partitionCount

	// 4. 检查数据目录是否为空：
	//    分区数为 0 时轮询等待 file.delete.delay.ms（默认 60s）异步清理完成，目录一空立即返回，
	//    最多等待 100s，避免固定 sleep 100s 拉长 KRaft 4.1 的 drain -> stop 窗口期。
	dataDirs, err := kafkautil.ReadDataDirs(cst.KafkaConfigFile)
	if err != nil {
		return fmt.Errorf("failed to read data directories: %w", err)
	}
	result.Details["data_dirs"] = fmt.Sprintf("%v", dataDirs)

	var isEmpty bool
	if partitionCount == 0 {
		isEmpty, err = waitForBrokerDataDirsEmpty(
			func() (bool, error) { return kafkautil.IsBrokerEmpty(dataDirs) },
			100*time.Second,
			5*time.Second,
		)
	} else {
		isEmpty, err = kafkautil.IsBrokerEmpty(dataDirs)
	}
	if err != nil {
		return fmt.Errorf("failed to check if broker is empty: %w", err)
	}
	result.IsEmpty = isEmpty

	// 5. 判断是否可以安全移除
	if isEmpty && partitionCount == 0 {
		result.SafeToRemove = true
		result.Reason = "Broker数据目录为空且没有分配任何分区，可以安全移除"
		err = nil
	} else if !isEmpty && partitionCount == 0 {
		result.SafeToRemove = true
		result.Reason = "Broker没有分配任何分区，但数据目录非空（可能存在元数据文件），请确认"
		err = fmt.Errorf("%s", result.Reason)
	} else if isEmpty && partitionCount > 0 {
		result.SafeToRemove = false
		result.Reason = fmt.Sprintf("Broker数据目录为空，但仍分配了%d个分区，请先执行分区迁移", partitionCount)
		err = fmt.Errorf("%s", result.Reason)
	} else {
		result.SafeToRemove = false
		result.Reason = fmt.Sprintf("Broker有%d个分区且数据目录非空，请先执行分区迁移", partitionCount)
		err = fmt.Errorf("%s", result.Reason)
	}

	logger.Info("Check result: SafeToRemove=%v, Reason=%s", result.SafeToRemove, result.Reason)
	c.CheckResult = result
	return err
}

// execCommand 执行shell命令
func (c *BrokerIsEmptyComp) execCommand(cmd string) (string, error) {
	return osutil.ExecShellCommandJ(false, cmd)
}

// isKRaftCluster 判断当前节点是否为 KRaft 模式：优先看 server.properties 是否存在非空 process.roles，
// 读不到配置文件时按版本 >= 4.0.0 兜底。
func isKRaftCluster(configFile, version string) bool {
	if roles, found, err := readConfigValue(configFile, "process.roles"); err == nil && found && roles != "" {
		return true
	}
	return kafkautil.CompareVersion(version, cst.Kafka400) >= 0
}

// shouldUseBootstrapForTopics 判断 kafka-topics.sh 是否应走 --bootstrap-server：
// KRaft 集群或 CLI 本身不支持 --zookeeper（如 Kafka 3.0+ / 3.8）时一律走 --bootstrap-server。
func shouldUseBootstrapForTopics(isKRaft, topicBinHasZk bool) bool {
	return isKRaft || !topicBinHasZk
}

// prepareClientProperties 根据 server.properties 的实际 listener 安全协议决定是否需要 SASL 认证配置：
//   - 无鉴权集群（PLAINTEXT，例如 no_security=1，即使磁盘上仍由 install_kafka 创建了 JAAS 文件）直接返回 (false, nil)，
//     避免把 SASL_PLAINTEXT 的 client.properties 传给 PLAINTEXT 监听器；
//   - 开启 SASL 认证的集群优先从 JAAS 文件生成/刷新 client.properties；若 JAAS 缺失则复用已有 client.properties；两者皆无则报错。
func prepareClientProperties(configFile, jaasFilePath, clientPropsPath string) (bool, error) {
	saslEnabled, err := kafkautil.IsSASLAuthEnabled(configFile)
	if err != nil {
		return false, fmt.Errorf("detect SASL auth from %s: %w", configFile, err)
	}
	if !saslEnabled {
		logger.Info("SASL auth disabled per %s, omitting client.properties for Kafka CLI", configFile)
		return false, nil
	}
	if _, err := os.Stat(jaasFilePath); err == nil {
		if err := kafkautil.GetClientProperties(jaasFilePath, clientPropsPath); err != nil {
			return false, err
		}
		return true, nil
	} else if !os.IsNotExist(err) {
		return false, fmt.Errorf("stat %s: %w", jaasFilePath, err)
	}
	if _, err := os.Stat(clientPropsPath); err == nil {
		return true, nil
	} else if !os.IsNotExist(err) {
		return false, fmt.Errorf("stat %s: %w", clientPropsPath, err)
	}
	return false, fmt.Errorf(
		"SASL auth enabled in %s, but neither JAAS (%s) nor client.properties (%s) exists",
		configFile, jaasFilePath, clientPropsPath,
	)
}

// buildBootstrapEndpoint 拼接 --bootstrap-server 及可选鉴权参数（configFlag 如 "--command-config" 或 "--config"）。
func buildBootstrapEndpoint(bootstrapServer string, hasClientProps bool, configFlag, clientPropsPath string) string {
	return "--bootstrap-server " + buildBootstrapEndpointValue(bootstrapServer, hasClientProps, configFlag, clientPropsPath)
}

// buildBootstrapEndpointValue 拼接紧跟在 --bootstrap-server 后的地址与可选鉴权参数。
func buildBootstrapEndpointValue(bootstrapServer string, hasClientProps bool, configFlag, clientPropsPath string) string {
	if hasClientProps {
		return fmt.Sprintf("%s %s %s",
			shellSingleQuote(bootstrapServer), configFlag, shellSingleQuote(clientPropsPath))
	}
	return shellSingleQuote(bootstrapServer)
}

// buildListEndpointsCmd 构造 kafka-cluster.sh list-endpoints 命令。
// 注意 kafka-cluster.sh 的参数顺序要求子命令 list-endpoints 必须在 --bootstrap-server 之前。
func buildListEndpointsCmd(
	clusterBin, bootstrapServer string,
	includeFenced, hasClientProps bool,
	clientPropsPath string,
) string {
	var parts []string
	parts = append(parts, clusterBin, "list-endpoints", "--bootstrap-server", shellSingleQuote(bootstrapServer))
	if includeFenced {
		parts = append(parts, "--include-fenced-brokers")
	}
	if hasClientProps {
		parts = append(parts, "--config", shellSingleQuote(clientPropsPath))
	}
	return strings.Join(parts, " ")
}

// isIncludeFencedUnsupportedErr 精确判断 list-endpoints 失败是否源于旧版本 Kafka 不支持 --include-fenced-brokers 参数，
// 避免 UnknownHostException / UnknownServerException 等非参数异常误触发降级。
func isIncludeFencedUnsupportedErr(output string, err error) bool {
	if err == nil {
		return false
	}
	lower := strings.ToLower(output + " " + err.Error())
	if !strings.Contains(lower, "include-fenced-brokers") {
		return false
	}
	return strings.Contains(lower, "unrecognized") ||
		strings.Contains(lower, "not a recognized option") ||
		strings.Contains(lower, "unknown option") ||
		strings.Contains(lower, "unknown argument") ||
		strings.Contains(lower, "unsupported")
}

func listKraftEndpointsWithExec(
	execFn func(string) (string, error),
	bootstrapServer string,
	hasClientProps bool,
	clientPropsPath string,
	allowFallback bool,
) (string, error) {
	cmd := buildListEndpointsCmd(cst.KafkaClusterBin, bootstrapServer, true, hasClientProps, clientPropsPath)
	logger.Info("Executing cluster list-endpoints command: %s", cmd)
	out, err := execFn(cmd)
	if err == nil {
		return out, nil
	}
	if allowFallback && isIncludeFencedUnsupportedErr(out, err) {
		logger.Warn("list-endpoints --include-fenced-brokers unsupported, retrying without flag: %s", out)
		fallbackCmd := buildListEndpointsCmd(cst.KafkaClusterBin, bootstrapServer, false, hasClientProps, clientPropsPath)
		logger.Info("Executing fallback cluster list-endpoints command: %s", fallbackCmd)
		return execFn(fallbackCmd)
	}
	return out, err
}

// listKraftEndpoints 调用 kafka-cluster.sh list-endpoints，默认带 --include-fenced-brokers；
// 仅当明确返回 --include-fenced-brokers 参数不支持错误时，才回退到不带该参数。
func listKraftEndpoints(bootstrapServer string, hasClientProps bool, clientPropsPath string) (string, error) {
	return listKraftEndpointsWithExec(
		func(c string) (string, error) { return osutil.ExecShellCommandJ(false, c) },
		bootstrapServer, hasClientProps, clientPropsPath, true,
	)
}

// listKraftEndpointsStrict 强制要求带 --include-fenced-brokers 执行 list-endpoints，绝不静默降级：
// 注销流程必须看到 fenced broker 以区分「已停机仍注册」和「已彻底注销」（Kafka 4.0/4.1 均原生支持该参数）。
func listKraftEndpointsStrict(bootstrapServer string, hasClientProps bool, clientPropsPath string) (string, error) {
	return listKraftEndpointsWithExec(
		func(c string) (string, error) { return osutil.ExecShellCommandJ(false, c) },
		bootstrapServer, hasClientProps, clientPropsPath, false,
	)
}

// waitForBrokerDataDirsEmpty 轮询等待 broker 数据目录被异步删除干净（file.delete.delay.ms），
// 一旦为空立即返回，最多等待 maxWait，避免固定 sleep 100s 拉长 KRaft 4.1 的 drain -> stop 窗口期。
func waitForBrokerDataDirsEmpty(
	checkFn func() (bool, error),
	maxWait, pollInterval time.Duration,
) (bool, error) {
	deadline := time.Now().Add(maxWait)
	for {
		empty, err := checkFn()
		if err != nil {
			return false, err
		}
		if empty {
			return true, nil
		}
		if !time.Now().Before(deadline) {
			return false, nil
		}
		remaining := time.Until(deadline)
		sleepDur := pollInterval
		if remaining < sleepDur {
			sleepDur = remaining
		}
		if sleepDur > 0 {
			logger.Info("Broker data dirs not empty yet (waiting for log deletion), retrying in %s...", sleepDur)
			time.Sleep(sleepDur)
		}
	}
}
