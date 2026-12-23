package kafka

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/components"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/rollback"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/kafkautil"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/osutil"
	"dbm-services/common/go-pubpkg/logger"
)

const (
	defaultUnregisterMaxRetries    = 24
	defaultUnregisterRetryInterval = 5 * time.Second
	defaultVerifyMaxRetries        = 360 // 360 * 5s = 30min，防止不可收敛的迁移无限卡死
)

type unregisterOutcome int

const (
	unregisterSuccess unregisterOutcome = iota
	unregisterAlreadyRemoved
	unregisterRetryable
	unregisterFatal
)

// residualPartition 与 residualReassignmentPlan 用于构造最小粒度的定点补迁 JSON，
// 省略 log_dirs 字段（避免序列化出 "log_dirs":null），只迁移命中已注销 broker 的单个分区。
type residualPartition struct {
	Topic     string `json:"topic"`
	Partition int    `json:"partition"`
	Replicas  []int  `json:"replicas"`
}

type residualReassignmentPlan struct {
	Version    int                 `json:"version"`
	Partitions []residualPartition `json:"partitions"`
}

type topicResidualPlan struct {
	Topic string
	Plan  residualReassignmentPlan
}

type unregisterPersistedState struct {
	TargetIDs []string `json:"target_ids"`
}

// UnregisterBrokerComp 在存活的 KRaft broker 节点上完成下线节点的停机后闭环：
//  1. 调 kafka-cluster.sh list-endpoints --include-fenced-brokers 定位待注销 broker ID，并与本地持久化状态合并（支持重试恢复）；
//  2. 轮询等待仍在集群中的待注销节点全部进入 fenced 状态；
//  3. 先逐个执行 kafka-cluster.sh unregister 彻底清除 controller 注册记录（闭合 StripedReplicaPlacer 给 fenced 节点分配新副本的竞态窗口）；
//  4. 全部注销后扫描全集群分区副本，若仍有残留命中已注销 ID 的分区，仅针对受影响分区基于现有副本做定点替换补迁（不重排其他分区、不改变副本数）并复核 0 残留；
//  5. 确认 0 残留后清理本地状态文件，放行下游 CleanData。
type UnregisterBrokerComp struct {
	GeneralParam    *components.GeneralParam
	Params          *UnregisterBrokerParams
	RollBackContext rollback.RollBackObjects
	RootID          string

	execFn           func(cmd string) (stdout, stderr string, exitCode int)
	listEndpointsFn  func() ([]kafkautil.KraftEndpoint, error)
	getResidualsFn   func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error)
	getOrphansFn     func(endpoint string, registeredIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, []string, error)
	stateFilePath    string
	maxRetries       int
	verifyMaxRetries int
	retryInterval    time.Duration
}

// UnregisterBrokerParams 注销 KRaft broker 的入参（由存活节点统一执行）
type UnregisterBrokerParams struct {
	Host             string   `json:"host"`              // 执行节点（存活 broker IP）
	BootstrapServers string   `json:"bootstrap_servers"` // 可选；为空时从执行节点本机 server.properties 读取
	ExcludeBrokers   []string `json:"exclude_brokers"`   // 待注销的旧 broker IP 列表
	BrokerIDs        []string `json:"broker_ids"`        // 可选；显式指定待注销的 broker ID 列表
}

// Init 初始化
func (u *UnregisterBrokerComp) Init() error {
	logger.Info("UnregisterBrokerComp Init")
	return nil
}

// UnregisterBroker 执行 KRaft broker 的停机后注销、残留检查与定点补迁（非 KRaft 集群自动跳过）
func (u *UnregisterBrokerComp) UnregisterBroker() error {
	version, verErr := kafkautil.GetKafkaVersion(cst.DefaultTopicBin)
	if verErr != nil {
		logger.Warn("Failed to get Kafka version: %v, will detect KRaft via config file", verErr)
		version = "2.4.0"
	}
	logger.Info("Detected Kafka version: %s", version)

	if !isKRaftCluster(cst.KafkaConfigFile, version) {
		logger.Info("Cluster is not in KRaft mode (version=%s), skip broker unregister", version)
		return nil
	}

	bootstrapServers := strings.TrimSpace(u.Params.BootstrapServers)
	if bootstrapServers == "" {
		var err error
		bootstrapServers, err = kafkautil.GetBootstrapServers(cst.KafkaConfigFile)
		if err != nil {
			return fmt.Errorf("failed to get bootstrap servers: %w", err)
		}
	}

	hasClientProps, err := prepareClientProperties(
		cst.KafkaConfigFile, cst.KafkaJaasFilePath, cst.KafkaClientProperties,
	)
	if err != nil {
		return fmt.Errorf("failed to prepare client properties: %w", err)
	}

	return u.runUnregisterWorkflow(bootstrapServers, hasClientProps, cst.KafkaClientProperties)
}

