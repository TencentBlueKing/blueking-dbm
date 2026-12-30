# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

On-host shell script snippets for REDIS_CONF_CHECK checkers.

Each checker that requires host-side collection contributes a self-contained bash snippet
printing tagged blocks:
    <CONFCHK checker="<name>" port="<port>">{json}</CONFCHK>
The batch collect component concatenates all snippets for a host into one script and
delivers a single BK-Job per host.
"""
import shlex
from typing import List, Optional, Sequence

CONF_CHECK_SCRIPT_HEADER = "#!/bin/bash\nset +e\n"


# Bash helper for the predixy_servers checker. Defined once per script; invoked
# once per predixy port that lives on the host.
_PREDIXY_CONF_READ_FUNC = r"""
__dbm_predixy_conf_servers() {
    local port="$1"
    local conf=""
    # Prefer the running process's actual conf path, fall back to the data dir.
    conf=$(ps aux 2>/dev/null | grep predixy | grep -w "$port" | grep predixy.conf | grep -v grep | head -1 | awk '{print $NF}')
    if [ -z "$conf" ]; then
        conf=$(ls "$REDIS_DATA_DIR/predixy/$port/predixy.conf" 2>/dev/null | head -1)
    fi
    if [ -z "$conf" ] || [ ! -f "$conf" ]; then
        echo "<CONFCHK checker=\"predixy_servers\" port=\"$port\">{\"error\": \"conf_not_found\"}</CONFCHK>"
        return
    fi
    # Servers live inside the pool block (ClusterServerPool -> Servers, StandaloneServerPool -> Masters).
    local servers
    servers=$(awk '{sub(/#.*/, "")} /(Servers|Masters)[[:space:]]*\{/{f=1; next} f&&/\}/{f=0} f{print}' "$conf" \
        | grep -oE '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:[0-9]+' | sort -u)
    local json="" first=1 s
    for s in $servers; do
        if [ "$first" -eq 1 ]; then first=0; else json="$json,"; fi
        json="$json\"$s\""
    done
    echo "<CONFCHK checker=\"predixy_servers\" port=\"$port\">{\"servers\": [$json]}</CONFCHK>"
}
"""


def build_predixy_conf_check_snippet(ports: List[int]) -> str:
    """
    Build the predixy_servers checker's on-host snippet for the given ports.

    Reads each predixy's local config file and prints one tagged block per port
    listing the configured backend servers (ip:port). Compared against live
    `INFO Servers` by ``PredixyServersChecker.evaluate`` in the report service.
    """
    calls = "\n".join('__dbm_predixy_conf_servers "{}"'.format(int(p)) for p in ports if str(p).isdigit())
    return _PREDIXY_CONF_READ_FUNC + "\n" + calls + "\n"


REDIS_CLI_CANDIDATES = ("/usr/local/redis/bin/redis-cli", "/home/mysql/dbtools/redis-cli")
STORAGE_CONF_DATA_DIRS = ("/data1", "/data")
STORAGE_CONF_INCLUDE_MAX_DEPTH = 8
STORAGE_CONF_CMD_TIMEOUT = 5

# Bash helpers for the storage_conf checker (bash 3.2 compatible, no python on host).
# BK-Job keeps job logs, so nothing printed here may carry a credential:
#   - redis-cli is invoked directly with quoted argv (no redis-cmd.sh wrapper); any
#     stderr password warning or echoed `redis-cli -a ...` line is dropped before
#     further processing.
#   - requirepass/masterauth/masteruser/user values are dropped from runtime config
#     by key name regardless of key/value position; blank lines stay because an empty
#     value is a blank line.
#   - failures are reported as fixed tokens, never as captured output.
_STORAGE_CONF_FUNCS = r"""
__DBM_SCC_HOST_IP=__DBM_SCC_HOST_IP_VALUE__
__DBM_SCC_REDIS_CLI=__DBM_SCC_REDIS_CLI_VALUE__
__DBM_SCC_CLI_RESOLVED=0
__DBM_SCC_CLI_BIN=""

