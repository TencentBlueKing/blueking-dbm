package kafka

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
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

// TopicReassignComp represents a component for handling Kafka topic reassignment operations
type TopicReassignComp struct {
	GeneralParam    *components.GeneralParam
	Params          *TopicReassignParams
	RollBackContext rollback.RollBackObjects
}

// TopicReassignParams contains parameters needed for topic reassignment
type TopicReassignParams struct {
	Brokers        []string `json:"brokers"`         // List of broker IPs
	ThrottleRate   int64    `json:"throttle_rate"`   // Throttle rate for reassignment
	Topics         []string `json:"topics"`          // List of topic patterns to filter
	ExcludeBrokers []string `json:"exclude_brokers"` // 同时兼容
	NewBrokers     []string `json:"new_brokers"`     // 替换单据
}

// TopicJSON represents the structure for topic reassignment JSON
type TopicJSON struct {
	Topics  []Topic `json:"topics"`
	Version int     `json:"version"`
}

// Topic represents a single topic in the reassignment JSON
type Topic struct {
	Topic string `json:"topic"`
}

type reassignTool struct {
	bin                 string
	flag                string
	checkOfflineSources bool // 只有原版 bootstrap CLI 需要由执行器判断是否跳过限速
}

// resolveReassignTool 按迁移工具的能力选择入口，3.8 ZK 集群也可能使用 bootstrap CLI。
// DBM 脚本自行校验配套 JAR 和版本；仅脚本未安装时允许回退，校验失败不能静默降级。
func resolveReassignTool(version, stockBin, dbmBin string) (reassignTool, error) {
	if hasZK, _ := supportsZookeeper(stockBin); hasZK {
		return reassignTool{bin: stockBin, flag: cst.KafkaZKFlag}, nil
	}
	if _, err := os.Lstat(dbmBin); err != nil {
		if os.IsNotExist(err) {
			return reassignTool{bin: stockBin, flag: cst.KafkaBootstrapFlag, checkOfflineSources: true}, nil
		}
		return reassignTool{}, fmt.Errorf("inspect DBM reassignment tool %s: %w", dbmBin, err)
	}
	// 不使用 GetKafkaVersion 的 libs 兜底，否则脚本校验失败也可能被误判为可用。
	out, err := osutil.ExecShellCommandJ(false, shellSingleQuote(dbmBin)+" --version")
	if err != nil {
		return reassignTool{}, fmt.Errorf("validate DBM reassignment tool %s: %w", dbmBin, err)
	}
	if v, ok := kafkautil.ParseKafkaVersion(out); !ok || v != version {
		return reassignTool{}, fmt.Errorf("DBM reassignment tool %s version %q does not match Kafka %q", dbmBin, v, version)
	}
	logger.Info("Using DBM reassignment tool %s for Kafka %s with offline source throttling", dbmBin, version)
	return reassignTool{bin: dbmBin, flag: cst.KafkaBootstrapFlag}, nil
}

func (tool reassignTool) shouldThrottle(rollbackFile string, liveBrokerIDs map[string]bool) bool {
	if tool.checkOfflineSources {
		if offline, ids := planReferencesOfflineBroker(rollbackFile, liveBrokerIDs); offline {
			logger.Warn("DBM reassignment patch not installed; %s references offline/fenced brokers %v; "+
				"proceeding without --throttle or dynamic rate updates", rollbackFile, ids)
			return false
		}
	}
	return true
}

// Init initializes the TopicReassignComp
func (t *TopicReassignComp) Init() error {
	logger.Info("Initializing topic reassignment component")
	if _, err := prepareClientProperties(cst.KafkaConfigFile, cst.KafkaJaasFilePath, cst.KafkaClientProperties); err != nil {
		logger.Error("Failed to prepare client properties: %v", err)
		return fmt.Errorf("prepare client properties: %w", err)
	}
	return nil
}

