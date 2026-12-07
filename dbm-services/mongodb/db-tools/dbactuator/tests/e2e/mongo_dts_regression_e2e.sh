#!/usr/bin/env bash
set -euo pipefail

# Local MongoDB DTS regression E2E for gaps not covered by mongo_dts_matrix_e2e.sh:
#   manual    start_wait_stop + holdConfirmFile (the real flow path): hold keeps syncing,
#             collector must NOT auto-exit before the confirm file appears
#   sigkill   collector SIGKILL after full sync -> same job auto-resumes from durable ckpt
#   port      second collector on the same http ports must be refused at start
#   transform transform.namespace renames the database on target
#   partial   check_empty_target_script only guards migrated namespaces
#   restore   mongodb_restore with skipExistCheck: importing the same dump twice succeeds
#
# Options:
#   --cases <csv>       subset of cases (default: all)
#   --keep-instance     skip deinstall after success

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${ROOT_DIR}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: run as root (sudo)." >&2
  exit 1
fi

source "${ROOT_DIR}/tests/e2e/mongo_dts_e2e_lib.sh"
dts_e2e_lib_init

CASES_CSV="manual,sigkill,port,transform,partial,restore"
KEEP_INSTANCE="${KEEP_INSTANCE:-0}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cases)
      CASES_CSV="${2:-}"
      shift 2
      ;;
    --keep-instance)
      KEEP_INSTANCE=1
      shift
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

IFS=',' read -r -a CASES <<< "${CASES_CSV}"

[[ -f "${DTS_TGZ}" ]] || die "missing ${DTS_TGZ}"
[[ -f "${PKG_PATH}" ]] || die "missing ${PKG_PATH}"

mkdir -p "${SHAKE_DIR}/logs"
ensure_loopback_ips
build_actuator

on_exit() {
  local rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    collect_failure_snapshot || true
  fi
  if [[ "${KEEP_INSTANCE}" != "1" ]]; then
    cleanup_from_manifest || true
    # assert_ports_closed uses die (exit), keep it in a subshell so the trap keeps rc.
    ( assert_ports_closed ) || true
  fi
  exit "${rc}"
}
trap on_exit EXIT

SRC_P_IP="" SRC_P_PORT="" DST_P_IP="" DST_P_PORT=""

refresh_primaries() {
  read -r SRC_P_IP SRC_P_PORT < <(current_primary_ip_port "${SRC_RS_IPS[0]}" "${SRC_RS_PORTS[0]}")
  read -r DST_P_IP DST_P_PORT < <(current_primary_ip_port "${DST_RS_IPS[0]}" "${DST_RS_PORTS[0]}")
}

# Reset source data + target business data/ckpt so each case starts like a fresh DTS task.
reset_case_data() {
  stop_collector_force
  rm -f "${SHAKE_DIR}/collector.conf" "${SHAKE_DIR}/collector.pid" "${SHAKE_DIR}/collector.stdout" \
    "${SHAKE_DIR}/collector.start_ts" "${SHAKE_DIR}/manual_stop.confirm" 2>/dev/null || true
  refresh_primaries
  mongo_eval_auth "${DST_P_IP}" "${DST_P_PORT}" '
    db.getSiblingDB("dtsdemo").dropDatabase();
    db.getSiblingDB("dtsdemo_migrated").dropDatabase();
    db.getSiblingDB("otherdb").dropDatabase();
    var m = db.getSiblingDB("mongoshake");
    m.getCollectionNames().forEach(function(c){ if (c.indexOf("ckpt_") === 0) { m.getCollection(c).drop(); } });
  '
  mongo_eval_auth "${SRC_P_IP}" "${SRC_P_PORT}" 'db.getSiblingDB("notwhite").dropDatabase();'
  seed_baseline_rs "${SRC_P_IP}" "${SRC_P_PORT}"
}

wait_doc_count() {
  # ip port db coll expected timeout_s
  local ip="$1" port="$2" dbn="$3" coll="$4" expected="$5" timeout="${6:-180}"
  local attempt=0 got=""
  while [[ ${attempt} -lt ${timeout} ]]; do
    got="$(doc_count "${ip}" "${port}" "${dbn}" "${coll}" 2>/dev/null || true)"
    if [[ "${got}" == "${expected}" ]]; then
      return 0
    fi
    attempt=$((attempt + 1))
    sleep 1
  done
  die "timeout waiting ${dbn}.${coll} count=${expected} on ${ip}:${port}, got ${got:-?}"
}

