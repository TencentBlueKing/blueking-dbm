// Package kafkautil TODO
package kafkautil

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/osutil"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/go-zookeeper/zk"
)

// TP define topic
type TP struct {
	Topic string `json:"topic"`
}

// TPs topic.json struct
type TPs struct {
	Topics  []TP `json:"topics"`
	Version int  `json:"version"`
}

// GetHostByID ZooKeeper中获取特定ID的broker信息
func GetHostByID(conn *zk.Conn, id string, root string) (string, error) {
	// 构造ZooKeeper中broker信息的路径
	var path string
	if root == "/" {
		path = fmt.Sprintf("/brokers/ids/%s", id)
	} else {
		path = fmt.Sprintf("%s/brokers/ids/%s", root, id)
	}
	// 从ZooKeeper获取broker信息
	data, _, err := conn.Get(path)
	if err != nil {
		logger.Error("get %s failed: %s", path, err)
		return "", err // 返回错误信息
	}

	// 解析JSON数据
	var result map[string]interface{}
	if err = json.Unmarshal(data, &result); err != nil {
		logger.Error("Parse json failed, %s", err)
		return "", err // JSON解析失败，返回错误
	}

	// 确保endpoints字段存在且为非空数组
	endpoints, ok := result["endpoints"].([]interface{})
	if !ok || len(endpoints) == 0 {
		return "", fmt.Errorf("endpoints not found or empty in broker %s data", id)
	}

	// 假设第一个endpoint是我们需要的host信息
	ep, ok := endpoints[0].(string)
	if !ok {
		return "", fmt.Errorf("endpoint format is invalid for broker %s", id)
	}

	// 使用正则表达式去除协议部分（如"http://"或"kafka://"）
	m1 := regexp.MustCompile(`.*://`)
	hostPort := m1.ReplaceAllString(ep, "")

	// 分割字符串以获取host部分
	hostParts := strings.Split(hostPort, ":")
	if len(hostParts) == 0 {
		return "", fmt.Errorf("invalid hostport format for broker %s", id)
	}
	brokerHost := hostParts[0] // 取出host部分

	logger.Info("brokerHost:[%s]", brokerHost)
	return brokerHost, nil // 返回broker的host
}

// GetBrokerIds TODO
func GetBrokerIds(conn *zk.Conn, root string) ([]string, error) {
	// zk: ls /brokers/ids
	// output: [0,1,2]
	var path string
	if root == "/" {
		path = "/brokers/ids"
	} else {
		path = fmt.Sprintf("%s/brokers/ids", root)
	}
	ids, _, err := conn.Children(path)
	if err != nil {
		logger.Error("Get broker ids failed, %s", err)
		return ids, err
	}

	logger.Info("Broker ids: %v", ids)
	return ids, nil
}

// GetBrokerIDByHost 根据host返回brokerid, brokerhost -> 0
func GetBrokerIDByHost(conn *zk.Conn, host string, root string) (string, error) {
	logger.Info("Getting broker id of host ...")

	// Retrieve all broker IDs from ZooKeeper.
	ids, err := GetBrokerIds(conn, root)
	if err != nil {
		logger.Error("Can't get broker ids, %s", err)
		return "", err // Return the error if we can't get the broker IDs.
	}

	// Check if the list of broker IDs is empty.
	if len(ids) == 0 {
		return "", fmt.Errorf("no broker ids found")
	}

	// Iterate over the broker IDs to find a matching host.
	for _, kfid := range ids {
		kfHost, err := GetHostByID(conn, kfid, root)
		if err != nil {
			// Log the error and continue checking the next ID.
			logger.Error("Can't get host by id, %s", err)
			continue
		}
		// Check if the retrieved host matches the given host.
		if kfHost == host {
			logger.Info("host:[%s] id is [%s]", kfHost, kfid)
			return kfid, nil
		}
	}

	// If we reach this point, it means no matching host was found
	return "", fmt.Errorf("broker id for host %s not found", host)
}

// GetDeadBrokerIDs 从 partitionCount（kafka-topics --describe 解析出的 broker_id→分区数）中
// 找出不在 ZK /brokers/ids 中的 broker_id（即故障/离线 broker）。
// 返回 dead broker_id 列表。
func GetDeadBrokerIDs(conn *zk.Conn, root string, partitionCount map[string]int) ([]string, error) {
	liveIDs, err := GetBrokerIds(conn, root)
	if err != nil {
		return nil, fmt.Errorf("cannot get live broker ids: %w", err)
	}
	liveSet := make(map[string]bool)
	for _, lid := range liveIDs {
		liveSet[lid] = true
	}

	var deadIDs []string
	for bid := range partitionCount {
		if !liveSet[bid] {
			deadIDs = append(deadIDs, bid)
		}
	}
	return deadIDs, nil
}

// PickRandom TODO
func PickRandom(arr []string) string {
	rand.Seed(time.Now().Unix())
	return arr[rand.Intn(len(arr))]
}

// GenReassignmentJSON TODO
func GenReassignmentJSON(conn *zk.Conn, zkHost string, root string, xBrokerIds []string) error {
	idsArr, _ := GetBrokerIds(conn, root)
	logger.Info("idsArr %v", idsArr)
	tempArr := make([]string, len(idsArr))
	copy(tempArr, idsArr)
	// 剔除缩容的ids
	for _, id := range xBrokerIds {
		tempArr = findAndDelete(tempArr, id)
	}
	logger.Info("tempArr %v", tempArr)
	logger.Info("idsArr %v", idsArr)

	// 获取brokerid, eg: 1,2,3
	tempIds := strings.Join(tempArr[:], ",")

	planJSONFile := cst.PlanJSONFile
	// 127.0.0.1:2181/xxxx
	zk := zkHost + root
	extraCmd := fmt.Sprintf("%s --topics-to-move-json-file %s/topic.json --generate --zookeeper %s --broker-list %s >%s",
		cst.DefaultReassignPartitionsBin, cst.DefaultKafkaEnv, zk, tempIds, planJSONFile)

	logger.Info("extraCmd, %s", extraCmd)
	output, _ := osutil.ExecShellCommandJ(false, extraCmd)
	logger.Info("output: %s", output)
	b, err := os.ReadFile(planJSONFile)
	if err != nil {
		logger.Error("Cant read plan.json, %s", err)
		return err
	}
	// plan.json content
	s := string(b)
	failedKeyWord := "Partitions reassignment failed"
	if strings.Contains(s, failedKeyWord) {
		logger.Error(s)
		return errors.New(s)
	}

	// 生成rollback.json
	rollbackFile := cst.RollbackFile
	// sed -n '2p' plan.json  >rollback.json
	extraCmd = fmt.Sprintf("sed -n '2p' %s  > %s", planJSONFile, rollbackFile)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("sed plan.json failed, %s", err)
		return err
	}

	// Delete Current part
	extraCmd = fmt.Sprintf("sed -i '1,4d'  %s", planJSONFile)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("sed plan.json failed, %s", err)
		return err
	}
	// 判断缩容的host是否还有partiton,对应已经提前均衡的情况，执行也不应该跑执行计划
	jsonFile, err := os.Open(rollbackFile)
	if err != nil {
		logger.Error("Error opening JSON file[%s]: %s", rollbackFile, err)
		return err
	}
	defer jsonFile.Close()
	byteValue, err := io.ReadAll(jsonFile)
	if err != nil {
		logger.Error("Error reading JSON file: %s", err)
		return err
	}
	var config KafkaConfig
	if err = json.Unmarshal(byteValue, &config); err != nil {
		logger.Error("Error unmarshalling JSON: %s", err)
		return err
	}
	if notPresent := CheckReplicas(config, xBrokerIds); notPresent {
		logger.Info("缩容的broker没有topic.将rollback.json做为执行计划")
		_ = RollbackPlan()
	}
	logger.Info("Generate plan.json done")
	return nil
}