// GenerateReassignmentPlans generates reassignment plans for all topics
func (t *TopicReassignComp) GenerateReassignmentPlans() error {
	version, verErr := kafkautil.GetKafkaVersion(cst.DefaultTopicBin)
	logger.Info("Detected Kafka version: %s", version)
	tool, err := resolveReassignTool(version, cst.DefaultReassignPartitionsBin, cst.DBMReassignPartitionsBin)
	if err != nil {
		return err
	}
	// 删除上次生成的文件
	cleanFiles()
	// 写入 ThrottleRate 到文件（原子写，防止并发读者读到截断内容）
	if err := writeAtomically(cst.ThrottleFile, fmt.Appendf(nil, "%d", t.Params.ThrottleRate)); err != nil {
		return fmt.Errorf("failed to write throttle rate file: %w", err)
	}

	// Topic 和迁移 CLI 独立判断是否使用 --zookeeper。
	topicBinHasZk, _ := supportsZookeeper(cst.DefaultTopicBin)
	topicFlag := cst.KafkaZKFlag
	if !topicBinHasZk {
		topicFlag = cst.KafkaBootstrapFlag
	}

	var bootstrapStr string
	var hasClientProps bool
	var zkHost, zkPath, zkStr string
	var conn *zk.Conn
	useBootstrapAPI := verErr == nil && kafkautil.CompareVersion(version, cst.Kafka400) >= 0
	if topicFlag == cst.KafkaBootstrapFlag || tool.flag == cst.KafkaBootstrapFlag || useBootstrapAPI {
		bootstrapStr, err = kafkautil.GetBootstrapServers(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get bootstrap servers: %w", err)
		}
		logger.Info("bootstrap servers: %s", bootstrapStr)
		hasClientProps, err = prepareClientProperties(
			cst.KafkaConfigFile, cst.KafkaJaasFilePath, cst.KafkaClientProperties,
		)
		if err != nil {
			return fmt.Errorf("failed to prepare client properties: %w", err)
		}
	}

	// 3) 只在需要 ZK API 时才获取 zkHost/zkPath 和 建立连接
	if !useBootstrapAPI {
		zkHost, zkPath, err = kafkautil.GetZookeeperConnect(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get zookeeper connection string: %w", err)
		}
		conn, _, err = zk.Connect([]string{zkHost}, 10*time.Second)
		if err != nil {
			return fmt.Errorf("connect zk failed: %w", err)
		}
		defer conn.Close()
		zkStr = zkHost + zkPath
		logger.Info("zk: %s", zkStr)
	}

	// Get list of topics (use correct endpoint)
	topicEndpoint := zkStr
	if topicFlag == cst.KafkaBootstrapFlag {
		logger.Info(bootstrapStr)
		topicEndpoint = buildBootstrapEndpointValue(bootstrapStr, hasClientProps, "--command-config", cst.KafkaClientProperties)
	}
	logger.Info(topicEndpoint)
	cmd := fmt.Sprintf("%s --list %s %s", cst.DefaultTopicBin, topicFlag, topicEndpoint)
	logger.Info("Executing command to get topic list: %s", cmd)
	output, err := osutil.ExecShellCommandJ(false, cmd)
	if err != nil {
		return fmt.Errorf("failed to get topic list: %w", err)
	}

	topics := strings.Split(strings.TrimSpace(output), "\n")
	// Filter topics based on patterns if provided
	filterTopics := filterTopics(topics, t.Params.Topics)
	logger.Info("filterTopics: %v", filterTopics)
	// Write filtered topics to list file
	if err := os.WriteFile(cst.TopicListFilePath, []byte(strings.Join(filterTopics, "\n")), 0644); err != nil {
		return fmt.Errorf("failed to write topic list file: %w", err)
	}

	// 获取各 broker 当前的分区数
	var partitionCount map[string]int
	endPoint := topicFlag + " " + topicEndpoint
	if partitionCount, err = kafkautil.GetBrokerPartitionCounts(endPoint); err != nil {
		return fmt.Errorf("failed to get broker partition counts: %w", err)
	}
	logger.Info("Broker partition counts: %v", partitionCount)

	excludeCount := len(t.Params.ExcludeBrokers)
	newCount := len(t.Params.NewBrokers)

	replaceMode := false
	shrinkMode := false
	if excludeCount > 0 && newCount > 0 {
		replaceMode = true
	} else if excludeCount > 0 && newCount == 0 {
		shrinkMode = true
	}

	var brokerListStr string
	var excludeIDs, newIDs []int
	var clusterOutput string
	listEndpointsFn := func() (string, error) {
		return listKraftEndpoints(bootstrapStr, hasClientProps, cst.KafkaClientProperties)
	}
	if useBootstrapAPI && !replaceMode {
		// 使用 kafka-cluster.sh list-endpoints --bootstrap-server ... --include-fenced-brokers 获取完整 broker 列表
		// （包含 fenced 节点，确保故障机缩容时也能按 IP 拿到旧 broker ID；目标承接列表另用 KraftUnfencedBrokerIDs 过滤）
		out, listErr := listEndpointsFn()
		if listErr != nil {
			return fmt.Errorf("failed to exec list-endpoints: %w; output: %s", listErr, out)
		}
		clusterOutput = out
	}
	if replaceMode {
		if useBootstrapAPI {
			// 新 broker 必须处于 unfenced 状态才可用于承接副本；刚启动的新节点可能尚未完成注册激活，
			// 短轮询等待所有 new_brokers 变为 unfenced，避免选到同 IP 历史 fenced 记录或未激活节点。
			clusterOutput, newIDs, err = waitForNewKraftBrokersUnfenced(
				listEndpointsFn, t.Params.NewBrokers, defaultNewBrokerWaitRetries, defaultNewBrokerWaitInterval,
			)
			if err != nil {
				return fmt.Errorf("new brokers not ready as unfenced via bootstrap: %w", err)
			}
			var allBrokerIDs []string
			allBrokerIDs, err = kafkautil.KraftUnfencedBrokerIDs(clusterOutput)
			if err != nil {
				return fmt.Errorf("failed to parse unfenced broker ids from cluster output: %w", err)
			}
			// exclude 允许匹配 fenced（兼容已故障停机的旧 broker）
			excludeStrs := make([]string, 0, len(t.Params.ExcludeBrokers))
			for _, ip := range t.Params.ExcludeBrokers {
				idStr, err := kafkautil.KraftBrokerIDByIP(clusterOutput, ip)
				if err != nil {
					return fmt.Errorf("failed to get broker ID for exclude %s via bootstrap: %w", ip, err)
				}
				excludeStrs = append(excludeStrs, idStr)
				if n, e := strconv.Atoi(idStr); e == nil {
					excludeIDs = append(excludeIDs, n)
				}
			}
			remainBrokers := difference(allBrokerIDs, excludeStrs)
			brokerListStr = strings.Join(remainBrokers, ",")
		} else {
			// 获取 exclude/new broker 的ID
			bIDs := make([]string, 0)
			var failedExcludeIPs []string
			for _, ip := range t.Params.ExcludeBrokers {
				id, err := kafkautil.GetBrokerIDByHost(conn, ip, zkPath)
				if err != nil {
					// broker 可能已故障，不在 /brokers/ids 中，先记录后降级处理
					logger.Warn("broker ID for exclude %s not found in /brokers/ids: %v", ip, err)
					failedExcludeIPs = append(failedExcludeIPs, ip)
					continue
				}
				bIDs = append(bIDs, id)
				intID, _ := strconv.Atoi(id)
				excludeIDs = append(excludeIDs, intID)
			}
			// 降级路径：通过 partitionCount 推断故障 broker 的 ID
			if len(failedExcludeIPs) > 0 {
				deadIDs, err := kafkautil.GetDeadBrokerIDs(conn, zkPath, partitionCount)
				if err != nil {
					return fmt.Errorf("fallback failed for dead brokers %v: %w", failedExcludeIPs, err)
				}
				if len(deadIDs) == len(failedExcludeIPs) {
					// dead broker 数量与未找到的 IP 数量一致，直接使用
					logger.Info("fallback: found dead broker IDs %v for offline hosts %v", deadIDs, failedExcludeIPs)
					for _, did := range deadIDs {
						bIDs = append(bIDs, did)
						intID, _ := strconv.Atoi(did)
						excludeIDs = append(excludeIDs, intID)
					}
				} else if len(deadIDs) > len(failedExcludeIPs) {
					return fmt.Errorf("fallback failed: found %d dead broker IDs %v but only %d offline hosts %v, cannot determine mapping",
						len(deadIDs), deadIDs, len(failedExcludeIPs), failedExcludeIPs)
				} else {
					return fmt.Errorf("fallback failed: found %d dead broker IDs %v but %d offline hosts %v, some dead brokers have no partitions",
						len(deadIDs), deadIDs, len(failedExcludeIPs), failedExcludeIPs)
				}
			}
			for _, ip := range t.Params.NewBrokers {
				id, err := kafkautil.GetBrokerIDByHost(conn, ip, zkPath)
				if err != nil {
					return fmt.Errorf("failed to get broker ID for new %s: %w", ip, err)
				}
				intID, _ := strconv.Atoi(id)
				newIDs = append(newIDs, intID)
			}
			allBrokerIDs, err := kafkautil.GetBrokerIds(conn, zkPath)
			if err != nil {
				return fmt.Errorf("failed to get all broker IDs: %w", err)
			}
			remainBrokers := difference(allBrokerIDs, bIDs)
			brokerListStr = strings.Join(remainBrokers, ",")
		}
	} else if shrinkMode {
		// 1) 检查 exclude_brokers 是否在 kafka broker 列表里：
		//    如果所有 exclude_brokers 都不存在于集群中，则直接返回 nil（nothing to shrink）。
		//    如果部分存在，则以存在的那些作为要排除的目标继续后续流程。
		var allBrokerIDs []string
		excludeStrs := make([]string, 0, len(t.Params.ExcludeBrokers)) // 用于 KRaft 分支（string IDs）
		bIDs := make([]string, 0, len(t.Params.ExcludeBrokers))        // 用于 ZK 分支（string IDs）
		// a) collect exclude IDs from cluster (only collect those that actually exist)
		if useBootstrapAPI {
			allBrokerIDs, err = kafkautil.KraftUnfencedBrokerIDs(clusterOutput)
			if err != nil {
				return fmt.Errorf("failed to parse unfenced broker ids from cluster output: %w", err)
			}
			// collect only those exclude brokers that exist in cluster
			foundExcludeStrs := make([]string, 0, len(t.Params.ExcludeBrokers))
			for _, ip := range t.Params.ExcludeBrokers {
				idStr, e := kafkautil.KraftBrokerIDByIP(clusterOutput, ip)
				if e != nil {
					logger.Warn("Exclude broker %s not found in cluster (via bootstrap), will ignore it: %v", ip, e)
					continue
				}
				foundExcludeStrs = append(foundExcludeStrs, idStr)
				if n, e2 := strconv.Atoi(idStr); e2 == nil {
					excludeIDs = append(excludeIDs, n)
				}
			}
			if len(foundExcludeStrs) == 0 {
				logger.Info("none of exclude brokers found in cluster (via bootstrap), nothing to shrink")
				if err = copyToDoneFile(); err != nil {
					return err
				}
				return nil
			}
			excludeStrs = foundExcludeStrs
			pCount := sumPartitionCounts(partitionCount, excludeStrs)
			if pCount == 0 {
				logger.Info("all exclude brokers have zero partitions, nothing to shrink")
				if err = copyToDoneFile(); err != nil {
					return err
				}
				return nil
			}
		} else {
			// ZK 分支：只收集实际存在的 exclude brokers
			foundBIDs := make([]string, 0, len(t.Params.ExcludeBrokers))
			for _, ip := range t.Params.ExcludeBrokers {
				id, e := kafkautil.GetBrokerIDByHost(conn, ip, zkPath)
				if e != nil {
					logger.Warn("Exclude broker %s not found in cluster (via zookeeper), will ignore it: %v", ip, e)
					continue
				}
				foundBIDs = append(foundBIDs, id)
				intID, _ := strconv.Atoi(id)
				excludeIDs = append(excludeIDs, intID)
			}
			if len(foundBIDs) == 0 {
				logger.Info("none of exclude brokers found in cluster (via zookeeper), nothing to shrink")
				if err = copyToDoneFile(); err != nil {
					return err
				}
				return nil
			}
			bIDs = foundBIDs
			pCount := sumPartitionCounts(partitionCount, bIDs)
			if pCount == 0 {
				logger.Info("all exclude brokers have zero partitions, nothing to shrink")
				if err = copyToDoneFile(); err != nil {
					return err
				}
				return nil
			}
			var allIDs []string
			allIDs, err = kafkautil.GetBrokerIds(conn, zkPath)
			if err != nil {
				return fmt.Errorf("failed to get all broker IDs: %w", err)
			}
			allBrokerIDs = allIDs
		}

		// c) 通过排除 excludeStrs / bIDs 获取 remain brokers（跟 replaceMode 相似），构造 brokerListStr
		if useBootstrapAPI {
			remainBrokers := difference(allBrokerIDs, excludeStrs)
			brokerListStr = strings.Join(remainBrokers, ",")
		} else {
			remainBrokers := difference(allBrokerIDs, bIDs)
			brokerListStr = strings.Join(remainBrokers, ",")
		}
		// 检查exclude_brokers在partitionCount里面的分区数是否都为0
		if useBootstrapAPI {

		}
	} else {
		// 普通模式，获取所有目标 broker 的ID（KRaft 下必须为 unfenced）
		brokerIDs := make([]string, 0)
		var id string
		for _, brokerIP := range t.Params.Brokers {
			if useBootstrapAPI {
				id, err = kafkautil.KraftUnfencedBrokerIDByIP(clusterOutput, brokerIP)
			} else {
				id, err = kafkautil.GetBrokerIDByHost(conn, brokerIP, zkPath)
			}
			if err != nil {
				return fmt.Errorf("failed to get broker ID for %s: %w", brokerIP, err)
			}
			brokerIDs = append(brokerIDs, id)
		}
		brokerListStr = strings.Join(brokerIDs, ",")
	}

	// reassign endpoint depending on flag
	reassignEndpoint := zkStr
	if tool.flag == cst.KafkaBootstrapFlag {
		reassignEndpoint = buildBootstrapEndpointValue(bootstrapStr, hasClientProps, "--command-config", cst.KafkaClientProperties)
	}

	for _, topic := range filterTopics {
		if topic == "" {
			continue
		}

		// 1. 生成topic JSON文件
		topicJSON := TopicJSON{
			Topics:  []Topic{{Topic: topic}},
			Version: 1,
		}
		jsonData, err := json.Marshal(topicJSON)
		if err != nil {
			return fmt.Errorf("failed to marshal topic JSON: %w", err)
		}
		topicJSONFile := fmt.Sprintf("%s.json", topic)
		if err := os.WriteFile(topicJSONFile, jsonData, 0644); err != nil {
			return fmt.Errorf("failed to write topic JSON file: %w", err)
		}

		// 2. 生成分配计划
		cmd = fmt.Sprintf("%s --broker-list %s --topics-to-move-json-file %s --generate %s %s",
			tool.bin, brokerListStr, topicJSONFile, tool.flag, reassignEndpoint)
		logger.Info("Executing command to generate reassignment plan: %s", cmd)
		output, err := osutil.ExecShellCommandJ(false, cmd)

		// 检查输出中是否包含 rack 相关的错误提示
		needRetry := strings.Contains(output, "Not all brokers have rack information") ||
			strings.Contains(output, "Add --disable-rack-aware")

		if err != nil && !needRetry {
			return fmt.Errorf("failed to generate reassignment plan: %w; output: %s", err, output)
		}

		if needRetry {
			logger.Warn("Detected missing broker.rack info; retrying with --disable-rack-aware")
			cmd = fmt.Sprintf("%s --broker-list %s --topics-to-move-json-file %s --generate %s %s --disable-rack-aware",
				tool.bin, brokerListStr, topicJSONFile, tool.flag, reassignEndpoint)
			logger.Info("Executing command to generate reassignment plan (disable rack aware): %s", cmd)
			output, err = osutil.ExecShellCommandJ(false, cmd)
			if err != nil {
				return fmt.Errorf("failed to generate reassignment plan with --disable-rack-aware: %w; output: %s", err, output)
			}
		}

		// 3. 解析current assignment
		parts := strings.Split(output, "Proposed partition reassignment configuration")
		logger.Info("Parts length: %d", len(parts))
		if len(parts) != 2 {
			return fmt.Errorf("unexpected output format from reassignment plan generation")
		}
		currentJSON := strings.TrimSpace(strings.TrimPrefix(parts[0], "Current partition replica assignment"))
		proposedJSON := strings.TrimSpace(parts[1])

		// 4. 写入rollback和reassign文件
		if err := os.WriteFile(fmt.Sprintf("rollback-%s.json", topic), []byte(currentJSON), 0644); err != nil {
			return fmt.Errorf("failed to write rollback JSON: %w", err)
		}

		if replaceMode {
			// 反序列化为ReassignmentPlan
			var plan kafkautil.ReassignmentPlan
			if err := json.Unmarshal([]byte(currentJSON), &plan); err != nil {
				return fmt.Errorf("unmarshal current assignment: %w", err)
			}
			// 替换exclude broker为new broker
			kafkautil.ReplaceBrokerIds(&plan, excludeIDs, newIDs)
			newAssignmentJSON, err := json.MarshalIndent(plan, "", "  ")
			if err != nil {
				return fmt.Errorf("marshal new assignment: %w", err)
			}
			if err := os.WriteFile(fmt.Sprintf("reassign-%s.json", topic), newAssignmentJSON, 0644); err != nil {
				return fmt.Errorf("failed to write reassignment JSON: %w", err)
			}
		} else {
			if err := os.WriteFile(fmt.Sprintf("reassign-%s.json", topic), []byte(proposedJSON), 0644); err != nil {
				return fmt.Errorf("failed to write reassignment JSON: %w", err)
			}
		}
	}
	return nil
}

