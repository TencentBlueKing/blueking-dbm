package atommongodb

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"

	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"

	"github.com/pkg/errors"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"go.mongodb.org/mongo-driver/mongo/readconcern"
	"go.mongodb.org/mongo-driver/mongo/readpref"
)

const (
	mongoshakeOpStart         = "start"
	mongoshakeOpStartWait     = "start_wait"      // 启动后同一 Job 内追平（可 hold），避免 Start 结束后窗口里进程被收掉
	mongoshakeOpStartWaitStop = "start_wait_stop" // 启动+追平(+可选 hold)+切停在同一 Job 内完成，失败重试可从 durable ckpt 续跑
	mongoshakeOpWait          = "wait"
	mongoshakeOpWaitStop      = "wait_stop"
	mongoshakeOpStop          = "stop"
	mongoshakeBinName         = "collector.linux"
	cutTargetDelaySec         = int64(3153600000) // 100 years: hold the first new batch until ExitPoint is installed.
	cutLeadSeconds            = uint32(60)
	defaultMaxAutoRestarts    = 3
)

var (
	mongoshakeWorkDirRe          = regexp.MustCompile(`^/data/mongo-dts/mongodts[A-Za-z0-9]{1,12}$`)
	autoRestartBackoff           = 2 * time.Second
	errCollectorExitedDuringHold = errors.New("collector exited during manual confirm hold")
)

// mongoshakeCollectorParam 在执行机上启动、等待追平、追平后停止或停止 MongoShake collector。
// 不在流程脚本里用 python/shell 拉起进程。
type mongoshakeCollectorParam struct {
	Op              string `json:"op"`
	WorkDir         string `json:"workDir"`
	PkgPath         string `json:"pkgPath"`
	Conf            string `json:"conf"`
	ConfFile        string `json:"confFile"`
	FullHTTPPort    int    `json:"fullHttpPort"`
	IncrHTTPPort    int    `json:"incrHttpPort"`
	LagSeconds      int    `json:"lagSeconds"`
	StableRounds    int    `json:"stableRounds"`
	PollSeconds     int    `json:"pollSeconds"`
	DeadlineSeconds int    `json:"deadlineSeconds"`
	RemoveConf      bool   `json:"removeConf"`
	// HoldConfirmFile：追平后继续跑并阻塞，直到该文件出现（手动确认模式用）。
	HoldConfirmFile string `json:"holdConfirmFile"`
	// MaxAutoRestarts：进程异常退出且目标库已有 durable checkpoint 时允许自动续跑的最大次数。
	// start_wait / start_wait_stop 未设置（0）时默认 3；负值表示禁用。
	MaxAutoRestarts int `json:"maxAutoRestarts"`
}

type mongoshakeCollectorJob struct {
	BaseJob
	param *mongoshakeCollectorParam
}

// NewMongoShakeCollectorJob 实例化
func NewMongoShakeCollectorJob() jobruntime.JobRunner {
	return &mongoshakeCollectorJob{}
}

func (s *mongoshakeCollectorJob) Name() string {
	return "mongoshake_collector"
}

func (s *mongoshakeCollectorJob) Param() string {
	raw, _ := json.MarshalIndent(mongoshakeCollectorParam{}, "", "\t")
	return string(raw)
}

func (s *mongoshakeCollectorJob) Init(runtime *jobruntime.JobGenericRuntime) error {
	s.runtime = runtime
	if err := json.Unmarshal([]byte(s.runtime.PayloadDecoded), &s.param); err != nil {
		return errors.Wrap(err, "payload json.Unmarshal failed")
	}
	if err := validateMongoShakeWorkDir(s.param.WorkDir); err != nil {
		return err
	}
	switch s.param.Op {
	case mongoshakeOpStart,
		mongoshakeOpStartWait,
		mongoshakeOpStartWaitStop,
		mongoshakeOpWait,
		mongoshakeOpWaitStop,
		mongoshakeOpStop:
	default:
		return errors.Errorf("op must be start, start_wait, start_wait_stop, wait, wait_stop or stop, got %s", s.param.Op)
	}
	if s.param.LagSeconds <= 0 {
		s.param.LagSeconds = 15
	}
	if s.param.StableRounds <= 0 {
		s.param.StableRounds = 3
	}
	if s.param.PollSeconds <= 0 {
		s.param.PollSeconds = 10
	}
	if s.param.DeadlineSeconds <= 0 {
		s.param.DeadlineSeconds = 82800
	}
	return nil
}

func (s *mongoshakeCollectorJob) Run() error {
	switch s.param.Op {
	case mongoshakeOpStart:
		return s.start()
	case mongoshakeOpStartWait:
		if err := s.start(); err != nil {
			return err
		}
		return s.waitCaughtUp(false)
	case mongoshakeOpStartWaitStop:
		if err := s.start(); err != nil {
			return err
		}
		return s.waitCaughtUp(true)
	case mongoshakeOpWait:
		return s.waitCaughtUp(false)
	case mongoshakeOpWaitStop:
		return s.waitCaughtUp(true)
	case mongoshakeOpStop:
		return s.stop()
	default:
		return errors.Errorf("unknown op %s", s.param.Op)
	}
}

func validateMongoShakeWorkDir(workDir string) error {
	if !mongoshakeWorkDirRe.MatchString(workDir) {
		return errors.Errorf("workDir %s is not under /data/mongo-dts/mongodts*", workDir)
	}
	return nil
}

// listeningSocketInodes 返回正在监听 port 的 socket inode 集合（读 /proc/net/tcp*）。
func listeningSocketInodes(port int) map[string]bool {
	inodes := map[string]bool{}
	for _, path := range []string{"/proc/net/tcp", "/proc/net/tcp6"} {
		raw, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		for _, line := range strings.Split(string(raw), "\n") {
			fields := strings.Fields(line)
			if len(fields) < 10 || fields[3] != "0A" { // 0A = LISTEN
				continue
			}
			local := fields[1]
			idx := strings.LastIndex(local, ":")
			if idx < 0 {
				continue
			}
			got, err := strconv.ParseInt(local[idx+1:], 16, 32)
			if err != nil || int(got) != port {
				continue
			}
			inodes[fields[9]] = true
		}
	}
	return inodes
}

func pidSocketInodes(pid int) map[string]bool {
	inodes := map[string]bool{}
	entries, err := os.ReadDir(fmt.Sprintf("/proc/%d/fd", pid))
	if err != nil {
		return inodes
	}
	for _, entry := range entries {
		target, err := os.Readlink(fmt.Sprintf("/proc/%d/fd/%s", pid, entry.Name()))
		if err != nil {
			continue
		}
		if strings.HasPrefix(target, "socket:[") && strings.HasSuffix(target, "]") {
			inodes[target[len("socket:["):len(target)-1]] = true
		}
	}
	return inodes
}

// portOwnedByPid 判断 port 是否已被监听、且监听者是否为 pid。
// HTTP 端口只按 crc32 推算（mongoshake_conf.collector_http_ports），可能与别的 collector
// 或进程撞车；撞车时读写别人的 /repl、ExitPoint 会停错进程，必须先验身份再信任 HTTP。
func portOwnedByPid(port, pid int) (listening bool, owned bool) {
	listeners := listeningSocketInodes(port)
	if len(listeners) == 0 {
		return false, false
	}
	ownedInodes := pidSocketInodes(pid)
	for inode := range listeners {
		if ownedInodes[inode] {
			return true, true
		}
	}
	return true, false
}

func (s *mongoshakeCollectorJob) checkHTTPPortsFree() error {
	for _, port := range []int{s.param.FullHTTPPort, s.param.IncrHTTPPort} {
		if port <= 0 {
			continue
		}
		if listening, _ := portOwnedByPid(port, os.Getpid()); listening {
			return errors.Errorf(
				"mongoshake http port %d already in use by another process; refuse to start (port collision)", port,
			)
		}
	}
	return nil
}

// verifyCollectorHTTPPort 端口已被监听却不属于本 collector 时，拒绝再信任其 HTTP 接口。
// 尚未监听（启动/全量阶段未就绪）时不报错，沿用原有轮询等待。
func verifyCollectorHTTPPort(port, pid int) error {
	if port <= 0 {
		return nil
	}
	if listening, owned := portOwnedByPid(port, pid); listening && !owned {
		return errors.Errorf(
			"mongoshake http port %d is listened by another process, not collector pid=%d; refuse to trust it",
			port, pid,
		)
	}
	return nil
}