// GenReplaceReassignmentJSON TODO
func GenReplaceReassignmentJSON(conn *zk.Conn, zkHost string, root string, oldBrokerIds, newBrokerIds []string) error {
	// all brokers id
	idsArr, _ := GetBrokerIds(conn, root)
	ids := strings.Join(idsArr[:], ",")
	planJSONFile := cst.PlanJSONFile
	zk := zkHost + root
	extraCmd := fmt.Sprintf("%s --topics-to-move-json-file %s/topic.json --generate --zookeeper %s --broker-list %s >%s",
		cst.DefaultReassignPartitionsBin, cst.DefaultKafkaEnv, zk, ids, planJSONFile)

	logger.Info("extraCmd, %s", extraCmd)
	output, _ := osutil.ExecShellCommandJ(false, extraCmd)
	logger.Info("output: %s", output)
	b, err := os.ReadFile(planJSONFile)
	if err != nil {
		logger.Error("Cant read plan.json, %s", err)
		return err
	}
	// plan.json content
	s := string(b)
	failedKeyWord := "Partitions reassignment failed"
	if strings.Contains(s, failedKeyWord) {
		logger.Error(s)
		return errors.New(s)
	}
	// 生成rollback.json
	rollbackFile := cst.RollbackFile
	// sed -n '2p' plan.json  >rollback.json
	extraCmd = fmt.Sprintf("sed -n '2p' %s  > %s", planJSONFile, rollbackFile)
	if _, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("sed plan.json failed, %s", err)
		return err
	}

	// 读取 rollback.json 并解析
	data, err := os.ReadFile(rollbackFile)
	if err != nil {
		logger.Error("读取 rollback.json 失败: %s", err)
		return err
	}
	var plan ReassignmentPlan
	err = json.Unmarshal(data, &plan)
	if err != nil {
		logger.Error("JSON 解析失败: %s", err)
		return err
	}
	oldBrokers, _ := stringsToInts(oldBrokerIds)
	newBrokers, _ := stringsToInts(newBrokerIds)
	ReplaceBrokerIds(&plan, oldBrokers, newBrokers)
	// 写入 plan.json
	outData, err := json.MarshalIndent(plan, "", "  ")
	if err != nil {
		logger.Error("JSON 序列化失败: %s", err)
		return err
	}

	err = os.WriteFile(cst.PlanJSONFile, outData, 0644)
	if err != nil {
		logger.Error("写入 plan.json 失败: %s", err)
		return err
	}
	logger.Info("Generate plan.json done")

	return nil
}

// GenReplaceReassignmentJSONBak TODO
func GenReplaceReassignmentJSONBak(oldBrokerID string, newBrokerID string, zk string) (output string, err error) {
	extraCmd := fmt.Sprintf(`
	json="{\n"
	json="$json  \"partitions\": [\n"

	for topicPartitionReplicas in $(%s --zookeeper %s --describe | awk '{ print $2"#"$4"#"$6"#"$8 }'); do
	  IFS=$'#' read -a array <<< "$topicPartitionReplicas"
	  topic="${array[0]}"     # e.g. "zerg.hydra"
	  partition="${array[1]}" # e.g. "4"
	  leaders="${array[2]}"
	  replicas="${array[3]}"  # e.g. "0,8"  (= comma-separated list of broker IDs)
	  if [[ $replicas =~ %s ]];then 
	  	new_replicas=${replicas/%s/%s}
	  	if [ -z "$new_replicas" ]; then
			echo "ERROR: Cannot find any replacement broker.  Maybe you have only a single broker in your cluster?"
			exit 60
	  	fi
	  	json="$json    {\"topic\": \"${topic}\", \"partition\": ${partition}, \"replicas\": [${new_replicas}] },\n"
	  fi
	done

	# Remove tailing comma, if any.
	json=${json%%",\n"}
	json="${json}\n"

	# "Footer" of JSON file
	json="$json  ],\n"
	json="$json  \"version\": 1\n"
	json="${json}}\n"

	# Print JSON to STDOUT
	echo -e $json
	`, cst.DefaultTopicBin, zk, oldBrokerID, oldBrokerID, newBrokerID)
	logger.Info("extraCmd, %s", extraCmd)
	if output, err = osutil.ExecShellCommand(false, extraCmd); err != nil {
		logger.Error("gen json failed, %s, %s", output, err.Error())
		return "", err
	}
	logger.Info("output %s", output)

	return output, nil
}

// DoReassignPartitions TODO
func DoReassignPartitions(zk string, jsonFile string) error {

	// default limit 30MB/s
	speedLimit := 30000000
	extraCmd := fmt.Sprintf(`%s --zookeeper %s --reassignment-json-file %s --throttle %d --execute `,
		cst.DefaultReassignPartitionsBin,
		zk, jsonFile, speedLimit)
	logger.Info("extraCmd: %s", extraCmd)
	output, _ := osutil.ExecShellCommandJ(false, extraCmd)
	logger.Info("output %s", output)
	logger.Info("Doing patitions reassignment, default speed rate is 30MB/s")
	logger.Info("Changing the rate, please rerun [%s] with other rate", extraCmd)
	return nil
}

// CheckReassignPartitions TODO
func CheckReassignPartitions(zk string, jsonFile string) (output string, err error) {
	extraCmd := fmt.Sprintf(`%s --zookeeper %s --reassignment-json-file %s --verify|grep -Ev 'Status|successfully'|tail`,
		cst.DefaultReassignPartitionsBin,
		zk, jsonFile)
	logger.Info("cmd: [%s]", extraCmd)
	// 这里不判断status状态
	output, _, _ = osutil.ExecShellCommandBd(false, extraCmd)
	logger.Info("output %s", output)
	return strings.TrimSuffix(output, "\n"), nil
}