func (u *UnregisterBrokerComp) runUnregisterWorkflow(
	bootstrapServers string,
	hasClientProps bool,
	clientPropsPath string,
) error {
	listFn := u.listEndpointsFn
	if listFn == nil {
		listFn = func() ([]kafkautil.KraftEndpoint, error) {
			out, listErr := listKraftEndpointsStrict(bootstrapServers, hasClientProps, clientPropsPath)
			if listErr != nil {
				return nil, fmt.Errorf("list-endpoints --include-fenced-brokers failed: %w; output: %s", listErr, out)
			}
			return kafkautil.ParseKraftEndpoints(out)
		}
	}

	statePath := u.stateFilePath
	if statePath == "" {
		statePath = unregisterStateFilePath(u.RootID, u.Params.ExcludeBrokers, u.Params.BrokerIDs)
	}
	topicsEndpoint := buildBootstrapEndpoint(bootstrapServers, hasClientProps, "--command-config", clientPropsPath)

	// Step A: 从 list-endpoints 匹配目标 ID，并与当前单据持久化保存的 ID 合并（防止注销完成后补迁失败重试时丢失已消失的 ID）
	persistedIDs, err := loadPersistedTargetIDs(statePath)
	if err != nil {
		return fmt.Errorf("failed to load persisted unregister state %s: %w", statePath, err)
	}
	endpoints, err := listFn()
	if err != nil {
		return err
	}
	unmatchedExcludeIPs := findUnmatchedExcludeIPs(endpoints, u.Params.ExcludeBrokers)

	combinedExplicitIDs := make([]string, 0, len(u.Params.BrokerIDs)+len(persistedIDs))
	combinedExplicitIDs = append(combinedExplicitIDs, u.Params.BrokerIDs...)
	combinedExplicitIDs = append(combinedExplicitIDs, persistedIDs...)

	targetIDs, err := matchTargetBrokerIDs(endpoints, u.Params.ExcludeBrokers, combinedExplicitIDs)
	if err != nil {
		return err
	}
	if len(targetIDs) == 0 {
		// 即使 list-endpoints 未查到 exclude_brokers 且无本地状态（例如临时状态丢失或更换执行节点后重试），
		// 也不能盲目放行 CleanData：必须全量扫描确认集群中不存在任何引用「未注册 broker ID」的孤儿分区副本。
		if err := u.verifyNoOrphanPartitions(endpoints, topicsEndpoint); err != nil {
			return err
		}
		logger.Info("None of exclude_brokers %v are registered and zero orphan partitions exist, already unregistered",
			u.Params.ExcludeBrokers)
		removePersistedState(statePath)
		return nil
	}
	if err := savePersistedTargetIDs(statePath, targetIDs); err != nil {
		return fmt.Errorf("failed to persist target broker IDs %v to %s: %w", targetIDs, statePath, err)
	}
	logger.Info("Matched KRaft broker IDs to unregister (persisted to %s): %v (exclude_brokers=%v, unmatched_ips=%v)",
		statePath, targetIDs, u.Params.ExcludeBrokers, unmatchedExcludeIPs)

	// Step B.1: 若存在上次重试已提交或外部触发的进行中迁移，先等待其完成再获取最新 broker 状态
	// （避免等待期间目标节点异常重启变 unfenced 或存活节点故障变 fenced 导致复用过期状态，也避免预检读到迁移中间态膨胀副本列表）。
	if err := u.waitForNoOngoingReassignments(topicsEndpoint); err != nil {
		return err
	}

	// Step B.2: 轮询等待仍在集群中的待注销节点全部进入 fenced 状态（紧贴预检和 unregister 前获取最新 endpoints）
	fencedEndpoints, err := u.waitForBrokersFenced(listFn, targetIDs)
	if err != nil {
		return err
	}

	// Step B.3: 预检是否存在不可恢复分区或存活节点数不足以维持原副本数，命中则在注销之前立即阻断并提示恢复旧节点。
	if err := u.precheckRecoverableBeforeUnregister(fencedEndpoints, targetIDs, topicsEndpoint); err != nil {
		return err
	}

	// Step C: 先逐个执行 kafka-cluster.sh unregister 彻底清除 controller 注册记录。
	// Kafka 4.1 中 fenced 节点仍可能被 StripedReplicaPlacer 分配新副本，而 unregisterBroker 不会自动迁走残留副本，
	// 因此必须先全部注销闭合竞态窗口，随后再统一扫描并定点补迁残留副本。
	for _, id := range targetIDs {
		cmd := buildUnregisterBrokerCmd(
			cst.KafkaClusterBin, bootstrapServers, id, hasClientProps, clientPropsPath,
		)
		logger.Info("Unregistering KRaft broker id=%s via [%s]", id, cmd)
		if err := u.unregisterWithRetry(cmd, id); err != nil {
			return err
		}
	}

	// Step C.5: 若窗口期内存在进行中迁移，先等待其完成，再轮询 list-endpoints --include-fenced-brokers
	// 确认所有目标 ID 均已彻底从 controller 注册表消失，并直接获取迁移完成后的最新 endpoints 供后续补迁与孤儿检查使用。
	if err := u.waitForNoOngoingReassignments(topicsEndpoint); err != nil {
		return err
	}
	latestEndpoints, err := u.waitForBrokersUnregistered(listFn, targetIDs)
	if err != nil {
		return err
	}
	logger.Info("Confirmed all target KRaft brokers disappeared from controller metadata: %v; checking post-unregister residual replicas", targetIDs)

	// Step D: 全部注销完成后检查并定点补迁任何残留副本，确认 0 残留
	if err := u.drainResidualPartitions(latestEndpoints, targetIDs, topicsEndpoint); err != nil {
		return err
	}

	// Step D.5: 批量下架场景下，若初始 list-endpoints 存在未匹配到的 exclude_brokers（例如前一次执行中部分节点
	// 已注销但本地状态文件丢失或切换了执行节点），必须再执行一次孤儿副本检查，防止已消失节点的残留副本被遗漏。
	if len(unmatchedExcludeIPs) > 0 {
		logger.Info("Detected unmatched exclude_brokers %v in initial list-endpoints; running orphan partition guard", unmatchedExcludeIPs)
		if err := u.verifyNoOrphanPartitions(latestEndpoints, topicsEndpoint); err != nil {
			return err
		}
	}

	// Step E: 全部注销且复核 0 残留后清理持久化状态，放行后续 CleanData
	removePersistedState(statePath)
	logger.Info("KRaft broker unregister and post-unregister verification completed successfully: %v", targetIDs)
	return nil
}