func (s *mongoshakeCollectorJob) start() error {
	work := s.param.WorkDir
	if alive, pid := collectorPidAlive(work); alive {
		if s.param.Op == mongoshakeOpStartWait || s.param.Op == mongoshakeOpStartWaitStop {
			s.logInfo("collector already running pid=%d, resuming wait workDir=%s", pid, work)
			return nil
		}
		return errors.Errorf("collector already running pid=%d", pid)
	}
	if err := s.checkHTTPPortsFree(); err != nil {
		return err
	}
	confText, err := s.confText()
	if err != nil {
		return err
	}
	pkg := filepath.Clean(s.param.PkgPath)
	if filepath.Base(pkg) != "mongo-dts.tar.gz" || !filepath.IsAbs(pkg) || strings.Contains(s.param.PkgPath, "..") {
		return errors.Errorf("pkgPath must be an absolute mongo-dts.tar.gz")
	}
	if _, err = os.Stat(pkg); err != nil {
		return errors.Wrap(err, "pkgPath")
	}
	unpack := filepath.Join(work, "pkg")
	if err = os.RemoveAll(unpack); err != nil {
		return errors.Wrap(err, "remove unpack dir")
	}
	if err = os.MkdirAll(filepath.Join(work, "logs"), 0755); err != nil {
		return errors.Wrap(err, "mkdir logs")
	}
	if err = os.MkdirAll(unpack, 0755); err != nil {
		return errors.Wrap(err, "mkdir unpack")
	}
	if err = untarGz(pkg, unpack); err != nil {
		return err
	}
	bin, err := findCollectorBin(unpack)
	if err != nil {
		return err
	}
	if err = os.Chmod(bin, 0755); err != nil {
		return errors.Wrap(err, "chmod collector")
	}
	confPath := filepath.Join(work, "collector.conf")
	if err = os.WriteFile(confPath, []byte(confText), 0600); err != nil {
		return errors.Wrap(err, "write collector.conf")
	}
	// 源端在增量起点之后一直没有写入时，wait_stop 以这个位点为起点检查源端是否有变更。
	// 重试拉起时保留首次记录的起点，避免跳过崩溃与重试窗口内的源端写入。
	if _, err := readStartTsMap(work); err != nil {
		startTs, err := sourceOpTimes(confText)
		if err != nil {
			return errors.Wrap(err, "get source operationTimes")
		}
		if err = writeStartTsMap(work, startTs); err != nil {
			return errors.Wrap(err, "write start timestamps")
		}
	}
	// Job 脚本结束后会清理进程组/cgroup。Go Setsid 仍留在 Job cgroup 里，
	// 延迟回收会把 collector 一起杀掉，手动确认窗口里就会变成「自动退出」。
	// 用 bash setsid 拉起，并把 pid 挪到各 cgroup 根，脱离 Job 生命周期。
	pid, err := s.launchCollector(work, bin, confPath)
	if err != nil {
		return err
	}
	s.logInfo("collector started pid=%d workDir=%s", pid, work)
	return nil
}

func (s *mongoshakeCollectorJob) launchCollector(work, bin, confPath string) (int, error) {
	stdoutPath := filepath.Join(work, "collector.stdout")
	pidPath := filepath.Join(work, "collector.pid")
	_ = os.Remove(stdoutPath)
	script := fmt.Sprintf(
		"setsid %s -conf=%s >>%s 2>&1 </dev/null & echo $! >%s",
		shellSingleQuote(bin),
		shellSingleQuote(confPath),
		shellSingleQuote(stdoutPath),
		shellSingleQuote(pidPath),
	)
	cmd := exec.Command("/bin/bash", "-c", script)
	cmd.Dir = work
	if out, err := cmd.CombinedOutput(); err != nil {
		return 0, errors.Wrapf(err, "start collector: %s", tailOf(string(out), 500))
	}
	time.Sleep(time.Second)
	alive, pid := collectorPidAlive(work)
	if !alive {
		tail, _ := os.ReadFile(stdoutPath)
		return 0, errors.Errorf("collector exited immediately: %s", tailOf(string(tail), 500))
	}
	escapeJobCgroup(pid)
	return pid, nil
}

func (s *mongoshakeCollectorJob) maxAutoRestarts() int {
	if s.param.MaxAutoRestarts > 0 {
		return s.param.MaxAutoRestarts
	}
	if s.param.MaxAutoRestarts < 0 {
		return 0
	}
	if s.param.Op == mongoshakeOpStartWait || s.param.Op == mongoshakeOpStartWaitStop {
		return defaultMaxAutoRestarts
	}
	return 0
}

func hasAllDurableCheckpoints(sources []shakeSource, durableCkpts map[string]primitive.Timestamp) bool {
	if len(sources) == 0 {
		return false
	}
	for _, source := range sources {
		ts, ok := lookupDurableCheckpoint(sources, durableCkpts, source.Replset)
		if !ok || ts.T == 0 {
			return false
		}
	}
	return true
}

func formatDurableCheckpoints(sources []shakeSource, durableCkpts map[string]primitive.Timestamp) string {
	parts := make([]string, 0, len(sources))
	for _, source := range sources {
		ts, _ := lookupDurableCheckpoint(sources, durableCkpts, source.Replset)
		parts = append(parts, fmt.Sprintf("%s=%d.%d", source.Replset, ts.T, ts.I))
	}
	return strings.Join(parts, " ")
}

// tryAutoResumeFromDurable 在 collector 被意外杀掉且目标库已落盘全部源的 durable checkpoint 时，
// 原地拉起 collector，让 MongoShake 自动加载目标库 durable checkpoint 跳过全量并续跑增量。
func (s *mongoshakeCollectorJob) tryAutoResumeFromDurable(
	stage string,
	deadPID int,
	sources []shakeSource,
	ckptConf shakeCheckpointConf,
	restarts *int,
	maxRestarts int,
) (int, bool, error) {
	if maxRestarts <= 0 || *restarts >= maxRestarts {
		return 0, false, nil
	}
	durableCkpts, err := durableCheckpoints(ckptConf)
	if err != nil {
		s.logInfo("collector pid=%d exited during %s; read durable checkpoint failed (%v), skip auto-resume",
			deadPID, stage, err)
		return 0, false, nil
	}
	if !hasAllDurableCheckpoints(sources, durableCkpts) {
		s.logInfo("collector pid=%d exited during %s; durable checkpoint incomplete (%s), skip auto-resume",
			deadPID, stage, formatDurableCheckpoints(sources, durableCkpts))
		return 0, false, nil
	}
	work := s.param.WorkDir
	confPath := filepath.Join(work, "collector.conf")
	if _, err = os.Stat(confPath); err != nil {
		return 0, false, errors.Wrap(err, "auto-resume missing collector.conf")
	}
	bin, err := findCollectorBin(filepath.Join(work, "pkg"))
	if err != nil {
		return 0, false, errors.Wrap(err, "auto-resume find collector.linux")
	}
	*restarts++
	if autoRestartBackoff > 0 {
		time.Sleep(autoRestartBackoff)
	}
	newPID, err := s.launchCollector(work, bin, confPath)
	if err != nil {
		return 0, false, errors.Wrapf(
			err, "auto-restart collector from durable checkpoint failed (attempt %d/%d)", *restarts, maxRestarts,
		)
	}
	s.logInfo(
		"collector pid=%d exited during %s; durable checkpoint verified (%s); auto-restarted pid=%d (attempt %d/%d)",
		deadPID, stage, formatDurableCheckpoints(sources, durableCkpts), newPID, *restarts, maxRestarts,
	)
	return newPID, true, nil
}

func shellSingleQuote(s string) string {
	return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'"
}