// GetTopics return topic list
func GetTopics(zk string) (topicList []string, err error) {
	extraCmd := fmt.Sprintf(`%s --zookeeper %s --list`, cst.DefaultTopicBin, zk)
	logger.Info("cmd: [%s]", extraCmd)
	output, _, _ := osutil.ExecShellCommandBd(false, extraCmd)
	logger.Info("output %s", output)
	// empty output, return empty list
	if output == "" {
		return topicList, nil
	}
	topicList = strings.Split(strings.TrimSuffix(output, "\n"), "\n")
	return topicList, nil
}

// WriteTopicJSON TODO
func WriteTopicJSON(zk string) (b []byte, err error) {
	topics, err := GetTopics(zk)
	if err != nil {
		logger.Error("Get topics list failed, %s", err)
		return b, err
	}

	logger.Info("topics: [%d]", len(topics))
	// if no topic, nothing
	if len(topics) == 0 {
		logger.Info("No topics found.")
		b = []byte("")
	} else {
		logger.Info("Topics list %v", topics)
		var tps []TP
		for _, t := range topics {
			tps = append(tps, TP{Topic: t})
		}
		tpJSON := &TPs{
			Topics:  tps,
			Version: 1,
		}
		b, err = json.Marshal(tpJSON)
		if err != nil {
			logger.Info("Pase topic json failed, %s", err)
			return b, err
		}
		logger.Info("topic.json: %s", string(b))
	}

	return b, nil
}

// GenerateReassginFile TODO
func GenerateReassginFile(zk, topic, idStrs, host string) error {
	topicJSON := fmt.Sprintf(`
	{
		"version": 1,
		"topics": [
			{ "topic": "%s"}
		]
	}`, topic)
	topicFile := "/tmp/topic.json"
	if err := os.WriteFile(topicFile, []byte(topicJSON), 0644); err != nil {
		logger.Error("write %s failed, %v", topicFile, err)
		return err
	}
	extraCmd := fmt.Sprintf(
		`%s  --zookeeper %s  --topics-to-move-json-file %s \
		--broker-list %s --generate | grep -E -A1 ^Proposed|grep -E -v ^Proposed`,
		cst.DefaultReassignPartitionsBin,
		zk, topicFile, idStrs)
	logger.Info("cmd: [%s]", extraCmd)
	output, err := osutil.ExecShellCommandJ(false, extraCmd)
	if err != nil {
		logger.Error("生成迁移计划失败, %v", err)
		return err
	}
	logger.Info("迁移计划json: [%s]", output)
	// /data/kafkaenv/{host}/topic1.json
	jsonDir := fmt.Sprintf("%s/%s", cst.DefaultKafkaEnv, host)
	// mkdir
	extraCmd = fmt.Sprintf("mkdir -p %s", jsonDir)
	logger.Info("cmd: [%s]", extraCmd)
	_, err = osutil.ExecShellCommand(false, extraCmd)
	if err != nil {
		logger.Error("创建目录失败, %v", err)
		return err
	}

	planJSONFile := fmt.Sprintf("%s/%s.json", jsonDir, topic)
	if err := os.WriteFile(planJSONFile, []byte(output), 0644); err != nil {
		logger.Error("write %s failed, %v", planJSONFile, err)
		return err
	}
	return nil
}

func findAndDelete(s []string, item string) []string {
	index := 0
	for _, i := range s {
		if i != item {
			s[index] = i
			index++
		}
	}
	return s[:index]
}

// ExporterParam exporter参数写入环境变量
func ExporterParam(noSecurity int, username, password, version string) error {
	// noSecurity, 1:无鉴权, 0:有鉴权
	param := ""
	authParam := fmt.Sprintf(
		`export SASL_USERNAME="%s"
	export SASL_PASSWORD="%s"
	export SASL_MECHANISM=scram-sha512
	export SASL_ENABLED=true`,
		username, password)
	if version == "0.10.2" {
		param = param + "export KAFKA_VERSION=0.10.2.1"
		if noSecurity == 0 {
			param = param + "\n" + authParam
		}
	} else {
		if noSecurity == 0 {
			param = param + authParam
		}
	}
	logger.Info("Exporter parameter is %s", param)

	// Write to env
	extraCmd := fmt.Sprintf(`echo '%s'  > /etc/profile.d/kafka.sh`, param)
	logger.Info("cmd: [%s]", extraCmd)
	_, err := osutil.ExecShellCommand(false, extraCmd)
	if err != nil {
		logger.Error("写入/etc/profile.d/kafka.sh失败 %s", err)
		return err
	}
	// make env worked
	extraCmd = "source /etc/profile"
	logger.Info("cmd :[%s]", extraCmd)
	_, _ = osutil.ExecShellCommand(false, extraCmd)

	return nil
}

// KafkaConfig matches the JSON structure for easy unmarshalling.
type KafkaConfig struct {
	Version    int `json:"version"`
	Partitions []struct {
		Replicas []int `json:"replicas"`
	} `json:"partitions"`
}

// CheckReplicas checks if the given numbers are not present in any replicas list.
func CheckReplicas(config KafkaConfig, numbersToCheck []string) bool {
	// Create a map to store the presence of numbers in replicas
	replicaMap := make(map[int]bool)

	// Populate the map with numbers from replicas
	for _, partition := range config.Partitions {
		for _, replica := range partition.Replicas {
			replicaMap[replica] = true
		}
	}

	// Check if any of the numbers to check are in the map
	for _, str := range numbersToCheck {
		num, _ := strconv.Atoi(str)
		if replicaMap[num] {
			return false
		}
	}

	return true
}

// RollbackPlan 将rollback.json重命名为plan.json
func RollbackPlan() error {
	// 获取当前时间戳
	currentTime := time.Now().Unix()

	// 构建新的文件名，附加时间戳
	newPlanFileName := fmt.Sprintf("%s.%d", cst.PlanJSONFile, currentTime)

	// 重命名 plan.json 为 plan.json.当前时间戳
	if err := os.Rename(cst.PlanJSONFile, newPlanFileName); err != nil {
		return fmt.Errorf("failed to rename plan.json to %s: %v", newPlanFileName, err)
	}

	// 重命名 rollback.json 为 plan.json
	if err := os.Rename(cst.RollbackFile, cst.PlanJSONFile); err != nil {
		return fmt.Errorf("failed to rename rollback.json to plan.json: %v", err)
	}

	return nil
}