// ExecuteReassignment executes the reassignment plans for all topics
func (t *TopicReassignComp) ExecuteReassignment() (retErr error) {
	// 用指针跟踪执行进度，让 defer 在错误退出时能记录失败时已完成的 topic 数和总数，
	// 便于值守判断"失败前完成了多少、是否值得从 done.list 恢复"
	var doneCountRef, totalRef int
	defer func() {
		if retErr != nil {
			writeProgress(doneCountRef, totalRef, "", "failed")
		}
	}()
	version, verErr := kafkautil.GetKafkaVersion(cst.DefaultTopicBin)
	logger.Info("Detected Kafka version: %s", version)
	tool, err := resolveReassignTool(version, cst.DefaultReassignPartitionsBin, cst.DBMReassignPartitionsBin)
	if err != nil {
		return err
	}
	useBootstrapAPI := verErr == nil && kafkautil.CompareVersion(version, cst.Kafka400) >= 0
	var zkHost, zkPath, zkStr string
	if !useBootstrapAPI {
		// Get Zookeeper connection string
		zkHost, zkPath, err = kafkautil.GetZookeeperConnect(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get zookeeper connection string: %w", err)
		}
		zkStr = zkHost + zkPath
	}

	// If bootstrap-server needed, fetch it and prepare client.properties per listener security protocol
	var bootstrapStr string
	var hasClientProps bool
	var liveBrokerIDs map[string]bool
	if tool.flag == cst.KafkaBootstrapFlag {
		bootstrapStr, err = kafkautil.GetBootstrapServers(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get bootstrap servers: %w", err)
		}
		logger.Info("bootstrap servers: %s", bootstrapStr)
		hasClientProps, err = prepareClientProperties(
			cst.KafkaConfigFile, cst.KafkaJaasFilePath, cst.KafkaClientProperties,
		)
		if err != nil {
			return fmt.Errorf("failed to prepare client properties: %w", err)
		}
		if tool.checkOfflineSources {
			liveBrokerIDs = detectLiveBrokerIDs(useBootstrapAPI, bootstrapStr, hasClientProps, cst.KafkaClientProperties, zkHost, zkPath)
		}
	}

	// Read list of topics
	rawTopics, err := os.ReadFile(cst.TopicListFilePath)
	if err != nil {
		return fmt.Errorf("failed to read topic list: %w", err)
	}

	// 过滤空行后再计算 total，防止空文件或尾部空行导致 total 虚高、百分比偏低
	topicList := make([]string, 0)
	for _, line := range strings.Split(string(rawTopics), "\n") {
		if line = strings.TrimSpace(line); line != "" {
			topicList = append(topicList, line)
		}
	}
	total := len(topicList)
	totalRef = total // 供 defer 读取
	doneFile := cst.DoneFile
	logger.Info("Total topics to reassign: %d", total)

	// 明确写入初始状态，防止上一次任务遗留的 progress.json 被 MCP/值守误读
	writeProgress(0, total, "", "pending")

	// reassign endpoint
	reassignEndpoint := zkStr
	if tool.flag == cst.KafkaBootstrapFlag {
		reassignEndpoint = buildBootstrapEndpointValue(bootstrapStr, hasClientProps, "--command-config", cst.KafkaClientProperties)
	}

	// doneCountRef 记录已真正完成的 topic 数量（含本次跳过的已完成项），
	// 用于进度计算，比用循环索引 i 更准确。
	// 同时被 defer 闭包捕获，出错退出时能记录失败前已完成的数量
	doneCountRef = 0

	for i, topic := range topicList {
		if topic == "" {
			continue
		}

		// Skip if already done
		doneContentBytes, _ := os.ReadFile(doneFile)
		doneLines := strings.Split(strings.TrimSpace(string(doneContentBytes)), "\n")
		isDone := false
		for _, line := range doneLines {
			if strings.TrimSpace(line) == topic {
				isDone = true
				break
			}
		}
		if isDone {
			doneCountRef++
			logger.Info("Skipping reassignment for topic %s (already done)", topic)
			// 跳过已完成 topic 时也更新进度，恢复执行时进度不会长期落后
			writeProgress(doneCountRef, total, topic, "in_progress")
			continue
		}

		// 读取并校验 throttle_rate.txt：throttle_rate.txt 由单据值守动态写入，
		// 是跨进程输入边界，必须在 dbactuator 侧做最后一道数值校验，
		// 防止文件写入中途（空/半截）、非数字或负数内容被直接拼入 shell 命令
		throttleRate, err := readThrottleRate(cst.ThrottleFile)
		if err != nil {
			return fmt.Errorf("invalid initial throttle rate: %w", err)
		}

		logger.Info("[%d/%d] Starting reassignment for topic %s...", i+1, total, topic)

		// Execute reassignment
		planJSONFile := fmt.Sprintf("reassign-%s.json", topic)
		rollbackJSONFile := fmt.Sprintf("rollback-%s.json", topic)

		useThrottle := tool.shouldThrottle(rollbackJSONFile, liveBrokerIDs)
		cmd := buildExecuteReassignCmd(
			tool.bin, planJSONFile, throttleRate, tool.flag, reassignEndpoint, useThrottle,
		)

		logger.Info("Executing reassignment command: [%s]", cmd)
		if output, err, exitCode := osutil.ExecShellCommandBd(false, cmd); exitCode != 0 {
			return fmt.Errorf("failed to execute reassignment for topic %s: %s", topic, err+output)
		}

		// Wait for reassignment to complete
		for {
			cmd = buildVerifyReassignCmd(
				tool.bin, planJSONFile, tool.flag, reassignEndpoint, !useThrottle,
			)
			logger.Info("Verifying reassignment status for topic %s: [%s]", topic, cmd)
			output, err, exitCode := osutil.ExecShellCommandBd(false, cmd)
			if exitCode != 0 {
				return fmt.Errorf("failed to verify reassignment for topic %s: %s", topic, err+output)
			}

			if !strings.Contains(output, "is still in progress") {
				logger.Info("[%d/%d] Topic %s reassignment completed", i+1, total, topic)
				break
			}

			// 动态感知 throttle 变化：仅当本次迁移启用了 --throttle 时才尝试动态调速；
			// 若源 broker 离线跳过了 --throttle，继续下发 --throttle 同样会导致 AdminClient 超时。
			if useThrottle {
				newRate, readErr := readThrottleRate(cst.ThrottleFile)
				if readErr != nil {
					logger.Warn("ignore invalid throttle rate update: %v", readErr)
				} else if newRate != throttleRate {
					alterCmd := buildUpdateThrottleCmd(
						tool.bin, planJSONFile, newRate, tool.flag, reassignEndpoint,
					)
					logger.Info("Throttle rate changed %d -> %d, applying: [%s]", throttleRate, newRate, alterCmd)
					if altOut, altErr, altExitCode := osutil.ExecShellCommandBd(false, alterCmd); altExitCode != 0 {
						logger.Warn(
							"failed to apply new throttle rate for topic %s (exit=%d): %s %s, will retry next poll",
							topic, altExitCode, altErr, altOut,
						)
					} else {
						throttleRate = newRate
					}
				}
			}

			// 更新进度：当前 topic 仍在进行中
			writeProgress(doneCountRef, total, topic, "in_progress")
			logger.Info("[%d/%d] Topic %s reassignment in progress, waiting 5 seconds...", i+1, total, topic)
			time.Sleep(5 * time.Second)
		}

		// Mark as done：先写持久化恢复点，再更新进度，保证两者一致
		// 不用 defer，立即关闭 fd，避免大量 topic 时积累 fd 触发 "too many open files"
		f, err := os.OpenFile(doneFile, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0644)
		if err != nil {
			return fmt.Errorf("failed to open done file for append: %w", err)
		}
		if _, err := f.WriteString(topic + "\n"); err != nil {
			_ = f.Close()
			return fmt.Errorf("failed to update done file: %w", err)
		}
		if err := f.Close(); err != nil {
			return fmt.Errorf("failed to close done file: %w", err)
		}
		doneCountRef++
		// 进度更新在 done.list 写入成功后，保证持久化恢复点与可观测状态一致
		writeProgress(doneCountRef, total, topic, "in_progress")
	}

	logger.Info("All topic reassignments completed!")
	writeProgress(total, total, "", "completed")

	return nil

}

