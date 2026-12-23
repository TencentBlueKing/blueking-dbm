#!/bin/bash
set -euo pipefail

# ============================================================
# install_dbm_mcp_cli.sh
# 从 https://git.example.com/dbs/go-mcporter/-/releases 下载最新的
# go-mcporter 并安装到 /usr/local/bin，同时配置 DBM MCP 环境。
# ============================================================

INSTALL_DIR="/usr/local/bin"
BINARY_NAME="go-mcporter"
SYMLINK_NAME="dbm-mcp-cli"
RELEASE_BASE_URL="https://git.example.com/dbs/go-mcporter/-/releases"
CONFIG_MCP_FILE="$HOME/.bkdbm_mcp_servers"
CONFIG_TOKEN_FILE="$HOME/.bkdbm_access_token"

# ---------- Helper functions ----------

info() {
    echo -e "\033[1;32m[INFO]\033[0m $*"
}

warn() {
    echo -e "\033[1;33m[WARN]\033[0m $*"
}

error() {
    echo -e "\033[1;31m[ERROR]\033[0m $*" >&2
    exit 1
}

detect_os_arch() {
    local os arch

    os="$(uname -s | tr '[:upper:]' '[:lower:]')"
    arch="$(uname -m)"

    case "$os" in
        linux)  os="linux" ;;
        darwin) os="darwin" ;;
        *)      error "Unsupported OS: $os" ;;
    esac

    case "$arch" in
        x86_64|amd64)  arch="amd64" ;;
        aarch64|arm64) arch="arm64" ;;
        *)             error "Unsupported architecture: $arch" ;;
    esac

    echo "${os}-${arch}"
}

# ---------- Step 1: Download latest go-mcporter ----------

info "Detecting platform..."
PLATFORM="$(detect_os_arch)"
info "Platform: $PLATFORM"

info "Fetching latest release info from git.example.com..."

# Try to get the latest release tag via the releases page
# The asset naming convention: go-mcporter-<os>-<arch> (e.g. go-mcporter-darwin-arm64)
LATEST_TAG=$(curl -sSf "${RELEASE_BASE_URL}" 2>/dev/null \
    | grep -oP '/-/releases/\K[^"]+' \
    | head -1 || true)

if [ -z "$LATEST_TAG" ]; then
    # Fallback: try permalink pattern
    LATEST_TAG=$(curl -sSf "${RELEASE_BASE_URL}" 2>/dev/null \
        | grep -oE 'tag/[^"]+' \
        | head -1 \
        | sed 's|tag/||' || true)
fi

if [ -z "$LATEST_TAG" ]; then
    warn "Could not auto-detect latest release tag."
    read -rp "Please enter the release tag (e.g. v1.0.0): " LATEST_TAG
    if [ -z "$LATEST_TAG" ]; then
        error "Release tag is required."
    fi
fi

info "Latest release tag: $LATEST_TAG"

# Construct download URL
# Attachment naming: go-mcporter-<os>-<arch> (e.g. go-mcporter-darwin-arm64, go-mcporter-linux-amd64)
DOWNLOAD_URL="${RELEASE_BASE_URL}/${LATEST_TAG}/downloads/${BINARY_NAME}-${PLATFORM}"

info "Download URL: $DOWNLOAD_URL"
info "Downloading go-mcporter..."

TMPDIR_DL="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_DL"' EXIT

if curl -sSfL -o "$TMPDIR_DL/$BINARY_NAME" "$DOWNLOAD_URL" 2>/dev/null; then
    BINARY_PATH="$TMPDIR_DL/$BINARY_NAME"
else
    error "Failed to download go-mcporter from:\n  $DOWNLOAD_URL\nPlease check network and release URL."
fi

if [ -z "${BINARY_PATH:-}" ] || [ ! -f "$BINARY_PATH" ]; then
    error "Binary not found after download/extraction."
fi

chmod +x "$BINARY_PATH"

# ---------- Step 2: Install binary and create symlink ----------

info "Installing to ${INSTALL_DIR}/${BINARY_NAME} ..."

if [ -w "$INSTALL_DIR" ]; then
    cp "$BINARY_PATH" "${INSTALL_DIR}/${BINARY_NAME}"