// IsBrokerEmpty 检查Kafka broker数据目录是否为空
// 支持Zookeeper模式和KRaft模式（4.0+版本）
func IsBrokerEmpty(dataDirs []string) (bool, error) {
	// 定义Broker为空时应该包含的文件名和目录
	emptyBrokerFiles := map[string]struct{}{
		"meta.properties":                  {},
		"recovery-point-offset-checkpoint": {},
		"log-start-offset-checkpoint":      {},
		"replication-offset-checkpoint":    {},
		"cleaner-offset-checkpoint":        {},
		"bootstrap.checkpoint":             {}, // KRaft 4.0+
		".lock":                            {}, // 锁文件
		"__cluster_metadata-0":             {}, // KRaft 4.0+ 元数据目录
	}

	// 遍历所有数据目录
	for _, dataDir := range dataDirs {
		// 读取目录中的文件和子目录
		files, err := os.ReadDir(dataDir)
		if err != nil {
			return false, fmt.Errorf("failed to read data directory '%s': %v", dataDir, err)
		}

		// 检查目录中的文件是否只是Broker为空时应该包含的文件
		for _, file := range files {
			// 如果文件或目录不在预期的列表中，则Broker不为空
			if _, ok := emptyBrokerFiles[file.Name()]; !ok {
				return false, nil
			}
		}
	}

	// 如果所有检查都通过，则Broker为空
	return true, nil
}

// ReadDataDirs 从Kafka配置文件中读取数据目录。
func ReadDataDirs(configFilePath string) ([]string, error) {
	file, err := os.Open(configFilePath)
	if err != nil {
		return nil, fmt.Errorf("failed to open config file: %v", err)
	}
	defer file.Close()

	var dataDirs []string
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		line := scanner.Text()
		if strings.HasPrefix(line, "log.dirs=") {
			dataDirs = strings.Split(strings.TrimPrefix(line, "log.dirs="), ",")
			break
		}
	}

	if err := scanner.Err(); err != nil {
		return nil, fmt.Errorf("failed to read config file: %v", err)
	}

	return dataDirs, nil
}

// KfVersionMap 转换成cmak能识别的版本
func KfVersionMap(version string) string {
	switch version {
	case "2.4.0":
		return "2.4.0"
	case "0.10.2":
		return "0.10.2.1"
	default:
		return "2.4.0"
	}
}

// GetZookeeperConnect 从指定的Kafka配置文件中读取zookeeper.connect的值
func GetZookeeperConnect(filePath string) (string, string, error) {
	file, err := os.Open(filePath)
	if err != nil {
		return "", "", err
	}
	defer file.Close()

	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		// 跳过空行和注释行
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		if strings.HasPrefix(line, "zookeeper.connect=") {
			// 去掉前缀，获取值
			zkHost, zkPath := parseZkAndPath(strings.TrimPrefix(line, "zookeeper.connect="))
			return zkHost, zkPath, nil
		}
	}

	if err := scanner.Err(); err != nil {
		return "", "", err
	}

	return "", "", fmt.Errorf("zookeeper.connect not found in file")
}

// Partition 表示JSON中的一个分区结构
type Partition struct {
	Topic     string   `json:"topic"`
	Partition int      `json:"partition"`
	Replicas  []int    `json:"replicas"`
	LogDirs   []string `json:"log_dirs"`
}

// ReassignmentPlan 表示整个JSON结构
type ReassignmentPlan struct {
	Version    int         `json:"version"`
	Partitions []Partition `json:"partitions"`
}

// ReplaceBrokerIds 替换replicas中的brokerId
func ReplaceBrokerIds(plan *ReassignmentPlan, oldBrokerIds, newBrokerIds []int) {
	if len(oldBrokerIds) != len(newBrokerIds) {
		logger.Error("oldBrokerIds and newBrokerIds length mismatch")
		return
	}
	replaceMap := make(map[int]int)
	for i := range oldBrokerIds {
		replaceMap[oldBrokerIds[i]] = newBrokerIds[i]
	}

	for i, p := range plan.Partitions {
		for j, brokerId := range p.Replicas {
			if newId, ok := replaceMap[brokerId]; ok {
				plan.Partitions[i].Replicas[j] = newId
			}
		}
	}
}

func stringsToInts(strs []string) ([]int, error) {
	ints := make([]int, len(strs))
	for i, s := range strs {
		n, err := strconv.Atoi(s)
		if err != nil {
			return nil, err
		}
		ints[i] = n
	}
	return ints, nil
}

// parseZkAndPath 输入格式：多个zk地址和path部分混合的字符串
// 返回第一个zk地址 + path部分（如果没有path，自动加上"/"）
func parseZkAndPath(input string) (string, string) {
	slashIndex := strings.Index(input, "/")

	var zkStr, pathStr string
	if slashIndex == -1 {
		// 不带斜杠，全部是ZK地址
		zkStr = input
		pathStr = ""
	} else {
		// 带斜杠，拆分
		zkStr = input[:slashIndex]
		pathStr = input[slashIndex:]
	}

	zkAddrs := strings.Split(zkStr, ",")
	if len(zkAddrs) == 0 {
		return "", ""
	}
	firstZk := zkAddrs[0]

	if pathStr == "" {
		return firstZk, "/"
	}
	return firstZk, pathStr
}

// GetBootstrapServers parses a kafka server.properties file and returns a bootstrap-server
// connection string like "host1:9092,host2:9092".
// It prefers advertised.listeners, and falls back to listeners if advertised.listeners is absent.
// Lines beginning with '#' (comments) and blank lines are ignored.
func GetBootstrapServers(kafkaConfigFile string) (string, error) {
	f, err := os.Open(kafkaConfigFile)
	if err != nil {
		return "", fmt.Errorf("open kafka config file %s: %w", kafkaConfigFile, err)
	}
	defer f.Close()

	var advertised string
	var fallbackListeners string

	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		// skip comments and empty lines
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}

		// We only consider lines that start exactly with the key name (no preceding spaces after TrimSpace)
		if strings.HasPrefix(line, "advertised.listeners=") {
			advertised = strings.TrimSpace(strings.TrimPrefix(line, "advertised.listeners="))
			// found preferred key, we can stop scanning
			break
		}
		if fallbackListeners == "" && strings.HasPrefix(line, "listeners=") {
			fallbackListeners = strings.TrimSpace(strings.TrimPrefix(line, "listeners="))
			// do not break, maybe advertised.listeners appears later and should override
		}
	}
	if err := scanner.Err(); err != nil {
		return "", fmt.Errorf("read kafka config file %s: %w", kafkaConfigFile, err)
	}

	listenersRaw := advertised
	if listenersRaw == "" {
		listenersRaw = fallbackListeners
	}
	if listenersRaw == "" {
		return "", fmt.Errorf("no advertised.listeners or listeners found in %s", kafkaConfigFile)
	}

	// listenersRaw may be comma separated entries like:
	//   SASL_PLAINTEXT://localhost:9092
	//   PLAINTEXT://host1:9092,SSL://host2:9093
	// We need to extract the host:port part(s)
	parts := strings.Split(listenersRaw, ",")
	var addrParts []string
	for _, p := range parts {
		p = strings.TrimSpace(p)
		if p == "" {
			continue
		}
		// remove protocol prefix if present (protocol://host:port)
		if idx := strings.Index(p, "://"); idx >= 0 {
			p = p[idx+3:]
		}
		// trim any possible surrounding quotes/spaces
		p = strings.Trim(p, "\"' ")
		if p != "" {
			addrParts = append(addrParts, p)
		}
	}

	if len(addrParts) == 0 {
		return "", fmt.Errorf("no host:port found in listeners value: %s", listenersRaw)
	}

	// join multiple addresses by comma as expected by --bootstrap-server
	return strings.Join(addrParts, ","), nil
}

