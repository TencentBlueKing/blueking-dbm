PROJ=mysql-priv-tidy
# 本工具是 dbactuator 模块内的一个组件, 不再是独立的 go module
PKG_DIR=pkg/components/mysql-priv-tidy
# dbactuator 模块根目录
MODULE_ROOT=$(abspath $(shell pwd)/../../..)
VERSION = $(error please set VERSION flag)
GITHASH=""
GITDATE=""
TAR_PKG=${PROJ}.tar
PKG=${PROJ}.tar.gz
OUTPUT_DIR=build
# version/gitHash 定义在 main 包里, 用 main.version 注入
RELEASE_BUILD_FLAG="-w -s -X main.version=${VERSION} -X main.gitHash=${GITHASH} "
DEV_BUILD_FLAG="-X main.version=develop -X main.gitHash= "

.PHONY: build
build:
	cd ${MODULE_ROOT} && CGO_ENABLED=0 GOARCH=amd64 GOOS=linux go build -gcflags="all=-trimpath=${MODULE_ROOT}" -asmflags="all=-trimpath=${MODULE_ROOT}" -ldflags ${RELEASE_BUILD_FLAG} -o ${PWD}/${OUTPUT_DIR}/${PROJ} ./${PKG_DIR}/cmd

.PHONY: release-bin
release-bin: build
	# 为了保证 tar 压缩得到的包的 md5 一致，这里修改文件的时间戳，同时把 tar -zcf 拆为 tar -cf && gzip
	find ${OUTPUT_DIR} -exec touch -t ${GITDATE} {} +
	tar --no-xattrs -C ${OUTPUT_DIR} --numeric-owner -cvf ${OUTPUT_DIR}/${TAR_PKG} ${PROJ}
	gzip -n -f ${OUTPUT_DIR}/${TAR_PKG}

.PHONY: dev-bin
dev-bin:
	cd ${MODULE_ROOT} && go build -ldflags ${DEV_BUILD_FLAG} -o ${PWD}/${OUTPUT_DIR}/${PROJ} ./${PKG_DIR}/cmd
	tar -C ${OUTPUT_DIR} -zcf ${OUTPUT_DIR}/${PKG} ${PROJ}

.PHONY: test
test:
	cd ${MODULE_ROOT} && go test ./${PKG_DIR}/...

.PHONY: clean
clean:
	rm -rf ${OUTPUT_DIR}