// escapeJobCgroup 尽量把进程挪到各 cgroup 层级的根，避免随 Job 回收被杀掉。
func escapeJobCgroup(pid int) {
	if pid <= 0 {
		return
	}
	body := []byte(strconv.Itoa(pid))
	for _, path := range []string{
		"/sys/fs/cgroup/cgroup.procs",
		"/sys/fs/cgroup/systemd/cgroup.procs",
		"/sys/fs/cgroup/memory/cgroup.procs",
		"/sys/fs/cgroup/cpu/cgroup.procs",
		"/sys/fs/cgroup/cpu,cpuacct/cgroup.procs",
		"/sys/fs/cgroup/pids/cgroup.procs",
	} {
		_ = os.WriteFile(path, body, 0)
	}
	raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/cgroup", pid))
	if err != nil {
		return
	}
	for _, line := range strings.Split(string(raw), "\n") {
		parts := strings.SplitN(line, ":", 3)
		if len(parts) != 3 || parts[2] == "" || parts[2] == "/" {
			continue
		}
		for _, ctrl := range strings.Split(parts[1], ",") {
			ctrl = strings.TrimPrefix(ctrl, "name=")
			if ctrl == "" {
				continue
			}
			_ = os.WriteFile(fmt.Sprintf("/sys/fs/cgroup/%s/cgroup.procs", ctrl), body, 0)
		}
	}
}

func (s *mongoshakeCollectorJob) logInfo(format string, args ...interface{}) {
	if s.runtime == nil || s.runtime.Logger == nil {
		return
	}
	s.runtime.Logger.Info(format, args...)
}

func (s *mongoshakeCollectorJob) confText() (string, error) {
	if strings.TrimSpace(s.param.Conf) != "" {
		return s.param.Conf, nil
	}
	if s.param.ConfFile == "" {
		return "", errors.New("conf or confFile is required")
	}
	clean := filepath.Clean(s.param.ConfFile)
	prefix := s.param.WorkDir + string(os.PathSeparator)
	if clean != filepath.Join(s.param.WorkDir, "collector.conf") && !strings.HasPrefix(clean, prefix) {
		return "", errors.New("confFile must be inside workDir")
	}
	raw, err := os.ReadFile(clean)
	if err != nil {
		return "", errors.Wrap(err, "read confFile")
	}
	if strings.TrimSpace(string(raw)) == "" {
		return "", errors.New("confFile is empty")
	}
	return string(raw), nil
}

// waitCaughtUp 轮询到追平。stopWhenCaught 为假时保持 collector 运行，供人工确认后再停。
// 追平判定以目标库 mongoshake.ckpt_* 中已落盘的 durable checkpoint 为准，不把内存 /repl lsn_ack 当作已追平。
func (s *mongoshakeCollectorJob) waitCaughtUp(stopWhenCaught bool) error {
	if s.param.FullHTTPPort <= 0 || s.param.IncrHTTPPort <= 0 {
		return errors.New("fullHttpPort and incrHttpPort are required")
	}
	confirmPath, err := s.holdConfirmPath()
	if err != nil {
		return err
	}
	// 不得删除已存在的 HoldConfirmFile：每个 DTS 流程独占 workDir，
	// 并行分支提前确认或节点失败重试时确认文件已落盘，删掉会导致 hold 永久卡死。
	raw, err := os.ReadFile(filepath.Join(s.param.WorkDir, "collector.conf"))
	if err != nil {
		return errors.Wrap(err, "read collector.conf")
	}
	confText := string(raw)
	sources, err := resolveShakeSources(confText)
	if err != nil {
		return err
	}
	ckptConf, err := parseShakeCheckpointConf(confText)
	if err != nil {
		return err
	}
	deadline := time.Now().Add(time.Duration(s.param.DeadlineSeconds) * time.Second)
	client := &http.Client{Timeout: 5 * time.Second}
	stable := 0
	seenFull := false
	restarts := 0
	maxRestarts := s.maxAutoRestarts()
	var lastProgress time.Time
	waitStart := time.Now()
	const startupGrace = 5 * time.Second
	for time.Now().Before(deadline) {
		alive, pid := collectorPidAlive(s.param.WorkDir)
		if !alive {
			_, resumed, resumeErr := s.tryAutoResumeFromDurable(
				"catch-up", pid, sources, ckptConf, &restarts, maxRestarts,
			)
			if resumeErr != nil {
				return resumeErr
			}
			if resumed {
				stable = 0
				seenFull = false
				waitStart = time.Now()
				lastProgress = time.Time{}
				continue
			}
			if restarts > 0 {
				return errors.Errorf("collector exited before catch-up after %d auto-restarts", restarts)
			}
			return errors.New("collector exited before catch-up")
		}
		// 端口身份校验：监听者不是本 collector 时，/repl、ExitPoint 都可能是别人的，必须停。
		for _, port := range []int{s.param.FullHTTPPort, s.param.IncrHTTPPort} {
			if err := verifyCollectorHTTPPort(port, pid); err != nil {
				return err
			}
		}
		now := time.Now()
		logNow := shouldLogProgress(lastProgress, now)
		var repls []shakeRepl
		if !seenFull {
			var progresses []shakeProgress
			var progressErr error
			seenFull, progresses, repls, progressErr = probeFullStage(client, s.param.FullHTTPPort, s.param.IncrHTTPPort)
			if len(repls) > 0 {
				s.logInfo("mongoshake progress stage=full skipped_or_done, incr /repl ready")
			} else if seenFull {
				if logNow {
					s.logFullProgress(progresses, nil)
				}
			} else {
				if progressErr != nil && now.Sub(waitStart) < startupGrace {
					time.Sleep(time.Second)
					continue
				}
				if logNow {
					s.logFullProgress(progresses, progressErr)
					lastProgress = now
				}
				time.Sleep(time.Duration(s.param.PollSeconds) * time.Second)
				continue
			}
		}
		var err error
		if len(repls) == 0 {
			repls, err = readReplLags(client, s.param.IncrHTTPPort)
		}
		if err != nil {
			stable = 0
			if logNow {
				s.logInfo("mongoshake progress stage=incr full=100%% repl_not_ready err=%s", err.Error())
				lastProgress = now
			}
			time.Sleep(time.Duration(s.param.PollSeconds) * time.Second)
			continue
		}
		caught, detail, checkErr := s.sourcesCaughtUp(sources, ckptConf, repls)
		if checkErr != nil {
			caught = false
		}
		if caught {
			stable++
		} else {
			stable = 0
		}
		if logNow {
			if checkErr != nil {
				s.logInfo("mongoshake progress stage=incr source_check_failed err=%s", checkErr.Error())
			}
			s.logInfo("mongoshake progress stage=incr full=100%% %s stable=%d/%d", detail, stable, s.param.StableRounds)
			lastProgress = now
		}
		if stable >= s.param.StableRounds {
			if confirmPath != "" {
				s.logInfo("mongoshake caught up, holding for manual confirm pid=%d", pid)
				if err := s.holdUntilConfirm(pid, deadline); err != nil {
					if errors.Is(err, errCollectorExitedDuringHold) {
						_, resumed, resumeErr := s.tryAutoResumeFromDurable(
							"manual_hold", pid, sources, ckptConf, &restarts, maxRestarts,
						)
						if resumeErr != nil {
							return resumeErr
						}
						if resumed {
							stable = 0
							seenFull = false
							waitStart = time.Now()
							lastProgress = time.Time{}
							continue
						}
					}
					return err
				}
			}
			if !stopWhenCaught {
				s.logInfo("mongoshake caught up, collector kept running pid=%d", pid)
				return nil
			}
			if err := s.cutAndStop(pid, sources, ckptConf, client, deadline); err != nil {
				if !pidRunning(pid) && !collectorExitedAtCut(s.param.WorkDir) {
					_, resumed, resumeErr := s.tryAutoResumeFromDurable(
						"cut_and_stop", pid, sources, ckptConf, &restarts, maxRestarts,
					)
					if resumeErr != nil {
						return resumeErr
					}
					if resumed {
						stable = 0
						seenFull = false
						waitStart = time.Now()
						lastProgress = time.Time{}
						continue
					}
				}
				return err
			}
			return nil
		}
		time.Sleep(time.Duration(s.param.PollSeconds) * time.Second)
	}
	return errors.New("catch-up timeout")
}

func (s *mongoshakeCollectorJob) holdConfirmPath() (string, error) {
	confirm := strings.TrimSpace(s.param.HoldConfirmFile)
	if confirm == "" {
		return "", nil
	}
	clean := filepath.Clean(confirm)
	if clean != confirm || !strings.HasPrefix(clean, s.param.WorkDir+string(os.PathSeparator)) {
		return "", errors.Errorf("holdConfirmFile must be inside workDir")
	}
	return clean, nil
}