// IsSASLAuthEnabled inspects server.properties and reports whether the broker's
// client-facing listener requires SASL authentication.
//
// It resolves advertised.listeners (falling back to listeners) through
// listener.security.protocol.map so custom listener names such as Kafka 4.1's
// "BROKER://ip:9092" with "BROKER:SASL_PLAINTEXT" vs "BROKER:PLAINTEXT" are
// classified accurately, regardless of whether a leftover JAAS file exists on disk.
func IsSASLAuthEnabled(kafkaConfigFile string) (bool, error) {
	f, err := os.Open(kafkaConfigFile)
	if err != nil {
		return false, fmt.Errorf("open kafka config file %s: %w", kafkaConfigFile, err)
	}
	defer f.Close()

	props := make(map[string]string)
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		idx := strings.IndexByte(line, '=')
		if idx <= 0 {
			continue
		}
		key := strings.TrimSpace(line[:idx])
		val := strings.TrimSpace(line[idx+1:])
		props[key] = val
	}
	if err := scanner.Err(); err != nil {
		return false, fmt.Errorf("read kafka config file %s: %w", kafkaConfigFile, err)
	}

	protoMap := make(map[string]string)
	if rawMap := props["listener.security.protocol.map"]; rawMap != "" {
		for _, entry := range strings.Split(rawMap, ",") {
			entry = strings.TrimSpace(entry)
			parts := strings.SplitN(entry, ":", 2)
			if len(parts) != 2 {
				continue
			}
			name := strings.ToUpper(strings.TrimSpace(parts[0]))
			proto := strings.ToUpper(strings.TrimSpace(parts[1]))
			if name != "" && proto != "" {
				protoMap[name] = proto
			}
		}
	}

	listenersRaw := props["advertised.listeners"]
	if listenersRaw == "" {
		listenersRaw = props["listeners"]
	}
	if listenersRaw != "" {
		foundClientListener := false
		for _, entry := range strings.Split(listenersRaw, ",") {
			entry = strings.TrimSpace(entry)
			if entry == "" {
				continue
			}
			idx := strings.Index(entry, "://")
			if idx <= 0 {
				continue
			}
			name := strings.ToUpper(strings.TrimSpace(entry[:idx]))
			if name == "CONTROLLER" {
				continue
			}
			foundClientListener = true
			proto := name
			if mapped, ok := protoMap[name]; ok {
				proto = mapped
			}
			if strings.HasPrefix(proto, "SASL_") || proto == "SASL" {
				return true, nil
			}
		}
		if foundClientListener {
			return false, nil
		}
	}

	// Fallback when no client listener is declared in server.properties
	if props["sasl.enabled.mechanisms"] != "" {
		return true, nil
	}
	if strings.HasPrefix(strings.ToUpper(props["security.inter.broker.protocol"]), "SASL_") {
		return true, nil
	}
	return false, nil
}

// GetClientProperties reads a JAAS file (e.g. kafka_server_scram_jaas.conf),
// extracts username and password and writes a Kafka client properties file
// suitable for passing to Kafka CLI tools via --command-config.
//
// Example:
//
//	jaasFile := "/data/kafkaenv/kafka/config/kafka_server_scram_jaas.conf"
//	clientProps := "/data/kafkaenv/kafka/client.properties"
//	if err := GetClientProperties(jaasFile, clientProps); err != nil { ... }
func GetClientProperties(jaasFilePath, clientPropsPath string) error {
	content, err := os.ReadFile(jaasFilePath)
	if err != nil {
		return fmt.Errorf("read jaas file %s: %w", jaasFilePath, err)
	}

	// Extract username and password using regex
	userRe := regexp.MustCompile(`username\s*=\s*"([^"]+)"`)
	passRe := regexp.MustCompile(`password\s*=\s*"([^"]+)"`)

	userMatch := userRe.FindSubmatch(content)
	passMatch := passRe.FindSubmatch(content)

	if userMatch == nil {
		return fmt.Errorf("username not found in jaas file %s", jaasFilePath)
	}
	if passMatch == nil {
		return fmt.Errorf("password not found in jaas file %s", jaasFilePath)
	}

	username := string(userMatch[1])
	password := string(passMatch[1])

	// Build client.properties content
	// Ensure the sasl.jaas.config line ends with a semicolon as required.
	props := fmt.Sprintf(
		`sasl.mechanism=SCRAM-SHA-512
security.protocol=SASL_PLAINTEXT
sasl.jaas.config=org.apache.kafka.common.security.scram.ScramLoginModule required username="%s" password="%s";
`, username, password)

	if err := os.WriteFile(clientPropsPath, []byte(props), 0644); err != nil {
		return fmt.Errorf("write client properties to %s: %w", clientPropsPath, err)
	}
	return nil
}

var (
	kafkaVersionLineRe    = regexp.MustCompile(`^(\d+\.\d+(?:\.\d+)*(?:-[A-Za-z0-9.]+)?)(?:\s|$)`)
	kafkaMainJarVersionRe = regexp.MustCompile(`^kafka_\d+\.\d+-(\d+\.\d+(?:\.\d+)*)\.jar$`)
	kafkaClientsJarVerRe  = regexp.MustCompile(`^kafka-clients-(\d+\.\d+(?:\.\d+)*)\.jar$`)
)

// ParseKafkaVersion extracts the semantic version token from the output of
// "<bin> --version", ignoring shell/JVM noise lines (e.g. egrep obsolescent
// warnings on tlinux 4.4, SLF4J, Jolokia BindException, Java stack traces)
// and stripping trailing metadata such as "(Commit:...)".
func ParseKafkaVersion(out string) (string, bool) {
	for _, raw := range strings.Split(out, "\n") {
		line := strings.TrimSpace(raw)
		if line == "" {
			continue
		}
		if m := kafkaVersionLineRe.FindStringSubmatch(line); len(m) >= 2 {
			return m[1], true
		}
	}
	return "", false
}