wait_job() {
  local bg_pid="$1" desc="$2"
  local rc=0
  wait "${bg_pid}" || rc=$?
  [[ "${rc}" -eq 0 ]] || die "${desc} job failed rc=${rc} (see ${ROOT_DIR}/logs and ${SHAKE_DIR})"
}

write_start_wait_stop_payload() {
  # outfile hold_confirm(0|1)
  local out="$1" hold="$2"
  cp -f "${WORK_DIR}/collector_regression.conf" "${SHAKE_DIR}/collector.conf"
  local hold_line=""
  if [[ "${hold}" == "1" ]]; then
    hold_line=",\n  \"holdConfirmFile\": \"${SHAKE_DIR}/manual_stop.confirm\""
  fi
  printf '{\n  "op": "start_wait_stop",\n  "workDir": "%s",\n  "pkgPath": "%s",\n  "confFile": "%s/collector.conf",\n  "fullHttpPort": %s,\n  "incrHttpPort": %s,\n  "lagSeconds": 15,\n  "stableRounds": 3,\n  "pollSeconds": 5,\n  "deadlineSeconds": 1200,\n  "removeConf": true%b\n}\n' \
    "${SHAKE_DIR}" "${DTS_TGZ}" "${SHAKE_DIR}" "${FULL_PORT}" "${INCR_PORT}" "${hold_line}" > "${out}"
}

gen_rs_conf() {
  SRC_KIND=rs DST_KIND=rs SOURCE_CONNECT_MODE=secondaryPreferred \
    generate_collector_conf "${WORK_DIR}/collector_regression.conf"
}

case_manual() {
  CASE_NAME="manual"
  log "======== CASE manual (start_wait_stop + holdConfirmFile) ========"
  reset_case_data
  gen_rs_conf
  write_start_wait_stop_payload "${WORK_DIR}/mongoshake_manual.json" 1

  local bg
  run_atom "e2e-dts-regression-shake-manual" "mongoshake_collector" "${WORK_DIR}/mongoshake_manual.json" "shake-manual" &
  bg=$!
  # Full sync finishes and hold begins: baseline must arrive while the job keeps running.
  wait_doc_count "${DST_P_IP}" "${DST_P_PORT}" dtsdemo orders 40 300
  kill -0 "${bg}" 2>/dev/null || die "manual job exited before confirm (auto-exit in manual mode)"
  local collector_pid
  collector_pid="$(cat "${SHAKE_DIR}/collector.pid")"
  kill -0 "${collector_pid}" 2>/dev/null || die "collector exited before manual confirm"

  # DML during hold must still be synced (collector keeps running), without any confirm yet.
  apply_incr_dml_rs "${SRC_P_IP}" "${SRC_P_PORT}"
  wait_doc_count "${DST_P_IP}" "${DST_P_PORT}" dtsdemo orders 41 180
  kill -0 "${bg}" 2>/dev/null || die "manual job exited during hold after DML"
  [[ ! -f "${SHAKE_DIR}/manual_stop.confirm" ]] || die "confirm file should not exist yet"

  # Confirm -> cut & stop in the same job.
  touch "${SHAKE_DIR}/manual_stop.confirm"
  wait_job "${bg}" "manual start_wait_stop"
  refresh_primaries
  assert_ns_synced "${SRC_P_IP}" "${SRC_P_PORT}" "${DST_P_IP}" "${DST_P_PORT}"
  assert_collector_cleaned
  log "OK: manual"
}

