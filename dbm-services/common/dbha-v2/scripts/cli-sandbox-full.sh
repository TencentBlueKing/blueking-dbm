#!/usr/bin/env bash
#
# MIT License
#
# Copyright (c) 2023 腾讯蓝鲸
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
#
# Full-path sandbox test: mock Admin HTTP + embedded MySQL + dbha-cli matrix.
set -euo pipefail

DBHA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT=/tmp/cli-sandbox
CLI="$ROOT/bin/dbha-cli"
MOCK="$ROOT/bin/dbha-cli-sandbox-mock"
CFG="$ROOT/etc/dbhacli.yaml"
CFG_WORLD="$ROOT/etc/dbhacli-world.yaml"
CFG_BAD_YAML="$ROOT/etc/dbhacli-bad.yaml"
CFG_NO_ADMIN="$ROOT/etc/dbhacli-no-admin.yaml"
CFG_NO_STORAGE_USER="$ROOT/etc/dbhacli-no-storage-user.yaml"
MOCKPID="$ROOT/pids/mock.pid"
RESULT="$ROOT/results/cli-full.txt"
ADMIN_HTTP=http://127.0.0.1:15060
MYSQL_ADDR=127.0.0.1:23406
PASS=sandbox-secret # test-only password for the loopback mock; must never appear in logs
WORKSPACE_WORK="$(cd "$DBHA_ROOT/../.." && pwd)/go.work"

export CC="${CC:-clang}"
if [[ -f "$WORKSPACE_WORK" ]]; then
  export GOWORK="$WORKSPACE_WORK"
fi

mkdir -p "$ROOT"/{bin,etc,logs,pids,results}
cd "$ROOT"

