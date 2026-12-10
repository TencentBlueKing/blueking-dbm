#!/usr/bin/env bash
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

# Target-service, process-isolation, cron-lock and regression tests for
# start-server.sh / stop-server.sh.
#
# Run: scripts/tests/test-server-start-stop-target-services.sh
# Builds the compiled stub in testdata/fake-server so /proc/<pid>/{comm,exe,cmdline}
# match real dbha-{admin,receiver,analysis} processes, while crontab is mocked
# through PATH so the real user crontab is never touched.

# Deliberately no "set -e": a failing assertion must not abort the run, and
# cleanup must always execute.
set -uo pipefail

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPTS_DIR="$(cd "${SELF_DIR}/.." && pwd)"
MODULE_DIR="$(cd "${SCRIPTS_DIR}/.." && pwd)"

TESTS_RUN=0
TESTS_FAILED=0

TMPROOT="$(mktemp -d)"
LIVE_TEST_PIDS=()

cleanup_all() {
    local p
    for p in "${LIVE_TEST_PIDS[@]:-}"; do
        [ -n "$p" ] && kill -KILL "$p" 2>/dev/null || true
    done
    if [ -d "${TMPROOT}/install/bin" ]; then
        local svc expected_exe pid
        for svc in admin receiver analysis; do
            expected_exe="$(readlink -f "${TMPROOT}/install/bin/dbha-${svc}" 2>/dev/null || true)"
            [ -n "$expected_exe" ] || continue
            while IFS= read -r pid; do
                [ -n "$pid" ] || continue
                if [ "$(readlink -f "/proc/${pid}/exe" 2>/dev/null || true)" = "$expected_exe" ]; then
                    kill -KILL "$pid" 2>/dev/null || true
                fi
            done < <(pgrep -x "dbha-${svc}" 2>/dev/null || true)
        done
    fi
    rm -rf "$TMPROOT"
}
trap cleanup_all EXIT

ok() {
    TESTS_RUN=$(( TESTS_RUN + 1 ))
    printf 'ok   %s\n' "$1"
}

fail() {
    TESTS_RUN=$(( TESTS_RUN + 1 ))
    TESTS_FAILED=$(( TESTS_FAILED + 1 ))
    printf 'FAIL %s\n' "$1"
    if [ -n "${2:-}" ]; then
        printf '     %s\n' "$2"
    fi
}

assert_eq() {
    if [ "$2" = "$3" ]; then
        ok "$1"
    else
        fail "$1" "want: [${2}] got: [${3}]"
    fi
}

assert_rc_nonzero() {
    if [ "$2" != "0" ]; then
        ok "$1"
    else
        fail "$1" "want non-zero rc, got 0"
    fi
}

assert_contains() {
    if grep -Fq "$3" "$2" 2>/dev/null; then
        ok "$1"
    else
        fail "$1" "missing [${3}] in ${2}"
    fi
}

if ! command -v go >/dev/null 2>&1; then
    echo "go toolchain required to build fake-server stub" >&2
    exit 1
fi

FAKE_SERVER_BIN="${TMPROOT}/fake-server"
if ! (cd "$MODULE_DIR" && GOWORK=off go build -o "$FAKE_SERVER_BIN" ./scripts/tests/testdata/fake-server); then
    echo "build fake-server stub failed" >&2
    exit 1
fi

ROOT="${TMPROOT}/install"
MOCKBIN="${TMPROOT}/bin"
mkdir -p "${ROOT}/bin" "${ROOT}/etc" "${ROOT}/lib" "${ROOT}/pids" "$MOCKBIN"

cp "${SCRIPTS_DIR}/start-server.sh" "${SCRIPTS_DIR}/stop-server.sh" "${ROOT}/"
cp "${SCRIPTS_DIR}/lib/guard-utils.sh" "${ROOT}/lib/"

for svc in admin receiver analysis; do
    cp "$FAKE_SERVER_BIN" "${ROOT}/bin/dbha-${svc}"
    chmod +x "${ROOT}/bin/dbha-${svc}"
    : > "${ROOT}/etc/${svc}.yaml"
done

export DBHA_LOG_ROOT="${TMPROOT}/logs"
export MOCK_CRONTAB_FILE="${TMPROOT}/crontab.store"
export MOCK_CRONTAB_FAIL_WRITE=0
export FAKE_SERVER_CALL_LOG="${ROOT}/calls.log"
export FAKE_SERVER_ORDER_LOG="${ROOT}/order.log"
export FAKE_SERVER_CRON_SNAPSHOT_SRC="$MOCK_CRONTAB_FILE"
: > "$MOCK_CRONTAB_FILE"

cat > "${MOCKBIN}/crontab" <<'MOCK'
#!/usr/bin/env bash
store="${MOCK_CRONTAB_FILE}"
case "${1:-}" in
    -l)
        if [ -s "$store" ]; then
            cat "$store"
        else
            echo "no crontab for tester" >&2
            exit 1
        fi
        ;;
    -)
        if [ "${MOCK_CRONTAB_FAIL_WRITE:-0}" = "1" ]; then
            echo "crontab write simulated failure" >&2
            exit 1
        fi
        if [ -n "${MOCK_CRONTAB_WRITE_SLEEP_MS:-}" ]; then
            sleep "0.$(printf '%03d' "${MOCK_CRONTAB_WRITE_SLEEP_MS}")" 2>/dev/null || sleep 1
        fi
        cat > "$store"
        ;;
    *)
        exit 1
        ;;