func (u *UnregisterBrokerComp) verifyNoOrphanPartitions(
	endpoints []kafkautil.KraftEndpoint,
	topicsEndpoint string,
) error {
	registeredIDSet := make(map[string]bool, len(endpoints))
	for _, ep := range endpoints {
		registeredIDSet[ep.ID] = true
	}
	getOrphansFn := u.getOrphansFn
	if getOrphansFn == nil {
		getOrphansFn = kafkautil.GetOrphanPartitionAssignments
	}
	orphans, orphanIDs, err := getOrphansFn(topicsEndpoint, registeredIDSet)
	if err != nil {
		return fmt.Errorf("failed to verify orphan partitions when target broker IDs are absent: %w", err)
	}
	if len(orphans) > 0 {
		return fmt.Errorf(
			"exclude_brokers %v not found in list-endpoints and no persisted state available, "+
				"but %d partition(s) still reference unregistered broker ID(s) %v (e.g. %s-%d); "+
				"refusing to proceed to CleanData (pass broker_ids explicitly or drain residual partitions first)",
			u.Params.ExcludeBrokers, len(orphans), orphanIDs, orphans[0].Topic, orphans[0].Partition,
		)
	}
	return nil
}

func unregisterStateFilePath(rootID string, excludeBrokers, explicitBrokerIDs []string) string {
	return unregisterStateFilePathInDir(defaultUnregisterStateDir(), rootID, excludeBrokers, explicitBrokerIDs)
}

func defaultUnregisterStateDir() string {
	kafkaDir := filepath.Join(cst.DefaultKafkaEnv, "kafka")
	if info, err := os.Stat(kafkaDir); err == nil && info.IsDir() {
		return kafkaDir
	}
	return os.TempDir()
}

func sanitizeStateToken(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	var sb strings.Builder
	for _, r := range raw {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '_' || r == '-' {
			sb.WriteRune(r)
		}
	}
	return sb.String()
}

func unregisterStateFilePathInDir(dir, rootID string, excludeBrokers, explicitBrokerIDs []string) string {
	normIPs := make([]string, 0, len(excludeBrokers))
	for _, ip := range excludeBrokers {
		if s := strings.TrimSpace(ip); s != "" {
			normIPs = append(normIPs, s)
		}
	}
	sort.Strings(normIPs)

	normIDs := make([]string, 0, len(explicitBrokerIDs))
	for _, id := range explicitBrokerIDs {
		if s := strings.TrimSpace(id); s != "" {
			normIDs = append(normIDs, s)
		}
	}
	sort.Strings(normIDs)

	safeRoot := sanitizeStateToken(rootID)
	key := safeRoot + "|" + strings.Join(normIPs, ",") + "|" + strings.Join(normIDs, ",")
	sum := sha256.Sum256([]byte(key))
	if safeRoot != "" {
		return filepath.Join(dir, fmt.Sprintf(".dbactuator_unregister_%s_%s.json", safeRoot, hex.EncodeToString(sum[:8])))
	}
	return filepath.Join(dir, fmt.Sprintf(".dbactuator_unregister_%s.json", hex.EncodeToString(sum[:8])))
}

func loadPersistedTargetIDs(statePath string) ([]string, error) {
	raw, err := os.ReadFile(statePath)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var st unregisterPersistedState
	if err := json.Unmarshal(raw, &st); err != nil {
		return nil, fmt.Errorf("corrupted state file %s: %w", statePath, err)
	}
	return st.TargetIDs, nil
}

func savePersistedTargetIDs(statePath string, targetIDs []string) error {
	data, err := json.Marshal(unregisterPersistedState{TargetIDs: targetIDs})
	if err != nil {
		return err
	}
	return writeAtomically(statePath, data)
}

func removePersistedState(statePath string) {
	if statePath == "" {
		return
	}
	if err := os.Remove(statePath); err != nil && !os.IsNotExist(err) {
		logger.Warn("failed to remove unregister state file %s: %v", statePath, err)
	}
}

// matchTargetBrokerIDs 从 list-endpoints 结果中匹配 excludeBrokers 对应的 broker ID，并合并显式/持久化传入的 brokerIDs。
func matchTargetBrokerIDs(
	endpoints []kafkautil.KraftEndpoint,
	excludeBrokers, explicitBrokerIDs []string,
) ([]string, error) {
	excludeSet := make(map[string]bool, len(excludeBrokers))
	for _, ip := range excludeBrokers {
		if trimmed := strings.TrimSpace(ip); trimmed != "" {
			excludeSet[trimmed] = true
		}
	}

	seen := make(map[string]bool)
	var targetIDs []string
	for _, ep := range endpoints {
		if excludeSet[ep.Host] && !seen[ep.ID] {
			id, err := validateNodeID(ep.ID)
			if err != nil {
				return nil, err
			}
			seen[id] = true
			targetIDs = append(targetIDs, id)
		}
	}
	for _, rawID := range explicitBrokerIDs {
		trimmed := strings.TrimSpace(rawID)
		if trimmed == "" {
			continue
		}
		id, err := validateNodeID(trimmed)
		if err != nil {
			return nil, err
		}
		if !seen[id] {
			seen[id] = true
			targetIDs = append(targetIDs, id)
		}
	}
	sort.Strings(targetIDs)
	return targetIDs, nil
}

