package common

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/mycmd"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"
)

const (
	mongo80THPScriptDir    = "/etc/mongodb"
	mongo80THPScriptName   = "mongo-80-thp.sh"
	mongo80THPRcMarker     = "mongo-80-thp.sh"
	mongo80THPLogPath      = "/var/log/mongo-80-thp.log"
	mongo80THPApplyTimeout = 30 * time.Second
	mongo80MaxMapCount     = 262144
)

// mongo80THPScript 在 mongod/mongos 启动前以 root 执行，设置 MongoDB 8.0 所需 THP、overcommit 与 max_map_count。
func mongo80THPScript() string {
	return fmt.Sprintf(`#!/bin/sh
# mongo-80-thp.sh - run as root BEFORE starting mongod/mongos
set -eu
export PATH=/usr/sbin:/sbin:/usr/bin:/bin:$PATH

THP=/sys/kernel/mm/transparent_hugepage
[ -d "$THP" ] || THP=/sys/kernel/mm/redhat_transparent_hugepage
if [ ! -d "$THP" ]; then
    echo "ERROR: transparent_hugepage sysfs directory not found" >&2
    exit 1
fi

ORIG_FILE=/etc/mongodb/thp.orig
ORIG_LOCK=/etc/mongodb/.thp.orig.lock
mkdir -p /etc/mongodb
(
    flock -x 9
    if [ ! -f "$ORIG_FILE" ]; then
        {
            echo "THP_ENABLED=$(sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$THP/enabled" 2>/dev/null || true)"
            echo "THP_DEFRAG=$(sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$THP/defrag" 2>/dev/null || true)"
            echo "THP_MAX_PTES_NONE=$(cat "$THP/khugepaged/max_ptes_none" 2>/dev/null || true)"
            echo "VM_OVERCOMMIT_MEMORY=$(cat /proc/sys/vm/overcommit_memory 2>/dev/null || true)"
            echo "VM_MAX_MAP_COUNT=$(cat /proc/sys/vm/max_map_count 2>/dev/null || true)"
        } > "$ORIG_FILE"
    elif ! grep -q '^VM_MAX_MAP_COUNT=' "$ORIG_FILE"; then
        CUR_MAX_MAP_COUNT=$(cat /proc/sys/vm/max_map_count 2>/dev/null || true)
        if [ -n "$CUR_MAX_MAP_COUNT" ]; then
            if [ -s "$ORIG_FILE" ] && [ "$(tail -c 1 "$ORIG_FILE" | wc -l)" -eq 0 ]; then
                echo >> "$ORIG_FILE"
            fi
            echo "VM_MAX_MAP_COUNT=$CUR_MAX_MAP_COUNT" >> "$ORIG_FILE"
        fi
    fi
) 9>"$ORIG_LOCK"

if [ ! -w "$THP/enabled" ]; then
    echo "ERROR: $THP/enabled is not writable (read-only sysfs?)" >&2
    exit 1
fi
echo always > "$THP/enabled"
if grep -qw 'defer+madvise' "$THP/defrag"; then
    echo defer+madvise > "$THP/defrag"
elif grep -qw 'madvise' "$THP/defrag"; then
    echo "WARN: defer+madvise not supported by kernel, falling back to madvise" >&2
    echo madvise > "$THP/defrag"
else
    echo "WARN: neither defer+madvise nor madvise supported in $THP/defrag" >&2
fi

if [ -w "$THP/khugepaged/max_ptes_none" ]; then
    echo 0 > "$THP/khugepaged/max_ptes_none"
else
    echo "WARN: $THP/khugepaged/max_ptes_none not writable, skipping" >&2
fi

sysctl -w vm.overcommit_memory=1 >/dev/null

MAX_MAP_COUNT_MIN=%d
CUR_MAX_MAP_COUNT=$(cat /proc/sys/vm/max_map_count 2>/dev/null || true)
EFFECTIVE_MAX_MAP_COUNT=""
case "$CUR_MAX_MAP_COUNT" in
    ''|*[!0-9]*)
        echo "WARN: vm.max_map_count unreadable, skip" >&2
        ;;
    *)
        EFFECTIVE_MAX_MAP_COUNT=$CUR_MAX_MAP_COUNT
        if [ "$CUR_MAX_MAP_COUNT" -lt "$MAX_MAP_COUNT_MIN" ]; then
            sysctl -w "vm.max_map_count=$MAX_MAP_COUNT_MIN" >/dev/null
            EFFECTIVE_MAX_MAP_COUNT=$MAX_MAP_COUNT_MIN
        fi
        ;;
esac

mkdir -p /etc/sysctl.d
{
    echo 'vm.overcommit_memory = 1'
    if [ -n "$EFFECTIVE_MAX_MAP_COUNT" ]; then
        echo "vm.max_map_count = $EFFECTIVE_MAX_MAP_COUNT"
    fi
} > /etc/sysctl.d/99-mongodb80.conf

echo '--- current baseline ---'
cat "$THP/enabled" "$THP/defrag" /proc/sys/vm/overcommit_memory /proc/sys/vm/max_map_count
[ -r "$THP/khugepaged/max_ptes_none" ] && cat "$THP/khugepaged/max_ptes_none" || true
echo 'THP settings applied; restart mongod/mongos for tcmalloc/HPAA to pick them up'
`, mongo80MaxMapCount)
}