else
    sudo cp "$BINARY_PATH" "${INSTALL_DIR}/${BINARY_NAME}"
fi

info "Creating symlink: ${INSTALL_DIR}/${SYMLINK_NAME} -> ${INSTALL_DIR}/${BINARY_NAME}"

if [ -w "$INSTALL_DIR" ]; then
    ln -sf "${INSTALL_DIR}/${BINARY_NAME}" "${INSTALL_DIR}/${SYMLINK_NAME}"
else
    sudo ln -sf "${INSTALL_DIR}/${BINARY_NAME}" "${INSTALL_DIR}/${SYMLINK_NAME}"
fi

info "Installation complete: $(${INSTALL_DIR}/${BINARY_NAME} --version 2>/dev/null || echo "${INSTALL_DIR}/${BINARY_NAME}")"

# ---------- Step 3: Configure DBM_MCPS and ACCESS_TOKEN ----------

echo ""
info "=== Configure DBM MCP ==="
echo ""

# DBM_MCPS
if [ -f "$CONFIG_MCP_FILE" ] && [ -s "$CONFIG_MCP_FILE" ]; then
    info "Existing MCP servers config found at $CONFIG_MCP_FILE:"
    cat "$CONFIG_MCP_FILE"
    echo ""
    read -rp "Overwrite with new value? [y/N]: " OVERWRITE_MCPS
    if [[ ! "$OVERWRITE_MCPS" =~ ^[Yy]$ ]]; then
        info "Keeping existing $CONFIG_MCP_FILE"
        SKIP_MCPS=true
    fi
fi

if [ "${SKIP_MCPS:-}" != "true" ]; then
    echo "Please enter DBM_MCPS (MCP server URLs, one per line, empty line to finish):"
    echo "  Example: https://bkapigw.example.com/prod/api/v2/mcp-servers/bkdbm-mcp-prod-mysql-query/mcp/"
    echo ""
    MCP_LINES=""
    while true; do
        read -rp "> " line
        if [ -z "$line" ]; then
            break
        fi
        MCP_LINES="${MCP_LINES}${line}"$'\n'
    done

    if [ -n "$MCP_LINES" ]; then
        echo -n "$MCP_LINES" > "$CONFIG_MCP_FILE"
        chmod 600 "$CONFIG_MCP_FILE"
        info "Saved MCP servers to $CONFIG_MCP_FILE"
    else
        warn "No MCP servers provided, skipping."
    fi
fi

echo ""

# ACCESS_TOKEN
if [ -f "$CONFIG_TOKEN_FILE" ] && [ -s "$CONFIG_TOKEN_FILE" ]; then
    info "Existing access token found at $CONFIG_TOKEN_FILE"
    read -rp "Overwrite with new value? [y/N]: " OVERWRITE_TOKEN
    if [[ ! "$OVERWRITE_TOKEN" =~ ^[Yy]$ ]]; then
        info "Keeping existing $CONFIG_TOKEN_FILE"
        SKIP_TOKEN=true
    fi
fi

if [ "${SKIP_TOKEN:-}" != "true" ]; then
    read -rsp "Please enter ACCESS_TOKEN: " ACCESS_TOKEN_INPUT
    echo ""

    if [ -n "$ACCESS_TOKEN_INPUT" ]; then
        echo -n "$ACCESS_TOKEN_INPUT" > "$CONFIG_TOKEN_FILE"
        chmod 600 "$CONFIG_TOKEN_FILE"
        info "Saved access token to $CONFIG_TOKEN_FILE"
    else
        warn "No access token provided, skipping."
    fi
fi

# ---------- Done ----------

echo ""
info "=== Setup Complete ==="
echo ""
echo "  Binary:   ${INSTALL_DIR}/${BINARY_NAME}"
echo "  Symlink:  ${INSTALL_DIR}/${SYMLINK_NAME}"
echo "  MCP List: ${CONFIG_MCP_FILE}"
echo "  Token:    ${CONFIG_TOKEN_FILE}"
echo ""
echo "Usage:"
echo "  dbm-mcp-cli list"
echo "  dbm-mcp-cli call <server>.<tool> [args...]"
echo ""