const (
	defaultNewBrokerWaitRetries  = 12
	defaultNewBrokerWaitInterval = 5 * time.Second
)

// waitForNewKraftBrokersUnfenced 轮询 list-endpoints，确保替换场景下的所有 newBrokers 均已激活为 unfenced，
// 并返回最后一次完整的 list-endpoints 输出与各 newBrokers 对应的整型 broker ID（顺序与 newBrokers 一致）。
func waitForNewKraftBrokersUnfenced(
	listFn func() (string, error),
	newBrokers []string,
	maxRetries int,
	retryInterval time.Duration,
) (string, []int, error) {
	if maxRetries <= 0 {
		maxRetries = defaultNewBrokerWaitRetries
	}
	if retryInterval <= 0 {
		retryInterval = defaultNewBrokerWaitInterval
	}

	var lastErr error
	for attempt := 1; attempt <= maxRetries; attempt++ {
		out, err := listFn()
		if err != nil {
			lastErr = fmt.Errorf("failed to exec list-endpoints: %w; output: %s", err, out)
			logger.Warn("waitForNewKraftBrokersUnfenced attempt %d/%d list-endpoints failed: %v", attempt, maxRetries, lastErr)
			if attempt < maxRetries {
				time.Sleep(retryInterval)
			}
			continue
		}

		ids := make([]int, 0, len(newBrokers))
		var pending []string
		for _, ip := range newBrokers {
			idStr, idErr := kafkautil.KraftUnfencedBrokerIDByIP(out, ip)
			if idErr != nil {
				pending = append(pending, fmt.Sprintf("%s (%v)", ip, idErr))
				continue
			}
			n, convErr := strconv.Atoi(idStr)
			if convErr != nil {
				return "", nil, fmt.Errorf("invalid broker ID %q for new broker %s: %w", idStr, ip, convErr)
			}
			ids = append(ids, n)
		}
		if len(pending) == 0 {
			logger.Info("All new KRaft brokers %v are unfenced (ids=%v) on attempt %d/%d",
				newBrokers, ids, attempt, maxRetries)
			return out, ids, nil
		}

		lastErr = fmt.Errorf("new brokers not unfenced yet: %s", strings.Join(pending, "; "))
		logger.Warn("waitForNewKraftBrokersUnfenced attempt %d/%d: %v", attempt, maxRetries, lastErr)
		if attempt < maxRetries {
			time.Sleep(retryInterval)
		}
	}
	return "", nil, fmt.Errorf("timed out after %d attempts waiting for new brokers to become unfenced: %w",
		maxRetries, lastErr)
}