// holdUntilConfirm 手动确认模式：追平后继续同步，直到确认文件出现才返回。
// 空 HoldConfirmFile 时立刻返回，兼容只等追平的调用方。
func (s *mongoshakeCollectorJob) holdUntilConfirm(pid int, deadline time.Time) error {
	clean, err := s.holdConfirmPath()
	if err != nil {
		return err
	}
	if clean == "" {
		return nil
	}
	s.logInfo("mongoshake holding for manual confirm file=%s pid=%d", clean, pid)
	for time.Now().Before(deadline) {
		if !pidRunning(pid) {
			return errCollectorExitedDuringHold
		}
		if _, err := os.Stat(clean); err == nil {
			s.logInfo("mongoshake manual confirm received, releasing hold pid=%d", pid)
			return nil
		}
		time.Sleep(time.Duration(s.param.PollSeconds) * time.Second)
	}
	return errors.New("manual confirm hold timeout")
}

func (s *mongoshakeCollectorJob) logFullProgress(progresses []shakeProgress, err error) {
	if err != nil {
		s.logInfo("mongoshake progress stage=full unavailable err=%s", err.Error())
		return
	}
	for _, prog := range progresses {
		s.logInfo(
			"mongoshake progress stage=full progress=%s finished=%d total=%d processing=%d waiting=%d",
			prog.Progress, prog.FinishedCollection, prog.TotalCollection, prog.ProcessingCollection, prog.WaitCollection,
		)
	}
}

// shouldLogProgress 进入等待后立刻打一次，之后每分钟一次。轮询间隔仍用于判断追平。
func shouldLogProgress(last, now time.Time) bool {
	return last.IsZero() || now.Sub(last) >= time.Minute
}

// cutAndStop first gates target writes, then installs one future whole-second ExitPoint.
// The packaged MongoShake's Shutdown sentinel deadlocks; do not use it.
func (s *mongoshakeCollectorJob) cutAndStop(
	pid int,
	sources []shakeSource,
	ckptConf shakeCheckpointConf,
	client *http.Client,
	deadline time.Time,
) (retErr error) {
	if err := postSentinelOptions(client, s.param.IncrHTTPPort, map[string]interface{}{
		"TargetDelay": cutTargetDelaySec,
	}); err != nil {
		return errors.Wrap(err, "gate mongoshake target writes")
	}
	gateActive := true
	cutInstalled := false
	defer func() {
		if retErr != nil && cutInstalled && pidRunning(pid) {
			_ = s.signalStop(pid)
			retErr = errors.Wrap(retErr, "collector stopped after armed cut failed")
			return
		}
		if gateActive && pidRunning(pid) {
			rollbackErr := postSentinelOptions(
				client,
				s.param.IncrHTTPPort,
				map[string]interface{}{"TargetDelay": int64(0)},
			)
			if rollbackErr != nil {
				_ = s.signalStop(pid)
				if retErr == nil {
					retErr = errors.Wrap(rollbackErr, "restore TargetDelay; collector stopped")
				} else {
					retErr = errors.Wrapf(retErr, "restore TargetDelay failed (%v); collector stopped", rollbackErr)
				}
			}
		}
	}()
	stable := 0
	for time.Now().Before(deadline) {
		if !pidRunning(pid) {
			return errors.New("collector exited while gating target writes")
		}
		workers, err := readWorkers(client, s.param.IncrHTTPPort)
		if err == nil && workersDrained(workers) {
			stable++
		} else {
			stable = 0
		}
		if stable >= 2 {
			break
		}
		time.Sleep(time.Duration(s.param.PollSeconds) * time.Second)
	}
	if stable < 2 {
		return errors.New("timeout waiting mongoshake workers to drain")
	}

	var maxSourceSecond uint32
	for _, source := range sources {
		ts, err := newestOplogTimestamp(source)
		if err != nil {
			return errors.Wrapf(err, "read newest oplog for %s", source.Replset)
		}
		if ts.T > maxSourceSecond {
			maxSourceSecond = ts.T
		}
	}
	if maxSourceSecond > ^uint32(0)-cutLeadSeconds {
		return errors.New("source oplog timestamp overflow")
	}
	// TargetDelay is already holding new batches. Keep the cut far enough in the
	// future that a batch entering the gate while ExitPoint is posted cannot cross it.
	cutTs := primitive.Timestamp{T: maxSourceSecond + cutLeadSeconds}
	packedCut := int64(cutTs.T) << 32
	if err := postSentinelOptions(client, s.param.IncrHTTPPort, map[string]interface{}{
		"ExitPoint": packedCut,
	}); err != nil {
		return errors.Wrap(err, "set mongoshake ExitPoint")
	}
	cutInstalled = true
	s.logInfo("mongoshake cut installed timestamp=%d,0 packed=%d", cutTs.T, packedCut)
	if err := waitSourcesPastCut(sources, cutTs, deadline, time.Duration(s.param.PollSeconds)*time.Second); err != nil {
		return err
	}
	if err := postSentinelOptions(client, s.param.IncrHTTPPort, map[string]interface{}{
		"TargetDelay": int64(0),
	}); err != nil {
		return errors.Wrap(err, "release mongoshake target delay")
	}
	gateActive = false

	var lastCutLog time.Time
	for time.Now().Before(deadline) {
		if !pidRunning(pid) {
			if !collectorExitedAtCut(s.param.WorkDir) {
				return errors.New("collector exited before confirming ExitPoint")
			}
			durableCkpts, err := durableCheckpoints(ckptConf)
			if err != nil {
				return errors.Wrap(err, "read target durable checkpoints after cut exit")
			}
			applied, summary, err := durableCutApplied(sources, durableCkpts, cutTs)
			if err != nil {
				return err
			}
			if !applied {
				return errors.Errorf("collector exited at cut before durable checkpoint covered cut=%d,0 (%s)", cutTs.T, summary)
			}
			s.removeConf()
			s.logInfo("mongoshake exited at cut timestamp=%d,0 durable=(%s)", cutTs.T, summary)
			return nil
		}
		workers, workerErr := readWorkers(client, s.param.IncrHTTPPort)
		repls, replErr := readReplLags(client, s.param.IncrHTTPPort)
		durableCkpts, ckptErr := durableCheckpoints(ckptConf)
		now := time.Now()
		logNow := shouldLogProgress(lastCutLog, now)
		if workerErr == nil && replErr == nil && ckptErr == nil && workersDrained(workers) {
			applied, summary, err := cutApplied(sources, repls, durableCkpts, cutTs)
			if err != nil {
				return err
			}
			if applied {
				s.logInfo(
					"mongoshake cut applied and durable checkpoint verified through cut=%d,0 (%s); stopping collector pid=%d",
					cutTs.T, summary, pid,
				)
				return s.signalStop(pid)
			}
			if logNow {
				s.logInfo("mongoshake waiting durable checkpoint for cut=%d,0 (%s)", cutTs.T, summary)
				lastCutLog = now
			}
		} else if logNow {
			s.logInfo(
				"mongoshake waiting cut=%d,0 workers_err=%v repl_err=%v ckpt_err=%v",
				cutTs.T, workerErr, replErr, ckptErr,
			)
			lastCutLog = now
		}
		time.Sleep(time.Duration(s.param.PollSeconds) * time.Second)
	}
	return errors.New("timeout waiting mongoshake ExitPoint")
}

func postSentinelOptions(client *http.Client, port int, values map[string]interface{}) error {
	raw, err := json.Marshal(values)
	if err != nil {
		return err
	}
	url := fmt.Sprintf("http://127.0.0.1:%d/sentinel/options", port)
	req, err := http.NewRequest(http.MethodPost, url, bytes.NewReader(raw))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return errors.Errorf("POST %s status %d", url, resp.StatusCode)
	}
	var result map[string]string
	if err = json.NewDecoder(resp.Body).Decode(&result); err != nil {
		return err
	}
	if result["sentinel"] != "success" {
		return errors.Errorf("POST %s failed: %s", url, result["sentinel"])
	}
	return nil
}