__dbm_scc_resolve_cli() {
    if [ "$__DBM_SCC_CLI_RESOLVED" -eq 1 ]; then
        return
    fi
    __DBM_SCC_CLI_RESOLVED=1
    if [ -n "$__DBM_SCC_REDIS_CLI" ]; then
        if [ -x "$__DBM_SCC_REDIS_CLI" ]; then
            __DBM_SCC_CLI_BIN="$__DBM_SCC_REDIS_CLI"
        else
            __DBM_SCC_CLI_BIN=""
        fi
        return
    fi
    local c
    for c in __DBM_SCC_CLI_CANDIDATES__; do
        if [ -x "$c" ]; then
            __DBM_SCC_CLI_BIN="$c"
            return
        fi
    done
    c=$(command -v redis-cli 2>/dev/null || true)
    if [ -n "$c" ] && [ -x "$c" ]; then
        __DBM_SCC_CLI_BIN="$c"
    else
        __DBM_SCC_CLI_BIN=""
    fi
}

__dbm_scc_b64() {
    gzip -c 2>/dev/null | base64 2>/dev/null | tr -d '\n\r'
}

__dbm_scc_canon() {
    local d
    d=$(cd "$(dirname "$1")" 2>/dev/null && pwd -P) || { printf '%s' "$1"; return; }
    printf '%s/%s' "$d" "$(basename "$1")"
}

__dbm_scc_json_path() {
    case "$1" in
        *[!A-Za-z0-9_./-]*) printf 'unsafe_path' ;;
        *) printf '%s' "$1" ;;
    esac
}