// detectLiveBrokerIDs 查询当前在线（KRaft 下为 unfenced，ZK 下为 /brokers/ids 在线）的 broker ID 集合。
// 查询失败时返回 nil 并打印警告，调用方保守保持 --throttle 行为。
func detectLiveBrokerIDs(
	useBootstrapAPI bool,
	bootstrapStr string,
	hasClientProps bool,
	clientPropsPath string,
	zkHost, zkPath string,
) map[string]bool {
	var ids []string
	var err error
	if useBootstrapAPI {
		out, listErr := listKraftEndpoints(bootstrapStr, hasClientProps, clientPropsPath)
		if listErr != nil {
			logger.Warn("detectLiveBrokerIDs: list-endpoints failed: %v", listErr)
			return nil
		}
		ids, err = kafkautil.KraftUnfencedBrokerIDs(out)
		if err != nil {
			logger.Warn("detectLiveBrokerIDs: parse unfenced broker IDs failed: %v", err)
			return nil
		}
	} else if zkHost != "" {
		conn, _, connErr := zk.Connect([]string{zkHost}, 10*time.Second)
		if connErr != nil {
			logger.Warn("detectLiveBrokerIDs: connect zk failed: %v", connErr)
			return nil
		}
		defer conn.Close()
		ids, err = kafkautil.GetBrokerIds(conn, zkPath)
		if err != nil {
			logger.Warn("detectLiveBrokerIDs: get broker IDs from zk failed: %v", err)
			return nil
		}
	}
	if len(ids) == 0 {
		return nil
	}
	live := make(map[string]bool, len(ids))
	for _, id := range ids {
		live[strings.TrimSpace(id)] = true
	}
	return live
}