// detectKafkaVersionFromLibs inspects "<kafka_home>/libs" derived from binPath
// (e.g. /data/kafkaenv/kafka/bin/kafka-topics.sh -> /data/kafkaenv/kafka/libs)
// and extracts the Kafka version from kafka_<scala>-<version>.jar or
// kafka-clients-<version>.jar. This serves as a fallback for legacy Kafka
// releases (such as 0.10.2.1) whose CLI scripts do not support --version.
func detectKafkaVersionFromLibs(binPath string) (string, bool) {
	if strings.TrimSpace(binPath) == "" {
		return "", false
	}
	libsDir := filepath.Join(filepath.Dir(filepath.Dir(binPath)), "libs")
	entries, err := os.ReadDir(libsDir)
	if err != nil {
		return "", false
	}
	names := make([]string, 0, len(entries))
	for _, entry := range entries {
		if !entry.IsDir() {
			names = append(names, entry.Name())
		}
	}
	sort.Strings(names)

	for _, name := range names {
		if m := kafkaMainJarVersionRe.FindStringSubmatch(name); len(m) >= 2 {
			return m[1], true
		}
	}
	for _, name := range names {
		if m := kafkaClientsJarVerRe.FindStringSubmatch(name); len(m) >= 2 {
			return m[1], true
		}
	}
	return "", false
}

// GetKafkaVersion runs "<binPath> --version" via ExecShellCommandJ and extracts
// the Kafka version token. If --version is unsupported (e.g. Kafka 0.10.2) or
// yields no valid version line, it falls back to inspecting the sibling libs/
// directory for kafka_<scala>-<version>.jar / kafka-clients-<version>.jar.
func GetKafkaVersion(binPath string) (string, error) {
	cmd := binPath + " --version"
	logger.Info("Getting Kafka version via command: [%s]", cmd)
	out, err := osutil.ExecShellCommandJ(false, cmd)
	if err == nil {
		if ver, ok := ParseKafkaVersion(out); ok {
			return ver, nil
		}
	}

	if ver, ok := detectKafkaVersionFromLibs(binPath); ok {
		logger.Info("Detected Kafka version %s from libs directory (fallback for %s --version)", ver, binPath)
		return ver, nil
	}

	if err != nil {
		return "", fmt.Errorf("exec %s --version failed: %v; output: %s", binPath, err, out)
	}
	return "", fmt.Errorf("no version line found in output: %s", out)
}

// CompareVersion TODO
// CompareResult: -1 a<b, 0 a==b, 1 a>b
func CompareVersion(a, b string) int {
	// split only on '.' and '_' (keep '-' so pre-release like "1.0.0-alpha" becomes "0-alpha")
	split := func(s string) []string {
		s = strings.TrimSpace(s)
		if s == "" {
			return []string{}
		}
		// normalize consecutive separators
		parts := strings.FieldsFunc(s, func(r rune) bool {
			return r == '.' || r == '_'
		})
		return parts
	}

	parseSeg := func(seg string) (hasNum bool, num int64, suf string) {
		// match leading digits (if any) and keep the rest as suffix (can include '-' etc.)
		re := regexp.MustCompile(`^(\d+)(.*)$`)
		if seg == "" {
			return true, 0, "" // treat empty as numeric zero
		}
		if m := re.FindStringSubmatch(seg); m != nil {
			n, _ := strconv.ParseInt(m[1], 10, 64)
			return true, n, m[2] // m[2] may be "" or like "-alpha" or "rc1" or ".bkbase" etc.
		}
		return false, 0, seg // no leading number, treat whole segment as suffix string
	}

	pa := split(a)
	pb := split(b)
	n := len(pa)
	if len(pb) > n {
		n = len(pb)
	}

	for i := 0; i < n; i++ {
		var sa, sb string
		if i < len(pa) {
			sa = pa[i]
		} else {
			sa = "" // missing -> treated as zero
		}
		if i < len(pb) {
			sb = pb[i]
		} else {
			sb = ""
		}

		ha, na, sufa := parseSeg(sa)
		hb, nb, sufb := parseSeg(sb)

		// both numeric-leading
		if ha && hb {
			if na < nb {
				return -1
			}
			if na > nb {
				return 1
			}
			// same leading number -> consider suffixes
			// rule: "" (no suffix) > non-empty suffix (release > pre-release)
			if sufa == "" && sufb == "" {
				continue
			}
			if sufa == "" && sufb != "" {
				return 1
			}
			if sufa != "" && sufb == "" {
				return -1
			}
			// both non-empty suffix: compare lexicographically
			if sufa < sufb {
				return -1
			}
			if sufa > sufb {
				return 1
			}
			continue
		}

		// one numeric-leading and the other not
		if ha && !hb {
			// decide rule: numeric-leading (e.g. "1") vs non-numeric (e.g. "beta")
			// 我们采用：数字段 > 非数字段 if numeric value != 0.
			// If numeric == 0 and other is empty, consider equal above.
			// This is heuristic; 若需其它策略可修改。
			if na != 0 {
				return 1
			}
			// if na == 0, compare suffix (sufa is entire seg if no leading digits)
			if "" < sufb {
				// fallback lexicographic
				if sufa < sufb {
					return -1
				}
				if sufa > sufb {
					return 1
				}
			}
			continue
		}
		if !ha && hb {
			if nb != 0 {
				return -1
			}
			if sa < sb {
				return -1
			}
			if sa > sb {
				return 1
			}
			continue
		}

		// both non-numeric-leading: plain string compare
		if sa < sb {
			return -1
		}
		if sa > sb {
			return 1
		}
		// equal, move to next
	}

	return 0
}

// KraftEndpoint 表示 kafka-cluster.sh list-endpoints [--include-fenced-brokers] 解析出的单条记录。
// 典型输出格式：
// ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
// 4          127.0.0.1     9092       126547 unfenced   broker
// 5          127.0.0.2     9092       92533  fenced     broker
type KraftEndpoint struct {
	ID           string
	Host         string
	Port         string
	Rack         string
	State        string
	EndpointType string
}

// ParseKraftEndpoints 解析 kafka-cluster.sh list-endpoints [--include-fenced-brokers] 的输出。
// 兼容 RACK 列存在（6 列）或为空缺失（5 列）的情况：ID/HOST/PORT 从左侧取，STATE/ENDPOINT_TYPE 从右侧取。
func ParseKraftEndpoints(listOutput string) ([]KraftEndpoint, error) {
	var endpoints []KraftEndpoint
	scanner := bufio.NewScanner(strings.NewReader(listOutput))
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" {
			continue
		}
		fields := strings.Fields(line)
		if len(fields) < 2 {
			continue
		}
		// 跳过表头及非数据噪声行（例如 SLF4J / egrep 警告）；合法数据行首列必须是非负整数 ID
		if fields[0] == "ID" {
			continue
		}
		if n, err := strconv.Atoi(fields[0]); err != nil || n < 0 {
			continue
		}
		ep := KraftEndpoint{
			ID:   fields[0],
			Host: fields[1],
		}
		if len(fields) >= 3 {
			ep.Port = fields[2]
		}
		switch {
		case len(fields) >= 6:
			ep.Rack = fields[3]
			ep.State = fields[len(fields)-2]
			ep.EndpointType = fields[len(fields)-1]
		case len(fields) == 5:
			ep.State = fields[3]
			ep.EndpointType = fields[4]
		case len(fields) == 4:
			ep.State = fields[3]
		}
		endpoints = append(endpoints, ep)
	}
	if err := scanner.Err(); err != nil {
		return nil, fmt.Errorf("scan broker list output: %w", err)
	}
	if len(endpoints) == 0 {
		return nil, fmt.Errorf("no broker endpoints found")
	}
	return endpoints, nil
}