__dbm_scc_expand() {
    local f="$1" depth="$2" stack="$3" base="$4" line inc canon re bare
    re='^[[:space:]]*[Ii][Nn][Cc][Ll][Uu][Dd][Ee][[:space:]]+([^[:space:]]+)'
    bare='^[[:space:]]*[Ii][Nn][Cc][Ll][Uu][Dd][Ee][[:space:]]*$'
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ $line =~ $bare ]]; then
            echo "#CONFCHK_ERR include_no_path $f"
        elif [[ $line =~ $re ]]; then
            inc="${BASH_REMATCH[1]}"
            inc="${inc#\"}"
            inc="${inc%\"}"
            case "$inc" in
                *'*'*|*'?'*|*'['*) echo "#CONFCHK_ERR include_glob $inc"; continue ;;
            esac
            case "$inc" in
                /*) ;;
                *) inc="$base/$inc" ;;
            esac
            if [ "$depth" -gt __DBM_SCC_MAX_DEPTH__ ]; then
                echo "#CONFCHK_ERR include_too_deep $inc"
                continue
            fi
            canon=$(__dbm_scc_canon "$inc")
            case "$stack" in
                *":$canon:"*) echo "#CONFCHK_ERR include_cycle $inc"; continue ;;
            esac
            if [ ! -f "$inc" ] || [ ! -r "$inc" ]; then
                echo "#CONFCHK_ERR include_unreadable $inc"
                continue
            fi
            __dbm_scc_expand "$inc" $((depth + 1)) "$stack$canon:" "$base"
        else
            printf '%s\n' "$line"
        fi
    done < "$f"
}

__dbm_scc_strip_disk() {
    awk '{
        l = $0
        sub(/^[ \t#]+/, "", l)
        n = l
        sub(/[ \t].*$/, "", n)
        n = tolower(n)
        if (n == "requirepass" || n == "masterauth" || n == "masteruser" || n == "user" || n == "rename-command") next
        print
    }'
}

__dbm_scc_strip_wrapper() {
    awk '{
        if (index($0, "redis-cli") > 0 && index($0, " -a ") > 0) next
        if (index($0, "Warning: Using a password") == 1) next
        print
    }'
}

__dbm_scc_strip_mem() {
    awk 'BEGIN { skip = 0 }
    {
        if (skip) { skip = 0; next }
        k = tolower($0)
        sub(/\r$/, "", k)
        if (k == "requirepass" || k == "masterauth" || k == "masteruser" || k == "user") { skip = 1; next }
        print
    }'
}

__dbm_scc_disk_pass() {
    LC_ALL=C awk '
    function hval(ch,    p) {
        p = index("0123456789abcdefABCDEF", ch)
        if (p == 0) return -1
        if (p > 16) return p - 7
        return p - 1
    }
    {
        l = $0
        sub(/\r$/, "", l)
        sub(/^[ \t]+/, "", l)
        if (l == "" || substr(l, 1, 1) == "#") next
        sp = match(l, /[ \t]/)
        if (sp == 0) {
            if (tolower(l) == "requirepass") { found = 1; last = "" }
            next
        }
        if (tolower(substr(l, 1, sp - 1)) != "requirepass") next
        rest = substr(l, sp)
        sub(/^[ \t]+/, "", rest)
        found = 1
        if (rest == "") { last = ""; next }
        n = length(rest)
        mode = 0
        cur = ""
        for (i = 1; i <= n; i++) {
            c = substr(rest, i, 1)
            if (mode == 1) {
                if (c == "\\" && i + 3 <= n && substr(rest, i + 1, 1) == "x") {
                    h1 = hval(substr(rest, i + 2, 1))
                    h2 = hval(substr(rest, i + 3, 1))
                    if (h1 >= 0 && h2 >= 0) {
                        v = h1 * 16 + h2
                        if (v > 0) cur = cur sprintf("%c", v)
                        i += 3
                        continue
                    }
                }
                if (c == "\\" && i + 1 <= n) {
                    i++
                    nc = substr(rest, i, 1)
                    if (nc == "n") cur = cur "\n"
                    else if (nc == "r") cur = cur "\r"
                    else if (nc == "t") cur = cur "\t"
                    else if (nc == "b") cur = cur "\010"
                    else if (nc == "a") cur = cur "\007"
                    else cur = cur nc
                } else if (c == "\"") {
                    break
                } else {
                    cur = cur c
                }
            } else if (mode == 2) {
                if (c == "\\" && i + 1 <= n && substr(rest, i + 1, 1) == "\047") {
                    i++
                    cur = cur "\047"
                } else if (c == "\047") {
                    break
                } else {
                    cur = cur c
                }
            } else {
                if (c == " " || c == "\t" || c == "\r" || c == "\n") break
                else if (c == "\"") mode = 1
                else if (c == "\047") mode = 2
                else cur = cur c
            }
        }
        last = cur
    }
    END {
        if (found) printf "1:%sx", last
        else printf "0:x"
    }'
}

# Usage: __dbm_scc_query <host_ip> <port> <pass> <arg1> [arg2 ...]
# Sets __DBM_SCC_BODY (warning/echo lines removed, trailing newlines kept) and __DBM_SCC_ERR.
__dbm_scc_query() {
    local host_ip="$1" port="$2" pass="$3" raw rc first
    shift 3
    __DBM_SCC_BODY=""
    __DBM_SCC_ERR=""
    __dbm_scc_resolve_cli
    if [ -z "$__DBM_SCC_CLI_BIN" ]; then
        __DBM_SCC_ERR="redis_cli_not_found"
        return
    fi
    raw=$(
        if command -v timeout >/dev/null 2>&1; then
            if [ -n "$pass" ]; then
                timeout __DBM_SCC_TIMEOUT__ "$__DBM_SCC_CLI_BIN" --raw -h "$host_ip" -p "$port" -a "$pass" "$@" 2>&1
            else
                timeout __DBM_SCC_TIMEOUT__ "$__DBM_SCC_CLI_BIN" --raw -h "$host_ip" -p "$port" "$@" 2>&1
            fi
        else
            # without timeout(1) the Job script timeout (10800s) is the only bound
            if [ -n "$pass" ]; then
                "$__DBM_SCC_CLI_BIN" --raw -h "$host_ip" -p "$port" -a "$pass" "$@" 2>&1
            else
                "$__DBM_SCC_CLI_BIN" --raw -h "$host_ip" -p "$port" "$@" 2>&1
            fi
        fi
        echo "__DBM_SCC_RC=$?"
    )
    rc="${raw##*__DBM_SCC_RC=}"
    raw="${raw%__DBM_SCC_RC=*}"
    __DBM_SCC_BODY=$(printf '%s' "$raw" | __dbm_scc_strip_wrapper; echo x)
    __DBM_SCC_BODY="${__DBM_SCC_BODY%x}"
    raw=""
    if [ "$rc" = "124" ]; then
        __DBM_SCC_ERR="redis_cmd_timeout"
        return
    fi
    first=$(printf '%s' "$__DBM_SCC_BODY" | head -n 1 | tr -d '\r' | tr '[:upper:]' '[:lower:]')
    case "$first" in
        *"unknown command"*) __DBM_SCC_ERR="unknown_command" ;;
        err*|noauth*|wrongpass*|auth*|"(error)"*|"could not connect"*)
            __DBM_SCC_ERR="redis_cmd_failed" ;;
    esac
    if [ -z "$__DBM_SCC_ERR" ] && [ "$rc" != "0" ]; then
        __DBM_SCC_ERR="redis_cmd_failed"
    fi
    if [ -z "$__DBM_SCC_ERR" ] && [ -z "$(printf '%s' "$__DBM_SCC_BODY" | tr -d '[:space:]')" ]; then
        __DBM_SCC_ERR="redis_cmd_empty"
    fi
}

__dbm_scc_port() {
    local port="$1" d p canon conf="" found="" conf_paths="" disk="" repl="" mem="" mem_cmd=""
    local disk_err="" repl_err="" mem_err="" host_ip="$__DBM_SCC_HOST_IP" pass=""
    local expanded="" pass_raw=""
    for d in "${REDIS_DATA_DIR:-}" __DBM_SCC_DATA_DIRS__; do
        [ -n "$d" ] || continue
        p="${d%/}/redis/$port/redis.conf"
        [ -f "$p" ] || continue
        canon=$(__dbm_scc_canon "$p")
        case " $found " in
            *" $canon "*) continue ;;
        esac
        found="${found:+$found }$canon"
        conf_paths="${conf_paths:+$conf_paths,}\"$(__dbm_scc_json_path "$p")\""
        [ -n "$conf" ] || conf="$p"
    done

    if [ -z "$conf" ]; then
        disk_err="conf_not_found"
    elif [ ! -r "$conf" ]; then
        disk_err="conf_unreadable"
    else
        expanded=$(__dbm_scc_expand "$conf" 1 ":$(__dbm_scc_canon "$conf"):" "$(dirname "$conf")"; echo x)
        expanded="${expanded%x}"
        disk=$(printf '%s' "$expanded" | __dbm_scc_strip_disk | __dbm_scc_b64)
        pass_raw=$(printf '%s' "$expanded" | __dbm_scc_disk_pass)
        case "$pass_raw" in
            1:*)
                pass="${pass_raw#1:}"
                pass="${pass%x}"
                ;;
        esac
        expanded=""
        pass_raw=""
    fi

    if [ -n "$disk_err" ]; then
        repl_err="$disk_err"
        mem_err="$disk_err"
    else
        [ -n "$host_ip" ] || host_ip="127.0.0.1"

        __dbm_scc_query "$host_ip" "$port" "$pass" info replication
        if [ -n "$__DBM_SCC_ERR" ]; then
            repl_err="$__DBM_SCC_ERR"
            [ "$repl_err" = "unknown_command" ] && repl_err="redis_cmd_failed"
        else
            repl=$(printf '%s' "$__DBM_SCC_BODY" | __dbm_scc_b64)
        fi

        mem_cmd="confxx"
        __dbm_scc_query "$host_ip" "$port" "$pass" confxx get '*'
        if [ "$__DBM_SCC_ERR" = "unknown_command" ]; then
            mem_cmd="config"
            __dbm_scc_query "$host_ip" "$port" "$pass" config get '*'
        fi
        if [ -n "$__DBM_SCC_ERR" ]; then
            mem_err="$__DBM_SCC_ERR"
            [ "$mem_err" = "unknown_command" ] && mem_err="redis_cmd_failed"
        else
            mem=$(printf '%s' "$__DBM_SCC_BODY" | __dbm_scc_strip_mem | __dbm_scc_b64)
        fi
        __DBM_SCC_BODY=""
        pass=""
    fi

    local fmt='<CONFCHK checker="storage_conf" port="%s">{"conf_path":"%s","conf_paths":[%s],'
    fmt="$fmt"'"disk":"%s","repl":"%s","mem":"%s","mem_cmd":"%s",'
    fmt="$fmt"'"disk_err":"%s","repl_err":"%s","mem_err":"%s"}</CONFCHK>\n'
    printf "$fmt" \
        "$port" "$(__dbm_scc_json_path "$conf")" "$conf_paths" "$disk" "$repl" "$mem" "$mem_cmd" \
        "$disk_err" "$repl_err" "$mem_err"
}
"""


def build_storage_conf_check_snippet(
    ports: List[int],
    ip: str = "",
    redis_cli: str = "",
    data_dirs: Optional[Sequence[str]] = None,
) -> str:
    """
    Build the storage_conf checker's on-host snippet for the given storage ports.

    Per port, prints one <CONFCHK checker="storage_conf"> block whose disk (include-expanded
    redis.conf), repl (INFO REPLICATION) and mem (CONFIG GET *) sections are gzip+base64
    encoded raw text; parsing happens in dbm-ui. ``$REDIS_DATA_DIR`` is always probed
    first, then ``data_dirs``. ``ip``, ``redis_cli`` and ``data_dirs`` let callers specify
    the target host IP and let tests inject stub binaries and temp config trees.
    """
    calls = "\n".join('__dbm_scc_port "{}"'.format(int(p)) for p in ports if str(p).isdigit())
    if not calls:
        return ""
    dirs = data_dirs if data_dirs is not None else STORAGE_CONF_DATA_DIRS
    funcs = (
        _STORAGE_CONF_FUNCS.replace("__DBM_SCC_HOST_IP_VALUE__", shlex.quote(ip))
        .replace("__DBM_SCC_REDIS_CLI_VALUE__", shlex.quote(redis_cli))
        .replace("__DBM_SCC_CLI_CANDIDATES__", " ".join(shlex.quote(c) for c in REDIS_CLI_CANDIDATES))
        .replace("__DBM_SCC_DATA_DIRS__", " ".join(shlex.quote(d) for d in dirs))
        .replace("__DBM_SCC_MAX_DEPTH__", str(STORAGE_CONF_INCLUDE_MAX_DEPTH))
        .replace("__DBM_SCC_TIMEOUT__", str(STORAGE_CONF_CMD_TIMEOUT))
    )
    return funcs + "\n" + calls + "\n"


DBMON_CONF_DEFAULT_PATH = "/home/mysql/bk-dbmon/dbmon-config.yaml"
DBMON_CONF_DEFAULT_PORT = 6677

# Bash helpers for the dbmon_conf checker (bash 3.2 compatible, no python/yq on host).
# Reads dbmon-config.yaml at most once per host, strips monitor token lines before
# gzip+base64 encoding so credentials never enter BK-Job logs, and probes bk-dbmon
# process liveness + start timestamp alongside config file mtime.
_DBMON_CONF_FUNCS = r"""
__DBM_DCC_CONF_PATH=__DBM_DCC_CONF_PATH_VALUE__
__DBM_DCC_PS_BIN=__DBM_DCC_PS_BIN_VALUE__
__DBM_DCC_DONE=0
__DBM_DCC_PROC_ALIVE=0
__DBM_DCC_PROC_START_TS=0

__dbm_dcc_b64() {
    gzip -c 2>/dev/null | base64 2>/dev/null | tr -d '\n\r'
}

__dbm_dcc_json_path() {
    case "$1" in
        *[!A-Za-z0-9_./-]*) printf 'unsafe_path' ;;
        *) printf '%s' "$1" ;;
    esac
}

__dbm_dcc_mtime() {
    local ts=""
    ts=$(stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || true)
    case "$ts" in
        ''|*[!0-9]*) printf '0' ;;
        *) printf '%s' "$ts" ;;
    esac
}

__dbm_dcc_strip_tokens() {
    awk 'BEGIN { skip = -1 }
    {
        raw = $0; sub(/\r$/, "", raw)
        if (skip >= 0) {
            if (raw ~ /^[ \t]*$/) next
            match(raw, /^[ \t]*/); ind = RLENGTH
            if (ind > skip) next
            skip = -1
        }
        if (raw ~ /^[ \t]*#/) {
            if (tolower(raw) ~ /bkmonitor_(event_|metirc_|metric_)?token/) next
            print raw; next
        }
        match(raw, /^[ \t]*(-[ \t]+)?/); kind = RLENGTH
        k = substr(raw, kind + 1)
        if (index(k, ":") > 0) {
            sub(/[ \t]*:.*$/, "", k); sub(/^["\047]/, "", k); sub(/["\047]$/, "", k)
            k = tolower(k)
            if (k == "bkmonitor_event_token" || k == "bkmonitor_metirc_token") { skip = kind; next }
            if (k == "bkmonitor_metric_token" || k == "bkmonitor_token") { skip = kind; next }
        }
        if (tolower(raw) ~ /bkmonitor_(event_|metirc_|metric_)?token["\047]?[ \t]*:/) next
        print raw
    }'
}

