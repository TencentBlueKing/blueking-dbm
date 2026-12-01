/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package partitionsvr

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"dbm-services/common/go-pubpkg/logger"
)

const (
	ptToolkitDirName = "percona-toolkit"
	ptToolkitPrefix  = "percona-toolkit-"
	ptOSCName        = "pt-online-schema-change"
)

// findPTOnlineSchemaChange 定位 pt-online-schema-change。
// 优先 <root>/percona-toolkit/bin/pt-online-schema-change。
// 该文件不存在时，在 root 下选择版本号最高、且包含该文件的 percona-toolkit-<version> 目录。
func findPTOnlineSchemaChange(root string) (string, error) {
	defaultPath := filepath.Join(root, ptToolkitDirName, "bin", ptOSCName)
	if isRegularFile(defaultPath) {
		return defaultPath, nil
	}

	entries, err := os.ReadDir(root)
	if err != nil {
		return "", fmt.Errorf("未找到 %s，且无法扫描 %s: %w", defaultPath, root, err)
	}

	var bestName string
	var bestVer []int
	for _, ent := range entries {
		name := ent.Name()
		ver, ok := perconaToolkitVersion(name)
		if !ok {
			continue
		}
		info, statErr := os.Stat(filepath.Join(root, name))
		if statErr != nil || !info.IsDir() {
			continue
		}
		bin := filepath.Join(root, name, "bin", ptOSCName)
		if !isRegularFile(bin) {
			continue
		}
		if bestName == "" || versionGreater(ver, bestVer) {
			bestName = name
			bestVer = ver
		}
	}
	if bestName == "" {
		return "", fmt.Errorf("未找到 pt-online-schema-change：%s 不存在，%s 下也没有可用的 percona-toolkit-*", defaultPath, root)
	}
	chosen := filepath.Join(root, bestName, "bin", ptOSCName)
	logger.Info("未找到 %s，改用 %s", defaultPath, chosen)
	return chosen, nil
}

// perconaToolkitVersion 解析 percona-toolkit-3.7.2 这类目录名。只接受纯数字版本段。
func perconaToolkitVersion(name string) ([]int, bool) {
	raw, ok := strings.CutPrefix(name, ptToolkitPrefix)
	if !ok || raw == "" {
		return nil, false
	}
	parts := strings.Split(raw, ".")
	ver := make([]int, len(parts))
	for i, part := range parts {
		n, err := strconv.Atoi(part)
		if err != nil || n < 0 {
			return nil, false
		}
		ver[i] = n
	}
	return ver, true
}

func versionGreater(a, b []int) bool {
	n := len(a)
	if len(b) > n {
		n = len(b)
	}
	for i := 0; i < n; i++ {
		av, bv := 0, 0
		if i < len(a) {
			av = a[i]
		}
		if i < len(b) {
			bv = b[i]
		}
		if av != bv {
			return av > bv
		}
	}
	return false
}

func isRegularFile(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.Mode().IsRegular()
}