// planReferencesOfflineBroker 检查 rollback JSON（迁移前的 current assignment）是否包含不在 liveBrokerIDs 中的离线/fenced broker。
func planReferencesOfflineBroker(rollbackJSONFile string, liveBrokerIDs map[string]bool) (bool, []int) {
	if len(liveBrokerIDs) == 0 {
		return false, nil
	}
	raw, err := os.ReadFile(rollbackJSONFile)
	if err != nil {
		return false, nil
	}
	var plan kafkautil.ReassignmentPlan
	if err := json.Unmarshal(raw, &plan); err != nil {
		return false, nil
	}
	seen := make(map[int]bool)
	var offline []int
	for _, p := range plan.Partitions {
		for _, r := range p.Replicas {
			if !liveBrokerIDs[strconv.Itoa(r)] && !seen[r] {
				seen[r] = true
				offline = append(offline, r)
			}
		}
	}
	return len(offline) > 0, offline
}

// buildExecuteReassignCmd 构造 kafka-reassign-partitions.sh --execute 命令；
// 当 useThrottle 为 false（例如 --bootstrap-server 下源 broker 已离线/fenced）时省略 --throttle。
func buildExecuteReassignCmd(
	bin, planJSONFile string,
	rate int64,
	reassignFlag, reassignEndpoint string,
	useThrottle bool,
) string {
	if useThrottle {
		return fmt.Sprintf("%s --execute --reassignment-json-file %s --throttle %d %s %s",
			bin, planJSONFile, rate, reassignFlag, reassignEndpoint)
	}
	return fmt.Sprintf("%s --execute --reassignment-json-file %s %s %s",
		bin, planJSONFile, reassignFlag, reassignEndpoint)
}