__dbm_dcc_probe_proc() {
    __DBM_DCC_PROC_ALIVE=0
    __DBM_DCC_PROC_START_TS=0
    local ps_bin="${__DBM_DCC_PS_BIN:-ps}" pid="" ts="" etimes="" now=""
    [ -n "$ps_bin" ] || ps_bin="ps"
    pid=$("$ps_bin" aux 2>/dev/null | awk '/bk-dbmon/ && /--config/ && !/dbactuator/ && !/awk/ {print $2; exit}')
    case "$pid" in
        ''|*[!0-9]*) return ;;
    esac
    __DBM_DCC_PROC_ALIVE=1
    [ -d "/proc/$pid" ] && ts=$(stat -c %Y "/proc/$pid" 2>/dev/null || true)
    case "$ts" in
        ''|*[!0-9]*|0)
            etimes=$("$ps_bin" -p "$pid" -o etimes= 2>/dev/null | tr -d '[:space:]' || true)
            now=$(date +%s 2>/dev/null || true)
            case "$etimes:$now" in
                ''|:*|*:|*[!0-9:]*) ts="0" ;;
                *) [ "$now" -ge "$etimes" ] 2>/dev/null && ts=$((now - etimes)) || ts="0" ;;
            esac
            ;;
    esac
    case "$ts" in ''|*[!0-9]*) ts="0" ;; esac
    __DBM_DCC_PROC_START_TS="$ts"
}