case_sigkill() {
  CASE_NAME="sigkill"
  log "======== CASE sigkill (auto-resume from durable ckpt) ========"
  reset_case_data
  gen_rs_conf
  write_start_wait_stop_payload "${WORK_DIR}/mongoshake_sigkill.json" 0

  local bg
  run_atom "e2e-dts-regression-shake-sigkill" "mongoshake_collector" "${WORK_DIR}/mongoshake_sigkill.json" "shake-sigkill" &
  bg=$!
  wait_doc_count "${DST_P_IP}" "${DST_P_PORT}" dtsdemo orders 40 300

  local collector_pid
  collector_pid="$(cat "${SHAKE_DIR}/collector.pid")"
  log "SIGKILL collector pid=${collector_pid}"
  kill -9 "${collector_pid}"
  # Writes while collector is down must be picked up after resume.
  apply_incr_dml_rs "${SRC_P_IP}" "${SRC_P_PORT}"

  wait_job "${bg}" "sigkill start_wait_stop"
  if ! rg -q "auto-restarted" "${ROOT_DIR}"/logs/mongo_actuator_*.log 2>/dev/null; then
    die "expected auto-restart from durable checkpoint in actuator logs"
  fi
  refresh_primaries
  assert_ns_synced "${SRC_P_IP}" "${SRC_P_PORT}" "${DST_P_IP}" "${DST_P_PORT}"
  assert_collector_cleaned
  log "OK: sigkill"
}

case_port() {
  CASE_NAME="port"
  log "======== CASE port (http port collision refused) ========"
  reset_case_data
  gen_rs_conf
  cp -f "${WORK_DIR}/collector_regression.conf" "${SHAKE_DIR}/collector.conf"
  cat > "${WORK_DIR}/mongoshake_start_only.json" <<EOF
{
  "op": "start",
  "workDir": "${SHAKE_DIR}",
  "pkgPath": "${DTS_TGZ}",
  "confFile": "${SHAKE_DIR}/collector.conf",
  "fullHttpPort": ${FULL_PORT},
  "incrHttpPort": ${INCR_PORT}
}
EOF
  run_atom "e2e-dts-regression-start" "mongoshake_collector" "${WORK_DIR}/mongoshake_start_only.json" "shake-port-1"
  sleep 2
  kill -0 "$(cat "${SHAKE_DIR}/collector.pid")" 2>/dev/null || die "first collector not running"

  # Second collector, different workDir but the same http ports: start must be refused.
  local other_dir="/data/mongo-dts/mongodtscol2"
  mkdir -p "${other_dir}/logs"
  cp -f "${WORK_DIR}/collector_regression.conf" "${other_dir}/collector.conf"
  cat > "${WORK_DIR}/mongoshake_start_other.json" <<EOF
{
  "op": "start",
  "workDir": "${other_dir}",
  "pkgPath": "${DTS_TGZ}",
  "confFile": "${other_dir}/collector.conf",
  "fullHttpPort": ${FULL_PORT},
  "incrHttpPort": ${INCR_PORT}
}
EOF
  if run_atom "e2e-dts-regression-start2" "mongoshake_collector" "${WORK_DIR}/mongoshake_start_other.json" "shake-port-2"; then
    rm -rf "${other_dir}"
    die "second collector on same http ports should have been refused"
  fi
  if ! rg -q "already in use" "${ROOT_DIR}"/logs/mongo_actuator_*.log 2>/dev/null; then
    rm -rf "${other_dir}"
    die "expected 'already in use' refusal in actuator logs"
  fi
  rm -rf "${other_dir}"

  # First collector must be untouched by the refused second start.
  kill -0 "$(cat "${SHAKE_DIR}/collector.pid")" 2>/dev/null || die "first collector died after port collision attempt"
  cat > "${WORK_DIR}/mongoshake_stop_only.json" <<EOF
{
  "op": "stop",
  "workDir": "${SHAKE_DIR}",
  "removeConf": true
}
EOF
  run_atom "e2e-dts-regression-stop" "mongoshake_collector" "${WORK_DIR}/mongoshake_stop_only.json" "shake-port-stop"
  log "OK: port"
}

