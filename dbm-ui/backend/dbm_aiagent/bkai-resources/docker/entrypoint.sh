#!/usr/bin/env bash
# dbm-aidev-init: render mcps → bkai-init validate → sync
#
# Job 必填:
#   BK_APIGW_STAGE_NAME
#   BKAI_SPACE               (目标空间完整 ID；不会自动拼租户前缀，如单租户 default-bkaidev / 多租户 system-bkaidev)
#   BKAI_AGENT_IMAGE_REPO    (Skill 基础镜像仓库前缀，不带末尾 /，用于渲染 Dockerfile)
#   BKAI_TENANT_ID           (BKPAAS_MULTI_TENANT_MODE=true 时必填，填应用实际归属租户，不默认 system)
# Job 鉴权/身份:
#   BKAI_APP_CODE / BKAI_APP_SECRET (或 BKPAAS_APP_ID / BKPAAS_APP_SECRET)
#   BK_API_URL_TMPL / BKAI_BASE_URL (由 BK_API_URL_TMPL 自动推导 bk-aidev 与 bk-user 网关地址)
#   BKPAAS_ADMIN_USERNAME    (生产部署请留空 BKAI_USERNAME，由 bkai-init 通过 BK User 解析真实 bk_username)
# Job 可选:
#   BK_APIGW_MCP_NAME        (默认 bkdbm-mcp)
#   BKPAAS_MULTI_TENANT_MODE (默认 false；多租户环境需为 true，否则 bkai-init 不带租户头)
#   BKAI_PUBLISH             (默认 1，传 0 则只同步草稿)
#   BKAI_PUBLISH_CONFIG_ONLY (默认 1)
#   BKAI_ADMINS              (可选，空格分隔的 bk_username，追加 Agent 管理员)
#   BKAI_EXCLUDE_RESOURCES   (可选，空格分隔的 kind/code，如 "agent/ai-dbm"，跳过对应资源)
set -euo pipefail

PKG=/app/bkai-resources
GATEWAY="${BK_APIGW_MCP_NAME:-bkdbm-mcp}"
STAGE="${BK_APIGW_STAGE_NAME:?BK_APIGW_STAGE_NAME is required}"
SPACE="${BKAI_SPACE:?BKAI_SPACE (space id) is required}"
AGENT_IMAGE_REPO="${BKAI_AGENT_IMAGE_REPO:?BKAI_AGENT_IMAGE_REPO is required}"
AGENT_IMAGE_REPO="${AGENT_IMAGE_REPO%/}"
MULTI_TENANT_MODE="$(printf '%s' "${BKPAAS_MULTI_TENANT_MODE:-false}" | tr '[:upper:]' '[:lower:]')"
TENANT_ID="${BKAI_TENANT_ID:-}"
PUBLISH="${BKAI_PUBLISH:-1}"
PUBLISH_CONFIG_ONLY="${BKAI_PUBLISH_CONFIG_ONLY:-1}"

if [[ "${MULTI_TENANT_MODE}" == "true" && -z "${TENANT_ID}" ]]; then
  echo "[dbm-aidev-init] error: BKAI_TENANT_ID is required when BKPAAS_MULTI_TENANT_MODE=true" >&2
  exit 1
fi

echo "[dbm-aidev-init] gateway=${GATEWAY} stage=${STAGE} multi_tenant=${MULTI_TENANT_MODE} tenant=${TENANT_ID:-<none>} space=${SPACE} agent_image_repo=${AGENT_IMAGE_REPO} publish=${PUBLISH}"

python3 "${PKG}/docker/render_agent_configs.py" \
  --package "${PKG}" \
  --bindings "${PKG}/docker/mcp_bindings.json" \
  --gateway "${GATEWAY}" \
  --stage "${STAGE}"

COMMON_ARGS=(
  -f "${PKG}/bkai.yaml"
  --space "${SPACE}"
  --var "BKAI_AGENT_IMAGE_REPO=${AGENT_IMAGE_REPO}"
)

SYNC_ARGS=(
  "${COMMON_ARGS[@]}"
  --confirm
)

if [[ -n "${TENANT_ID}" ]]; then
  SYNC_ARGS+=(--tenant-id "${TENANT_ID}")
fi

if [[ "${PUBLISH}" == "1" ]]; then
  SYNC_ARGS+=(--publish "--publish_config_only=${PUBLISH_CONFIG_ONLY}")
fi

if [[ -n "${BKAI_ADMINS:-}" ]]; then
  read -r -a ADMINS <<< "${BKAI_ADMINS}"
  SYNC_ARGS+=(--admins "${ADMINS[@]}")
fi

if [[ -n "${BKAI_EXCLUDE_RESOURCES:-}" ]]; then
  read -r -a EXCLUDE_RESOURCES <<< "${BKAI_EXCLUDE_RESOURCES}"
  for res in "${EXCLUDE_RESOURCES[@]}"; do
    SYNC_ARGS+=(--exclude-resource "${res}")
  done
fi

bkai-init validate "${COMMON_ARGS[@]}"
bkai-init sync "${SYNC_ARGS[@]}"

echo "[dbm-aidev-init] done"
