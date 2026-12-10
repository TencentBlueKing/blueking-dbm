#!/usr/bin/env bash
# Tune Linux sysctl for network throughput (idempotent).
# Usage:
#   sudo ./tune-linux-net-throughput.sh
#   sudo ./tune-linux-net-throughput.sh --apply-only
#   ./tune-linux-net-throughput.sh --dry-run

set -euo pipefail

DRY_RUN=0
APPLY_ONLY=0
PERSIST_FILE="${PERSIST_FILE:-/etc/sysctl.d/99-net-throughput.conf}"
HAVE_BBR=0

usage() {
	cat <<'EOF'
Usage:
  sudo ./tune-linux-net-throughput.sh
  sudo ./tune-linux-net-throughput.sh --apply-only
  ./tune-linux-net-throughput.sh --dry-run

--dry-run prints current and target sysctl values and changes nothing.
The default applies the values and writes PERSIST_FILE.
--apply-only applies the values to the running kernel only (not persisted across reboot).

PERSIST_FILE must be /etc/sysctl.d/<name>.conf.
Single-value settings take one non-negative integer.
TCP_RMEM, TCP_WMEM, and TCP_MEM take three integers.
IP_LOCAL_PORT_RANGE takes two integers, and the start port must be >= 1024.
EOF
}