case_transform() {
  CASE_NAME="transform"
  log "======== CASE transform (transform.namespace) ========"
  reset_case_data
  gen_rs_conf
  sed -i 's/^transform.namespace =.*/transform.namespace = dtsdemo:dtsdemo_migrated/' \
    "${WORK_DIR}/collector_regression.conf"
  grep -q '^transform.namespace = dtsdemo:dtsdemo_migrated' "${WORK_DIR}/collector_regression.conf"
  write_start_wait_stop_payload "${WORK_DIR}/mongoshake_transform.json" 0
  run_atom "e2e-dts-regression-transform" "mongoshake_collector" "${WORK_DIR}/mongoshake_transform.json" "shake-transform"

  refresh_primaries
  local src_cnt dst_cnt src_hash dst_hash
  src_cnt="$(doc_count "${SRC_P_IP}" "${SRC_P_PORT}" dtsdemo orders)"
  dst_cnt="$(doc_count "${DST_P_IP}" "${DST_P_PORT}" dtsdemo_migrated orders)"
  [[ "${src_cnt}" == "${dst_cnt}" ]] || die "transform count mismatch src=${src_cnt} migrated=${dst_cnt}"
  # canonical_hash takes (ip port db coll); compare across renamed db.
  src_hash="$(canonical_hash "${SRC_P_IP}" "${SRC_P_PORT}" dtsdemo orders)"
  dst_hash="$(canonical_hash "${DST_P_IP}" "${DST_P_PORT}" dtsdemo_migrated orders)"
  [[ "${src_hash}" == "${dst_hash}" ]] || die "transform hash mismatch src=${src_hash} migrated=${dst_hash}"
  local leaked
  leaked="$(mongo_eval_auth "${DST_P_IP}" "${DST_P_PORT}" 'print(db.getSiblingDB("dtsdemo").getCollectionNames().length)' | tr -d '[:space:]')"
  [[ "${leaked}" == "0" ]] || die "unrenamed dtsdemo leaked to target"
  assert_collector_cleaned
  log "OK: transform"
}