func newestOplogTimestamp(source shakeSource) (primitive.Timestamp, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	client, err := connectShakeSourcePrimary(ctx, source)
	if err != nil {
		return primitive.Timestamp{}, err
	}
	defer client.Disconnect(context.Background())
	var row struct {
		TS primitive.Timestamp `bson:"ts"`
	}
	err = client.Database("local").Collection("oplog.rs").FindOne(
		ctx,
		bson.D{},
		options.FindOne().SetSort(bson.D{{Key: "$natural", Value: -1}}).SetProjection(bson.D{{Key: "ts", Value: 1}}),
	).Decode(&row)
	if err != nil {
		return primitive.Timestamp{}, err
	}
	if row.TS.T == 0 {
		return primitive.Timestamp{}, errors.New("newest oplog timestamp is empty")
	}
	return row.TS, nil
}

func waitSourcesPastCut(sources []shakeSource, cutTs primitive.Timestamp, deadline time.Time, poll time.Duration) error {
	for time.Now().Before(deadline) {
		allPast := true
		for _, source := range sources {
			ts, err := newestOplogTimestamp(source)
			if err != nil {
				return errors.Wrapf(err, "read newest oplog for %s", source.Replset)
			}
			if primitive.CompareTimestamp(ts, cutTs) <= 0 {
				allPast = false
				break
			}
		}
		if allPast {
			return nil
		}
		time.Sleep(poll)
	}
	return errors.New("timeout waiting every source oplog to pass cut timestamp")
}

func cutApplied(
	sources []shakeSource,
	repls []shakeRepl,
	durableCkpts map[string]primitive.Timestamp,
	cutTs primitive.Timestamp,
) (bool, string, error) {
	byName := make(map[string]shakeRepl, len(repls))
	for _, repl := range repls {
		byName[repl.Replset] = repl
	}
	details := make([]string, 0, len(sources))
	allApplied := true
	for _, source := range sources {
		repl, ok := byName[source.Replset]
		if !ok && len(sources) == 1 && len(repls) == 1 {
			repl, ok = repls[0], true
		}
		if !ok {
			return false, strings.Join(details, " "), errors.Errorf("missing /repl status for %s", source.Replset)
		}
		ack, err := repl.LsnAck.packed()
		if err != nil {
			return false, strings.Join(details, " "), err
		}
		ackTs := packedTimestamp(ack)
		if ack > 0 && primitive.CompareTimestamp(ackTs, cutTs) > 0 {
			return false, strings.Join(details, " "), errors.Errorf(
				"source %s ack %v passed cut %v", source.Replset, ackTs, cutTs,
			)
		}
		durableCkpt, hasCkpt := lookupDurableCheckpoint(sources, durableCkpts, source.Replset)
		if !hasCkpt || durableCkpt.T == 0 {
			allApplied = false
			details = append(details, fmt.Sprintf("%s(durable_ckpt=0)", source.Replset))
			continue
		}
		// 内存 ACK 超前于目标库 durable checkpoint 时，不得停同步。
		if ack > 0 && primitive.CompareTimestamp(durableCkpt, ackTs) < 0 {
			allApplied = false
			details = append(details, fmt.Sprintf(
				"%s(durable_ckpt=%d.%d<ack=%d.%d)",
				source.Replset, durableCkpt.T, durableCkpt.I, ackTs.T, ackTs.I,
			))
			continue
		}
		if primitive.CompareTimestamp(durableCkpt, cutTs) >= 0 {
			details = append(details, fmt.Sprintf("%s(durable_ckpt=%d.%d)", source.Replset, durableCkpt.T, durableCkpt.I))
			continue
		}
		pending, err := sourcePendingThrough(source, nextTimestamp(durableCkpt), cutTs)
		if err != nil {
			return false, strings.Join(details, " "), errors.Wrapf(err, "check cut progress for %s", source.Replset)
		}
		if pending {
			allApplied = false
			details = append(details, fmt.Sprintf(
				"%s(durable_ckpt=%d.%d,pending=true)", source.Replset, durableCkpt.T, durableCkpt.I,
			))
			continue
		}
		details = append(details, fmt.Sprintf(
			"%s(durable_ckpt=%d.%d,no_dml_through=%d.%d)",
			source.Replset, durableCkpt.T, durableCkpt.I, cutTs.T, cutTs.I,
		))
	}
	return allApplied, strings.Join(details, " "), nil
}

// durableCutApplied 在 collector 到达 ExitPoint 自行退出后，核验目标库 durable checkpoint 已覆盖 cutTs 前全部白名单 DML。
func durableCutApplied(
	sources []shakeSource,
	durableCkpts map[string]primitive.Timestamp,
	cutTs primitive.Timestamp,
) (bool, string, error) {
	details := make([]string, 0, len(sources))
	allApplied := true
	for _, source := range sources {
		durableCkpt, hasCkpt := lookupDurableCheckpoint(sources, durableCkpts, source.Replset)
		if !hasCkpt || durableCkpt.T == 0 {
			allApplied = false
			details = append(details, fmt.Sprintf("%s(durable_ckpt=0)", source.Replset))
			continue
		}
		if primitive.CompareTimestamp(durableCkpt, cutTs) < 0 {
			pending, err := sourcePendingThrough(source, nextTimestamp(durableCkpt), cutTs)
			if err != nil {
				return false, strings.Join(details, " "), errors.Wrapf(err, "check durable cut progress for %s", source.Replset)
			}
			if pending {
				allApplied = false
				details = append(details, fmt.Sprintf(
					"%s(durable_ckpt=%d.%d,pending=true)", source.Replset, durableCkpt.T, durableCkpt.I,
				))
				continue
			}
			details = append(details, fmt.Sprintf(
				"%s(durable_ckpt=%d.%d,no_dml_through=%d.%d)",
				source.Replset, durableCkpt.T, durableCkpt.I, cutTs.T, cutTs.I,
			))
			continue
		}
		details = append(details, fmt.Sprintf("%s(durable_ckpt=%d.%d)", source.Replset, durableCkpt.T, durableCkpt.I))
	}
	return allApplied, strings.Join(details, " "), nil
}

// sourcePendingDML 单测里可替换，避免连接真实源端。
var sourcePendingDML = sourceHasPendingDML

func sourcePendingThrough(source shakeSource, since, through primitive.Timestamp) (bool, error) {
	return sourcePendingDML(source, since, &through)
}

func sourceHasPendingDML(source shakeSource, since primitive.Timestamp, through *primitive.Timestamp) (bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	// 固定读 primary：下面的「最新位点」与「区间 DML」两次查询必须看到同一份 oplog，
	// 读从库时第二次可能命中更滞后的节点，把未复制到的 DML 误报为不存在。
	client, err := connectShakeSourcePrimary(ctx, source)
	if err != nil {
		return false, err
	}
	defer client.Disconnect(context.Background())
	oplogColl := client.Database("local").Collection("oplog.rs")
	if through != nil {
		// 防御保留：若该节点 oplog 尚未追到 through，保守判为仍有积压。
		var newest struct {
			TS primitive.Timestamp `bson:"ts"`
		}
		err = oplogColl.FindOne(
			ctx,
			bson.D{},
			options.FindOne().SetSort(bson.D{{Key: "$natural", Value: -1}}).SetProjection(bson.D{{Key: "ts", Value: 1}}),
		).Decode(&newest)
		if err != nil {
			return false, errors.Wrap(err, "query newest source oplog")
		}
		if primitive.CompareTimestamp(newest.TS, *through) < 0 {
			return true, nil
		}
	}
	tsRange := bson.D{{Key: "$gte", Value: since}}
	if through != nil {
		tsRange = append(tsRange, bson.E{Key: "$lte", Value: *through})
	}
	filter := bson.D{
		{Key: "ts", Value: tsRange},
		{Key: "$or", Value: oplogDMLFilters(source.Whitelist)},
	}
	err = oplogColl.FindOne(
		ctx,
		filter,
		options.FindOne().SetProjection(bson.D{{Key: "ts", Value: 1}}),
	).Err()
	if err == mongo.ErrNoDocuments {
		return false, nil
	}
	if err != nil {
		return false, errors.Wrap(err, "query source oplog")
	}
	return true, nil
}

