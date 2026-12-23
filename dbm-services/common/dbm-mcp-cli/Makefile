APP_NAME := dbm-mcp-cli
BUILD_DIR := build
GO := go
GOFLAGS := -trimpath
LDFLAGS := -s -w

# 默认目标平台
GOOS ?= $(shell go env GOOS)
GOARCH ?= $(shell go env GOARCH)

.PHONY: all build clean test lint install

all: build-all

build:
	@mkdir -p $(BUILD_DIR)
	CGO_ENABLED=0 $(GO) build $(GOFLAGS) -ldflags "$(LDFLAGS)" -o $(BUILD_DIR)/$(APP_NAME) .
	cp $(BUILD_DIR)/$(APP_NAME) bkdbm-aidev-skills-env/$(APP_NAME)

# 交叉编译
build-linux:
	@mkdir -p $(BUILD_DIR)
	CGO_ENABLED=0 GOOS=linux GOARCH=amd64 $(GO) build $(GOFLAGS) -ldflags "$(LDFLAGS)" -o $(BUILD_DIR)/$(APP_NAME)-linux-amd64 .
	cp $(BUILD_DIR)/$(APP_NAME)-linux-amd64 bkdbm-aidev-skills-env/$(APP_NAME)

build-darwin:
	@mkdir -p $(BUILD_DIR)
	CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 $(GO) build $(GOFLAGS) -ldflags "$(LDFLAGS)" -o $(BUILD_DIR)/$(APP_NAME)-darwin-arm64 .

build-windows:
	@mkdir -p $(BUILD_DIR)
	CGO_ENABLED=0 GOOS=windows GOARCH=amd64 $(GO) build $(GOFLAGS) -ldflags "$(LDFLAGS)" -o $(BUILD_DIR)/$(APP_NAME)-windows-amd64.exe .

build-all: build-linux build-darwin build-windows

test:
	$(GO) test ./... -v

clean:
	rm -rf $(BUILD_DIR)

install: build
	cp $(BUILD_DIR)/$(APP_NAME) $(GOPATH)/bin/$(APP_NAME) 2>/dev/null || \
	cp $(BUILD_DIR)/$(APP_NAME) /usr/local/bin/$(APP_NAME)