stop_pidfile() {
  local f="$1"
  if [[ -f "$f" ]]; then
    local pid
    pid=$(cat "$f" 2>/dev/null || true)
    if [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      sleep 1
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$f"
  fi
}

cleanup() {
  stop_pidfile "$MOCKPID"
}
trap cleanup EXIT

stop_pidfile "$MOCKPID"

pass() { echo "PASS $*" | tee -a "$RESULT"; }
fail() { echo "FAIL $*" | tee -a "$RESULT"; exit 1; }

run_cli() {
  "$CLI" -c "$CFG" "$@"
}

expect_ok() {
  local name="$1"; shift
  local out
  if ! out=$(run_cli "$@" 2>"$ROOT/logs/${name}.err"); then
    fail "$name exit non-zero: $(cat "$ROOT/logs/${name}.err")"
  fi
  printf '%s\n' "$out" >"$ROOT/results/${name}.out"
  echo "$out"
}

expect_fail() {
  local name="$1"; shift
  local needle="$1"; shift
  if [[ "${1:-}" == "--" ]]; then
    shift
  fi
  local out rc=0
  set +e
  out=$(run_cli "$@" 2>"$ROOT/logs/${name}.err")
  rc=$?
  set -e
  printf '%s\n' "$out" >"$ROOT/results/${name}.out"
  if [[ "$rc" -eq 0 ]]; then
    fail "$name expected failure (out=$out err=$(cat "$ROOT/logs/${name}.err"))"
  fi
  if ! grep -q -- "$needle" "$ROOT/logs/${name}.err" && ! grep -q -- "$needle" "$ROOT/results/${name}.out"; then
    fail "$name missing needle '$needle': out=$out err=$(cat "$ROOT/logs/${name}.err")"
  fi
  pass "$name"
}

contains() {
  local name="$1" file="$2" needle="$3"
  if ! grep -qF -- "$needle" "$file"; then
    fail "$name missing '$needle' in $file"
  fi
}

control() {
  local path="$1"
  shift || true
  curl -fsS -X POST "$@" "$ADMIN_HTTP$path" >/dev/null
}

{
  echo "=== cli full-path sandbox $(date -Is) ==="
  echo "CC: $CC"
  echo "dbha_root: $DBHA_ROOT"
} | tee "$RESULT"

echo "build cli" | tee -a "$RESULT"
(cd "$DBHA_ROOT" && CGO_ENABLED=0 go build -o "$CLI" ./tools/cmd/dbhacli)

echo "build mock" | tee -a "$RESULT"
(cd "$DBHA_ROOT" && CGO_ENABLED=0 go build -o "$MOCK" ./tools/cmd/cli-sandbox-mock)

cat >"$CFG" <<EOF
admin:
  endpoint: "http://127.0.0.1:15060"
  timeout: 5s
storage:
  endpoint: "$MYSQL_ADDR"
  user: "sandbox"
  password: "$PASS"
  timeout: 5s
EOF
chmod 0600 "$CFG"

cp "$CFG" "$CFG_WORLD"
chmod 0644 "$CFG_WORLD"

cat >"$CFG_BAD_YAML" <<'EOF'
admin: [
EOF

cat >"$CFG_NO_ADMIN" <<EOF
storage:
  endpoint: "$MYSQL_ADDR"
  user: "sandbox"
  password: "$PASS"
EOF
chmod 0600 "$CFG_NO_ADMIN"

cat >"$CFG_NO_STORAGE_USER" <<EOF
admin:
  endpoint: "http://127.0.0.1:15060"
storage:
  endpoint: "$MYSQL_ADDR"
  password: "$PASS"
EOF
chmod 0600 "$CFG_NO_STORAGE_USER"

echo "start mock" | tee -a "$RESULT"
"$MOCK" \
  --admin-http-addr 127.0.0.1:15060 \
  --mysql-addr "$MYSQL_ADDR" \
  --mysql-user sandbox \
  --mysql-password "$PASS" \
  >"$ROOT/logs/mock.log" 2>&1 &
echo $! >"$MOCKPID"

for _ in $(seq 1 50); do
  if curl -fsS "$ADMIN_HTTP/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
curl -fsS "$ADMIN_HTTP/health" >/dev/null
pass "mock health"

# --- correct paths ---
out=$(expect_ok version version)
contains version "$ROOT/results/version.out" "Version"

out=$(expect_ok servers servers)
contains servers "$ROOT/results/servers.out" "admin"
contains servers "$ROOT/results/servers.out" "analysis"
contains servers "$ROOT/results/servers.out" "receiver"
contains servers "$ROOT/results/servers.out" "127.0.0.1"
pass "servers table"

out=$(expect_ok servers-json servers -o json)
contains servers-json "$ROOT/results/servers-json.out" '"role"'
pass "servers json"

out=$(expect_ok summary summary --active-within 24h --switch-within 24h)
contains summary "$ROOT/results/summary.out" "admin"
contains summary "$ROOT/results/summary.out" "mysql"
contains summary "$ROOT/results/summary.out" "failed"
contains summary "$ROOT/results/summary.out" "success"
# fixtures: 1 success + 1 failed post-switch; notify must not bump success to 2
python3 - <<'PY'
import re
from pathlib import Path
text = Path("/tmp/cli-sandbox/results/summary.out").read_text()
m = re.search(r"^success\s+(\d+)\s*$", text, re.M)
if not m or m.group(1) != "1":
    raise SystemExit(f"FAIL summary success count want 1 (notify excluded), got: {m}")
print("PASS summary notify excluded")
PY
pass "summary happy"

out=$(expect_ok switch-queue switch-queue --app 1001)
contains switch-queue "$ROOT/results/switch-queue.out" "101"
contains switch-queue "$ROOT/results/switch-queue.out" "102"
contains switch-queue "$ROOT/results/switch-queue.out" "103"
# same UID multi-instance
contains switch-queue "$ROOT/results/switch-queue.out" "3306"
contains switch-queue "$ROOT/results/switch-queue.out" "3307"
pass "switch-queue multi UID / multi instance"

out=$(expect_ok switch-queue-json switch-queue --app 1001 -o json --limit 1)
contains switch-queue-json "$ROOT/results/switch-queue-json.out" "next_cursor"
contains switch-queue-json "$ROOT/results/switch-queue-json.out" "has_more"
pass "switch-queue json page"

CURSOR=$(python3 - <<'PY'
import json, pathlib
raw = pathlib.Path("/tmp/cli-sandbox/results/switch-queue-json.out").read_text()
data = json.loads(raw)
print(data.get("next_cursor") or "")
PY
)
[[ -n "$CURSOR" ]] || fail "missing next_cursor"
out=$(expect_ok switch-queue-page2 switch-queue --app 1001 -o json --limit 1 --cursor "$CURSOR")
contains switch-queue-page2 "$ROOT/results/switch-queue-page2.out" "items"
pass "switch-queue cursor page2"

out=$(expect_ok switch-queue-filter switch-queue --app 1001 --ip 127.0.0.1 --port 3306)
contains switch-queue-filter "$ROOT/results/switch-queue-filter.out" "127.0.0.1"
if grep -qF '::1' "$ROOT/results/switch-queue-filter.out"; then
  fail "filtered queue must skip ::1 UID"
fi
pass "switch-queue ip/port filter skips other IP"

START=$(python3 - <<'PY'
from datetime import datetime, timezone, timedelta
print((datetime.now(timezone.utc)-timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"))
PY
)
out=$(expect_ok switch-queue-time switch-queue --app 1001 --start "$START")
contains switch-queue-time "$ROOT/results/switch-queue-time.out" "103"
pass "switch-queue start filter"

out=$(expect_ok switch-queue-empty switch-queue --app 1001 --ip 127.0.0.1 --port 59999 -o json)
contains switch-queue-empty "$ROOT/results/switch-queue-empty.out" '"items": []'
pass "switch-queue empty filter"

out=$(expect_ok switch-queue-all-jsonl switch-queue --app 1001 --all -o json --limit 1)
# JSON Lines: more than one JSON object line
python3 - <<'PY'
from pathlib import Path
lines=[ln for ln in Path("/tmp/cli-sandbox/results/switch-queue-all-jsonl.out").read_text().splitlines() if ln.strip()]
if len(lines) < 2:
    raise SystemExit(f"FAIL want JSONL multi lines, got {len(lines)}: {lines!r}")
import json
for ln in lines:
    json.loads(ln)
PY
pass "switch-queue --all jsonl"

out=$(expect_ok switch-log-api switch-log --sw-id 101 --ip 127.0.0.1 --port 3306)
contains switch-log-api "$ROOT/results/switch-log-api.out" "step-1"
pass "switch-log API"

out=$(expect_ok switch-log-storage switch-log --ip 127.0.0.1 --port 3306 --limit 1 -o json)
contains switch-log-storage "$ROOT/results/switch-log-storage.out" "next_cursor"
CURSOR2=$(python3 - <<'PY'
import json, pathlib
print(json.loads(pathlib.Path("/tmp/cli-sandbox/results/switch-log-storage.out").read_text())["next_cursor"])
PY
)
out=$(expect_ok switch-log-storage-p2 switch-log --ip 127.0.0.1 --port 3306 --limit 1 --cursor "$CURSOR2" -o json)
pass "switch-log storage pagination"

out=$(expect_ok switch-log-biz switch-log --ip 127.0.0.1 --port 3306 --bk-biz-id 1001)
contains switch-log-biz "$ROOT/results/switch-log-biz.out" "log-10"
if grep -q 'log-other-biz' "$ROOT/results/switch-log-biz.out"; then
  fail "bk-biz-id filter leaked other biz"
fi
pass "switch-log bk-biz-id"

out=$(expect_ok switch-log-all switch-log --ip 127.0.0.1 --port 3306 --all --limit 2)
contains switch-log-all "$ROOT/results/switch-log-all.out" "log-10"
pass "switch-log --all"

out=$(expect_ok status status --ip 127.0.0.1 --port 3306)
contains status "$ROOT/results/status.out" "default"
contains status "$ROOT/results/status.out" "heartbeat"
contains status "$ROOT/results/status.out" "repldelay"
if grep -q 'gone' "$ROOT/results/status.out"; then
  fail "deleted_at row must be invisible"
fi
pass "status multi harvest"

out=$(expect_ok status-ht status --ip 127.0.0.1 --port 3306 --harvest-type heartbeat)
contains status-ht "$ROOT/results/status-ht.out" "heartbeat"
if grep -q 'default' "$ROOT/results/status-ht.out"; then
  fail "harvest-type filter leaked default"
fi
pass "status harvest-type"

out=$(expect_ok status-raw status --ip 127.0.0.1 --port 3306 --raw -o json)
contains status-raw "$ROOT/results/status-raw.out" '"host"'
contains status-raw "$ROOT/results/status-raw.out" '"data"'
pass "status raw json"

out=$(expect_ok status-cloud status --ip 127.0.0.1 --port 3306 --bk-cloud-id 1 -o json)
# cloud 1 has redis row on same ip/port only for machine-b seed with port 3306 cloud 1
contains status-cloud "$ROOT/results/status-cloud.out" "redis"
pass "status bk-cloud-id"

out=$(expect_ok probe-version probe-version --active-within 24h)
contains probe-version "$ROOT/results/probe-version.out" "1.0.0"
contains probe-version "$ROOT/results/probe-version.out" "1.0.1"
pass "probe-version aggregate"

out=$(expect_ok probe-unknown probe-version --active-within 0)
contains probe-unknown "$ROOT/results/probe-unknown.out" "(unknown)"
pass "probe-version unknown + active-within 0"

out=$(expect_ok probe-filter probe-version --version 1.0.0 --active-within 24h)
contains probe-filter "$ROOT/results/probe-filter.out" "1.0.0"
if grep -q '1.0.1' "$ROOT/results/probe-filter.out"; then
  fail "version filter leaked 1.0.1"
fi
pass "probe-version --version"

out=$(expect_ok probe-list probe-version --list --limit 1 -o json --active-within 24h)
contains probe-list "$ROOT/results/probe-list.out" "next_cursor"
pass "probe-version --list page"

out=$(expect_ok probe-cloud probe-version --bk-cloud-id 1 --active-within 24h)
contains probe-cloud "$ROOT/results/probe-cloud.out" "1.0.1"
pass "probe-version bk-cloud-id"

# flag / env override
"$CLI" -c /dev/null --admin-endpoint http://127.0.0.1:15060 servers \
  >"$ROOT/results/flag-admin.out" 2>"$ROOT/logs/flag-admin.err" || fail "flag admin"
contains flag-admin "$ROOT/results/flag-admin.out" "admin"
pass "flag --admin-endpoint"

DBHACLI_ADMIN_ENDPOINT=http://127.0.0.1:15060 \
DBHACLI_STORAGE_ENDPOINT="$MYSQL_ADDR" \
DBHACLI_STORAGE_USER=sandbox \
DBHACLI_STORAGE_PASSWORD="$PASS" \
  "$CLI" -c /dev/null status --ip 127.0.0.1 --port 3306 \
  >"$ROOT/results/env-override.out" 2>"$ROOT/logs/env-override.err" || fail "env override"
contains env-override "$ROOT/results/env-override.out" "default"
pass "env DBHACLI_* override"

# shell pipe + next
printf '%s\n' \
  '' \
  '# comment' \
  'switch-queue --app 1001 --limit 1' \
  'next' \
  'exit' \
  | "$CLI" -c "$CFG" shell >"$ROOT/results/shell-next.out" 2>"$ROOT/logs/shell-next.err" || fail "shell next"
contains shell-next "$ROOT/results/shell-next.out" "103"
pass "shell next pagination"

# root help non-tty
if ! "$CLI" -c "$CFG" >"$ROOT/results/root-help.out" 2>"$ROOT/logs/root-help.err"; then
  fail "root help should exit 0"
fi
contains root-help "$ROOT/results/root-help.out" "Inspect"
pass "root non-tty help"

# --- unexpected paths ---
expect_fail bad-admin "admin" -- servers --admin-endpoint http://127.0.0.1:1
expect_fail bad-storage "storage" -- status --storage-endpoint 127.0.0.1:1 --ip 127.0.0.1 --port 3306

control /control/admin/mode --data 'http_500'
expect_fail admin-http500 "http_status" -- servers
control /control/admin/mode --data 'ok'

control /control/admin/mode --data 'biz_code_fail'
expect_fail admin-bizcode "code: 1" -- servers
control /control/admin/mode --data 'ok'

control /control/mysql/stop
set +e
run_cli summary --active-within 24h --switch-within 24h \
  >"$ROOT/results/summary-mysql-down.out" 2>"$ROOT/logs/summary-mysql-down.err"
rc=$?
set -e
[[ "$rc" -ne 0 ]] || fail "summary mysql down should fail"
contains summary-mysql-down "$ROOT/results/summary-mysql-down.out" "admin"
contains summary-mysql-down "$ROOT/logs/summary-mysql-down.err" "summary incomplete"
pass "summary half-fail mysql"
control /control/mysql/start
sleep 0.3

control /control/admin/mode --data 'http_500'
set +e
run_cli summary --active-within 24h --switch-within 24h \
  >"$ROOT/results/summary-admin-down.out" 2>"$ROOT/logs/summary-admin-down.err"
rc=$?
set -e
[[ "$rc" -ne 0 ]] || fail "summary admin down should fail"
contains summary-admin-down "$ROOT/logs/summary-admin-down.err" "summary incomplete"
pass "summary half-fail admin"
control /control/admin/mode --data 'ok'

expect_fail bad-output "output" -- version -o xml
expect_fail bad-admin-timeout "timeout" -- servers --admin-timeout notaduration
expect_fail bad-storage-timeout "timeout" -- status --storage-timeout nope --ip 127.0.0.1 --port 3306

set +e
"$CLI" -c "$CFG_BAD_YAML" servers >"$ROOT/results/bad-yaml.out" 2>"$ROOT/logs/bad-yaml.err"
rc=$?
set -e
[[ "$rc" -ne 0 ]] || fail "bad yaml should fail"
pass "bad yaml"

expect_fail missing-app "app" -- switch-queue
expect_fail bad-start "RFC3339" -- switch-queue --app 1001 --start "2026-01-01"
expect_fail switch-log-need-ip "ip" -- switch-log
expect_fail switch-log-neg-swid "sw-id" -- switch-log --sw-id -1 --ip 127.0.0.1 --port 3306
expect_fail switch-log-swid-cursor "cursor" -- switch-log --sw-id 101 --ip 127.0.0.1 --port 3306 --cursor abc
expect_fail status-need-ip "ip" -- status
out=$(expect_ok status-miss status --ip 127.0.0.1 --port 59999)
contains status-miss "$ROOT/results/status-miss.out" "no status found"
pass "status miss message"

expect_fail probe-cursor-nolist "list" -- probe-version --cursor abc
expect_fail probe-neg-active "active-within" -- probe-version --active-within -1s
expect_fail summary-bad-window "positive" -- summary --active-within 0s --switch-within 1h
expect_fail bad-limit "limit" -- switch-queue --app 1001 --limit 0
expect_fail bad-limit-hi "limit" -- switch-queue --app 1001 --limit 1001
expect_fail bad-cursor "cursor" -- switch-queue --app 1001 --cursor '!!!'

# cross-command cursor reuse
CROSS=$(python3 - <<'PY'
import json, pathlib
print(json.loads(pathlib.Path("/tmp/cli-sandbox/results/switch-log-storage.out").read_text())["next_cursor"])
PY
)
expect_fail cross-cursor "cursor" -- switch-queue --app 1001 --cursor "$CROSS"

# shell next without history / no more / line fail continue
set +e
printf '%s\n' 'next' 'servers' \
  | "$CLI" -c "$CFG" shell >"$ROOT/results/shell-no-prev.out" 2>"$ROOT/logs/shell-no-prev.err"
rc=$?
set -e
[[ "$rc" -ne 0 ]] || fail "shell no previous should fail overall"
contains shell-no-prev "$ROOT/logs/shell-no-prev.err" "no previous paginated command"
contains shell-no-prev "$ROOT/results/shell-no-prev.out" "admin"
pass "shell continue after line fail + no previous"

set +e
printf '%s\n' 'switch-queue --app 1001 --limit 100' 'next' \
  | "$CLI" -c "$CFG" shell >"$ROOT/results/shell-nomore.out" 2>"$ROOT/logs/shell-nomore.err"
rc=$?
set -e
contains shell-nomore "$ROOT/results/shell-nomore.out" "no more results"
pass "shell no more results"

# config world-readable warning
set +e
"$CLI" -c "$CFG_WORLD" servers >"$ROOT/results/world-cfg.out" 2>"$ROOT/logs/world-cfg.err"
rc=$?
set -e
[[ "$rc" -eq 0 ]] || fail "world cfg should still run"
contains world-cfg "$ROOT/logs/world-cfg.err" "recommended: 0600"
pass "world-readable config warning"

set +e
"$CLI" -c "$CFG_NO_ADMIN" servers >"$ROOT/results/no-admin.out" 2>"$ROOT/logs/no-admin.err"
rc=$?
set -e
[[ "$rc" -ne 0 ]] || fail "missing admin.endpoint should fail"
pass "missing admin.endpoint"

set +e
"$CLI" -c "$CFG_NO_STORAGE_USER" status --ip 127.0.0.1 --port 3306 \
  >"$ROOT/results/no-user.out" 2>"$ROOT/logs/no-user.err"
rc=$?
set -e
[[ "$rc" -ne 0 ]] || fail "missing storage.user should fail"
pass "missing storage.user"

# password must not appear in mock/cli logs
if grep -R --fixed-strings -- "$PASS" "$ROOT/logs" >/dev/null 2>&1; then
  fail "sandbox password leaked into logs"
fi
pass "logs have no plaintext password"

control /control/reset
pass "control reset"

echo "ALL PASS" | tee -a "$RESULT"
