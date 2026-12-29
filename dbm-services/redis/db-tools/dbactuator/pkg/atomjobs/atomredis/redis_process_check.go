package atomredis

import (
	"bytes"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"dbm-services/redis/db-tools/dbactuator/pkg/redisconf"
)

// redisProcRoot 进程扫描根目录, 单测中可替换为临时目录.
var redisProcRoot = "/proc"

// isLocalRedisProcessAlive 检查本机是否仍有目标端口对应的存活存储实例进程.
//
// 仅凭 TCP 端口不可连不足以确认进程已完全退出: 例如 TendisPlus 在 ServerEntry::stop()
// 中先停 network 再关闭 RocksDB stores, 端口关闭后进程仍可能持有数据目录 LOCK 文件.
// 覆盖 redis-server / valkey-server (含 setproctitle 改写后的命令行) 与 tendisplus,
// 跳过僵尸进程与无关进程; /proc 读取失败时保守返回错误, 不得当作"已退出".
func isLocalRedisProcessAlive(ip string, port int) (bool, error) {
	entries, err := os.ReadDir(redisProcRoot)
	if err != nil {
		return false, fmt.Errorf("read proc root(%s) failed,err:%w", redisProcRoot, err)
	}
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		pid, err := strconv.Atoi(entry.Name())
		if err != nil || pid <= 0 {
			continue
		}
		alive, matched := procMatchesRedisPort(pid, ip, port)
		if alive && matched {
			return true, nil
		}
	}
	if alive := isPidFileProcessAlive(port); alive {
		return true, nil
	}
	return false, nil
}

func isRedisStorageBinary(name string) bool {
	base := strings.TrimSpace(filepath.Base(strings.TrimSpace(name)))
	switch base {
	case "redis-server", "valkey-server", "tendisplus":
		return true
	default:
		return false
	}
}

// procState 从 /proc/<pid>/stat 解析进程状态字节 (如 'R', 'S', 'Z').
func procState(pid int) (byte, bool) {
	raw, err := os.ReadFile(filepath.Join(redisProcRoot, strconv.Itoa(pid), "stat"))
	if err != nil {
		return 0, false
	}
	end := bytes.LastIndexByte(raw, ')')
	if end < 0 || end+1 >= len(raw) {
		return 0, false
	}
	rest := bytes.TrimSpace(raw[end+1:])
	if len(rest) == 0 {
		return 0, false
	}
	return rest[0], true
}

func isLiveNonZombiePID(pid int) bool {
	state, ok := procState(pid)
	if !ok {
		return false
	}
	return state != 'Z' && state != 'X'
}

func readProcCmdlineTokens(pid int) []string {
	raw, err := os.ReadFile(filepath.Join(redisProcRoot, strconv.Itoa(pid), "cmdline"))
	if err != nil || len(raw) == 0 {
		return nil
	}
	var tokens []string
	for _, part := range bytes.Split(raw, []byte{0}) {
		if len(part) == 0 {
			continue
		}
		// redis-server / valkey-server 通过 setproctitle 改写 argv[0],
		// 整个命令行会以空格拼在同一段 NUL 分隔串内, 需要再按空白拆分.
		tokens = append(tokens, strings.Fields(string(part))...)
	}
	return tokens
}

func readProcComm(pid int) string {
	raw, err := os.ReadFile(filepath.Join(redisProcRoot, strconv.Itoa(pid), "comm"))
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(raw))
}

func isRedisStoragePID(pid int, tokens []string) bool {
	if len(tokens) > 0 && isRedisStorageBinary(tokens[0]) {
		return true
	}
	return isRedisStorageBinary(readProcComm(pid))
}

func procMatchesRedisPort(pid int, ip string, port int) (alive bool, matched bool) {
	if !isLiveNonZombiePID(pid) {
		return false, false
	}
	tokens := readProcCmdlineTokens(pid)
	if !isRedisStoragePID(pid, tokens) {
		return true, false
	}
	return true, tokensMatchRedisPort(tokens, ip, port)
}

func tokensMatchRedisPort(tokens []string, ip string, port int) bool {
	portStr := strconv.Itoa(port)
	confSuffixes := []string{
		"/" + portStr + "/redis.conf",
		"/" + portStr + "/instance.conf",
	}
	addrTargets := make([]string, 0, 7)
	if ip != "" {
		addrTargets = append(addrTargets, net.JoinHostPort(ip, portStr))
	}
	addrTargets = append(addrTargets,
		"*:"+portStr,
		"0.0.0.0:"+portStr,
		"127.0.0.1:"+portStr,
		"[::]:"+portStr,
		":::"+portStr,
	)
	for _, tok := range tokens {
		for _, suffix := range confSuffixes {
			if strings.HasSuffix(tok, suffix) {
				return true
			}
		}
		for _, target := range addrTargets {
			if tok == target {
				return true
			}
		}
	}
	return false
}

// tokenIdentifiesOtherPort 判断命令行是否明确归属另一个端口, 避免 pidfile 残留 + PID 复用误判.
func tokenIdentifiesOtherPort(tokens []string, port int) bool {
	portStr := strconv.Itoa(port)
	for _, tok := range tokens[1:] {
		if strings.HasSuffix(tok, "/redis.conf") || strings.HasSuffix(tok, "/instance.conf") {
			dirPort := filepath.Base(filepath.Dir(tok))
			if p, err := strconv.Atoi(dirPort); err == nil && p > 0 && dirPort != portStr {
				return true
			}
		}
		if idx := strings.LastIndexByte(tok, ':'); idx >= 0 && idx+1 < len(tok) {
			cand := tok[idx+1:]
			if p, err := strconv.Atoi(cand); err == nil && p > 0 && cand != portStr {
				return true
			}
		}
	}
	return false
}

func isPidFileProcessAlive(port int) bool {
	eff, err := redisconf.LoadEffective(port)
	if err != nil {
		return false
	}
	dirs := redisconf.ParseDirectives(eff.Expanded)
	pidFile := redisconf.Unquote(dirs.LastValue("pidfile"))
	if pidFile == "" {
		return false
	}
	if !filepath.IsAbs(pidFile) {
		pidFile = filepath.Join(filepath.Dir(eff.File), pidFile)
	}
	raw, err := os.ReadFile(pidFile)
	if err != nil {
		return false
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(raw)))
	if err != nil || pid <= 0 {
		return false
	}
	if !isLiveNonZombiePID(pid) {
		return false
	}
	tokens := readProcCmdlineTokens(pid)
	if !isRedisStoragePID(pid, tokens) {
		return false
	}
	if len(tokens) > 1 && tokenIdentifiesOtherPort(tokens, port) {
		return false
	}
	return true
}