// waitForBrokersFenced 轮询 list-endpoints --include-fenced-brokers，直到 targetIDs 中所有仍存在的节点
// 的 STATE 均为 fenced（已消失的节点视为已注销）。
func (u *UnregisterBrokerComp) waitForBrokersFenced(
	listFn func() ([]kafkautil.KraftEndpoint, error),
	targetIDs []string,
) ([]kafkautil.KraftEndpoint, error) {
	maxRetries := u.maxRetries
	if maxRetries <= 0 {
		maxRetries = defaultUnregisterMaxRetries
	}
	retryInterval := u.retryInterval
	if retryInterval <= 0 {
		retryInterval = defaultUnregisterRetryInterval
	}

	var lastEndpoints []kafkautil.KraftEndpoint
	for attempt := 1; attempt <= maxRetries; attempt++ {
		endpoints, err := listFn()
		if err != nil {
			logger.Warn("list-endpoints attempt %d/%d failed: %v", attempt, maxRetries, err)
			if attempt < maxRetries {
				time.Sleep(retryInterval)
			}
			continue
		}
		lastEndpoints = endpoints
		unfenced := findUnfencedTargets(endpoints, targetIDs)
		if len(unfenced) == 0 {
			logger.Info("All target brokers %v are fenced (or already unregistered) on attempt %d/%d",
				targetIDs, attempt, maxRetries)
			return endpoints, nil
		}
		logger.Info("Waiting for target brokers to become fenced (still unfenced: %v, attempt %d/%d)...",
			unfenced, attempt, maxRetries)
		if attempt < maxRetries {
			time.Sleep(retryInterval)
		}
	}

	stillUnfenced := findUnfencedTargets(lastEndpoints, targetIDs)
	return lastEndpoints, fmt.Errorf(
		"target brokers %v did not become fenced after %d attempts (ensure broker processes are stopped)",
		stillUnfenced, maxRetries,
	)
}

func findUnmatchedExcludeIPs(endpoints []kafkautil.KraftEndpoint, excludeBrokers []string) []string {
	endpointHosts := make(map[string]bool, len(endpoints))
	for _, ep := range endpoints {
		endpointHosts[ep.Host] = true
	}
	seen := make(map[string]bool)
	var unmatched []string
	for _, ip := range excludeBrokers {
		trimmed := strings.TrimSpace(ip)
		if trimmed == "" || seen[trimmed] {
			continue
		}
		seen[trimmed] = true
		if !endpointHosts[trimmed] {
			unmatched = append(unmatched, trimmed)
		}
	}
	sort.Strings(unmatched)
	return unmatched
}

// isPartitionRecoverable 判断一个命中 targetIDSet 的残留分区是否具备可用的存活同步数据源：
// 按 Kafka 4.1 PartitionReassignmentReplicas 语义，迁移完成要求目标副本全部进入 ISR，
// 因此分区必须至少拥有一个「既在 Replicas、又不在 targetIDSet、当前处于存活 unfenced 状态且在 ISR 中」的副本。
func isPartitionRecoverable(
	p kafkautil.TopicPartitionAssignment,
	targetIDSet map[int]bool,
	survivingIDSet map[int]bool,
) bool {
	isrSet := make(map[int]bool, len(p.ISR))
	for _, id := range p.ISR {
		isrSet[id] = true
	}
	for _, r := range p.Replicas {
		if targetIDSet[r] {
			continue
		}
		if survivingIDSet[r] && isrSet[r] {
			return true
		}
	}
	return false
}

func checkResidualsRecoverable(
	residuals []kafkautil.TopicPartitionAssignment,
	targetIDSet map[int]bool,
	survivingBrokers []kafkautil.KraftEndpoint,
) error {
	if len(residuals) == 0 {
		return nil
	}
	survivingIDSet := make(map[int]bool, len(survivingBrokers))
	survivingIDs := make([]int, 0, len(survivingBrokers))
	for _, ep := range survivingBrokers {
		if id, err := strconv.Atoi(strings.TrimSpace(ep.ID)); err == nil && !survivingIDSet[id] {
			survivingIDSet[id] = true
			survivingIDs = append(survivingIDs, id)
		}
	}
	sort.Ints(survivingIDs)

	var badISR []string
	var insufficientBrokers []string
	for _, p := range residuals {
		if !isPartitionRecoverable(p, targetIDSet, survivingIDSet) {
			badISR = append(badISR, fmt.Sprintf("%s-%d(replicas=%v,leader=%d,isr=%v)",
				p.Topic, p.Partition, p.Replicas, p.Leader, p.ISR))
		}
		if len(survivingIDSet) < len(p.Replicas) {
			insufficientBrokers = append(insufficientBrokers, fmt.Sprintf("%s-%d(rf=%d,surviving=%d)",
				p.Topic, p.Partition, len(p.Replicas), len(survivingIDSet)))
		}
	}
	if len(badISR) > 0 {
		return fmt.Errorf(
			"found %d unrecoverable partition(s) with no live in-sync replica outside target brokers: %s; "+
				"refusing to proceed (recover stopped broker process to restore data before decommissioning)",
			len(badISR), strings.Join(badISR, ", "),
		)
	}
	if len(insufficientBrokers) > 0 {
		return fmt.Errorf(
			"insufficient surviving unfenced brokers %v to preserve replication factor for %d partition(s): %s; "+
				"refusing to proceed",
			survivingIDs, len(insufficientBrokers), strings.Join(insufficientBrokers, ", "),
		)
	}
	return nil
}

// hasOngoingReassignments 解析 kafka-reassign-partitions.sh --list 的输出，判断集群是否存在正在进行中的分区迁移。
func hasOngoingReassignments(output string) bool {
	inHeader := false
	for _, raw := range strings.Split(output, "\n") {
		line := strings.TrimSpace(raw)
		if line == "" {
			continue
		}
		lower := strings.ToLower(line)
		if strings.Contains(lower, "no partition reassignments found") {
			return false
		}
		if strings.Contains(lower, "current partition reassignments:") {
			inHeader = true
			continue
		}
		// Kafka 4.0/4.1 ReassignPartitionsCommand --list 实际输出格式：
		//   <topic>-<partition>: replicas: 4,7,5. adding: 7. removing: 5.
		if strings.Contains(lower, "replicas:") && (strings.Contains(lower, "adding:") || strings.Contains(lower, "removing:")) {
			return true
		}
		if strings.Contains(lower, "replicas=") && (strings.Contains(lower, "adding=") || strings.Contains(lower, "removing=")) {
			return true
		}
		if inHeader && strings.Contains(line, ":") {
			return true
		}
	}
	return false
}