// KraftBrokerIDs parses the output of "kafka-cluster.sh list-endpoints" (or similar)
// and returns a slice of broker ID strings in the order they appear.
func KraftBrokerIDs(listOutput string) ([]string, error) {
	endpoints, err := ParseKraftEndpoints(listOutput)
	if err != nil {
		return nil, fmt.Errorf("no broker ids found: %w", err)
	}
	ids := make([]string, 0, len(endpoints))
	for _, ep := range endpoints {
		ids = append(ids, ep.ID)
	}
	return ids, nil
}

// KraftUnfencedBrokerIDs 从 list-endpoints [--include-fenced-brokers] 输出中只返回处于 unfenced 状态的 broker ID，
// 避免把已 fenced 的节点当作分区迁移目标。
func KraftUnfencedBrokerIDs(listOutput string) ([]string, error) {
	endpoints, err := ParseKraftEndpoints(listOutput)
	if err != nil {
		return nil, fmt.Errorf("no broker ids found: %w", err)
	}
	var ids []string
	for _, ep := range endpoints {
		if strings.EqualFold(ep.State, "fenced") {
			continue
		}
		if ep.EndpointType != "" && !strings.EqualFold(ep.EndpointType, "broker") {
			continue
		}
		ids = append(ids, ep.ID)
	}
	if len(ids) == 0 {
		return nil, fmt.Errorf("no unfenced broker ids found")
	}
	return ids, nil
}

// KraftBrokerIDByIP searches listOutput for a broker matching ip:
//   - prefers unfenced broker endpoints (returns error if multiple unfenced brokers share the same IP);
//   - falls back to fenced broker endpoints only when no unfenced broker matches (returns error if
//     multiple fenced brokers share the same IP and cannot be uniquely identified).
func KraftBrokerIDByIP(listOutput, ip string) (string, error) {
	endpoints, err := ParseKraftEndpoints(listOutput)
	if err != nil {
		return "", err
	}
	var unfencedIDs []string
	var fencedIDs []string
	seenUnfenced := make(map[string]bool)
	seenFenced := make(map[string]bool)
	for _, ep := range endpoints {
		if ep.Host != ip {
			continue
		}
		if ep.EndpointType != "" && !strings.EqualFold(ep.EndpointType, "broker") {
			continue
		}
		if strings.EqualFold(ep.State, "fenced") {
			if !seenFenced[ep.ID] {
				seenFenced[ep.ID] = true
				fencedIDs = append(fencedIDs, ep.ID)
			}
			continue
		}
		if !seenUnfenced[ep.ID] {
			seenUnfenced[ep.ID] = true
			unfencedIDs = append(unfencedIDs, ep.ID)
		}
	}
	if len(unfencedIDs) == 1 {
		return unfencedIDs[0], nil
	}
	if len(unfencedIDs) > 1 {
		return "", fmt.Errorf("multiple unfenced brokers found for ip %s (ids=%s)", ip, strings.Join(unfencedIDs, ","))
	}
	if len(fencedIDs) == 1 {
		return fencedIDs[0], nil
	}
	if len(fencedIDs) > 1 {
		return "", fmt.Errorf(
			"multiple fenced brokers found for ip %s (ids=%s), cannot uniquely identify broker",
			ip, strings.Join(fencedIDs, ","),
		)
	}
	return "", fmt.Errorf("ip %s not found in broker list", ip)
}

// KraftUnfencedBrokerIDByIP searches listOutput for an unfenced broker endpoint matching ip.
// If the IP only exists as fenced endpoint(s), it returns an explicit error instead of returning a fenced ID.
func KraftUnfencedBrokerIDByIP(listOutput, ip string) (string, error) {
	endpoints, err := ParseKraftEndpoints(listOutput)
	if err != nil {
		return "", err
	}
	var fencedIDs []string
	for _, ep := range endpoints {
		if ep.Host != ip {
			continue
		}
		if ep.EndpointType != "" && !strings.EqualFold(ep.EndpointType, "broker") {
			continue
		}
		if strings.EqualFold(ep.State, "fenced") {
			fencedIDs = append(fencedIDs, ep.ID)
			continue
		}
		return ep.ID, nil
	}
	if len(fencedIDs) > 0 {
		return "", fmt.Errorf("broker for ip %s is currently fenced (id=%s), cannot use as unfenced target",
			ip, strings.Join(fencedIDs, ","))
	}
	return "", fmt.Errorf("ip %s not found in unfenced broker list", ip)
}

// TopicPartitionAssignment 表示单个分区的当前副本分配与同步状态信息（从 kafka-topics.sh --describe 解析）。
type TopicPartitionAssignment struct {
	Topic     string
	Partition int
	Leader    int
	Replicas  []int
	ISR       []int
}

var (
	describeTopicRe    = regexp.MustCompile(`Topic:\s*(\S+)`)
	describePartRe     = regexp.MustCompile(`Partition:\s*(\d+)`)
	describeLeaderRe   = regexp.MustCompile(`Leader:\s*(-?\d+|none)`)
	describeReplicasRe = regexp.MustCompile(`Replicas:\s*([0-9,]+)`)
	describeISRRe      = regexp.MustCompile(`Isr:\s*([0-9,]*)`)
)

func parseDescribeLeaderAndISR(line string) (int, []int) {
	leader := -1
	if lm := describeLeaderRe.FindStringSubmatch(line); len(lm) >= 2 {
		if !strings.EqualFold(lm[1], "none") {
			if n, err := strconv.Atoi(lm[1]); err == nil {
				leader = n
			}
		}
	}
	var isr []int
	if im := describeISRRe.FindStringSubmatch(line); len(im) >= 2 && strings.TrimSpace(im[1]) != "" {
		for _, rawID := range strings.Split(im[1], ",") {
			idStr := strings.TrimSpace(rawID)
			if idStr == "" {
				continue
			}
			if n, err := strconv.Atoi(idStr); err == nil {
				isr = append(isr, n)
			}
		}
	}
	return leader, isr
}

