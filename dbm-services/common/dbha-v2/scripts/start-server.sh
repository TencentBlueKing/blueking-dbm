#!/usr/bin/env bash

set -euo pipefail

readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly LOG_ROOT="${DBHA_LOG_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/dbha-v2/logs}"
readonly SERVICES=(admin receiver analysis)
readonly CRON_MARKER_PREFIX="DBHA_V2_SERVER_GUARD"
readonly CRON_LOCK_FILE="${LOG_ROOT}/dbha-v2-crontab.lock"
readonly CRON_LOCK_TIMEOUT="${DBHA_CRON_LOCK_WAIT:-30}"
readonly CRON_LOCK_STALE_SECS="${DBHA_CRON_LOCK_STALE_SECS:-60}"
readonly PROC_ROOT="${DBHA_SERVER_PROC_ROOT:-/proc}"

LOG_FILE=""
FROM_CRON=0
EXPLICIT_SERVICE=0
LAST_RUN_RC=0
TARGET_SERVICES=()
SERVER_PID_KIND="unknown"

if [ ! -f "${SCRIPT_DIR}/lib/guard-utils.sh" ]; then
    echo "missing required script, path: ${SCRIPT_DIR}/lib/guard-utils.sh" >&2
    exit 1
fi
source "${SCRIPT_DIR}/lib/guard-utils.sh"

is_valid_service() {
    local candidate="$1"
    local svc

    for svc in "${SERVICES[@]}"; do
        if [ "$svc" = "$candidate" ]; then
            return 0
        fi
    done
    return 1
}

# add_target_services <comma-list>
# Splits on commas, trims leading/trailing spaces, rejects empty or unknown
# names with exact matching, and de-duplicates keeping the first occurrence.
add_target_services() {
    local raw="$1"
    local rest="$raw" part svc
    local has_more=1 exists=0

    while [ "$has_more" -eq 1 ]; do
        if [[ "$rest" == *,* ]]; then
            part="${rest%%,*}"
            rest="${rest#*,}"
        else
            part="$rest"
            rest=""
            has_more=0
        fi
        part="${part#"${part%%[![:space:]]*}"}"
        part="${part%"${part##*[![:space:]]}"}"
        if [ -z "$part" ]; then
            echo "Invalid --service argument, errmsg: empty service" >&2
            return 1
        fi
        if ! is_valid_service "$part"; then
            echo "Unknown service: ${part}" >&2
            return 1
        fi
        exists=0
        if [ ${#TARGET_SERVICES[@]} -gt 0 ]; then
            for svc in "${TARGET_SERVICES[@]}"; do
                if [ "$svc" = "$part" ]; then
                    exists=1
                    break
                fi
            done
        fi
        if [ "$exists" -eq 0 ]; then
            TARGET_SERVICES+=("$part")
        fi
    done
}

# server_cmdline_kind_from_tokens <argv0> [argv1 ...]
# Deterministic 4-state classifier for dbha-{admin,receiver,analysis}:
#   - guard:   daemon-start plus optional -c/--config
#   - worker:  argv[0] only, or start, plus optional -c/--config
#   - mgmt:    management subcommands (migrate, health, reload, version, stop, help) or -h/--help
#   - unknown: unrecognized flags/subcommands or malformed config options
server_cmdline_kind_from_tokens() {
    if [ $# -eq 0 ] || [ -z "${1:-}" ]; then
        echo "unknown"
        return 0
    fi
    shift

    local subcmd="" saw_help=0 expect_cfg_val=0 tok
    for tok in "$@"; do
        if [ "$expect_cfg_val" -eq 1 ]; then
            if [ -z "$tok" ]; then
                echo "unknown"
                return 0
            fi
            expect_cfg_val=0
            continue
        fi
        case "$tok" in
            -c|--config)
                expect_cfg_val=1
                ;;
            --config=*)
                if [ -z "${tok#--config=}" ]; then
                    echo "unknown"
                    return 0
                fi
                ;;
            -c=*)
                if [ -z "${tok#-c=}" ]; then
                    echo "unknown"
                    return 0
                fi
                ;;
            -c?*)
                ;;
            -h|--help)
                saw_help=1
                ;;
            daemon-start|start)
                if [ -n "$subcmd" ]; then
                    echo "unknown"
                    return 0
                fi
                subcmd="$tok"
                ;;
            migrate|health|reload|version|stop|help)
                if [ -n "$subcmd" ]; then
                    echo "unknown"
                    return 0
                fi
                echo "mgmt"
                return 0
                ;;
            *)
                echo "unknown"
                return 0
                ;;
        esac
    done

    if [ "$expect_cfg_val" -eq 1 ]; then
        echo "unknown"
        return 0
    fi
    if [ "$saw_help" -eq 1 ]; then
        echo "mgmt"
        return 0
    fi
    if [ "$subcmd" = "daemon-start" ]; then
        echo "guard"
        return 0
    fi
    echo "worker"
}