// waitForNoOngoingReassignments 通过 kafka-reassign-partitions.sh --list 识别集群中是否已有进行中的迁移
// （例如上次补迁已 --execute 提交但 --verify 失败/超时后的重试场景）；若有则等待其完成再重新扫描残留分区，
// 避免在迁移中间态读取膨胀后的副本列表或重复 --execute 被已有迁移拒绝。
func (u *UnregisterBrokerComp) waitForNoOngoingReassignments(endpoint string) error {
	execFn := u.execFn
	if execFn == nil {
		execFn = func(c string) (string, string, int) {
			return osutil.ExecShellCommandBd(false, c)
		}
	}
	verifyMaxRetries := u.verifyMaxRetries
	if verifyMaxRetries <= 0 {
		verifyMaxRetries = defaultVerifyMaxRetries
	}
	retryInterval := u.retryInterval
	if retryInterval <= 0 {
		retryInterval = defaultUnregisterRetryInterval
	}

	listCmd := fmt.Sprintf("%s --list %s", cst.DefaultReassignPartitionsBin, endpoint)
	var lastOut string
	for attempt := 1; attempt <= verifyMaxRetries; attempt++ {
		out, errOut, exitCode := execFn(listCmd)
		if exitCode != 0 {
			return fmt.Errorf("failed to list ongoing partition reassignments (exit=%d): %s %s", exitCode, errOut, out)
		}
		combined := strings.TrimSpace(out)
		lastOut = combined
		if !hasOngoingReassignments(combined) {
			if attempt > 1 {
				logger.Info("All ongoing partition reassignments completed (attempt %d/%d)", attempt, verifyMaxRetries)
			}
			return nil
		}
		logger.Info("Detected ongoing partition reassignments (attempt %d/%d), waiting %s for completion before rescanning...",
			attempt, verifyMaxRetries, retryInterval)
		if attempt < verifyMaxRetries {
			time.Sleep(retryInterval)
		}
	}
	return fmt.Errorf(
		"ongoing partition reassignments did not complete after %d attempts (last output: %s)",
		verifyMaxRetries, lastOut,
	)
}

func (u *UnregisterBrokerComp) precheckRecoverableBeforeUnregister(
	endpoints []kafkautil.KraftEndpoint,
	targetIDs []string,
	topicsEndpoint string,
) error {
	targetIDSet := make(map[string]bool, len(targetIDs))
	targetIDIntSet := make(map[int]bool, len(targetIDs))
	for _, id := range targetIDs {
		targetIDSet[id] = true
		n, err := strconv.Atoi(id)
		if err != nil {
			return fmt.Errorf("invalid target broker ID %q: %w", id, err)
		}
		targetIDIntSet[n] = true
	}

	getResidualsFn := u.getResidualsFn
	if getResidualsFn == nil {
		getResidualsFn = kafkautil.GetResidualPartitionAssignments
	}
	residuals, err := getResidualsFn(topicsEndpoint, targetIDSet)
	if err != nil {
		return fmt.Errorf("failed to pre-check residual partitions before unregister: %w", err)
	}
	if len(residuals) == 0 {
		return nil
	}
	survivingBrokers := selectSurvivingUnfencedBrokers(endpoints, targetIDSet)
	return checkResidualsRecoverable(residuals, targetIDIntSet, survivingBrokers)
}

// waitForBrokersUnregistered 轮询 list-endpoints --include-fenced-brokers，确认 targetIDs 中所有 broker ID
// 均已从 controller 注册表中彻底消失；超时仍有残留则报错阻断 CleanData。
func (u *UnregisterBrokerComp) waitForBrokersUnregistered(
	listFn func() ([]kafkautil.KraftEndpoint, error),
	targetIDs []string,
) ([]kafkautil.KraftEndpoint, error) {
	maxRetries := u.maxRetries
	if maxRetries <= 0 {
		maxRetries = defaultUnregisterMaxRetries
	}
	retryInterval := u.retryInterval
	if retryInterval <= 0 {
		retryInterval = defaultUnregisterRetryInterval
	}

	targetSet := make(map[string]bool, len(targetIDs))
	for _, id := range targetIDs {
		targetSet[id] = true
	}

	var lastStillRegistered []string
	var lastEndpoints []kafkautil.KraftEndpoint
	for attempt := 1; attempt <= maxRetries; attempt++ {
		endpoints, err := listFn()
		if err != nil {
			logger.Warn("waitForBrokersUnregistered list-endpoints attempt %d/%d failed: %v", attempt, maxRetries, err)
			if attempt < maxRetries {
				time.Sleep(retryInterval)
			}
			continue
		}
		lastEndpoints = endpoints
		var stillPresent []string
		for _, ep := range endpoints {
			if targetSet[ep.ID] {
				stillPresent = append(stillPresent, fmt.Sprintf("%s(%s)", ep.ID, ep.State))
			}
		}
		if len(stillPresent) == 0 {
			return endpoints, nil
		}
		lastStillRegistered = stillPresent
		logger.Warn("Target brokers still present in list-endpoints after unregister (attempt %d/%d): %v",
			attempt, maxRetries, stillPresent)
		if attempt < maxRetries {
			time.Sleep(retryInterval)
		}
	}

	return lastEndpoints, fmt.Errorf(
		"target brokers %v are still registered in controller metadata after %d verification attempts",
		lastStillRegistered, maxRetries,
	)
}

func findUnfencedTargets(endpoints []kafkautil.KraftEndpoint, targetIDs []string) []string {
	stateByID := make(map[string]string, len(endpoints))
	for _, ep := range endpoints {
		stateByID[ep.ID] = ep.State
	}
	var unfenced []string
	for _, id := range targetIDs {
		state, exists := stateByID[id]
		if !exists {
			continue
		}
		if !strings.EqualFold(state, "fenced") {
			unfenced = append(unfenced, id)
		}
	}
	return unfenced
}