func oplogDMLFilters(whitelist []string) bson.A {
	nsCondition := oplogNamespaceCondition(whitelist)
	dmlOps := bson.D{{Key: "$in", Value: bson.A{"i", "u", "d"}}}
	return bson.A{
		bson.D{
			{Key: "op", Value: dmlOps},
			{Key: "ns", Value: nsCondition},
		},
		bson.D{
			{Key: "op", Value: "c"},
			{Key: "o.applyOps", Value: bson.D{{Key: "$elemMatch", Value: bson.D{
				{Key: "op", Value: dmlOps},
				{Key: "ns", Value: nsCondition},
			}}}},
		},
	}
}

func oplogNamespaceCondition(whitelist []string) bson.D {
	if len(whitelist) == 0 {
		return bson.D{{Key: "$not", Value: primitive.Regex{Pattern: "^(admin|config|local)\\."}}}
	}
	patterns := make(bson.A, 0, len(whitelist))
	for _, ns := range whitelist {
		pattern := "^" + regexp.QuoteMeta(ns)
		if dbName, coll, ok := strings.Cut(ns, "."); ok {
			pattern += "$"
			patterns = append(patterns, primitive.Regex{Pattern: pattern})
			if !strings.HasPrefix(coll, "system.buckets.") {
				bucketNS := dbName + ".system.buckets." + coll
				patterns = append(patterns, primitive.Regex{Pattern: "^" + regexp.QuoteMeta(bucketNS) + "$"})
			}
		} else {
			pattern += "\\."
			patterns = append(patterns, primitive.Regex{Pattern: pattern})
		}
	}
	return bson.D{{Key: "$in", Value: patterns}}
}

func packedTimestamp(value int64) primitive.Timestamp {
	return primitive.Timestamp{T: uint32(uint64(value) >> 32), I: uint32(value)}
}

func collectorExitedAtCut(work string) bool {
	raw, err := os.ReadFile(filepath.Join(work, "collector.stdout"))
	return err == nil && strings.Contains(string(raw), "all syncer shutdown")
}

func (s *mongoshakeCollectorJob) stop() error {
	alive, pid := collectorPidAlive(s.param.WorkDir)
	if !alive {
		s.removeConf()
		s.logInfo("collector already stopped")
		return nil
	}
	return s.signalStop(pid)
}

func (s *mongoshakeCollectorJob) signalStop(pid int) error {
	_ = syscall.Kill(pid, syscall.SIGTERM)
	stopped := false
	for i := 0; i < 30; i++ {
		if !pidRunning(pid) {
			stopped = true
			break
		}
		time.Sleep(time.Second)
	}
	if !stopped {
		_ = syscall.Kill(pid, syscall.SIGKILL)
		s.logInfo("collector killed pid=%d", pid)
	} else {
		s.logInfo("collector stopped pid=%d", pid)
	}
	s.removeConf()
	return nil
}

func (s *mongoshakeCollectorJob) removeConf() {
	if !s.param.RemoveConf {
		return
	}
	_ = os.Remove(filepath.Join(s.param.WorkDir, "collector.conf"))
}

func collectorPidAlive(work string) (bool, int) {
	raw, err := os.ReadFile(filepath.Join(work, "collector.pid"))
	if err != nil {
		return false, 0
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(raw)))
	if err != nil || pid <= 0 {
		return false, 0
	}
	if !pidRunning(pid) {
		return false, pid
	}
	return true, pid
}

// pidRunning 把僵尸进程视为已退出。本进程 fork 出来的 collector 在被信号杀掉后、
// 未被 Wait 之前会停在 Z 状态，kill(pid,0) 仍然成功。
func pidRunning(pid int) bool {
	if pid <= 0 {
		return false
	}
	if err := syscall.Kill(pid, 0); err != nil {
		return false
	}
	raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	if err != nil {
		return false
	}
	text := string(raw)
	i := strings.LastIndex(text, ")")
	if i < 0 || i+2 >= len(text) {
		return true
	}
	state := text[i+2]
	return state != 'Z' && state != 'X'
}

// mongoShakeCaughtUp 用 lsn - lsn_ack 判断写入端跟上了拉取端。
// 这只是必要条件：lsn 是已拉取位点，不代表源端最新位点，源端是否还有积压由 sourcePendingAfter 判断。
// 源端写入后再空闲时 lsn/lsn_ack 相等且长期不变，ack > 0 即可；从未有增量时两者为 0，见 pendingCheckFrom。
func mongoShakeCaughtUp(lsn, ack, lagSeconds int64) (int64, bool) {
	if ack <= 0 || lsn < ack {
		return -1, false
	}
	lag := lsn - ack
	return lag, lag <= lagSeconds
}

func (s *mongoshakeCollectorJob) sourcesCaughtUp(
	sources []shakeSource,
	ckptConf shakeCheckpointConf,
	repls []shakeRepl,
) (bool, string, error) {
	durableCkpts, err := durableCheckpoints(ckptConf)
	if err != nil {
		return false, "", errors.Wrap(err, "read target durable checkpoints")
	}
	byName := make(map[string]shakeRepl, len(repls))
	for _, repl := range repls {
		if repl.Replset != "" {
			byName[repl.Replset] = repl
		}
	}
	allCaught := true
	details := make([]string, 0, len(sources))
	for _, source := range sources {
		repl, ok := byName[source.Replset]
		if !ok && len(sources) == 1 && len(repls) == 1 {
			repl, ok = repls[0], true
		}
		if !ok {
			return false, strings.Join(details, " "), errors.Errorf("missing /repl status for %s", source.Replset)
		}
		if repl.FetcherStatus != "" && repl.FetcherStatus != "normal" {
			allCaught = false
			details = append(details, fmt.Sprintf("%s(fetcher=%s)", source.Replset, repl.FetcherStatus))
			continue
		}
		durableCkpt, hasCkpt := lookupDurableCheckpoint(sources, durableCkpts, source.Replset)
		if !hasCkpt || durableCkpt.T == 0 {
			allCaught = false
			details = append(details, fmt.Sprintf("%s(durable_ckpt=0,caught=false)", source.Replset))
			continue
		}
		lsnPacked, err := repl.Lsn.packed()
		if err != nil {
			return false, strings.Join(details, " "), err
		}
		ackPacked, err := repl.LsnAck.packed()
		if err != nil {
			return false, strings.Join(details, " "), err
		}
		lsnTs := packedTimestamp(lsnPacked)
		ackTs := packedTimestamp(ackPacked)
		lag, caught := mongoShakeCaughtUp(int64(lsnTs.T), int64(ackTs.T), int64(s.param.LagSeconds))
		if caught && primitive.CompareTimestamp(lsnTs, ackTs) < 0 {
			caught = false
		}
		// 内存 ACK 领先于目标库 durable checkpoint 时，不得判为已追平。
		ckptBehind := ackPacked > 0 && primitive.CompareTimestamp(durableCkpt, ackTs) < 0
		if ckptBehind {
			caught = false
		}
		if caught && int64(lsnTs.T)-int64(durableCkpt.T) > int64(s.param.LagSeconds) {
			caught = false
		}
		pending := false
		if !ckptBehind {
			if since, check := s.pendingCheckFrom(int64(lsnTs.T), int64(ackTs.T), caught, durableCkpt); check {
				caught = true
				pending, err = sourcePendingAfter(source, since)
				if err != nil {
					return false, strings.Join(details, " "), errors.Wrapf(err, "check source %s", source.Replset)
				}
				if pending {
					caught = false
				}
			}
		}
		if !caught {
			allCaught = false
		}
		details = append(
			details,
			fmt.Sprintf(
				"%s(lag=%d,ckpt=%d.%d,ckpt_behind=%t,pending=%t,caught=%t)",
				source.Replset, lag, durableCkpt.T, durableCkpt.I, ckptBehind, pending, caught,
			),
		)
	}
	return allCaught, strings.Join(details, " "), nil
}

func nextTimestamp(ts primitive.Timestamp) primitive.Timestamp {
	if ts.I == ^uint32(0) {
		return primitive.Timestamp{T: ts.T + 1}
	}
	return primitive.Timestamp{T: ts.T, I: ts.I + 1}
}