# classify_server_pid <svc> <pid> [quiet]
# Populates SERVER_PID_KIND without command-substitution so log_msg output
# goes to stdout and LOG_FILE intact. Unreadable cmdline conservatively yields
# "unreadable" so non-target or uninspectable processes are never signalled.
classify_server_pid() {
    local svc="$1"
    local pid="$2"
    local quiet="${3:-0}"
    local cmdline_file="${PROC_ROOT}/${pid}/cmdline"
    local -a toks=()
    local tok

    SERVER_PID_KIND="unreadable"
    if [ ! -r "$cmdline_file" ]; then
        if [ "$quiet" != "1" ] && is_pid_running "$pid"; then
            log_msg "WARN" "skip process, service: ${svc}, pid: ${pid}, reason: cmdline unreadable"
        fi
        return 0
    fi

    if ! {
        while IFS= read -r -d '' tok || [ -n "$tok" ]; do
            toks+=("$tok")
        done < "$cmdline_file"
    } 2>/dev/null; then
        if [ "$quiet" != "1" ] && is_pid_running "$pid"; then
            log_msg "WARN" "skip process, service: ${svc}, pid: ${pid}, reason: cmdline unreadable"
        fi
        return 0
    fi

    if [ ${#toks[@]} -eq 0 ]; then
        if [ "$quiet" != "1" ] && is_pid_running "$pid"; then
            log_msg "WARN" "skip process, service: ${svc}, pid: ${pid}, reason: cmdline unreadable"
        fi
        return 0
    fi

    SERVER_PID_KIND="$(server_cmdline_kind_from_tokens "${toks[@]}")"
    if { [ "$SERVER_PID_KIND" = "mgmt" ] || [ "$SERVER_PID_KIND" = "unknown" ]; } && [ "$quiet" != "1" ]; then
        log_msg "WARN" "skip process, service: ${svc}, pid: ${pid}, reason: cmdline not target shape"
    fi
    return 0
}

reclaim_stale_cron_lockdir() {
    local lock_dir="$1"
    local reap_dir="${lock_dir}.reap"
    local holder="$2"
    local holder_now reap_ts now age

    now="$(date +%s)"
    if mkdir "$reap_dir" 2>/dev/null; then
        printf '%s\n' "$now" > "${reap_dir}/ts" 2>/dev/null || true
        holder_now="$(cat "${lock_dir}/pid" 2>/dev/null || true)"
        if [ "$holder_now" = "$holder" ]; then
            rm -rf "$lock_dir" 2>/dev/null || true
            log_msg "WARN" "reclaimed stale cron lockdir, path: ${lock_dir}, holder_pid: ${holder:-none}"
        fi
        rm -rf "$reap_dir" 2>/dev/null || true
        return 0
    fi

    reap_ts="$(cat "${reap_dir}/ts" 2>/dev/null || true)"
    case "$reap_ts" in
        ''|*[!0-9]*)
            rm -rf "$reap_dir" 2>/dev/null || true
            ;;
        *)
            age=$(( now - reap_ts ))
            if [ "$age" -gt "$CRON_LOCK_STALE_SECS" ]; then
                rm -rf "$reap_dir" 2>/dev/null || true
            fi
            ;;
    esac
    return 0
}