func selectSurvivingUnfencedBrokerIDs(endpoints []kafkautil.KraftEndpoint, targetIDSet map[string]bool) []string {
	eps := selectSurvivingUnfencedBrokers(endpoints, targetIDSet)
	ids := make([]string, 0, len(eps))
	for _, ep := range eps {
		ids = append(ids, ep.ID)
	}
	return ids
}

func selectSurvivingUnfencedBrokers(
	endpoints []kafkautil.KraftEndpoint,
	targetIDSet map[string]bool,
) []kafkautil.KraftEndpoint {
	var res []kafkautil.KraftEndpoint
	for _, ep := range endpoints {
		if targetIDSet[ep.ID] {
			continue
		}
		if strings.EqualFold(ep.State, "fenced") {
			continue
		}
		if ep.EndpointType != "" && !strings.EqualFold(ep.EndpointType, "broker") {
			continue
		}
		res = append(res, ep)
	}
	return res
}

type survivingBrokerCandidate struct {
	ID   int
	Rack string
}

// buildResidualReassignmentPlansByTopic 基于各受影响分区当前的副本分配构造最小补迁计划：
//   - 仅包含 Replicas 命中 targetIDSet 的单个分区，未命中分区完全不触碰；
//   - 保留原分区中所有非 target 副本及顺序，仅将命中的 target 槽位替换为未在该分区出现的存活 unfenced broker；
//   - 优先选择当前分区尚未覆盖的机架（Rack），同级按全局分配次数最少 + ID 升序均衡；无 Rack 信息时平滑降级；
//   - 严格保持每个分区原有副本数，若存活 unfenced broker 数不足则直接报错，绝不静默降副本数。
func buildResidualReassignmentPlansByTopic(
	residuals []kafkautil.TopicPartitionAssignment,
	targetIDSet map[int]bool,
	survivingBrokers []kafkautil.KraftEndpoint,
) ([]topicResidualPlan, error) {
	if len(residuals) == 0 {
		return nil, nil
	}
	candidates := make([]survivingBrokerCandidate, 0, len(survivingBrokers))
	rackByID := make(map[int]string, len(survivingBrokers))
	seenSurv := make(map[int]bool, len(survivingBrokers))
	for _, ep := range survivingBrokers {
		id, err := strconv.Atoi(strings.TrimSpace(ep.ID))
		if err != nil {
			return nil, fmt.Errorf("invalid surviving broker ID %q: %w", ep.ID, err)
		}
		if targetIDSet[id] || seenSurv[id] {
			continue
		}
		seenSurv[id] = true
		rack := strings.TrimSpace(ep.Rack)
		rackByID[id] = rack
		candidates = append(candidates, survivingBrokerCandidate{ID: id, Rack: rack})
	}
	sort.Slice(candidates, func(i, j int) bool { return candidates[i].ID < candidates[j].ID })

	survivingIDsForErr := make([]int, len(candidates))
	for i, c := range candidates {
		survivingIDsForErr[i] = c.ID
	}

	// 记录本次补迁中各存活节点被选中的次数，按最少使用优先实现均衡
	assignedCount := make(map[int]int, len(candidates))
	byTopic := make(map[string][]residualPartition)
	var topicOrder []string

	for _, p := range residuals {
		if len(candidates) < len(p.Replicas) {
			return nil, fmt.Errorf(
				"topic %s partition %d requires %d replicas, but only %d surviving unfenced brokers %v are available",
				p.Topic, p.Partition, len(p.Replicas), len(candidates), survivingIDsForErr,
			)
		}

		existingKeep := make(map[int]bool, len(p.Replicas))
		usedRacks := make(map[string]bool, len(p.Replicas))
		for _, r := range p.Replicas {
			if !targetIDSet[r] {
				existingKeep[r] = true
				if rk := rackByID[r]; rk != "" {
					usedRacks[rk] = true
				}
			}
		}

		newReplicas := make([]int, len(p.Replicas))
		usedInPartition := make(map[int]bool, len(p.Replicas))
		for idx, r := range p.Replicas {
			if !targetIDSet[r] {
				newReplicas[idx] = r
				usedInPartition[r] = true
				continue
			}
			// 先挑「未出现在该分区且属于该分区尚未覆盖的机架」中分配次数最少的节点；
			// 若所有新机架已覆盖或集群未配置 Rack，则降级到任意未出现在该分区的存活节点。
			pickedIdx := -1
			for i, cand := range candidates {
				if existingKeep[cand.ID] || usedInPartition[cand.ID] {
					continue
				}
				if cand.Rack == "" || usedRacks[cand.Rack] {
					continue
				}
				if pickedIdx == -1 || assignedCount[cand.ID] < assignedCount[candidates[pickedIdx].ID] {
					pickedIdx = i
				}
			}
			if pickedIdx == -1 {
				for i, cand := range candidates {
					if existingKeep[cand.ID] || usedInPartition[cand.ID] {
						continue
					}
					if pickedIdx == -1 || assignedCount[cand.ID] < assignedCount[candidates[pickedIdx].ID] {
						pickedIdx = i
					}
				}
			}
			if pickedIdx == -1 {
				return nil, fmt.Errorf(
					"topic %s partition %d: unable to pick replacement broker from surviving unfenced %v (current replicas=%v)",
					p.Topic, p.Partition, survivingIDsForErr, p.Replicas,
				)
			}
			picked := candidates[pickedIdx]
			newReplicas[idx] = picked.ID
			usedInPartition[picked.ID] = true
			assignedCount[picked.ID]++
			if picked.Rack != "" {
				usedRacks[picked.Rack] = true
			}
		}

		if _, exists := byTopic[p.Topic]; !exists {
			topicOrder = append(topicOrder, p.Topic)
		}
		byTopic[p.Topic] = append(byTopic[p.Topic], residualPartition{
			Topic:     p.Topic,
			Partition: p.Partition,
			Replicas:  newReplicas,
		})
	}

	plans := make([]topicResidualPlan, 0, len(topicOrder))
	for _, topic := range topicOrder {
		plans = append(plans, topicResidualPlan{
			Topic: topic,
			Plan: residualReassignmentPlan{
				Version:    1,
				Partitions: byTopic[topic],
			},
		})
	}
	return plans, nil
}