// pendingCheckFrom 返回单个源检查积压的起点（以目标库已落盘 durableCkpt 为基准）。
func (s *mongoshakeCollectorJob) pendingCheckFrom(
	lsn, ack int64, caught bool, durableCkpt primitive.Timestamp,
) (primitive.Timestamp, bool) {
	if durableCkpt.T == 0 {
		return primitive.Timestamp{}, false
	}
	if caught {
		return primitive.Timestamp{T: durableCkpt.T + uint32(s.param.LagSeconds) + 1}, true
	}
	if lsn != 0 || ack != 0 {
		return primitive.Timestamp{}, false
	}
	return nextTimestamp(durableCkpt), true
}

const collectorStartTsFile = "collector.start_ts"

// sourceOpTime 单测里替换，避免连接真实源端。
var sourceOpTimes = sourceOperationTimes

type storedTimestamp struct {
	T uint32 `json:"t"`
	I uint32 `json:"i"`
}

func writeStartTsMap(work string, timestamps map[string]primitive.Timestamp) error {
	stored := make(map[string]storedTimestamp, len(timestamps))
	for name, ts := range timestamps {
		stored[name] = storedTimestamp{T: ts.T, I: ts.I}
	}
	raw, err := json.Marshal(stored)
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(work, collectorStartTsFile), raw, 0600)
}

func readStartTsMap(work string) (map[string]primitive.Timestamp, error) {
	raw, err := os.ReadFile(filepath.Join(work, collectorStartTsFile))
	if err != nil {
		return nil, errors.Wrap(err, "read start timestamps")
	}
	var stored map[string]storedTimestamp
	if err = json.Unmarshal(raw, &stored); err != nil {
		return nil, errors.Wrap(err, "decode start timestamps")
	}
	timestamps := make(map[string]primitive.Timestamp, len(stored))
	for name, ts := range stored {
		if name == "" || ts.T == 0 {
			return nil, errors.Errorf("bad start timestamp for %q", name)
		}
		timestamps[name] = primitive.Timestamp{T: ts.T, I: ts.I}
	}
	if len(timestamps) == 0 {
		return nil, errors.New("source start timestamps are empty")
	}
	return timestamps, nil
}

type shakeSource struct {
	URI       string
	Direct    bool
	Replset   string
	Whitelist []string
}

// shakeSourceConf 是 collector.conf 中判断源端积压需要的字段。
type shakeSourceConf struct {
	Sources   []shakeSource
	Whitelist []string
}

func parseShakeSourceConf(text string) (shakeSourceConf, error) {
	kv := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		kv[strings.TrimSpace(k)] = strings.TrimSpace(v)
	}
	conf := shakeSourceConf{}
	direct := kv["mongo_connect_mode"] == "standalone"
	if uri := kv["mongo_s_url"]; uri != "" {
		conf.Sources = []shakeSource{{URI: uri}}
	} else {
		for _, uri := range strings.Split(kv["mongo_urls"], ";") {
			if uri = strings.TrimSpace(uri); uri != "" {
				conf.Sources = append(conf.Sources, shakeSource{URI: uri, Direct: direct})
			}
		}
	}
	if len(conf.Sources) == 0 {
		return conf, errors.New("collector.conf: mongo_s_url or mongo_urls is required")
	}
	for _, ns := range strings.Split(kv["filter.namespace.white"], ";") {
		if ns = strings.TrimSpace(ns); ns != "" {
			conf.Whitelist = append(conf.Whitelist, ns)
		}
	}
	return conf, nil
}

func connectShakeSource(ctx context.Context, source shakeSource) (*mongo.Client, error) {
	return connectShakeSourceWithPref(ctx, source, readpref.SecondaryPreferred())
}

// connectShakeSourcePrimary 切停/追平的位点判定专用：固定读 primary。
// secondaryPreferred 下两次查询可能命中不同从库，滞后从库会把未复制到的 DML 误判为不存在，
// 切停时可能丢数据；primary 是单点，两次查询看到同一份 oplog。直连 backup 节点时
// Single 拓扑只连该节点，read preference 不改变目标节点。
func connectShakeSourcePrimary(ctx context.Context, source shakeSource) (*mongo.Client, error) {
	return connectShakeSourceWithPref(ctx, source, readpref.Primary())
}

func connectShakeSourceWithPref(ctx context.Context, source shakeSource, pref *readpref.ReadPref) (*mongo.Client, error) {
	opt := options.Client().ApplyURI(source.URI).
		SetReadPreference(pref).
		SetServerSelectionTimeout(15 * time.Second)
	if source.Direct {
		opt.SetDirect(true)
	}
	client, err := mongo.Connect(ctx, opt)
	if err != nil {
		return nil, errors.Wrap(err, "connect source")
	}
	return client, nil
}

func resolveShakeSources(confText string) ([]shakeSource, error) {
	conf, err := parseShakeSourceConf(confText)
	if err != nil {
		return nil, err
	}
	seen := map[string]struct{}{}
	for i := range conf.Sources {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		client, connectErr := connectShakeSource(ctx, conf.Sources[i])
		if connectErr != nil {
			cancel()
			return nil, connectErr
		}
		raw, commandErr := client.Database("admin").RunCommand(ctx, bson.D{{Key: "isMaster", Value: 1}}).DecodeBytes()
		_ = client.Disconnect(context.Background())
		cancel()
		if commandErr != nil {
			return nil, errors.Wrap(commandErr, "isMaster source")
		}
		name, ok := raw.Lookup("setName").StringValueOK()
		if !ok || name == "" {
			name = "mongos"
		}
		if _, ok = seen[name]; ok {
			return nil, errors.Errorf("duplicated source replset %s", name)
		}
		seen[name] = struct{}{}
		conf.Sources[i].Replset = name
		conf.Sources[i].Whitelist = append([]string(nil), conf.Whitelist...)
	}
	return conf.Sources, nil
}

// sourceOperationTimes 取每个源端当前 operationTime，作为 collector 启动前的源端位点。
func sourceOperationTimes(confText string) (map[string]primitive.Timestamp, error) {
	sources, err := resolveShakeSources(confText)
	if err != nil {
		return nil, err
	}
	timestamps := make(map[string]primitive.Timestamp, len(sources))
	for _, source := range sources {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		client, connectErr := connectShakeSource(ctx, source)
		if connectErr != nil {
			cancel()
			return nil, connectErr
		}
		raw, commandErr := client.Database("admin").RunCommand(ctx, bson.D{{Key: "ping", Value: 1}}).DecodeBytes()
		_ = client.Disconnect(context.Background())
		cancel()
		if commandErr != nil {
			return nil, errors.Wrap(commandErr, "ping source")
		}
		t, i, ok := raw.Lookup("operationTime").TimestampOK()
		if !ok || t == 0 {
			return nil, errors.Errorf("source %s reply has no operationTime", source.Replset)
		}
		timestamps[source.Replset] = primitive.Timestamp{T: t, I: i}
	}
	return timestamps, nil
}

// shakeCheckpointConf 是 collector.conf 中目标库 durable checkpoint 存储位置。
type shakeCheckpointConf struct {
	URL        string
	DB         string
	Collection string
}

func parseShakeCheckpointConf(text string) (shakeCheckpointConf, error) {
	kv := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		kv[strings.TrimSpace(k)] = strings.TrimSpace(v)
	}
	conf := shakeCheckpointConf{
		URL:        kv["checkpoint.storage.url"],
		DB:         kv["checkpoint.storage.db"],
		Collection: kv["checkpoint.storage.collection"],
	}
	if conf.URL == "" || conf.DB == "" || conf.Collection == "" {
		return conf, errors.New("collector.conf: checkpoint.storage.{url,db,collection} are required")
	}
	return conf, nil
}

// durableCheckpoints 单测里可替换，避免连接真实目标端。
var durableCheckpoints = readDurableCheckpoints

