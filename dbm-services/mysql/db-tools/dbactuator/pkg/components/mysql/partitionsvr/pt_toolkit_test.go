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
	"os"
	"path/filepath"
	"testing"
)

func TestFindPTOnlineSchemaChangePrefersDefaultDir(t *testing.T) {
	root := t.TempDir()
	touchPT(t, root, "percona-toolkit")
	touchPT(t, root, "percona-toolkit-3.7.2")

	got, err := findPTOnlineSchemaChange(root)
	if err != nil {
		t.Fatal(err)
	}
	want := filepath.Join(root, "percona-toolkit", "bin", "pt-online-schema-change")
	if got != want {
		t.Fatalf("got %s, want %s", got, want)
	}
}

func TestFindPTOnlineSchemaChangePicksHighestVersion(t *testing.T) {
	root := t.TempDir()
	touchPT(t, root, "percona-toolkit-3.5.8")
	touchPT(t, root, "percona-toolkit-3.7.2")
	touchPT(t, root, "percona-toolkit-3.10.1")
	touchPT(t, root, "percona-toolkit-3.9.9")

	got, err := findPTOnlineSchemaChange(root)
	if err != nil {
		t.Fatal(err)
	}
	want := filepath.Join(root, "percona-toolkit-3.10.1", "bin", "pt-online-schema-change")
	if got != want {
		t.Fatalf("got %s, want %s", got, want)
	}
}

func TestFindPTOnlineSchemaChangeSkipsVersionWithoutBinary(t *testing.T) {
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, "percona-toolkit-3.7.2", "bin"), 0o755); err != nil {
		t.Fatal(err)
	}
	touchPT(t, root, "percona-toolkit-3.5.8")

	got, err := findPTOnlineSchemaChange(root)
	if err != nil {
		t.Fatal(err)
	}
	want := filepath.Join(root, "percona-toolkit-3.5.8", "bin", "pt-online-schema-change")
	if got != want {
		t.Fatalf("got %s, want %s", got, want)
	}
}

func TestFindPTOnlineSchemaChangeIgnoresNonVersionNames(t *testing.T) {
	root := t.TempDir()
	touchPT(t, root, "percona-toolkit-3.5.8-el7")
	touchPT(t, root, "percona-toolkit-latest")
	touchPT(t, root, "percona-toolkit-3.5.8")

	got, err := findPTOnlineSchemaChange(root)
	if err != nil {
		t.Fatal(err)
	}
	want := filepath.Join(root, "percona-toolkit-3.5.8", "bin", "pt-online-schema-change")
	if got != want {
		t.Fatalf("got %s, want %s", got, want)
	}
}

func TestFindPTOnlineSchemaChangeMissing(t *testing.T) {
	root := t.TempDir()
	if _, err := findPTOnlineSchemaChange(root); err == nil {
		t.Fatal("expected error when toolkit is missing")
	}
}

func touchPT(t *testing.T, root, dir string) {
	t.Helper()
	binDir := filepath.Join(root, dir, "bin")
	if err := os.MkdirAll(binDir, 0o755); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(binDir, "pt-online-schema-change")
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
}