__dbm_dcc_collect() {
    [ "$__DBM_DCC_DONE" -eq 1 ] && return
    __DBM_DCC_DONE=1
    local port="$1" conf="${DBM_DBMON_CONF_PATH:-$__DBM_DCC_CONF_PATH}"
    local conf_b64="" conf_err="" conf_mtime="0"
    if [ ! -e "$conf" ] || [ ! -f "$conf" ]; then
        conf_err="conf_not_found"
    elif [ ! -r "$conf" ]; then
        conf_err="conf_unreadable"
    else
        conf_mtime=$(__dbm_dcc_mtime "$conf")
        conf_b64=$(__dbm_dcc_strip_tokens < "$conf" | __dbm_dcc_b64)
        [ -z "$conf_b64" ] && [ -s "$conf" ] && conf_err="encode_failed"
    fi
    __dbm_dcc_probe_proc
    local fmt='<CONFCHK checker="dbmon_conf" port="%s">{"conf_path":"%s","conf":"%s",'
    fmt="$fmt"'"conf_err":"%s","proc_alive":%s,"proc_start_ts":%s,"conf_mtime":%s}</CONFCHK>\n'
    printf "$fmt" \
        "$port" "$(__dbm_dcc_json_path "$conf")" "$conf_b64" "$conf_err" \
        "$__DBM_DCC_PROC_ALIVE" "$__DBM_DCC_PROC_START_TS" "$conf_mtime"
}
"""


def build_dbmon_conf_check_snippet(
    conf_path: str = DBMON_CONF_DEFAULT_PATH,
    port: int = DBMON_CONF_DEFAULT_PORT,
    ps_bin: str = "",
) -> str:
    """Build the dbmon_conf on-host snippet (single-read, token-stripped, bash 3.2 compatible)."""
    port_str = str(int(port)) if str(port).isdigit() else str(DBMON_CONF_DEFAULT_PORT)
    funcs = _DBMON_CONF_FUNCS.replace("__DBM_DCC_CONF_PATH_VALUE__", shlex.quote(conf_path)).replace(
        "__DBM_DCC_PS_BIN_VALUE__", shlex.quote(ps_bin)
    )
    return funcs + '\n__dbm_dcc_collect "{}"\n'.format(port_str)