acquire_cron_lockdir() {
    local lock_dir="$1"
    local owner_pid="$2"
    local deadline max_iter iter holder lock_ts dir_mtime now age stale

    deadline=$(( $(date +%s) + CRON_LOCK_TIMEOUT ))
    max_iter=$(( CRON_LOCK_TIMEOUT * 5 + 20 ))
    iter=0

    while :; do
        if [ -L "$lock_dir" ]; then
            log_msg "ERROR" "cron lockdir is symlink, path: ${lock_dir}, errmsg: symlink refused"
            return 1
        fi
        if mkdir "$lock_dir" 2>/dev/null; then
            printf '%s\n' "$owner_pid" > "${lock_dir}/pid" 2>/dev/null || true
            date +%s > "${lock_dir}/ts" 2>/dev/null || true
            return 0
        fi

        now="$(date +%s)"
        holder="$(cat "${lock_dir}/pid" 2>/dev/null || true)"
        lock_ts="$(cat "${lock_dir}/ts" 2>/dev/null || true)"
        stale=0

        if [ -n "$holder" ] && ! is_pid_running "$holder"; then
            stale=1
        fi
        case "$lock_ts" in
            ''|*[!0-9]*)
                dir_mtime="$(stat -c %Y "$lock_dir" 2>/dev/null || echo "")"
                case "$dir_mtime" in
                    ''|*[!0-9]*) ;;
                    *)
                        if [ $(( now - dir_mtime )) -gt "$CRON_LOCK_STALE_SECS" ]; then
                            stale=1
                        fi
                        ;;
                esac
                ;;
            *)
                age=$(( now - lock_ts ))
                if [ "$age" -gt "$CRON_LOCK_STALE_SECS" ]; then
                    stale=1
                fi
                ;;
        esac

        if [ "$stale" -eq 1 ]; then
            reclaim_stale_cron_lockdir "$lock_dir" "$holder"
        fi

        iter=$(( iter + 1 ))
        if [ "$iter" -ge "$max_iter" ] || [ "$(date +%s)" -ge "$deadline" ]; then
            log_msg "ERROR" "acquire cron lockdir failed, path: ${lock_dir}, errmsg: lockdir timeout"
            return 1
        fi
        sleep 0.2 || sleep 1
    done
}

# with_cron_lock <fn> [args...]
# Serialises crontab read-modify-write across parallel services using flock when
# available, or an atomic mkdir lockdir fallback with timeout and stale reclaim.
with_cron_lock() {
    local lock_parent lock_dir="${CRON_LOCK_FILE}.d"

    lock_parent="$(dirname "$CRON_LOCK_FILE")"
    if ! mkdir -p -m 700 "$lock_parent" 2>/dev/null; then
        log_msg "ERROR" "create cron lock dir failed, path: ${lock_parent}, errmsg: mkdir failed"
        return 1
    fi
    if [ -L "$CRON_LOCK_FILE" ] || [ -L "$lock_dir" ]; then
        log_msg "ERROR" "cron lock path is symlink, path: ${CRON_LOCK_FILE}, errmsg: symlink refused"
        return 1
    fi

    if command -v flock >/dev/null 2>&1; then
        (
            if [ -L "$CRON_LOCK_FILE" ]; then
                log_msg "ERROR" "cron lock path is symlink, path: ${CRON_LOCK_FILE}, errmsg: symlink refused"
                exit 1
            fi
            exec 200>>"$CRON_LOCK_FILE" || {
                log_msg "ERROR" "open cron lock failed, path: ${CRON_LOCK_FILE}, errmsg: cannot open lock file"
                exit 1
            }
            if ! flock -x -w "$CRON_LOCK_TIMEOUT" 200; then
                log_msg "ERROR" "acquire cron lock failed, path: ${CRON_LOCK_FILE}, errmsg: flock timeout"
                exit 1
            fi
            "$@"
        )
        return $?
    fi

    (
        acquire_cron_lockdir "$lock_dir" "$BASHPID" || exit 1
        trap 'rm -rf "$lock_dir"' EXIT INT TERM
        "$@"
    )
}

register_cron_guard_locked() {
    local cron_cmd="$1"
    local marker="$2"

    with_cron_lock register_cron_guard "$cron_cmd" "$marker"
}

