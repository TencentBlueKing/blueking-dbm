# bkdbm aidev skills 运行环境：Python 3.11 + dbm-mcp-cli
FROM python:3.11-slim
WORKDIR /app

# python env
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    jq \
    && rm -rf /var/lib/apt/lists/*

ENV PIP_INDEX_URL=https://mirrors.tencent.com/pypi/simple/
ENV PIP_EXTRA_INDEX_URL=https://mirrors.tencent.com/tencent_pypi/simple/
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
RUN pip cache purge

# dbm-mcp-cli bin
# download dbm-mcp-cli to /usr/bin/
# 构建期在镜像内执行 dbm-mcp-cli_download.sh：目录下有 dbm-mcp-cli 则直接使用，否则从 GitHub 下载，安装到 /usr/bin
COPY dbm-mcp-cli* /tmp/
RUN chmod 0755 /tmp/dbm-mcp-cli_download.sh \
    && DBM_MCP_CLI_DEST_DIR=/usr/bin /tmp/dbm-mcp-cli_download.sh \
    && rm -f /tmp/dbm-mcp-cli* \
    && dbm-mcp-cli --help > /dev/null