func readDurableCheckpoints(conf shakeCheckpointConf) (map[string]primitive.Timestamp, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	opt := options.Client().ApplyURI(conf.URL).
		SetReadPreference(readpref.Primary()).
		SetServerSelectionTimeout(15 * time.Second)
	client, err := mongo.Connect(ctx, opt)
	if err != nil {
		return nil, errors.Wrap(err, "connect checkpoint storage")
	}
	defer client.Disconnect(context.Background())
	coll := client.Database(conf.DB).Collection(
		conf.Collection,
		options.Collection().SetReadConcern(readconcern.Majority()),
	)
	cur, err := coll.Find(ctx, bson.D{})
	if err != nil {
		return nil, errors.Wrap(err, "query checkpoint collection")
	}
	defer cur.Close(ctx)
	result := map[string]primitive.Timestamp{}
	for cur.Next(ctx) {
		var row struct {
			Name string        `bson:"name"`
			Ckpt bson.RawValue `bson:"ckpt"`
		}
		if err = cur.Decode(&row); err != nil {
			return nil, errors.Wrap(err, "decode checkpoint row")
		}
		if row.Name == "" {
			continue
		}
		ts, err := decodeCheckpointTimestamp(row.Ckpt)
		if err != nil {
			return nil, errors.Wrapf(err, "decode durable ckpt for %s", row.Name)
		}
		result[row.Name] = ts
	}
	if err = cur.Err(); err != nil {
		return nil, errors.Wrap(err, "iterate checkpoint cursor")
	}
	return result, nil
}

func decodeCheckpointTimestamp(raw bson.RawValue) (primitive.Timestamp, error) {
	if raw.Type == 0 {
		return primitive.Timestamp{}, nil
	}
	switch raw.Type {
	case bson.TypeTimestamp:
		t, i := raw.Timestamp()
		return primitive.Timestamp{T: t, I: i}, nil
	case bson.TypeInt64:
		return packedTimestamp(raw.Int64()), nil
	case bson.TypeInt32:
		return packedTimestamp(int64(raw.Int32())), nil
	case bson.TypeNull, bson.TypeUndefined:
		return primitive.Timestamp{}, nil
	default:
		return primitive.Timestamp{}, errors.Errorf("unsupported ckpt BSON type %s", raw.Type)
	}
}

func lookupDurableCheckpoint(
	sources []shakeSource,
	durableCkpts map[string]primitive.Timestamp,
	replset string,
) (primitive.Timestamp, bool) {
	if ts, ok := durableCkpts[replset]; ok {
		return ts, true
	}
	if len(sources) == 1 && len(durableCkpts) == 1 {
		for _, ts := range durableCkpts {
			return ts, true
		}
	}
	return primitive.Timestamp{}, false
}

// sourcePendingAfter 直接检查 backup oplog 中尚未同步的白名单 DML。
func sourcePendingAfter(source shakeSource, since primitive.Timestamp) (bool, error) {
	return sourcePendingDML(source, since, nil)
}

type shakeTime struct {
	Unix int64  `json:"unix"`
	TS   string `json:"ts"`
}

type shakeRepl struct {
	Replset       string     `json:"replset"`
	Lsn           *shakeTime `json:"lsn"`
	LsnAck        *shakeTime `json:"lsn_ack"`
	LsnCkpt       *shakeTime `json:"lsn_ckpt"`
	FetcherStatus string     `json:"fetcher_status"`
}

func (t *shakeTime) packed() (int64, error) {
	if t == nil {
		return 0, nil
	}
	if t.TS == "" {
		return t.Unix << 32, nil
	}
	value, err := strconv.ParseInt(t.TS, 10, 64)
	if err != nil {
		return 0, errors.Wrapf(err, "parse mongoshake timestamp %q", t.TS)
	}
	return value, nil
}

type shakeProgress struct {
	Progress             string `json:"progress"`
	TotalCollection      int    `json:"total_collection_number"`
	FinishedCollection   int    `json:"finished_collection_number"`
	ProcessingCollection int    `json:"processing_collection_number"`
	WaitCollection       int    `json:"wait_collection_number"`
}

type shakeWorker struct {
	WorkerID    int `json:"worker_id"`
	JobsInQueue int `json:"jobs_in_queue"`
	JobsUnack   int `json:"jobs_unack_buffer"`
}

func readFullProgress(client *http.Client, port int) ([]shakeProgress, error) {
	return getJSONList[shakeProgress](client, fmt.Sprintf("http://127.0.0.1:%d/progress", port))
}

// probeFullStage 检查全量阶段是否完成。
// 断点续传（直接进入 incr 模式）时 MongoShake 不会监听 FullSyncHttpApi，
// 因此在 full 端口不可达时回退探测增量 /repl（仅在全量完成后或 incr 模式启动）。
func probeFullStage(client *http.Client, fullPort, incrPort int) (bool, []shakeProgress, []shakeRepl, error) {
	progresses, err := readFullProgress(client, fullPort)
	if err == nil {
		return allFullProgressFinished(progresses), progresses, nil, nil
	}
	if repls, incrErr := readReplLags(client, incrPort); incrErr == nil && len(repls) > 0 {
		return true, nil, repls, nil
	}
	return false, nil, nil, err
}

func allFullProgressFinished(progresses []shakeProgress) bool {
	if len(progresses) == 0 {
		return false
	}
	for _, progress := range progresses {
		if !strings.HasPrefix(strings.TrimSpace(progress.Progress), "100") {
			return false
		}
	}
	return true
}

func readReplLags(client *http.Client, port int) ([]shakeRepl, error) {
	return getJSONList[shakeRepl](client, fmt.Sprintf("http://127.0.0.1:%d/repl", port))
}

func readWorkers(client *http.Client, port int) ([]shakeWorker, error) {
	return getJSONList[shakeWorker](client, fmt.Sprintf("http://127.0.0.1:%d/worker", port))
}

func workersDrained(workers []shakeWorker) bool {
	if len(workers) == 0 {
		return false
	}
	for _, worker := range workers {
		if worker.JobsInQueue != 0 || worker.JobsUnack != 0 {
			return false
		}
	}
	return true
}

func getJSONList[T any](client *http.Client, url string) ([]T, error) {
	resp, err := client.Get(url)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, errors.Errorf("GET %s status %d", url, resp.StatusCode)
	}
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, err
	}
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 {
		return nil, errors.Errorf("GET %s returned an empty body", url)
	}
	if raw[0] == '[' {
		var values []T
		if err = json.Unmarshal(raw, &values); err != nil {
			return nil, err
		}
		if len(values) == 0 {
			return nil, errors.Errorf("GET %s returned an empty array", url)
		}
		return values, nil
	}
	var value T
	if err = json.Unmarshal(raw, &value); err != nil {
		return nil, err
	}
	return []T{value}, nil
}

func findCollectorBin(root string) (string, error) {
	var found string
	err := filepath.Walk(root, func(path string, info os.FileInfo, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if info.IsDir() {
			return nil
		}
		if info.Name() == mongoshakeBinName {
			found = path
			return io.EOF
		}
		return nil
	})
	if err != nil && err != io.EOF {
		return "", errors.Wrap(err, "find collector.linux")
	}
	if found == "" {
		return "", errors.New("collector.linux not found in mongo-dts.tar.gz")
	}
	return found, nil
}

func untarGz(src, dst string) error {
	file, err := os.Open(src)
	if err != nil {
		return errors.Wrap(err, "open tar")
	}
	defer file.Close()
	gz, err := gzip.NewReader(file)
	if err != nil {
		return errors.Wrap(err, "gzip")
	}
	defer gz.Close()
	tr := tar.NewReader(gz)
	for {
		hdr, err := tr.Next()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return errors.Wrap(err, "tar next")
		}
		name := filepath.Clean(hdr.Name)
		if name == "." {
			// tar -C dir . 打出的包带 ./ 条目，跳过而不是拒绝整个包。
			continue
		}
		if strings.HasPrefix(name, "..") || strings.Contains(name, "../") {
			return errors.Errorf("illegal tar path %s", hdr.Name)
		}
		target := filepath.Join(dst, name)
		if !strings.HasPrefix(target, dst+string(os.PathSeparator)) && target != dst {
			return errors.Errorf("tar path escapes unpack dir: %s", hdr.Name)
		}
		switch hdr.Typeflag {
		case tar.TypeDir:
			if err = os.MkdirAll(target, 0755); err != nil {
				return err
			}
		case tar.TypeReg:
			if err = os.MkdirAll(filepath.Dir(target), 0755); err != nil {
				return err
			}
			out, err := os.OpenFile(target, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, os.FileMode(hdr.Mode)&0777)
			if err != nil {
				return err
			}
			if _, err = io.Copy(out, tr); err != nil {
				out.Close()
				return err
			}
			out.Close()
		}
	}
}

func tailOf(text string, n int) string {
	if len(text) <= n {
		return text
	}
	return text[len(text)-n:]
}