case_partial() {
  CASE_NAME="partial"
  log "======== CASE partial (empty-target check scoped to migrated namespaces) ========"
  reset_case_data
  # Generate the real check script from the repo python helper (stdlib-only module).
  CHECK_SCRIPT_FILE="${WORK_DIR}/check_empty_target.sh" REPO_ROOT="${REPO_ROOT}" \
  DST_IP="${DST_P_IP}" DST_PORT="${DST_P_PORT}" ADMIN_USER="${ADMIN_USER}" ADMIN_PASS="${ADMIN_PASS}" \
  python3 - <<'PY'
import importlib.util, os
path = os.path.join(os.environ["REPO_ROOT"], "dbm-ui/backend/flow/utils/mongodb/mongoshake_conf.py")
spec = importlib.util.spec_from_file_location("mongoshake_conf", path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
script = mod.check_empty_target_script(
    os.environ["DST_IP"], int(os.environ["DST_PORT"]),
    os.environ["ADMIN_USER"], os.environ["ADMIN_PASS"],
    namespaces=["dtsdemo.orders"],
)
with open(os.environ["CHECK_SCRIPT_FILE"], "w", encoding="utf-8") as f:
    f.write(script)
PY
  local run_check="PATH=${BIN_DIR}/mongodb/bin:${PATH} bash ${WORK_DIR}/check_empty_target.sh"

  # Unrelated data on target must not block a partial migration.
  mongo_eval_auth "${DST_P_IP}" "${DST_P_PORT}" 'db.getSiblingDB("otherdb").keep.insertOne({_id:1,x:1})'
  if ! eval "${run_check}" >"${WORK_DIR}/check_partial_pass.log" 2>&1; then
    cat "${WORK_DIR}/check_partial_pass.log" >&2
    die "partial check should pass with only unrelated collections on target"
  fi
  # A document in the migrated namespace must block it.
  mongo_eval_auth "${DST_P_IP}" "${DST_P_PORT}" 'db.getSiblingDB("dtsdemo").orders.insertOne({_id:999999,x:1})'
  if eval "${run_check}" >"${WORK_DIR}/check_partial_fail.log" 2>&1; then
    die "partial check should fail when migrated namespace has documents"
  fi
  rg -q "target not empty" "${WORK_DIR}/check_partial_fail.log" \
    || die "expected 'target not empty' in partial check log"
  mongo_eval_auth "${DST_P_IP}" "${DST_P_PORT}" 'db.getSiblingDB("dtsdemo").dropDatabase(); db.getSiblingDB("otherdb").dropDatabase();'
  log "OK: partial"
}

case_restore() {
  CASE_NAME="restore"
  log "======== CASE restore (skipExistCheck duplicate import) ========"
  reset_case_data
  local dump_root="${WORK_DIR}/restorepkg" tar_file="${WORK_DIR}/restorepkg.tar.gz"
  rm -rf "${dump_root}" "${tar_file}"
  mkdir -p "${dump_root}"
  local mongodump_bin="${BIN_DIR}/mongodb/bin/mongodump"
  [[ -x "${mongodump_bin}" ]] || die "mongodump not found at ${mongodump_bin}"
  # mongodb_restore looks up mongorestore under /home/<actuator-user>/dbtools/mg/mongotools;
  # stage the local tools dir there when running as root in this test environment.
  if [[ ! -e /home/root/dbtools/mg/mongotools ]]; then
    local cand
    for cand in /data/home/mysql/dbtools/mongotools /home/mysql/dbtools/mongotools; do
      if [[ -e "${cand}/mongorestore.100.7" ]]; then
        mkdir -p /home/root/dbtools/mg
        ln -s "${cand}" /home/root/dbtools/mg/mongotools
        break
      fi
    done
  fi
  "${mongodump_bin}" --host "${SRC_P_IP}" --port "${SRC_P_PORT}" \
    -u "${ADMIN_USER}" -p "${ADMIN_PASS}" --authenticationDatabase admin \
    --db dtsdemo --out "${dump_root}" >/dev/null
  tar -czf "${tar_file}" -C "${WORK_DIR}" restorepkg

  local recover_dir="${WORK_DIR}/recover"
  mkdir -p "${recover_dir}"
  cat > "${WORK_DIR}/mongodb_restore.json" <<EOF
{
  "ip": "${DST_P_IP}",
  "port": ${DST_P_PORT},
  "adminUsername": "${ADMIN_USER}",
  "adminPassword": "${ADMIN_PASS}",
  "instanceType": "mongod",
  "Args": {
    "recoverDir": "${recover_dir}",
    "localFile": "${tar_file}",
    "isPartial": false,
    "oplog": false,
    "nsFilter": {},
    "skipExistCheck": true
  }
}
EOF
  # First import into the empty target, second import of the same dump must be
  # tolerated as duplicate-key skips (retry / multi-shard append semantics).
  run_atom "e2e-dts-regression-restore1" "mongodb_restore" "${WORK_DIR}/mongodb_restore.json" "restore-1"
  wait_doc_count "${DST_P_IP}" "${DST_P_PORT}" dtsdemo orders 40 120
  run_atom "e2e-dts-regression-restore2" "mongodb_restore" "${WORK_DIR}/mongodb_restore.json" "restore-2"
  local cnt
  cnt="$(doc_count "${DST_P_IP}" "${DST_P_PORT}" dtsdemo orders)"
  [[ "${cnt}" == "40" ]] || die "duplicate import changed count: ${cnt}"
  log "OK: restore"
}

deploy_replicaset src "${SRC_RS_SET}" \
  "${SRC_RS_IPS[0]}" "${SRC_RS_PORTS[0]}" \
  "${SRC_RS_IPS[1]}" "${SRC_RS_PORTS[1]}" \
  "${SRC_RS_IPS[2]}" "${SRC_RS_PORTS[2]}"
deploy_replicaset dst "${DST_RS_SET}" \
  "${DST_RS_IPS[0]}" "${DST_RS_PORTS[0]}" \
  "${DST_RS_IPS[1]}" "${DST_RS_PORTS[1]}" \
  "${DST_RS_IPS[2]}" "${DST_RS_PORTS[2]}"
refresh_primaries
seed_baseline_rs "${SRC_P_IP}" "${SRC_P_PORT}"
create_dts_users_on_all_source_rs rs
create_dts_users_on_target rs

for c in "${CASES[@]}"; do
  case "${c}" in
    manual) case_manual ;;
    sigkill) case_sigkill ;;
    port) case_port ;;
    transform) case_transform ;;
    partial) case_partial ;;
    restore) case_restore ;;
    *) die "unknown case: ${c}" ;;
  esac
done

drop_temp_users_and_ckpt rs rs
echo "OK: DTS regression cases passed: ${CASES_CSV}"
