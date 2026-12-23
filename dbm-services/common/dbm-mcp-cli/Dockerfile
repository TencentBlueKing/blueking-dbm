FROM python:3.11-slim

WORKDIR /app
COPY build/go-mcporter /usr/bin/go-mcporter
RUN ln -s /usr/bin/go-mcporter /usr/bin/mcporter
# RUN ln -s /usr/bin/go-mcporter /usr/bin/dbm-mcp-cli
COPY dbm-mcp-cli /usr/bin/dbm-mcp-cli
RUN chmod +x /usr/bin/mcporter && chmod +x /usr/bin/dbm-mcp-cli
ENV PATH=$PATH:/usr/bin

RUN apt-get update && apt-get install -y --no-install-recommends \
    jq \
    && rm -rf /var/lib/apt/lists/*

ENV PIP_INDEX_URL=https://mirrors.tencent.com/pypi/simple/
ENV PIP_EXTRA_INDEX_URL=https://mirrors.tencent.com/tencent_pypi/simple/
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
RUN pip cache purge


# COPY dbm-mcp-cli /usr/bin/dbm-mcp-cli
RUN ln -s /usr/bin/go-mcporter /usr/bin/dbm-mcp-cli
RUN chmod +x /usr/bin/mcporter && chmod +x /usr/bin/dbm-mcp-cli