// buildVerifyReassignCmd 构造 kafka-reassign-partitions.sh --verify 命令；
// 当 preserveThrottles 为 true 时附加 --preserve-throttles，避免未主动限速时误清集群限速配置。
func buildVerifyReassignCmd(
	bin, planJSONFile, reassignFlag, reassignEndpoint string,
	preserveThrottles bool,
) string {
	if preserveThrottles {
		return fmt.Sprintf("%s --verify --preserve-throttles --reassignment-json-file %s %s %s",
			bin, planJSONFile, reassignFlag, reassignEndpoint)
	}
	return fmt.Sprintf("%s --verify --reassignment-json-file %s %s %s",
		bin, planJSONFile, reassignFlag, reassignEndpoint)
}

// buildUpdateThrottleCmd builds the kafka-reassign-partitions.sh command to update the
// throttle of an in-progress reassignment. Under --bootstrap-server (Kafka 2.5+/3.8/4.x),
// --additional is required to alter an existing assignment without failing; under legacy
// --zookeeper mode --additional does not exist and must be omitted.
func buildUpdateThrottleCmd(bin, planJSONFile string, rate int64, reassignFlag, reassignEndpoint string) string {
	if reassignFlag == cst.KafkaBootstrapFlag {
		return fmt.Sprintf("%s --execute --additional --reassignment-json-file %s --throttle %d %s %s",
			bin, planJSONFile, rate, reassignFlag, reassignEndpoint)
	}
	return fmt.Sprintf("%s --execute --reassignment-json-file %s --throttle %d %s %s",
		bin, planJSONFile, rate, reassignFlag, reassignEndpoint)
}