start_service_guard_mode() {
    local svc="$1"
    local bin="./bin/dbha-${svc}"
    local cfg="./etc/${svc}.yaml"
    local expected_name="dbha-${svc}"
    local expected_exe
    local pids guards=() workers=() pid i

    LOG_FILE="${LOG_ROOT}/dbha-v2-${svc}.log"
    ensure_log_file "$LOG_FILE"

    if [ ! -x "$bin" ]; then
        log_msg "ERROR" "binary missing, path: ${bin}"
        return 1
    fi
    if [ ! -f "$cfg" ]; then
        log_msg "ERROR" "config missing, path: ${cfg}"
        return 1
    fi

    expected_exe="$(readlink -f "$bin")"
    pids="$(get_valid_pids "$expected_name" "$expected_exe" || true)"

    while IFS= read -r pid; do
        [ -z "$pid" ] && continue
        classify_server_pid "$svc" "$pid"
        case "$SERVER_PID_KIND" in
            guard)  guards+=("$pid") ;;
            worker) workers+=("$pid") ;;
            *)      ;;
        esac
    done <<< "$pids"

    local marker="${CRON_MARKER_PREFIX}_${svc^^}"
    local cron_cmd="cd \"${SCRIPT_DIR}\" && ./start-server.sh --from-cron --service \"${svc}\" >>\"${LOG_ROOT}/dbha-v2-${svc}-cron.log\" 2>&1"

    # Guard-first: if guard exists, keep current state and avoid duplicate daemon-start.
    if [ ${#guards[@]} -gt 0 ]; then
        log_msg "INFO" "guard already running, keep current state"
        if [ "$FROM_CRON" -eq 0 ]; then
            register_cron_guard_locked "$cron_cmd" "$marker"
        fi
        return 0
    fi

    # If only worker exists, terminate stale worker and recover to guard+worker shape.
    if [ ${#workers[@]} -gt 0 ]; then
        log_msg "WARN" "worker without guard detected, converting to guard+worker mode"
        local -a starttimes=()
        for pid in "${workers[@]}"; do
            starttimes+=("$(get_pid_starttime "$pid" 2>/dev/null || echo "")")
            signal_pid_safe "$pid" "TERM" "$expected_name" "$expected_exe" || true
        done
        sleep 1
        for i in "${!workers[@]}"; do
            if safe_kill_after_term "${workers[$i]}" "$expected_name" \
                    "$expected_exe" "${starttimes[$i]}"; then
                wait_pid_exit "${workers[$i]}" 10 || true
            fi
        done
    fi

    if "$bin" daemon-start -c "$cfg"; then
        log_msg "INFO" "daemon-start success"
        if [ "$FROM_CRON" -eq 0 ]; then
            register_cron_guard_locked "$cron_cmd" "$marker"
        fi
        return 0
    fi

    log_msg "ERROR" "daemon-start failed"
    return 1
}

# run_service_isolated <svc>
# Runs outside any if/|| condition so bash keeps set -e enabled throughout the
# call tree (including guard-utils.sh functions), storing exit status in LAST_RUN_RC.
run_service_isolated() {
    local svc="$1"
    local child_pid

    LAST_RUN_RC=0
    (
        start_service_guard_mode "$svc"
    ) &
    child_pid=$!
    wait "$child_pid" || LAST_RUN_RC=$?
    return 0
}

main() {
    cd "$SCRIPT_DIR" || exit 1

    while [ $# -gt 0 ]; do
        case "$1" in
            --from-cron)
                FROM_CRON=1
                shift
                ;;
            --service)
                if [ $# -lt 2 ] || [ -z "${2:-}" ] || [[ "${2:-}" == --* ]]; then
                    echo "Invalid --service argument, errmsg: empty service" >&2
                    exit 1
                fi
                EXPLICIT_SERVICE=1
                add_target_services "${2:-}" || exit 1
                shift 2
                ;;
            *)
                echo "Unknown argument: $1" >&2
                exit 1
                ;;
        esac
    done

    local fail_count=0 svc i rc

    # Default (no --service): preserve historical serial order admin -> receiver -> analysis.
    if [ "$EXPLICIT_SERVICE" -eq 0 ]; then
        for svc in "${SERVICES[@]}"; do
            run_service_isolated "$svc"
            if [ "$LAST_RUN_RC" -ne 0 ]; then
                fail_count=$((fail_count + 1))
            fi
        done
        if [ "$fail_count" -gt 0 ]; then
            return 1
        fi
        return 0
    fi

    if [ ${#TARGET_SERVICES[@]} -eq 1 ]; then
        run_service_isolated "${TARGET_SERVICES[0]}"
        return "$LAST_RUN_RC"
    fi

    # Multiple explicit services: run in parallel and collect exit codes in memory via wait.
    local -a pids=()
    for svc in "${TARGET_SERVICES[@]}"; do
        (
            start_service_guard_mode "$svc"
        ) &
        pids+=("$!")
    done

    for i in "${!TARGET_SERVICES[@]}"; do
        svc="${TARGET_SERVICES[$i]}"
        rc=0
        wait "${pids[$i]}" || rc=$?
        if [ "$rc" -ne 0 ]; then
            fail_count=$((fail_count + 1))
            echo "start failed, service: ${svc}, errmsg: service start returned non-zero" >&2
        fi
    done

    if [ "$fail_count" -gt 0 ]; then
        echo "some services failed, count: ${fail_count}" >&2
        return 1
    fi
    return 0
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