require_int_list() {
	local name="$1"
	local value="$2"
	local expect="$3"
	local -a parts=()

	if [[ ! "$value" =~ ^[0-9]+(\ [0-9]+){0,2}$ ]]; then
		echo "invalid value, key: ${name}" >&2
		exit 1
	fi
	read -r -a parts <<<"$value"
	if [[ ${#parts[@]} -ne $expect ]]; then
		echo "invalid value, key: ${name}" >&2
		exit 1
	fi
}

validate_persist_file() {
	local path="$1"
	local dir base

	if [[ "$path" != /* || "$path" == *".."* ]]; then
		echo "invalid persist path, path: ${path}" >&2
		exit 1
	fi
	dir="$(dirname "$path")"
	base="$(basename "$path")"
	if [[ "$dir" != "/etc/sysctl.d" ]]; then
		echo "invalid persist path, path: ${path}" >&2
		exit 1
	fi
	if [[ ! "$base" =~ ^[A-Za-z0-9._-]+\.conf$ ]]; then
		echo "invalid persist path, path: ${path}" >&2
		exit 1
	fi
}

validate_inputs() {
	require_int_list RMEM_MAX "$RMEM_MAX" 1
	require_int_list WMEM_MAX "$WMEM_MAX" 1
	require_int_list RMEM_DEFAULT "$RMEM_DEFAULT" 1
	require_int_list WMEM_DEFAULT "$WMEM_DEFAULT" 1
	require_int_list OPTMEM_MAX "$OPTMEM_MAX" 1
	require_int_list NETDEV_MAX_BACKLOG "$NETDEV_MAX_BACKLOG" 1
	require_int_list SOMAXCONN "$SOMAXCONN" 1
	require_int_list TCP_MAX_SYN_BACKLOG "$TCP_MAX_SYN_BACKLOG" 1
	require_int_list NETDEV_BUDGET "$NETDEV_BUDGET" 1
	require_int_list NETDEV_BUDGET_USECS "$NETDEV_BUDGET_USECS" 1
	require_int_list TCP_TW_REUSE "$TCP_TW_REUSE" 1
	require_int_list TCP_FIN_TIMEOUT "$TCP_FIN_TIMEOUT" 1
	require_int_list TCP_MAX_TW_BUCKETS "$TCP_MAX_TW_BUCKETS" 1
	require_int_list TCP_SLOW_START_AFTER_IDLE "$TCP_SLOW_START_AFTER_IDLE" 1
	require_int_list TCP_MTU_PROBING "$TCP_MTU_PROBING" 1
	require_int_list GC_THRESH1 "$GC_THRESH1" 1
	require_int_list GC_THRESH2 "$GC_THRESH2" 1
	require_int_list GC_THRESH3 "$GC_THRESH3" 1
	require_int_list TCP_RMEM "$TCP_RMEM" 3
	require_int_list TCP_WMEM "$TCP_WMEM" 3
	require_int_list TCP_MEM "$TCP_MEM" 3
	require_int_list IP_LOCAL_PORT_RANGE "$IP_LOCAL_PORT_RANGE" 2

	local port_start="${IP_LOCAL_PORT_RANGE%% *}"
	if [[ "$port_start" -lt 1024 ]]; then
		echo "invalid value, key: IP_LOCAL_PORT_RANGE" >&2
		exit 1
	fi
	validate_persist_file "$PERSIST_FILE"
}

bbr_available() {
	local path="/proc/sys/net/ipv4/tcp_available_congestion_control"
	[[ -r "$path" ]] && grep -qw bbr "$path"
}

ensure_bbr() {
	HAVE_BBR=0
	if bbr_available; then
		HAVE_BBR=1
		return
	fi
	if [[ $DRY_RUN -eq 1 ]]; then
		return
	fi
	local err=""
	if ! err="$(modprobe tcp_bbr 2>&1)"; then
		echo "load tcp_bbr skipped, errmsg: ${err}" >&2
	fi
	if bbr_available; then
		HAVE_BBR=1
		return
	fi
	echo "bbr unavailable, congestion control unchanged" >&2
}

# Emit key=value lines. Multi-value settings keep spaces after '='.
planned_lines() {
	cat <<EOF
net.core.rmem_max=${RMEM_MAX}
net.core.wmem_max=${WMEM_MAX}
net.core.rmem_default=${RMEM_DEFAULT}
net.core.wmem_default=${WMEM_DEFAULT}
net.core.optmem_max=${OPTMEM_MAX}
net.core.netdev_max_backlog=${NETDEV_MAX_BACKLOG}
net.core.somaxconn=${SOMAXCONN}
net.core.netdev_budget=${NETDEV_BUDGET}
net.core.netdev_budget_usecs=${NETDEV_BUDGET_USECS}
net.ipv4.tcp_rmem=${TCP_RMEM}
net.ipv4.tcp_wmem=${TCP_WMEM}
net.ipv4.tcp_mem=${TCP_MEM}
net.ipv4.tcp_max_syn_backlog=${TCP_MAX_SYN_BACKLOG}
net.ipv4.ip_local_port_range=${IP_LOCAL_PORT_RANGE}
net.ipv4.tcp_tw_reuse=${TCP_TW_REUSE}
net.ipv4.tcp_fin_timeout=${TCP_FIN_TIMEOUT}
net.ipv4.tcp_max_tw_buckets=${TCP_MAX_TW_BUCKETS}
net.ipv4.tcp_slow_start_after_idle=${TCP_SLOW_START_AFTER_IDLE}
net.ipv4.tcp_mtu_probing=${TCP_MTU_PROBING}
net.ipv4.neigh.default.gc_thresh1=${GC_THRESH1}
net.ipv4.neigh.default.gc_thresh2=${GC_THRESH2}
net.ipv4.neigh.default.gc_thresh3=${GC_THRESH3}
EOF
	if [[ $HAVE_BBR -eq 1 ]]; then
		cat <<EOF
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
EOF
	fi
}

normalize_spaces() {
	echo "$1" | tr -s '[:space:]' ' ' | sed 's/^ //;s/ $//'
}

read_current() {
	local key="$1"
	local path="/proc/sys/${key//.//}"
	if [[ ! -e "$path" ]]; then
		echo ""
		return 1
	fi
	tr -d '\n' <"$path"
	return 0
}

CHANGE_COUNT=0
UNCHANGED_COUNT=0
MISSING_COUNT=0

print_diff() {
	local key target current status
	CHANGE_COUNT=0
	UNCHANGED_COUNT=0
	MISSING_COUNT=0

	printf '%-44s %-28s %-28s %s\n' "KEY" "CURRENT" "TARGET" "STATUS"
	printf '%-44s %-28s %-28s %s\n' \
		"--------------------------------------------" \
		"----------------------------" \
		"----------------------------" \
		"--------"

	while IFS= read -r line; do
		[[ -z "$line" ]] && continue
		key="${line%%=*}"
		target="${line#*=}"
		target="$(normalize_spaces "$target")"

		if ! current="$(read_current "$key")"; then
			status="missing"
			current="(n/a)"
			MISSING_COUNT=$((MISSING_COUNT + 1))
		else
			current="$(normalize_spaces "$current")"
			if [[ "$current" == "$target" ]]; then
				status="unchanged"
				UNCHANGED_COUNT=$((UNCHANGED_COUNT + 1))
			else
				status="change"
				CHANGE_COUNT=$((CHANGE_COUNT + 1))
			fi
		fi
		printf '%-44s %-28s %-28s %s\n' "$key" "$current" "$target" "$status"
	done <<<"$(planned_lines)"

	echo
	echo "summary: change=${CHANGE_COUNT} unchanged=${UNCHANGED_COUNT} missing=${MISSING_COUNT}"
}

build_persist_conf() {
	while IFS= read -r line; do
		[[ -z "$line" ]] && continue
		local key="${line%%=*}"
		local val="${line#*=}"
		printf '%s = %s\n' "$key" "$val"
	done <<<"$(planned_lines)"
}

# Write PERSIST_FILE. The first differing snapshot is kept as <file>.bak.
# Later runs do not replace that .bak. Identical content skips the write.
install_persist_file() {
	local stage bak
	stage="$(mktemp)"
	bak="${PERSIST_FILE}.bak"
	{
		echo "# generated by tune-linux-net-throughput.sh"
		build_persist_conf
	} >"$stage"

	if [[ -f "$PERSIST_FILE" ]] && cmp -s "$PERSIST_FILE" "$stage"; then
		rm -f "$stage"
		echo "persist unchanged, path: ${PERSIST_FILE}"
		return 0
	fi
	if [[ -f "$PERSIST_FILE" && ! -e "$bak" ]]; then
		cp -p "$PERSIST_FILE" "$bak"
		echo "backup created, path: ${bak}"
	fi
	cat "$stage" >"$PERSIST_FILE"
	rm -f "$stage"
	echo "persisted, path: ${PERSIST_FILE}"
}

apply_live() {
	local line key val path cur tgt err
	while IFS= read -r line; do
		[[ -z "$line" ]] && continue
		key="${line%%=*}"
		val="${line#*=}"
		path="/proc/sys/${key//.//}"
		if [[ ! -e "$path" ]]; then
			echo "skip missing key: ${key}" >&2
			continue
		fi
		cur="$(normalize_spaces "$(tr -d '\n' <"$path")")"
		tgt="$(normalize_spaces "$val")"
		if [[ "$cur" == "$tgt" ]]; then
			continue
		fi
		if ! err="$(sysctl -w "${key}=${val}" 2>&1)"; then
			echo "set sysctl failed, key: ${key}, errmsg: ${err}" >&2
			exit 1
		fi
	done <<<"$(planned_lines)"
}

load_persist_file() {
	local err=""
	if ! err="$(sysctl -p "$PERSIST_FILE" 2>&1)"; then
		echo "load sysctl failed, path: ${PERSIST_FILE}, errmsg: ${err}" >&2
		exit 1
	fi
}

load_defaults() {
	RMEM_MAX="${RMEM_MAX:-16777216}"
	WMEM_MAX="${WMEM_MAX:-16777216}"
	RMEM_DEFAULT="${RMEM_DEFAULT:-262144}"
	WMEM_DEFAULT="${WMEM_DEFAULT:-262144}"
	OPTMEM_MAX="${OPTMEM_MAX:-20480}"
	TCP_RMEM="${TCP_RMEM:-4096 262144 16777216}"
	TCP_WMEM="${TCP_WMEM:-4096 262144 16777216}"
	TCP_MEM="${TCP_MEM:-945000 1415000 2120000}"
	NETDEV_MAX_BACKLOG="${NETDEV_MAX_BACKLOG:-250000}"
	SOMAXCONN="${SOMAXCONN:-65535}"
	TCP_MAX_SYN_BACKLOG="${TCP_MAX_SYN_BACKLOG:-65535}"
	NETDEV_BUDGET="${NETDEV_BUDGET:-600}"
	NETDEV_BUDGET_USECS="${NETDEV_BUDGET_USECS:-8000}"
	IP_LOCAL_PORT_RANGE="${IP_LOCAL_PORT_RANGE:-10000 65535}"
	TCP_TW_REUSE="${TCP_TW_REUSE:-1}"
	TCP_FIN_TIMEOUT="${TCP_FIN_TIMEOUT:-15}"
	TCP_MAX_TW_BUCKETS="${TCP_MAX_TW_BUCKETS:-2000000}"
	TCP_SLOW_START_AFTER_IDLE="${TCP_SLOW_START_AFTER_IDLE:-0}"
	TCP_MTU_PROBING="${TCP_MTU_PROBING:-1}"
	GC_THRESH1="${GC_THRESH1:-4096}"
	GC_THRESH2="${GC_THRESH2:-8192}"
	GC_THRESH3="${GC_THRESH3:-16384}"
}

main() {
	local arg
	for arg in "$@"; do
		case "$arg" in
		--dry-run) DRY_RUN=1 ;;
		--apply-only) APPLY_ONLY=1 ;;
		-h | --help)
			usage
			exit 0
			;;
		*)
			echo "unknown arg: ${arg}" >&2
			exit 2
			;;
		esac
	done

	load_defaults
	validate_inputs

	if [[ $DRY_RUN -eq 0 && ${EUID} -ne 0 ]]; then
		echo "must run as root (or use --dry-run)" >&2
		exit 1
	fi

	ensure_bbr

	echo "==== sysctl before -> after ===="
	print_diff

	if [[ $DRY_RUN -eq 1 ]]; then
		echo "dry-run only; nothing applied"
		exit 0
	fi

	apply_live

	if [[ $APPLY_ONLY -eq 0 ]]; then
		install_persist_file
		load_persist_file
	fi

	echo
	echo "==== sysctl after apply (re-read) ===="
	print_diff
	echo "done"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
	main "$@"
fi