type mongo80THPOptions struct {
	ScriptPath  string
	RcLocalPath string
	SkipApply   bool
}

// MongoNeeds80THP 判断 MongoDB 版本是否需要 8.0 THP / overcommit / max_map_count 设置。
func MongoNeeds80THP(dbVersion string) bool {
	raw := strings.ToLower(strings.TrimSpace(dbVersion))
	raw = strings.TrimPrefix(raw, "mongodb-")
	if raw == "" {
		return false
	}
	numeric := strings.SplitN(raw, "-", 2)[0]
	majorStr := strings.SplitN(numeric, ".", 2)[0]
	major, err := strconv.Atoi(majorStr)
	if err != nil {
		return false
	}
	return major >= 8
}

// Mongo80THPScriptPath 返回持久化脚本路径（/etc/mongodb/mongo-80-thp.sh）。
func Mongo80THPScriptPath() string {
	return filepath.Join(mongo80THPScriptDir, mongo80THPScriptName)
}

// EnsureMongo80THP 在 MongoDB 8.0+ 上安装 THP 脚本、注册 rc.local 开机启动，并立即执行。
// 低于 8.0 的版本直接跳过。
func EnsureMongo80THP(runtime *jobruntime.JobGenericRuntime, dbVersion string) error {
	if !MongoNeeds80THP(dbVersion) {
		mongo80THPLogInfo(runtime, "skip mongo 8.0 THP settings, dbVersion=%s", dbVersion)
		return nil
	}
	opts := mongo80THPOptions{
		ScriptPath:  Mongo80THPScriptPath(),
		RcLocalPath: resolveRcLocalPath(),
	}
	return ensureMongo80THP(runtime, dbVersion, opts)
}

func ensureMongo80THP(runtime *jobruntime.JobGenericRuntime, dbVersion string, opts mongo80THPOptions) error {
	mongo80THPLogInfo(runtime, "apply mongo 8.0 THP settings, dbVersion=%s, script=%s", dbVersion, opts.ScriptPath)
	if err := writeMongo80THPScript(opts.ScriptPath); err != nil {
		return err
	}

	if err := registerMongo80THPRcLocal(opts.RcLocalPath, opts.ScriptPath); err != nil {
		return err
	}
	mongo80THPLogInfo(runtime, "registered rc.local boot entry %s", opts.RcLocalPath)

	if opts.SkipApply {
		return nil
	}
	if err := runMongo80THPScript(runtime, opts.ScriptPath); err != nil {
		return err
	}
	mongo80THPLogInfo(runtime, "applied mongo 8.0 THP settings")
	return nil
}

// writeMongo80THPScript 原子写入脚本并显式设置 0755 权限，避免覆盖旧文件时保留非可执行权限或留下半写文件。
func writeMongo80THPScript(scriptPath string) error {
	dir := filepath.Dir(scriptPath)
	if err := os.MkdirAll(dir, 0755); err != nil {
		return fmt.Errorf("create mongo 8.0 THP script dir: %w", err)
	}
	tmpFile, err := os.CreateTemp(dir, ".mongo-80-thp.sh.tmp.")
	if err != nil {
		return fmt.Errorf("create temp mongo 8.0 THP script: %w", err)
	}
	tmpName := tmpFile.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpName)
		}
	}()
	if _, err := tmpFile.Write([]byte(mongo80THPScript())); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("write temp mongo 8.0 THP script %s: %w", tmpName, err)
	}
	if err := tmpFile.Chmod(0755); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("chmod temp mongo 8.0 THP script %s: %w", tmpName, err)
	}
	if err := tmpFile.Sync(); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("sync temp mongo 8.0 THP script %s: %w", tmpName, err)
	}
	if err := tmpFile.Close(); err != nil {
		return fmt.Errorf("close temp mongo 8.0 THP script %s: %w", tmpName, err)
	}
	if err := os.Rename(tmpName, scriptPath); err != nil {
		return fmt.Errorf("rename mongo 8.0 THP script to %s: %w", scriptPath, err)
	}
	cleanup = false
	if err := os.Chmod(scriptPath, 0755); err != nil {
		return fmt.Errorf("chmod mongo 8.0 THP script %s: %w", scriptPath, err)
	}
	return nil
}

