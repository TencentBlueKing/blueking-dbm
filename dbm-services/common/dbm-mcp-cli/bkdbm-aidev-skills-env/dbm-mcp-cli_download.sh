#!/usr/bin/env bash
# 获取 dbm-mcp-cli 到目标目录（默认脚本当前目录），供镜像构建时使用。
# 由 Dockerfile 在构建镜像时于容器内执行（COPY 进镜像后 RUN）。
#
# 顺序：
#   1. 脚本所在目录存在 dbm-mcp-cli 时，直接使用它（复制到目标目录）
#   2. 否则从 GitHub Release 下载；默认不校验 sha256
#
# 环境变量（均可选）：
#   DBM_MCP_CLI_VERSION   Release 版本，默认 v1.0.0
#   DBM_MCP_CLI_SHA256    二进制 sha256；设置后才校验下载结果，默认不校验
#   DBM_MCP_CLI_DEST_DIR  目标目录，默认脚本当前目录.
#       例如: DBM_MCP_CLI_DEST_DIR=/usr/bin ./dbm-mcp-cli_download.sh
set -euo pipefail

VERSION="${DBM_MCP_CLI_VERSION:-v1.0.0}"
URL="https://github.com/TencentBlueKing/blueking-dbm/releases/download/${VERSION}/dbm-mcp-cli-linux-amd64"
SHA256="${DBM_MCP_CLI_SHA256:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_BIN="${SCRIPT_DIR}/dbm-mcp-cli"
DEST_DIR="${DBM_MCP_CLI_DEST_DIR:-${SCRIPT_DIR}}"
DEST_BIN="${DEST_DIR}/dbm-mcp-cli"

# macOS 自带 shasum，Linux 自带 sha256sum
file_sha256() {
    if command -v sha256sum > /dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

mkdir -p "${DEST_DIR}"

if [ -f "${LOCAL_BIN}" ]; then
    if [ "${LOCAL_BIN}" != "${DEST_BIN}" ]; then
        cp -f "${LOCAL_BIN}" "${DEST_BIN}"
    fi
    echo ">>> 使用当前目录已有的 dbm-mcp-cli：${LOCAL_BIN}"
elif [ -f "${DEST_BIN}" ]; then
    echo ">>> dbm-mcp-cli 已存在于目标目录，跳过下载：${DEST_BIN}"
else
    echo ">>> 下载 dbm-mcp-cli ${VERSION}"
    curl -fsSL --retry 3 -o "${DEST_BIN}.tmp" "${URL}"
    if [ -n "${SHA256}" ]; then
        ACTUAL="$(file_sha256 "${DEST_BIN}.tmp")"
        if [ "${ACTUAL}" != "${SHA256}" ]; then
            echo "错误：sha256 校验失败，期望 ${SHA256}，实际 ${ACTUAL}"
            rm -f "${DEST_BIN}.tmp"
            exit 1
        fi
    fi
    mv "${DEST_BIN}.tmp" "${DEST_BIN}"
fi

chmod 0755 "${DEST_BIN}"
echo ">>> dbm-mcp-cli 已就绪：${DEST_BIN}"