// readThrottleRate 读取并校验限速文件，返回解析后的 int64 速率（bytes/s）。
// throttle_rate.txt 由单据值守动态写入，是跨进程输入边界；在 dbactuator 侧做最后一道
// 强校验，防止文件写入中途（空/半截内容）或异常值（非数字、负数）被直接拼入 shell 命令。
// 业务上限由上游（页面序列化器 / MCP 序列化器）负责，actuator 侧只做格式与符号校验
func readThrottleRate(path string) (int64, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	rate, err := strconv.ParseInt(strings.TrimSpace(string(raw)), 10, 64)
	if err != nil || rate <= 0 {
		return 0, fmt.Errorf("invalid throttle rate: %q (must be a positive integer)", strings.TrimSpace(string(raw)))
	}
	return rate, nil
}

// writeAtomically 通过临时文件后 rename 实现原子写入，防止并发读者读到截断/半截内容
func writeAtomically(path string, data []byte) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// writeProgress 将当前 rebalance 进度写入 progress.json，供 MCP 工具/值守查询。
// 写失败只打 warn 日志，不中断主流程。
func writeProgress(current, total int, currentTopic, status string) {
	type progress struct {
		CurrentTopic string  `json:"current_topic"`
		Current      int     `json:"current"`
		Total        int     `json:"total"`
		Percent      float64 `json:"percent"`
		Status       string  `json:"status"`
	}
	pct := 0.0
	if total > 0 {
		pct = float64(current) / float64(total) * 100
	}
	p := progress{
		CurrentTopic: currentTopic,
		Current:      current,
		Total:        total,
		Percent:      pct,
		Status:       status,
	}
	data, err := json.Marshal(p)
	if err != nil {
		logger.Warn("failed to marshal progress: %v", err)
		return
	}
	if err := writeAtomically(cst.ProgressFile, data); err != nil {
		logger.Warn("failed to write progress file: %v", err)
	}
}

func cleanFiles() {
	// Clean up files（含 .tmp 残留，防止 writeAtomically 中途崩溃遗留）
	filesToRemove := []string{
		cst.ThrottleFile, cst.ThrottleFile + ".tmp",
		cst.TopicListFilePath,
		cst.DoneFile,
		cst.ProgressFile, cst.ProgressFile + ".tmp",
	}
	jsonFiles, err := filepath.Glob("*.json")
	if err != nil {
		logger.Warn("failed to list JSON files: %v", err)
	}
	filesToRemove = append(filesToRemove, jsonFiles...)
	for _, file := range filesToRemove {
		if err := os.Remove(file); err != nil && !os.IsNotExist(err) {
			logger.Warn("failed to remove file %s: %v", file, err)
		}
	}
}

// wildcardToRegexp converts a wildcard pattern to a regular expression
func wildcardToRegexp(pattern string) string {
	// 先把*分割，分别转义，再用.*连接
	parts := strings.Split(pattern, "*")
	for i, p := range parts {
		parts[i] = regexp.QuoteMeta(p)
	}
	return "^" + strings.Join(parts, ".*") + "$"
}

// matchWildcard checks if a string matches a wildcard pattern
func matchWildcard(pattern, s string) bool {
	re := regexp.MustCompile(wildcardToRegexp(pattern))
	return re.MatchString(s)
}

// filterTopics filters topics based on patterns
func filterTopics(allTopics []string, topicPatterns []string) []string {
	var result []string
	for _, topic := range allTopics {
		for _, pattern := range topicPatterns {
			if matchWildcard(pattern, topic) {
				result = append(result, topic)
				break
			}
		}
	}
	return result
}

// difference returns the elements in slice 'a' that are not present in slice 'b'.
// It constructs a map from slice 'b' for efficient look-up and iterates over slice 'a',
// collecting elements that do not exist in the map.
func difference(a, b []string) []string {
	m := make(map[string]struct{})
	for _, item := range b {
		m[item] = struct{}{}
	}

	var diff []string
	for _, item := range a {
		if _, found := m[item]; !found {
			diff = append(diff, item)
		}
	}
	return diff
}

// supportsZookeeper checks if the given binary's help output contains "zookeeper".
// If executing the help command fails, it logs a warning and returns false without error
// (so the caller can fallback to using --bootstrap-server).
func supportsZookeeper(bin string) (bool, error) {
	helpCmd := bin
	output, _ := osutil.ExecShellCommandJ(false, helpCmd)
	logger.Warn("failed to exec help for %s, output: %s", bin, output)

	return strings.Contains(output, "--zookeeper"), nil
}

func copyToDoneFile() error {
	// 复制cst.TopicListFilePath到cst.DoneFilePath，表示操作成功完成但无实际变更
	doneFile := cst.DoneFile
	input, readErr := os.ReadFile(cst.TopicListFilePath)
	if readErr != nil {
		return fmt.Errorf("failed to read topic list file for done file creation: %w", readErr)
	}
	if writeErr := os.WriteFile(doneFile, input, 0644); writeErr != nil {
		return fmt.Errorf("failed to write done file: %w", writeErr)
	}

	return nil
}

func sumPartitionCounts(counts map[string]int, keys []string) int {
	if counts == nil {
		return 0
	}
	sum := 0
	for _, k := range keys {
		if v, ok := counts[k]; ok {
			sum += v
		}
	}
	return sum
}