func runMongo80THPScript(runtime *jobruntime.JobGenericRuntime, scriptPath string) error {
	ret, err := mycmd.New("/bin/sh", scriptPath).Run(mongo80THPApplyTimeout)
	if ret != nil {
		if stdout := strings.TrimSpace(ret.GetStdout()); stdout != "" {
			mongo80THPLogInfo(runtime, "mongo 8.0 THP script stdout:\n%s", stdout)
		}
		if stderr := strings.TrimSpace(ret.GetStderr()); stderr != "" {
			mongo80THPLogInfo(runtime, "mongo 8.0 THP script stderr:\n%s", stderr)
		}
	}
	if err != nil {
		return fmt.Errorf("execute mongo 8.0 THP script %s: %w", scriptPath, err)
	}
	return nil
}

func registerMongo80THPRcLocal(rcLocalPath, scriptPath string) error {
	if err := ensureRcLocalFile(rcLocalPath); err != nil {
		return err
	}
	content, err := os.ReadFile(rcLocalPath)
	if err != nil {
		return fmt.Errorf("read rc.local %s: %w", rcLocalPath, err)
	}
	updated, changed := insertMongo80THPRcLocal(string(content), scriptPath)
	if changed {
		if err := os.WriteFile(rcLocalPath, []byte(updated), 0755); err != nil {
			return fmt.Errorf("write rc.local %s: %w", rcLocalPath, err)
		}
	}
	if err := os.Chmod(rcLocalPath, 0755); err != nil {
		return fmt.Errorf("chmod rc.local %s: %w", rcLocalPath, err)
	}
	return nil
}

// isTopLevelExitLine 仅识别行首无缩进的顶层 exit，避免误插进 if/case 等代码块内。
func isTopLevelExitLine(line string) bool {
	if line == "" || line[0] == ' ' || line[0] == '\t' {
		return false
	}
	trimmed := strings.TrimRight(line, " \t\r")
	return trimmed == "exit" || strings.HasPrefix(trimmed, "exit ") || strings.HasPrefix(trimmed, "exit\t")
}

func hasActiveMongo80THPEntry(lines []string) bool {
	for _, l := range lines {
		trimmed := strings.TrimSpace(l)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		if strings.Contains(trimmed, mongo80THPRcMarker) {
			return true
		}
	}
	return false
}

func formatMongo80THPRcLocalLine(scriptPath string) string {
	return fmt.Sprintf("/bin/sh %s >>%s 2>&1 || true", scriptPath, mongo80THPLogPath)
}

func insertMongo80THPRcLocal(content, scriptPath string) (string, bool) {
	line := formatMongo80THPRcLocalLine(scriptPath)
	trimmedContent := strings.TrimRight(content, "\n")
	if trimmedContent == "" {
		return "#!/bin/bash\n" + line + "\nexit 0\n", true
	}
	lines := strings.Split(trimmedContent, "\n")
	if hasActiveMongo80THPEntry(lines) {
		return content, false
	}

	// 插入到第一个顶层 exit 语句之前，确保无论 exit 在中间还是末尾都能执行到
	insertAt := len(lines)
	for i, l := range lines {
		if isTopLevelExitLine(l) {
			insertAt = i
			break
		}
	}
	newLines := make([]string, 0, len(lines)+1)
	newLines = append(newLines, lines[:insertAt]...)
	newLines = append(newLines, line)
	newLines = append(newLines, lines[insertAt:]...)
	return strings.Join(newLines, "\n") + "\n", true
}

func ensureRcLocalFile(rcLocalPath string) error {
	if _, err := os.Stat(rcLocalPath); err == nil {
		return nil
	} else if !os.IsNotExist(err) {
		return fmt.Errorf("stat rc.local %s: %w", rcLocalPath, err)
	}
	if err := os.MkdirAll(filepath.Dir(rcLocalPath), 0755); err != nil {
		return fmt.Errorf("create rc.local dir: %w", err)
	}
	content := "#!/bin/bash\nexit 0\n"
	if err := os.WriteFile(rcLocalPath, []byte(content), 0755); err != nil {
		return fmt.Errorf("create rc.local %s: %w", rcLocalPath, err)
	}
	return nil
}

func resolveRcLocalPath() string {
	return resolveRcLocalPathFrom([]string{"/etc/rc.local", "/etc/rc.d/rc.local"}, "/etc/rc.d/rc.local")
}

func resolveRcLocalPathFrom(candidates []string, fallback string) string {
	for _, candidate := range candidates {
		info, err := os.Lstat(candidate)
		if err != nil {
			continue
		}
		if info.Mode()&os.ModeSymlink != 0 {
			resolved, err := filepath.EvalSymlinks(candidate)
			if err == nil && resolved != "" {
				return resolved
			}
			// 坏软链跳过，继续检查下一个候选路径
			continue
		}
		return candidate
	}
	return fallback
}

func mongo80THPLogInfo(runtime *jobruntime.JobGenericRuntime, format string, args ...interface{}) {
	if runtime == nil || runtime.Logger == nil {
		return
	}
	runtime.Logger.Info(format, args...)
}
