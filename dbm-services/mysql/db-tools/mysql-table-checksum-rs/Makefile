CARGO_BIN := mysql-table-checksum-rs
BINARY    := mysql-table-checksum
BUILD_DIR := build
DEV_DIR   := $(BUILD_DIR)/dev

LINUX_TARGET := x86_64-unknown-linux-musl
LINUX_LINKER := x86_64-linux-musl-gcc
LINUX_BIN    := target/$(LINUX_TARGET)/release/$(CARGO_BIN)

# 默认用本次构建时间；CI 需要可复现 md5 时可外部传入固定时间（如 commit 时间）
GITDATE ?= $(shell date +%Y%m%d%H%M)
# 最终产物：mysql-checksum-rs.tar.gz
TAR_PKG := mysql-checksum-rs.tar
PKG     := mysql-checksum-rs.tar.gz

.PHONY: dev release verify md5 clean

# 本地开发构建（host 平台）。macOS 上产出的是 Mach-O，仅能在本机运行。
# 产物放在 build/dev/，与 release 产物隔离，避免误传到 Linux。
dev:
	@mkdir -p $(DEV_DIR)
	cargo build
	@cp target/debug/$(CARGO_BIN) $(DEV_DIR)/$(BINARY)
	@echo "=> $(DEV_DIR)/$(BINARY)  (host binary, local debug only, DO NOT deploy)"
	@$(MAKE) --no-print-directory md5 FILE=$(DEV_DIR)/$(BINARY)

# 发布构建：交叉编译为 Linux x86_64 静态二进制（musl），strip 后写入 build/
# strip 由 Cargo.toml 的 [profile.release] strip = true 完成，跨平台工具链由 cargo 选择
release:
	@mkdir -p $(BUILD_DIR)
	CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER=$(LINUX_LINKER) \
		cargo build --release --target $(LINUX_TARGET)
	@cp $(LINUX_BIN) $(BUILD_DIR)/$(BINARY)
	@$(MAKE) --no-print-directory verify
	@ls -lh $(BUILD_DIR)/$(BINARY)
	@$(MAKE) --no-print-directory md5 FILE=$(BUILD_DIR)/$(BINARY)
	@rm -rf $(BUILD_DIR)/lib $(BUILD_DIR)/pt-table-sync $(BUILD_DIR)/$(TAR_PKG) $(BUILD_DIR)/$(PKG)
	@cp -r perl-dep/lib $(BUILD_DIR)/
	@cp -a perl-dep/pt-table-sync $(BUILD_DIR)/
	@find $(BUILD_DIR)/$(BINARY) $(BUILD_DIR)/pt-table-sync $(BUILD_DIR)/lib -exec touch -t $(GITDATE) {} +
	tar --no-xattrs -C $(BUILD_DIR) --numeric-owner -cvf $(BUILD_DIR)/$(TAR_PKG) $(BINARY) pt-table-sync lib
	gzip -n -f $(BUILD_DIR)/$(TAR_PKG)
	@ls -lh $(BUILD_DIR)/$(PKG)
	@$(MAKE) --no-print-directory md5 FILE=$(BUILD_DIR)/$(PKG)

# 校验 build/ 下的产物必须是 Linux 静态可执行文件，防止误传 host 平台产物
verify:
	@test -f $(BUILD_DIR)/$(BINARY) \
		|| { echo "ERROR: $(BUILD_DIR)/$(BINARY) not found, run 'make release' first"; exit 1; }
	@file -b $(BUILD_DIR)/$(BINARY) | grep -q "ELF 64-bit" \
		|| { echo "ERROR: not a Linux ELF binary:"; file $(BUILD_DIR)/$(BINARY); exit 1; }
	@file -b $(BUILD_DIR)/$(BINARY) | grep -Eq "statically linked|static-pie linked" \
		|| { echo "ERROR: not statically linked:"; file $(BUILD_DIR)/$(BINARY); exit 1; }
	@echo "ok: $$(file -b $(BUILD_DIR)/$(BINARY))"

# 输出产物 md5。Linux 用 md5sum，macOS 用 md5 -r，两者输出格式一致（hash  文件名）
# 用法：make md5 FILE=build/mysql-table-checksum
md5:
	@test -n "$(FILE)" || { echo "usage: make md5 FILE=<path>"; exit 1; }
	@test -f "$(FILE)" || { echo "ERROR: $(FILE) not found"; exit 1; }
	@if command -v md5sum >/dev/null 2>&1; then md5sum "$(FILE)"; else md5 -r "$(FILE)"; fi

clean:
	cargo clean
	@rm -rf $(BUILD_DIR)