// drainResidualPartitions 在全部目标 broker 注销完成后扫描全集群分区副本，若窗口期内有新建 topic 或新扩分区
// 的副本落到了已注销的 targetIDs 上，则仅针对受影响分区定点替换补迁到存活 unfenced broker 并复核 0 残留。
func (u *UnregisterBrokerComp) drainResidualPartitions(
	endpoints []kafkautil.KraftEndpoint,
	targetIDs []string,
	topicsEndpoint string,
) error {
	targetIDSet := make(map[string]bool, len(targetIDs))
	targetIDIntSet := make(map[int]bool, len(targetIDs))
	for _, id := range targetIDs {
		targetIDSet[id] = true
		n, err := strconv.Atoi(id)
		if err != nil {
			return fmt.Errorf("invalid target broker ID %q: %w", id, err)
		}
		targetIDIntSet[n] = true
	}

	getResidualsFn := u.getResidualsFn
	if getResidualsFn == nil {
		getResidualsFn = kafkautil.GetResidualPartitionAssignments
	}

	residuals, err := getResidualsFn(topicsEndpoint, targetIDSet)
	if err != nil {
		return fmt.Errorf("failed to check residual partitions after unregister: %w", err)
	}
	if len(residuals) == 0 {
		logger.Info("Post-unregister check passed: no residual partitions found on target brokers %v", targetIDs)
		return nil
	}

	survivingBrokers := selectSurvivingUnfencedBrokers(endpoints, targetIDSet)
	if len(survivingBrokers) == 0 {
		return fmt.Errorf("no surviving unfenced brokers available to drain %d residual partition(s)", len(residuals))
	}
	if err := checkResidualsRecoverable(residuals, targetIDIntSet, survivingBrokers); err != nil {
		return err
	}

	plans, err := buildResidualReassignmentPlansByTopic(residuals, targetIDIntSet, survivingBrokers)
	if err != nil {
		return fmt.Errorf("failed to build residual reassignment plan: %w", err)
	}

	logger.Warn(
		"Detected %d residual partition(s) across %d topic(s) referencing unregistered brokers %v; starting targeted partition reassignment to surviving unfenced brokers",
		len(residuals), len(plans), targetIDs,
	)

	workDir, err := os.MkdirTemp("", "kafka-unregister-drain-*")
	if err != nil {
		return fmt.Errorf("create temp dir for residual reassignment: %w", err)
	}
	defer func() {
		_ = os.RemoveAll(workDir)
	}()

	for i, tp := range plans {
		logger.Info("[%d/%d] Reassigning %d residual partition(s) of topic %s off brokers %v",
			i+1, len(plans), len(tp.Plan.Partitions), tp.Topic, targetIDs)
		if err := u.executeTargetedPlan(workDir, tp.Topic, tp.Plan, topicsEndpoint); err != nil {
			return fmt.Errorf("residual reassignment failed for topic %s: %w", tp.Topic, err)
		}
	}

	// 补迁完成后再次复核，确认已注销 broker 上已彻底无副本残留
	remaining, err := getResidualsFn(topicsEndpoint, targetIDSet)
	if err != nil {
		return fmt.Errorf("failed to re-verify residual partitions after reassignment: %w", err)
	}
	if len(remaining) > 0 {
		return fmt.Errorf("unregistered brokers %v still referenced by %d partition(s) after residual reassignment (e.g. %s-%d)",
			targetIDs, len(remaining), remaining[0].Topic, remaining[0].Partition)
	}

	logger.Info("Residual reassignment completed and verified: unregistered brokers %v hold zero partitions", targetIDs)
	return nil
}

// executeTargetedPlan 执行注销后的单分区定点补迁。
// 注意：此处刻意不传 --throttle，因为 Kafka 4.x 的 ReassignPartitionsCommand 会在提交迁移前向
// 源+目标所有 broker 下发 broker 级限速配置，而源 broker 此时已注销，AdminClient 会直接超时导致计划无法提交；
// 相应地，--verify 附加 --preserve-throttles 以避免误清集群上可能存在的其他限速配置。
func (u *UnregisterBrokerComp) executeTargetedPlan(
	workDir, topic string,
	plan residualReassignmentPlan,
	endpoint string,
) error {
	execFn := u.execFn
	if execFn == nil {
		execFn = func(c string) (string, string, int) {
			return osutil.ExecShellCommandBd(false, c)
		}
	}
	retryInterval := u.retryInterval
	if retryInterval <= 0 {
		retryInterval = defaultUnregisterRetryInterval
	}

	planBytes, err := json.MarshalIndent(plan, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal residual reassignment plan: %w", err)
	}
	safeName := strings.NewReplacer("/", "_", "\\", "_", " ", "_").Replace(topic)
	planFile := filepath.Join(workDir, fmt.Sprintf("reassign-%s.json", safeName))
	if err := os.WriteFile(planFile, planBytes, 0644); err != nil {
		return fmt.Errorf("write reassignment plan file: %w", err)
	}

	execCmd := fmt.Sprintf("%s --execute --reassignment-json-file %s %s",
		cst.DefaultReassignPartitionsBin, shellSingleQuote(planFile), endpoint)
	logger.Info("Executing targeted residual reassignment for topic %s (without --throttle): [%s]", topic, execCmd)
	if out, errOut, exitCode := execFn(execCmd); exitCode != 0 {
		return fmt.Errorf("execute plan failed (exit=%d): %s %s", exitCode, errOut, out)
	}

	verifyMaxRetries := u.verifyMaxRetries
	if verifyMaxRetries <= 0 {
		verifyMaxRetries = defaultVerifyMaxRetries
	}
	verifyCmd := fmt.Sprintf("%s --verify --preserve-throttles --reassignment-json-file %s %s",
		cst.DefaultReassignPartitionsBin, shellSingleQuote(planFile), endpoint)
	var lastVerifyOut string
	for attempt := 1; attempt <= verifyMaxRetries; attempt++ {
		out, errOut, exitCode := execFn(verifyCmd)
		if exitCode != 0 {
			return fmt.Errorf("verify plan failed (exit=%d): %s %s", exitCode, errOut, out)
		}
		lastVerifyOut = strings.TrimSpace(out)
		if !strings.Contains(out, "is still in progress") {
			logger.Info("Targeted residual reassignment for topic %s completed (attempt %d/%d)",
				topic, attempt, verifyMaxRetries)
			return nil
		}
		logger.Info("Targeted residual reassignment for topic %s still in progress (attempt %d/%d), waiting %s...",
			topic, attempt, verifyMaxRetries, retryInterval)
		if attempt < verifyMaxRetries {
			time.Sleep(retryInterval)
		}
	}
	return fmt.Errorf(
		"targeted residual reassignment for topic %s timed out after %d verify attempts (last output: %s)",
		topic, verifyMaxRetries, lastVerifyOut,
	)
}