// ParseResidualPartitionAssignments 从 kafka-topics.sh --describe 输出中解析出所有 Replicas 命中
// targetBrokerIDs 的单个分区，完整保留其原有副本列表、Leader 与 ISR，供可恢复性校验与定点补迁使用。
func ParseResidualPartitionAssignments(
	describeOutput string,
	targetBrokerIDs map[string]bool,
) []TopicPartitionAssignment {
	if len(targetBrokerIDs) == 0 {
		return nil
	}

	var matched []TopicPartitionAssignment
	for _, line := range strings.Split(describeOutput, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		pm := describePartRe.FindStringSubmatch(line)
		if len(pm) < 2 {
			continue
		}
		rm := describeReplicasRe.FindStringSubmatch(line)
		if len(rm) < 2 {
			continue
		}
		tm := describeTopicRe.FindStringSubmatch(line)
		if len(tm) < 2 {
			continue
		}
		partNum, err := strconv.Atoi(pm[1])
		if err != nil {
			continue
		}

		rawIDs := strings.Split(rm[1], ",")
		replicas := make([]int, 0, len(rawIDs))
		hit := false
		valid := true
		for _, rawID := range rawIDs {
			idStr := strings.TrimSpace(rawID)
			if idStr == "" {
				continue
			}
			idInt, convErr := strconv.Atoi(idStr)
			if convErr != nil {
				valid = false
				break
			}
			replicas = append(replicas, idInt)
			if targetBrokerIDs[idStr] {
				hit = true
			}
		}
		if valid && hit && len(replicas) > 0 {
			leader, isr := parseDescribeLeaderAndISR(line)
			matched = append(matched, TopicPartitionAssignment{
				Topic:     tm[1],
				Partition: partNum,
				Leader:    leader,
				Replicas:  replicas,
				ISR:       isr,
			})
		}
	}
	return matched
}

// GetResidualPartitionAssignments 执行 kafka-topics.sh --describe 并返回仍有副本落在 targetBrokerIDs 上的分区列表。
func GetResidualPartitionAssignments(
	endpoint string,
	targetBrokerIDs map[string]bool,
) ([]TopicPartitionAssignment, error) {
	if strings.TrimSpace(endpoint) == "" {
		return nil, fmt.Errorf("endpoint is empty")
	}
	if len(targetBrokerIDs) == 0 {
		return nil, nil
	}
	cmd := fmt.Sprintf("%s --describe %s", cst.DefaultTopicBin, endpoint)
	out, err := osutil.ExecShellCommandJ(false, cmd)
	if err != nil {
		return nil, err
	}
	return ParseResidualPartitionAssignments(out, targetBrokerIDs), nil
}

// ParseOrphanPartitionAssignments 从 kafka-topics.sh --describe 输出中找出任意分区 Replicas
// 引用了「不在 registeredBrokerIDs 中（已注销/孤儿）」的 broker ID 的分区，以及去重排序后的孤儿 broker ID 列表。
func ParseOrphanPartitionAssignments(
	describeOutput string,
	registeredBrokerIDs map[string]bool,
) ([]TopicPartitionAssignment, []string) {
	var matched []TopicPartitionAssignment
	orphanSet := make(map[string]bool)
	for _, line := range strings.Split(describeOutput, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		pm := describePartRe.FindStringSubmatch(line)
		if len(pm) < 2 {
			continue
		}
		rm := describeReplicasRe.FindStringSubmatch(line)
		if len(rm) < 2 {
			continue
		}
		tm := describeTopicRe.FindStringSubmatch(line)
		if len(tm) < 2 {
			continue
		}
		partNum, err := strconv.Atoi(pm[1])
		if err != nil {
			continue
		}

		rawIDs := strings.Split(rm[1], ",")
		replicas := make([]int, 0, len(rawIDs))
		hitOrphan := false
		valid := true
		for _, rawID := range rawIDs {
			idStr := strings.TrimSpace(rawID)
			if idStr == "" {
				continue
			}
			idInt, convErr := strconv.Atoi(idStr)
			if convErr != nil {
				valid = false
				break
			}
			replicas = append(replicas, idInt)
			if !registeredBrokerIDs[idStr] {
				hitOrphan = true
				orphanSet[idStr] = true
			}
		}
		if valid && hitOrphan && len(replicas) > 0 {
			leader, isr := parseDescribeLeaderAndISR(line)
			matched = append(matched, TopicPartitionAssignment{
				Topic:     tm[1],
				Partition: partNum,
				Leader:    leader,
				Replicas:  replicas,
				ISR:       isr,
			})
		}
	}

	orphanIDs := make([]string, 0, len(orphanSet))
	for id := range orphanSet {
		orphanIDs = append(orphanIDs, id)
	}
	sort.Strings(orphanIDs)
	return matched, orphanIDs
}

// GetOrphanPartitionAssignments 执行 kafka-topics.sh --describe 并检测是否存在引用未注册 broker ID 的孤儿分区。
func GetOrphanPartitionAssignments(
	endpoint string,
	registeredBrokerIDs map[string]bool,
) ([]TopicPartitionAssignment, []string, error) {
	if strings.TrimSpace(endpoint) == "" {
		return nil, nil, fmt.Errorf("endpoint is empty")
	}
	cmd := fmt.Sprintf("%s --describe %s", cst.DefaultTopicBin, endpoint)
	out, err := osutil.ExecShellCommandJ(false, cmd)
	if err != nil {
		return nil, nil, err
	}
	parts, ids := ParseOrphanPartitionAssignments(out, registeredBrokerIDs)
	return parts, ids, nil
}

// GetBrokerPartitionCounts 通过执行 kafka-topics.sh --describe --zookeeper <endpoint>
// 并直接解析其原始输出（不借助 sed/tr/uniq 等外部工具），
// 返回 map[brokerID]partitionCount（brokerID 为 string）。
// 依赖：存在可执行的 bin/kafka-topics.sh 并且 ExecShellCommandJ 可用。
func GetBrokerPartitionCounts(endpoint string) (map[string]int, error) {
	if strings.TrimSpace(endpoint) == "" {
		return nil, fmt.Errorf("endpoint is empty")
	}

	cmd := fmt.Sprintf("%s --describe %s", cst.DefaultTopicBin, endpoint)
	out, err := osutil.ExecShellCommandJ(false, cmd)
	if err != nil {
		return nil, err
	}

	// regexp 捕获 "Replicas: <数字,数字,...>"
	re := regexp.MustCompile(`Replicas:\s*([0-9,]+)`)
	counts := make(map[string]int)

	lines := strings.Split(out, "\n")
	for _, line := range lines {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		m := re.FindStringSubmatch(line)
		if len(m) < 2 {
			// 未匹配到 Replicas 字段，跳过
			continue
		}
		// 例如 "1002,1001"
		replicasCSV := m[1]
		ids := strings.Split(replicasCSV, ",")
		for _, id := range ids {
			id = strings.TrimSpace(id)
			if id == "" {
				continue
			}
			// 每出现一次代表该 broker 存储了该分区的一个副本
			counts[id]++
		}
	}

	return counts, nil
}