esac
MOCK
chmod +x "${MOCKBIN}/crontab"
ORIG_PATH="${MOCKBIN}:${PATH}"
PATH="$ORIG_PATH"
export PATH

# Build a deterministic PATH shadow without flock to force the lockdir fallback.
build_path_without_flock() {
    local shadow_dir="${TMPROOT}/no-flock-bin"
    local IFS_SAVE="$IFS" dir entry base

    rm -rf "$shadow_dir"
    mkdir -p "$shadow_dir"
    IFS=':'
    for dir in $ORIG_PATH; do
        [ -d "$dir" ] || continue
        for entry in "${dir}"/*; do
            [ -e "$entry" ] || continue
            base="$(basename "$entry")"
            [ "$base" = "flock" ] && continue
            [ -e "${shadow_dir}/${base}" ] && continue
            ln -s "$entry" "${shadow_dir}/${base}" 2>/dev/null || true
        done
    done
    IFS="$IFS_SAVE"
    echo "$shadow_dir"
}

NO_FLOCK_PATH="$(build_path_without_flock)"

kill_all_install_procs() {
    local svc expected_exe pid
    for svc in admin receiver analysis; do
        expected_exe="$(readlink -f "${ROOT}/bin/dbha-${svc}" 2>/dev/null || true)"
        [ -n "$expected_exe" ] || continue
        while IFS= read -r pid; do
            [ -n "$pid" ] || continue
            if [ "$(readlink -f "/proc/${pid}/exe" 2>/dev/null || true)" = "$expected_exe" ]; then
                kill -KILL "$pid" 2>/dev/null || true
                wait "$pid" 2>/dev/null || true
            fi
        done < <(pgrep -x "dbha-${svc}" 2>/dev/null || true)
        rm -f "${ROOT}/pids/${svc}.pid"
    done
}

reset_state() {
    kill_all_install_procs
    : > "$FAKE_SERVER_CALL_LOG"
    : > "$FAKE_SERVER_ORDER_LOG"
    : > "$MOCK_CRONTAB_FILE"
    rm -rf "$DBHA_LOG_ROOT"
    mkdir -p "$DBHA_LOG_ROOT"
    rm -f "${ROOT}/fail-admin" "${ROOT}/fail-receiver" "${ROOT}/fail-analysis"
    export FAKE_SERVER_SLEEP_MS=""
    export FAKE_SERVER_HOLD=""
    export FAKE_SERVER_IGNORE_TERM=""
    export MOCK_CRONTAB_FAIL_WRITE=0
    export MOCK_CRONTAB_WRITE_SLEEP_MS=""
    unset DBHA_SERVER_PROC_ROOT DBHA_CRON_LOCK_WAIT DBHA_CRON_LOCK_STALE_SECS
    PATH="$ORIG_PATH"
    export PATH
    chmod +x "${ROOT}/bin/dbha-admin" "${ROOT}/bin/dbha-receiver" "${ROOT}/bin/dbha-analysis"
    : > "${TMPROOT}/stdout.log"
    : > "${TMPROOT}/stderr.log"
}

run_start() {
    ( cd "$ROOT" && ./start-server.sh "$@" >"${TMPROOT}/stdout.log" 2>"${TMPROOT}/stderr.log" )
}

run_stop() {
    ( cd "$ROOT" && ./stop-server.sh "$@" >"${TMPROOT}/stdout.log" 2>"${TMPROOT}/stderr.log" )
}

called_set() {
    awk '{print $1}' "$FAKE_SERVER_CALL_LOG" 2>/dev/null | sort -u | paste -sd' ' -
}

called_seq() {
    awk -v subcmd="$1" '$2 == subcmd {print $1}' "$FAKE_SERVER_CALL_LOG" 2>/dev/null | paste -sd'>' -
}

call_count() {
    grep -c "^$1 $2" "$FAKE_SERVER_CALL_LOG" 2>/dev/null || true
}

cron_has() {
    if grep -q "$1" "$MOCK_CRONTAB_FILE" 2>/dev/null; then
        echo yes
    else
        echo no
    fi
}

seed_cron_all() {
    cat > "$MOCK_CRONTAB_FILE" <<'EOF'
* * * * * seed # DBHA_V2_SERVER_GUARD_ADMIN
* * * * * seed # DBHA_V2_SERVER_GUARD_RECEIVER
* * * * * seed # DBHA_V2_SERVER_GUARD_ANALYSIS
EOF
}

count_live_svc_procs() {
    local svc="$1"
    local expected_exe pid n=0
    expected_exe="$(readlink -f "${ROOT}/bin/dbha-${svc}")"
    while IFS= read -r pid; do
        [ -n "$pid" ] || continue
        if [ "$(readlink -f "/proc/${pid}/exe" 2>/dev/null || true)" = "$expected_exe" ]; then
            n=$(( n + 1 ))
        fi
    done < <(pgrep -x "dbha-${svc}" 2>/dev/null || true)
    echo "$n"
}

now_ms() {
    date +%s%3N
}

echo "=== U. unit checks: service validation and cmdline classifier ==="

(
    # shellcheck source=../start-server.sh
    source "${ROOT}/start-server.sh"
    is_valid_service "admin" && echo "ok-admin" || echo "bad-admin"
    is_valid_service "admin receiver" && echo "bad-space" || echo "ok-space-rejected"
    is_valid_service "receiver analysis" && echo "bad-space2" || echo "ok-space2-rejected"
    is_valid_service "*" && echo "bad-glob" || echo "ok-glob-rejected"
) > "${TMPROOT}/unit-svc.out"
assert_contains "U1 admin accepted" "${TMPROOT}/unit-svc.out" "ok-admin"
assert_contains "U2 internal space 'admin receiver' rejected" "${TMPROOT}/unit-svc.out" "ok-space-rejected"
assert_contains "U3 internal space 'receiver analysis' rejected" "${TMPROOT}/unit-svc.out" "ok-space2-rejected"
assert_contains "U4 glob '*' rejected" "${TMPROOT}/unit-svc.out" "ok-glob-rejected"

check_tokens_kind() {
    local label="$1" want="$2"
    shift 2
    local got_start got_stop
    got_start="$(
        # shellcheck source=../start-server.sh
        source "${ROOT}/start-server.sh"
        server_cmdline_kind_from_tokens "$@"
    )"
    got_stop="$(
        # shellcheck source=../stop-server.sh
        source "${ROOT}/stop-server.sh"
        server_cmdline_kind_from_tokens "$@"
    )"
    assert_eq "${label} (start-server.sh)" "$want" "$got_start"
    assert_eq "${label} (stop-server.sh)" "$want" "$got_stop"
}

start_fn_defs="$(
    # shellcheck source=../start-server.sh
    source "${ROOT}/start-server.sh"
    declare -f server_cmdline_kind_from_tokens classify_server_pid
)"
stop_fn_defs="$(
    # shellcheck source=../stop-server.sh
    source "${ROOT}/stop-server.sh"
    declare -f server_cmdline_kind_from_tokens classify_server_pid
)"
assert_eq "U4b classifier function definitions stay identical across start/stop" \
    "$start_fn_defs" "$stop_fn_defs"

check_tokens_kind "U5 guard with ./etc" "guard" "/opt/dbha/bin/dbha-admin" "daemon-start" "-c" "./etc/admin.yaml"
check_tokens_kind "U6 guard without ./ prefix" "guard" "/opt/dbha/bin/dbha-admin" "daemon-start" "-c" "etc/admin.yaml"
check_tokens_kind "U7 guard with --config=" "guard" "/opt/dbha/bin/dbha-admin" \
    "daemon-start" "--config=./etc/admin.yaml"
check_tokens_kind "U8 bare worker" "worker" "/opt/dbha/bin/dbha-admin"
check_tokens_kind "U9 worker with -c" "worker" "/opt/dbha/bin/dbha-admin" "-c" "./etc/admin.yaml"
check_tokens_kind "U10 migrate is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" \
    "migrate" "-c" "./etc/admin.yaml" "--type" "all"
check_tokens_kind "U11 health is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" "health" "-j"
check_tokens_kind "U12 reload is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" "reload" "-c" "./etc/admin.yaml"
check_tokens_kind "U13 stop is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" "stop" "-c" "./etc/admin.yaml"
check_tokens_kind "U14 version is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" "version"
check_tokens_kind "U15 dangling -c is unknown" "unknown" "/opt/dbha/bin/dbha-admin" "-c"
check_tokens_kind "U16 start bare is worker" "worker" "/opt/dbha/bin/dbha-admin" "start"
check_tokens_kind "U17 start with -c is worker" "worker" "/opt/dbha/bin/dbha-admin" \
    "start" "-c" "./etc/admin.yaml"
check_tokens_kind "U18 start after -c is worker" "worker" "/opt/dbha/bin/dbha-admin" \
    "-c" "./etc/admin.yaml" "start"
check_tokens_kind "U19 attached -c<path> is worker" "worker" "/opt/dbha/bin/dbha-admin" "-c./etc/admin.yaml"
check_tokens_kind "U20 attached -c=<path> is worker" "worker" "/opt/dbha/bin/dbha-admin" "-c=./etc/admin.yaml"
check_tokens_kind "U21 empty -c= is unknown" "unknown" "/opt/dbha/bin/dbha-admin" "-c="
check_tokens_kind "U22 empty --config= is unknown" "unknown" "/opt/dbha/bin/dbha-admin" "--config="
check_tokens_kind "U23 help subcmd is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" "help" "daemon-start"
check_tokens_kind "U24 --help flag is mgmt" "mgmt" "/opt/dbha/bin/dbha-admin" "daemon-start" "--help"
check_tokens_kind "U25 --help with bogus flag is unknown" "unknown" "/opt/dbha/bin/dbha-admin" \
    "daemon-start" "--help" "--bogus"
check_tokens_kind "U26 start mixed with daemon-start is unknown" "unknown" "/opt/dbha/bin/dbha-admin" \
    "start" "daemon-start"
check_tokens_kind "U27 restart is unknown" "unknown" "/opt/dbha/bin/dbha-admin" "restart"
check_tokens_kind "U28 unknown subcommand is unknown" "unknown" "/opt/dbha/bin/dbha-admin" "unknown-subcmd"

echo "=== S. start-server.sh target services, serial default & parallel explicit ==="

reset_state
run_start --service receiver
assert_eq "S1 single start rc" 0 $?
assert_eq "S1 only receiver started" "receiver" "$(called_set)"
assert_eq "S1 receiver cron registered" yes "$(cron_has DBHA_V2_SERVER_GUARD_RECEIVER)"
assert_eq "S1 admin cron untouched" no "$(cron_has DBHA_V2_SERVER_GUARD_ADMIN)"

reset_state
run_start --service "receiver, admin"
assert_eq "S2 comma list with spaces rc" 0 $?
assert_eq "S2 receiver and admin started" "admin receiver" "$(called_set)"
assert_eq "S2 analysis cron untouched" no "$(cron_has DBHA_V2_SERVER_GUARD_ANALYSIS)"

reset_state
run_start --service receiver --service receiver,admin
assert_eq "S3 repeated --service rc" 0 $?
assert_eq "S3 receiver de-duplicated" 1 "$(call_count receiver daemon-start)"
assert_eq "S3 admin started once" 1 "$(call_count admin daemon-start)"

reset_state
export FAKE_SERVER_SLEEP_MS=250
start_ms="$(now_ms)"
run_start
rc_serial_start=$?
elapsed_ms=$(( $(now_ms) - start_ms ))
export FAKE_SERVER_SLEEP_MS=""
assert_eq "S4 default start rc" 0 "$rc_serial_start"
assert_eq "S4 default serial order admin->receiver->analysis" "admin>receiver>analysis" "$(called_seq daemon-start)"
if [ "$elapsed_ms" -ge 700 ]; then
    ok "S4 default start ran serially (${elapsed_ms}ms >= 700ms)"
else
    fail "S4 default start ran serially (${elapsed_ms}ms >= 700ms)"
fi

reset_state
run_start --from-cron --service receiver
assert_eq "S5 from-cron single start rc" 0 $?
assert_eq "S5 from-cron does not register cron" no "$(cron_has DBHA_V2_SERVER_GUARD_RECEIVER)"

reset_state
run_start --from-cron
assert_eq "S5b from-cron without --service falls back to all rc" 0 $?
assert_eq "S5b from-cron without --service serial order" "admin>receiver>analysis" "$(called_seq daemon-start)"
assert_eq "S5b from-cron without --service writes no cron" no "$(cron_has DBHA_V2_SERVER_GUARD)"

reset_state
export FAKE_SERVER_SLEEP_MS=1000
start_ms="$(now_ms)"
run_start --service admin,receiver,analysis
rc_parallel_start=$?
elapsed_ms=$(( $(now_ms) - start_ms ))
export FAKE_SERVER_SLEEP_MS=""
assert_eq "S6 explicit multi-service parallel start rc" 0 "$rc_parallel_start"
assert_eq "S6 parallel start covers all targets" "admin analysis receiver" "$(called_set)"
if [ "$elapsed_ms" -lt 2500 ]; then
    ok "S6 parallel start elapsed ${elapsed_ms}ms < 2500ms"
else
    fail "S6 parallel start elapsed ${elapsed_ms}ms < 2500ms"
fi

reset_state
: > "${ROOT}/fail-admin"
run_start --service admin,receiver
assert_rc_nonzero "S7 one failed start makes rc non-zero" $?
assert_eq "S7 other target still attempted" "admin receiver" "$(called_set)"
assert_contains "S7 failure names the service" "${TMPROOT}/stderr.log" "service: admin"
assert_contains "S7 failure summary" "${TMPROOT}/stderr.log" "some services failed, count: 1"

expect_start_invalid() {
    local name="$1"
    shift
    reset_state
    run_start "$@"
    assert_rc_nonzero "${name} rc non-zero" $?
    assert_eq "${name} starts nothing" "" "$(called_set)"
}

expect_start_invalid "S8 missing --service value" --service
expect_start_invalid "S9 --service followed by flag" --service --from-cron
expect_start_invalid "S10 empty list item" --service receiver,,admin
expect_start_invalid "S11 only separators" --service ,
expect_start_invalid "S12 unknown service" --service badsvc
expect_start_invalid "S13 unknown argument" --bogus
expect_start_invalid "S14 space-joined services 'admin receiver'" --service "admin receiver"
expect_start_invalid "S15 space-joined services 'receiver analysis'" --service "receiver analysis"
expect_start_invalid "S16 glob '*' rejected" --service "*"

echo "=== T. stop-server.sh target services, cron-first order & error propagation ==="

reset_state
run_start >/dev/null 2>&1
: > "$FAKE_SERVER_CALL_LOG"
run_stop --service admin
assert_eq "T1 single stop rc" 0 $?
assert_eq "T1 only admin stopped" "admin" "$(called_set)"
assert_eq "T1 admin processes gone" "0" "$(count_live_svc_procs admin)"
assert_eq "T1 receiver still alive" "2" "$(count_live_svc_procs receiver)"
assert_eq "T1 admin cron removed" no "$(cron_has DBHA_V2_SERVER_GUARD_ADMIN)"
assert_eq "T1 receiver cron kept" yes "$(cron_has DBHA_V2_SERVER_GUARD_RECEIVER)"
assert_eq "T1 analysis cron kept" yes "$(cron_has DBHA_V2_SERVER_GUARD_ANALYSIS)"
assert_contains "T1 cron marker removed BEFORE stop binary ran" "$FAKE_SERVER_ORDER_LOG" "admin cron_at_stop:absent"

reset_state
run_start >/dev/null 2>&1
: > "$FAKE_SERVER_CALL_LOG"
run_stop --service admin,receiver
assert_eq "T2 multi stop rc" 0 $?
assert_eq "T2 only targets stopped" "admin receiver" "$(called_set)"
assert_eq "T2 admin processes gone" "0" "$(count_live_svc_procs admin)"
assert_eq "T2 receiver processes gone" "0" "$(count_live_svc_procs receiver)"
assert_eq "T2 analysis processes untouched" "2" "$(count_live_svc_procs analysis)"
assert_eq "T2 analysis cron kept" yes "$(cron_has DBHA_V2_SERVER_GUARD_ANALYSIS)"

reset_state
run_stop --service receiver,receiver
assert_eq "T3 duplicate stop rc" 0 $?
assert_eq "T3 receiver de-duplicated" 1 "$(call_count receiver stop)"

reset_state
seed_cron_all
export FAKE_SERVER_SLEEP_MS=250
start_ms="$(now_ms)"
run_stop
rc_serial_stop=$?
elapsed_ms=$(( $(now_ms) - start_ms ))
export FAKE_SERVER_SLEEP_MS=""
assert_eq "T4 default stop rc" 0 "$rc_serial_stop"
assert_eq "T4 default serial order admin->receiver->analysis" "admin>receiver>analysis" "$(called_seq stop)"
assert_eq "T4 all cron markers removed" no "$(cron_has DBHA_V2_SERVER_GUARD)"
if [ "$elapsed_ms" -ge 700 ]; then
    ok "T4 default stop ran serially (${elapsed_ms}ms >= 700ms)"
else
    fail "T4 default stop ran serially (${elapsed_ms}ms >= 700ms)"
fi

reset_state
chmod -x "${ROOT}/bin/dbha-admin"
run_stop --service admin,receiver
assert_rc_nonzero "T5 one failed stop makes rc non-zero" $?
assert_eq "T5 other target still attempted" "receiver" "$(called_set)"
assert_contains "T5 failure names the service" "${TMPROOT}/stderr.log" "service: admin"
assert_contains "T5 failure summary" "${TMPROOT}/stderr.log" "some services failed, count: 1"
chmod +x "${ROOT}/bin/dbha-admin"

expect_stop_invalid() {
    local name="$1"
    shift
    reset_state
    run_stop "$@"
    assert_rc_nonzero "${name} rc non-zero" $?
    assert_eq "${name} stops nothing" "" "$(called_set)"
}

expect_stop_invalid "T6 missing --service value" --service
expect_stop_invalid "T7 empty list item" --service receiver,,admin
expect_stop_invalid "T8 unknown service" --service badsvc
expect_stop_invalid "T9 unknown argument" --bogus
expect_stop_invalid "T10 space-joined services 'admin receiver'" --service "admin receiver"

echo "=== E. cron failure propagation (no silent exit 0) ==="

reset_state
export MOCK_CRONTAB_FAIL_WRITE=1
run_start --service admin
assert_rc_nonzero "E1 single start fails when crontab write fails" $?

reset_state
export MOCK_CRONTAB_FAIL_WRITE=1
run_start --service admin,receiver
assert_rc_nonzero "E2 parallel start fails when crontab write fails" $?
assert_contains "E2 parallel start reports failure summary" "${TMPROOT}/stderr.log" "some services failed"

reset_state
export MOCK_CRONTAB_FAIL_WRITE=1
run_start
assert_rc_nonzero "E3 default serial start fails when crontab write fails" $?

reset_state
seed_cron_all
export MOCK_CRONTAB_FAIL_WRITE=1
run_stop --service admin
assert_rc_nonzero "E4 single stop fails when crontab write fails" $?

reset_state
seed_cron_all
export MOCK_CRONTAB_FAIL_WRITE=1
run_stop --service admin,receiver
assert_rc_nonzero "E5 parallel stop fails when crontab write fails" $?

echo "=== P. real binary cmdline whitelist & unreadable fallback ==="

reset_state
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" migrate -c ./etc/admin.yaml --type all >/dev/null 2>&1 &
pid_migrate=$!
LIVE_TEST_PIDS+=("$pid_migrate")
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" health -j >/dev/null 2>&1 &
pid_health=$!
LIVE_TEST_PIDS+=("$pid_health")
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" reload -c ./etc/admin.yaml >/dev/null 2>&1 &
pid_reload=$!
LIVE_TEST_PIDS+=("$pid_reload")
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" version >/dev/null 2>&1 &
pid_version=$!
LIVE_TEST_PIDS+=("$pid_version")
sleep 0.2

run_start --service admin
assert_eq "P1 start succeeds alongside management subcommands" 0 $?
for pair in "migrate:${pid_migrate}" "health:${pid_health}" "reload:${pid_reload}" "version:${pid_version}"; do
    label="${pair%%:*}"
    mpid="${pair#*:}"
    if kill -0 "$mpid" 2>/dev/null; then
        ok "P1 ${label} process (${mpid}) survived start-server.sh"
    else
        fail "P1 ${label} process (${mpid}) survived start-server.sh"
    fi
done
assert_contains "P1 start logged skip reason for migrate" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" \
    "skip process, service: admin, pid: ${pid_migrate}, reason: cmdline not target shape"

run_stop --service admin
assert_eq "P2 stop succeeds without killing management subcommands" 0 $?
for pair in "migrate:${pid_migrate}" "health:${pid_health}" "reload:${pid_reload}" "version:${pid_version}"; do
    label="${pair%%:*}"
    mpid="${pair#*:}"
    if kill -0 "$mpid" 2>/dev/null; then
        ok "P2 ${label} process (${mpid}) survived stop-server.sh"
    else
        fail "P2 ${label} process (${mpid}) survived stop-server.sh"
    fi
done
assert_contains "P2 stop logged skip reason for migrate" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" \
    "skip process, service: admin, pid: ${pid_migrate}, reason: cmdline not target shape"
kill -KILL "$pid_migrate" "$pid_health" "$pid_reload" "$pid_version" 2>/dev/null || true
wait "$pid_migrate" "$pid_health" "$pid_reload" "$pid_version" 2>/dev/null || true

# Guard started without leading "./" in config path must still be recognised as guard.
reset_state
( cd "$ROOT" && ./bin/dbha-admin daemon-start -c etc/admin.yaml )
guard_pid_before="$(cat "${ROOT}/pids/admin.pid")"
: > "$FAKE_SERVER_CALL_LOG"
run_start --service admin
assert_eq "P3 start recognises guard with -c etc/admin.yaml" 0 $?
assert_eq "P3 guard was not restarted" "0" "$(call_count admin daemon-start)"
if kill -0 "$guard_pid_before" 2>/dev/null; then
    ok "P3 existing guard pid (${guard_pid_before}) kept alive"
else
    fail "P3 existing guard pid (${guard_pid_before}) kept alive"
fi

# Orphan worker recovery converts worker->guard+worker while leaving migrate untouched,
# and never touches a same-named dbha-admin running from another install root.
reset_state
OTHER_ROOT="${TMPROOT}/other-install"
mkdir -p "${OTHER_ROOT}/bin" "${OTHER_ROOT}/etc" "${OTHER_ROOT}/pids"
cp "$FAKE_SERVER_BIN" "${OTHER_ROOT}/bin/dbha-admin"
chmod +x "${OTHER_ROOT}/bin/dbha-admin"
: > "${OTHER_ROOT}/etc/admin.yaml"
( cd "$OTHER_ROOT" && ./bin/dbha-admin daemon-start -c ./etc/admin.yaml )
other_guard_pid="$(cat "${OTHER_ROOT}/pids/admin.pid")"
LIVE_TEST_PIDS+=("$other_guard_pid")

"${ROOT}/bin/dbha-admin" -c ./etc/admin.yaml >/dev/null 2>&1 &
orphan_worker_pid=$!
LIVE_TEST_PIDS+=("$orphan_worker_pid")
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" migrate -c ./etc/admin.yaml >/dev/null 2>&1 &
coexist_migrate_pid=$!
LIVE_TEST_PIDS+=("$coexist_migrate_pid")
sleep 0.2

run_start --service admin
assert_eq "P3b orphan worker recovery start rc" 0 $?
if ! kill -0 "$orphan_worker_pid" 2>/dev/null; then
    ok "P3b orphan worker (${orphan_worker_pid}) terminated during recovery"
else
    fail "P3b orphan worker (${orphan_worker_pid}) terminated during recovery"
fi
if kill -0 "$coexist_migrate_pid" 2>/dev/null; then
    ok "P3b migrate (${coexist_migrate_pid}) survived orphan worker recovery"
else
    fail "P3b migrate (${coexist_migrate_pid}) survived orphan worker recovery"
fi
if kill -0 "$other_guard_pid" 2>/dev/null; then
    ok "P3b other-install-root guard (${other_guard_pid}) untouched by start"
else
    fail "P3b other-install-root guard (${other_guard_pid}) untouched by start"
fi

run_stop --service admin
assert_eq "P3c stop with other-install-root guard alive rc" 0 $?
if kill -0 "$other_guard_pid" 2>/dev/null; then
    ok "P3c other-install-root guard (${other_guard_pid}) untouched by stop"
else
    fail "P3c other-install-root guard (${other_guard_pid}) untouched by stop"
fi
kill -KILL "$coexist_migrate_pid" "$other_guard_pid" 2>/dev/null || true
pkill -KILL -f "${OTHER_ROOT}/bin/dbha-admin" 2>/dev/null || true
rm -rf "$OTHER_ROOT"

# Fallback when /proc/<pid>/cmdline is unreadable or empty: conservative skip + log.
reset_state
"${ROOT}/bin/dbha-admin" -c ./etc/admin.yaml >/dev/null 2>&1 &
unreadable_pid=$!
LIVE_TEST_PIDS+=("$unreadable_pid")
sleep 0.2
FAKE_PROC="${TMPROOT}/fake-proc"
mkdir -p "${FAKE_PROC}/${unreadable_pid}"
# Leave cmdline empty (0 readable tokens) to deterministically simulate unreadable/empty /proc/<pid>/cmdline
# even when tests execute as root (root bypasses DAC chmod 000 on regular files).
: > "${FAKE_PROC}/${unreadable_pid}/cmdline"
export DBHA_SERVER_PROC_ROOT="$FAKE_PROC"
run_start --service admin
assert_eq "P4a start with unreadable cmdline skips target safely" 0 $?
if kill -0 "$unreadable_pid" 2>/dev/null; then
    ok "P4a process with unreadable cmdline survived start"
else
    fail "P4a process with unreadable cmdline survived start"
fi
assert_contains "P4a start logged unreadable cmdline reason" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" \
    "skip process, service: admin, pid: ${unreadable_pid}, reason: cmdline unreadable"
unset DBHA_SERVER_PROC_ROOT
run_stop --service admin >/dev/null 2>&1 || true

reset_state
"${ROOT}/bin/dbha-admin" -c ./etc/admin.yaml >/dev/null 2>&1 &
unreadable_pid=$!
LIVE_TEST_PIDS+=("$unreadable_pid")
sleep 0.2
FAKE_PROC="${TMPROOT}/fake-proc-stop"
mkdir -p "${FAKE_PROC}/${unreadable_pid}"
: > "${FAKE_PROC}/${unreadable_pid}/cmdline"
export DBHA_SERVER_PROC_ROOT="$FAKE_PROC"
run_stop --service admin
assert_eq "P4 stop with unreadable cmdline skips target safely" 0 $?
if kill -0 "$unreadable_pid" 2>/dev/null; then
    ok "P4 process with unreadable cmdline was not killed"
else
    fail "P4 process with unreadable cmdline was not killed"
fi
assert_contains "P4 logged unreadable cmdline reason" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" \
    "skip process, service: admin, pid: ${unreadable_pid}, reason: cmdline unreadable"
kill -KILL "$unreadable_pid" 2>/dev/null || true
wait "$unreadable_pid" 2>/dev/null || true

# Resident "start -c ..." process (review reproduction) is stopped by stop-server.sh
# and converted to guard+worker by start-server.sh.
reset_state
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" start -c ./etc/admin.yaml >/dev/null 2>&1 &
hold_start_pid=$!
LIVE_TEST_PIDS+=("$hold_start_pid")
sleep 0.2
run_stop --service admin
assert_eq "P5a stop terminates resident start -c process rc" 0 $?
if ! kill -0 "$hold_start_pid" 2>/dev/null; then
    ok "P5a resident start -c process (${hold_start_pid}) terminated by stop"
else
    fail "P5a resident start -c process (${hold_start_pid}) terminated by stop"
fi

reset_state
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" start -c ./etc/admin.yaml >/dev/null 2>&1 &
hold_start_pid2=$!
LIVE_TEST_PIDS+=("$hold_start_pid2")
sleep 0.2
: > "$FAKE_SERVER_CALL_LOG"
run_start --service admin
assert_eq "P5b start converts resident start -c process to guard+worker rc" 0 $?
if ! kill -0 "$hold_start_pid2" 2>/dev/null; then
    ok "P5b resident start -c process (${hold_start_pid2}) terminated during recovery"
else
    fail "P5b resident start -c process (${hold_start_pid2}) terminated during recovery"
fi
assert_eq "P5b guard+worker pair running" "2" "$(count_live_svc_procs admin)"

# Daemon-spawning "start -c ..." worker and SIGTERM-ignoring worker via SIGKILL fallback.
reset_state
( cd "$ROOT" && ./bin/dbha-admin start -c ./etc/admin.yaml )
spawned_worker_pid="$(cat "${ROOT}/pids/admin.pid")"
LIVE_TEST_PIDS+=("$spawned_worker_pid")
assert_eq "P6a start spawned background worker" "1" "$(count_live_svc_procs admin)"
run_stop --service admin
assert_eq "P6a stop terminates worker spawned by start rc" 0 $?
assert_eq "P6a spawned worker gone" "0" "$(count_live_svc_procs admin)"

reset_state
FAKE_SERVER_IGNORE_TERM=1 "${ROOT}/bin/dbha-admin" -c ./etc/admin.yaml >/dev/null 2>&1 &
stubborn_pid=$!
LIVE_TEST_PIDS+=("$stubborn_pid")
sleep 0.2
run_stop --service admin
assert_eq "P6b stop terminates SIGTERM-ignoring worker via SIGKILL rc" 0 $?
if ! kill -0 "$stubborn_pid" 2>/dev/null; then
    ok "P6b SIGTERM-ignoring worker (${stubborn_pid}) reaped before post-check"
else
    fail "P6b SIGTERM-ignoring worker (${stubborn_pid}) reaped before post-check"
fi

# Non-management unknown same-exe process: never killed, but stop-server.sh returns non-zero.
reset_state
FAKE_SERVER_HOLD=1 "${ROOT}/bin/dbha-admin" unknown-subcmd >/dev/null 2>&1 &
unknown_pid=$!
LIVE_TEST_PIDS+=("$unknown_pid")
sleep 0.2
run_stop --service admin
assert_rc_nonzero "P7 stop fails non-zero when unhandled same-exe process remains" $?
if kill -0 "$unknown_pid" 2>/dev/null; then
    ok "P7 unhandled same-exe process (${unknown_pid}) was not killed"
else
    fail "P7 unhandled same-exe process (${unknown_pid}) was not killed"
fi
assert_contains "P7 stop logged unhandled process error" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" \
    "stop failed, service: admin, pid: ${unknown_pid}, errmsg: unhandled process shape still running"
kill -KILL "$unknown_pid" 2>/dev/null || true
wait "$unknown_pid" 2>/dev/null || true

echo "=== L. lock safety & no-flock lockdir fallback ==="

# Symlink refusal on CRON_LOCK_FILE
reset_state
ln -s "${TMPROOT}/victim-file" "${DBHA_LOG_ROOT}/dbha-v2-crontab.lock"
run_start --service admin
assert_rc_nonzero "L1 start refuses symlink CRON_LOCK_FILE" $?
assert_contains "L1 start logs symlink refusal" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" "errmsg: symlink refused"

reset_state
seed_cron_all
ln -s "${TMPROOT}/victim-file" "${DBHA_LOG_ROOT}/dbha-v2-crontab.lock"
run_stop --service admin
assert_rc_nonzero "L2 stop refuses symlink CRON_LOCK_FILE" $?
assert_contains "L2 stop logs symlink refusal" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" "errmsg: symlink refused"

# Deterministic no-flock PATH shadow: verify flock is hidden and parallel crontab updates do not clobber.
reset_state
PATH="$NO_FLOCK_PATH"
export PATH
if command -v flock >/dev/null 2>&1; then
    fail "L3 PATH shadow hides flock"
else
    ok "L3 PATH shadow hides flock"
fi
export MOCK_CRONTAB_WRITE_SLEEP_MS=80
run_start --service admin,receiver,analysis
assert_eq "L3 parallel start without flock rc" 0 $?
assert_eq "L3 admin cron preserved without flock" yes "$(cron_has DBHA_V2_SERVER_GUARD_ADMIN)"
assert_eq "L3 receiver cron preserved without flock" yes "$(cron_has DBHA_V2_SERVER_GUARD_RECEIVER)"
assert_eq "L3 analysis cron preserved without flock" yes "$(cron_has DBHA_V2_SERVER_GUARD_ANALYSIS)"
if [ ! -e "${DBHA_LOG_ROOT}/dbha-v2-crontab.lock.d" ]; then
    ok "L3 lockdir cleaned up after parallel start"
else
    fail "L3 lockdir cleaned up after parallel start"
fi

run_stop --service admin,receiver
assert_eq "L4 parallel stop without flock rc" 0 $?
assert_eq "L4 admin cron removed without flock" no "$(cron_has DBHA_V2_SERVER_GUARD_ADMIN)"
assert_eq "L4 receiver cron removed without flock" no "$(cron_has DBHA_V2_SERVER_GUARD_RECEIVER)"
assert_eq "L4 analysis cron kept without flock" yes "$(cron_has DBHA_V2_SERVER_GUARD_ANALYSIS)"

# Lockdir timeout when held by a live process
reset_state
PATH="$NO_FLOCK_PATH"
export PATH
export DBHA_CRON_LOCK_WAIT=2
export DBHA_CRON_LOCK_STALE_SECS=120
LOCKDIR_PATH="${DBHA_LOG_ROOT}/dbha-v2-crontab.lock.d"
mkdir -p "$LOCKDIR_PATH"
printf '%s\n' "$$" > "${LOCKDIR_PATH}/pid"
date +%s > "${LOCKDIR_PATH}/ts"
start_ms="$(now_ms)"
run_start --service admin
rc_lock_timeout=$?
elapsed_ms=$(( $(now_ms) - start_ms ))
rm -rf "$LOCKDIR_PATH"
assert_rc_nonzero "L5 live lockdir causes timeout non-zero rc" "$rc_lock_timeout"
assert_contains "L5 lockdir timeout logged" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" "errmsg: lockdir timeout"
if [ "$elapsed_ms" -ge 1000 ] && [ "$elapsed_ms" -lt 6000 ]; then
    ok "L5 lockdir timeout respected budget (${elapsed_ms}ms)"
else
    fail "L5 lockdir timeout respected budget (${elapsed_ms}ms)"
fi

# Stale lockdir from a dead PID is reclaimed automatically
reset_state
PATH="$NO_FLOCK_PATH"
export PATH
sleep 0 &
dead_holder=$!
wait "$dead_holder" 2>/dev/null || true
LOCKDIR_PATH="${DBHA_LOG_ROOT}/dbha-v2-crontab.lock.d"
mkdir -p "$LOCKDIR_PATH"
printf '%s\n' "$dead_holder" > "${LOCKDIR_PATH}/pid"
date +%s > "${LOCKDIR_PATH}/ts"
run_start --service admin
assert_eq "L6 stale lockdir from dead holder reclaimed rc" 0 $?
assert_contains "L6 stale lockdir reclaim logged" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" "reclaimed stale cron lockdir"

# Age-expired lockdir (e.g. recycled live PID) is also reclaimed via timestamp threshold
reset_state
PATH="$NO_FLOCK_PATH"
export PATH
export DBHA_CRON_LOCK_STALE_SECS=2
LOCKDIR_PATH="${DBHA_LOG_ROOT}/dbha-v2-crontab.lock.d"
mkdir -p "$LOCKDIR_PATH"
printf '%s\n' "$$" > "${LOCKDIR_PATH}/pid"
printf '%s\n' "$(( $(date +%s) - 10 ))" > "${LOCKDIR_PATH}/ts"
run_start --service admin
assert_eq "L6b age-expired lockdir reclaimed despite live pid rc" 0 $?
assert_contains "L6b age-expired lockdir reclaim logged" \
    "${DBHA_LOG_ROOT}/dbha-v2-admin.log" "reclaimed stale cron lockdir"

# Symlink refusal on lockdir (.d) under no-flock mode
reset_state
PATH="$NO_FLOCK_PATH"
export PATH
ln -s "${TMPROOT}/victim-dir" "${DBHA_LOG_ROOT}/dbha-v2-crontab.lock.d"
run_start --service admin
assert_rc_nonzero "L6c start refuses symlink lockdir" $?
assert_contains "L6c symlink lockdir refusal logged" "${DBHA_LOG_ROOT}/dbha-v2-admin.log" "errmsg: symlink refused"

# Abnormal failure inside critical section cleans lockdir via trap so next run acquires lock
reset_state
PATH="$NO_FLOCK_PATH"
export PATH
export MOCK_CRONTAB_FAIL_WRITE=1
run_start --service admin
assert_rc_nonzero "L7 failed critical section returns non-zero" $?
if [ ! -e "${DBHA_LOG_ROOT}/dbha-v2-crontab.lock.d" ]; then
    ok "L7 lockdir released after critical section failure"
else
    fail "L7 lockdir released after critical section failure"
fi
export MOCK_CRONTAB_FAIL_WRITE=0
run_start --service admin
assert_eq "L7 subsequent start acquires lockdir cleanly" 0 $?

reset_state

echo
echo "tests run: ${TESTS_RUN}, failed: ${TESTS_FAILED}"
[ "$TESTS_FAILED" -eq 0 ]