func (u *UnregisterBrokerComp) unregisterWithRetry(cmd, brokerID string) error {
	execFn := u.execFn
	if execFn == nil {
		execFn = func(c string) (string, string, int) {
			return osutil.ExecShellCommandBd(false, c)
		}
	}
	maxRetries := u.maxRetries
	if maxRetries <= 0 {
		maxRetries = defaultUnregisterMaxRetries
	}
	retryInterval := u.retryInterval
	if retryInterval <= 0 {
		retryInterval = defaultUnregisterRetryInterval
	}

	var lastOutput string
	var lastExitCode int
	for attempt := 1; attempt <= maxRetries; attempt++ {
		stdout, stderr, exitCode := execFn(cmd)
		combined := strings.TrimSpace(strings.TrimSpace(stdout) + "\n" + strings.TrimSpace(stderr))
		lastOutput = combined
		lastExitCode = exitCode

		switch classifyUnregisterResult(exitCode, combined) {
		case unregisterSuccess:
			logger.Info("Successfully unregistered broker id=%s (attempt %d/%d): %s",
				brokerID, attempt, maxRetries, combined)
			return nil
		case unregisterAlreadyRemoved:
			logger.Info("Broker id=%s is already unregistered (attempt %d/%d): %s",
				brokerID, attempt, maxRetries, combined)
			return nil
		case unregisterFatal:
			return fmt.Errorf("unregister broker id=%s failed with non-retryable error (exit=%d): %s",
				brokerID, exitCode, combined)
		case unregisterRetryable:
			logger.Warn("Unregister broker id=%s attempt %d/%d failed (exit=%d): %s; retrying in %s",
				brokerID, attempt, maxRetries, exitCode, combined, retryInterval)
			if attempt < maxRetries {
				time.Sleep(retryInterval)
			}
		}
	}

	return fmt.Errorf("unregister broker id=%s failed after %d attempts (last exit=%d): %s",
		brokerID, maxRetries, lastExitCode, lastOutput)
}

func validateNodeID(raw string) (string, error) {
	trimmed := strings.TrimSpace(raw)
	n, err := strconv.Atoi(trimmed)
	if err != nil || n < 0 {
		return "", fmt.Errorf("invalid broker node.id: %q (must be a non-negative integer)", raw)
	}
	return strconv.Itoa(n), nil
}

// buildUnregisterBrokerCmd 构造 kafka-cluster.sh unregister 命令。
// 注意子命令 unregister 必须在 --bootstrap-server 之前。
func buildUnregisterBrokerCmd(
	clusterBin, bootstrapServers, brokerID string,
	hasClientProps bool, clientPropsPath string,
) string {
	var parts []string
	parts = append(parts, clusterBin, "unregister", "--bootstrap-server", shellSingleQuote(bootstrapServers), "--id", brokerID)
	if hasClientProps {
		parts = append(parts, "--config", shellSingleQuote(clientPropsPath))
	}
	return strings.Join(parts, " ")
}

// classifyUnregisterResult 根据退出码和输出将 kafka-cluster.sh unregister 结果分类：
// - exitCode==0 且未打印不支持提示 -> 成功（Kafka 4.1 ClusterTool 在集群不支持 unregister API 时可能返回 exitCode==0）
// - 已不存在/未注册 -> 幂等视为成功
// - 鉴权/参数/不支持错误 -> 快速失败不重试
// - not fenced 等其他错误 -> 等待重试
func classifyUnregisterResult(exitCode int, output string) unregisterOutcome {
	lower := strings.ToLower(output)
	if exitCode == 0 {
		if strings.Contains(lower, "does not support") || strings.Contains(lower, "unsupported") {
			return unregisterFatal
		}
		return unregisterSuccess
	}

	alreadyRemovedPatterns := []string{
		"not registered",
		"no broker with id",
		"brokeridnotregistered",
		"does not exist",
	}
	for _, pat := range alreadyRemovedPatterns {
		if strings.Contains(lower, pat) {
			return unregisterAlreadyRemoved
		}
	}

	fatalPatterns := []string{
		"saslauthenticationexception",
		"authentication failed",
		"authorizationexception",
		"clusterauthorizationexception",
		"unrecognizedoptionexception",
		"is not a recognized option",
		"unrecognized arguments",
		"missing required argument",
	}
	for _, pat := range fatalPatterns {
		if strings.Contains(lower, pat) {
			return unregisterFatal
		}
	}

	return unregisterRetryable
}
