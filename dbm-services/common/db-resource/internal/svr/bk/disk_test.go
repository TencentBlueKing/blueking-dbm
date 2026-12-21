package bk

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"
)

func TestExtractFirstJSONObject(t *testing.T) {
	tests := []struct {
		name     string
		input    string
		want     string
		wantErr  bool
		validate func(t *testing.T, got string) // 用于验证提取的JSON是否有效
	}{
		{
			name:  "单个JSON对象",
			input: `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[]}`,
			want:  `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[]}`,
			validate: func(t *testing.T, got string) {
				var obj ShellResCollection
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
			},
		},
		{
			name:  "多个JSON对象连在一起",
			input: `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[]}{"cpu":128,"mem":436373,"region":"","zone":"","disk":[]}`,
			want:  `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[]}`,
			validate: func(t *testing.T, got string) {
				var obj ShellResCollection
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
				if obj.Cpu != 128 {
					t.Errorf("期望 CPU=128, 得到 %d", obj.Cpu)
				}
			},
		},
		{
			name:  "嵌套JSON对象",
			input: `{"cpu":128,"mem":436373,"disk":[{"mount_point":"/data","size":21461}]}`,
			want:  `{"cpu":128,"mem":436373,"disk":[{"mount_point":"/data","size":21461}]}`,
			validate: func(t *testing.T, got string) {
				var obj ShellResCollection
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
				if len(obj.Disk) != 1 {
					t.Errorf("期望 1 个磁盘, 得到 %d", len(obj.Disk))
				}
			},
		},
		{
			name:  "包含字符串中的大括号",
			input: `{"cpu":128,"message":"包含{大括号}的字符串","disk":[]}`,
			want:  `{"cpu":128,"message":"包含{大括号}的字符串","disk":[]}`,
			validate: func(t *testing.T, got string) {
				var obj map[string]interface{}
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
			},
		},
		{
			name:  "包含转义字符",
			input: `{"cpu":128,"message":"包含\"引号\"的字符串","disk":[]}`,
			want:  `{"cpu":128,"message":"包含\"引号\"的字符串","disk":[]}`,
			validate: func(t *testing.T, got string) {
				var obj map[string]interface{}
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
			},
		},
		{
			name:  "JSON前后有额外文本",
			input: `some text before {"cpu":128,"mem":436373,"disk":[]} some text after`,
			want:  `{"cpu":128,"mem":436373,"disk":[]}`,
			validate: func(t *testing.T, got string) {
				var obj ShellResCollection
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
			},
		},
		{
			name:  "实际日志格式-多个JSON对象",
			input: `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[{"mount_point":"/data","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""},{"mount_point":"/data1","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""}]}{"cpu":128,"mem":436373,"region":"","zone":"","disk":[{"mount_point":"/data","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""},{"mount_point":"/data1","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""}]}`,
			want:  `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[{"mount_point":"/data","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""},{"mount_point":"/data1","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""}]}`,
			validate: func(t *testing.T, got string) {
				var obj ShellResCollection
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
				if obj.Cpu != 128 {
					t.Errorf("期望 CPU=128, 得到 %d", obj.Cpu)
				}
				if len(obj.Disk) != 2 {
					t.Errorf("期望 2 个磁盘, 得到 %d", len(obj.Disk))
				}
			},
		},
		{
			name:    "空字符串",
			input:   "",
			want:    "",
			wantErr: true,
		},
		{
			name:    "没有JSON对象",
			input:   "this is just text without json",
			want:    "",
			wantErr: true,
		},
		{
			name:  "只有开始大括号",
			input: `{"cpu":128,"mem":436373`,
			want:  "",
			validate: func(t *testing.T, got string) {
				if got != "" {
					t.Errorf("期望空字符串，得到: %s", got)
				}
			},
		},
		{
			name:  "深度嵌套JSON",
			input: `{"level1":{"level2":{"level3":{"value":123}}}}`,
			want:  `{"level1":{"level2":{"level3":{"value":123}}}}`,
			validate: func(t *testing.T, got string) {
				var obj map[string]interface{}
				if err := json.Unmarshal([]byte(got), &obj); err != nil {
					t.Errorf("提取的JSON无效: %v", err)
				}
			},
		},
		{
			name:  "JSON数组",
			input: `[{"cpu":128},{"cpu":256}]`,
			want:  "",
			validate: func(t *testing.T, got string) {
				// 这个函数只提取对象，不提取数组
				if got != "" {
					t.Logf("注意: 提取到非对象JSON: %s", got)
				}
			},
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got := extractFirstJSONObject(tt.input)

			if tt.want != "" && got != tt.want {
				t.Errorf("extractFirstJSONObject() = %v, want %v", got, tt.want)
			}

			if tt.wantErr && got != "" {
				t.Errorf("extractFirstJSONObject() = %v, 期望错误但得到了结果", got)
			}

			if tt.validate != nil {
				tt.validate(t, got)
			}

			// 如果提取到了内容，验证它是否是有效的JSON
			if got != "" {
				var testObj interface{}
				if err := json.Unmarshal([]byte(got), &testObj); err != nil {
					t.Errorf("提取的JSON无法解析: %v, 内容: %s", err, got)
				}
			}
		})
	}
}

// TestExtractFirstJSONObjectRealWorldCase 测试真实世界的案例
func TestExtractFirstJSONObjectRealWorldCase(t *testing.T) {
	// 这是用户提供的实际日志内容
	realLogContent := `{"cpu":128,"mem":436373,"region":"","zone":"","disk":[{"mount_point":"/data","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""},{"mount_point":"/data1","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""}]}{"cpu":128,"mem":436373,"region":"","zone":"","disk":[{"mount_point":"/data","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""},{"mount_point":"/data1","size":21461,"file_type":"ext4","disk_type":"SSD","disk_id":""}]}`

	extracted := extractFirstJSONObject(realLogContent)

	if extracted == "" {
		t.Fatal("未能提取到JSON对象")
	}

	var obj ShellResCollection
	if err := json.Unmarshal([]byte(extracted), &obj); err != nil {
		t.Fatalf("提取的JSON无法解析: %v\n提取的内容: %s", err, extracted)
	}

	// 验证解析结果
	if obj.Cpu != 128 {
		t.Errorf("期望 CPU=128, 得到 %d", obj.Cpu)
	}
	if obj.Mem != 436373 {
		t.Errorf("期望 Mem=436373, 得到 %d", obj.Mem)
	}
	if len(obj.Disk) != 2 {
		t.Errorf("期望 2 个磁盘, 得到 %d", len(obj.Disk))
	}
	if obj.Disk[0].MountPoint != "/data" {
		t.Errorf("期望第一个磁盘挂载点为 /data, 得到 %s", obj.Disk[0].MountPoint)
	}

	t.Logf("成功提取并解析JSON: CPU=%d, Mem=%d, Disk数量=%d", obj.Cpu, obj.Mem, len(obj.Disk))
}

// mockSysBlockDisk 描述用于测试 get_block_info.sh 的虚拟块设备。
type mockSysBlockDisk struct {
	name       string
	rotational string
	sizeSector string
	serial     string
	parts      map[string]string // 分区名 -> 扇区数
}

func runGetBlockInfoScript(t *testing.T, disks []mockSysBlockDisk, dfOutput string) ShellResCollection {
	t.Helper()

	tmpDir := t.TempDir()
	sysBlockDir := filepath.Join(tmpDir, "sys_block")
	binDir := filepath.Join(tmpDir, "bin")
	if err := os.MkdirAll(sysBlockDir, 0o755); err != nil {
		t.Fatalf("create sysBlockDir: %v", err)
	}
	if err := os.MkdirAll(binDir, 0o755); err != nil {
		t.Fatalf("create binDir: %v", err)
	}

	for _, d := range disks {
		diskDir := filepath.Join(sysBlockDir, d.name)
		if err := os.MkdirAll(filepath.Join(diskDir, "queue"), 0o755); err != nil {
			t.Fatalf("create disk queue dir: %v", err)
		}
		if err := os.WriteFile(filepath.Join(diskDir, "queue", "rotational"), []byte(d.rotational+"\n"), 0o644); err != nil {
			t.Fatalf("write rotational: %v", err)
		}
		if err := os.WriteFile(filepath.Join(diskDir, "size"), []byte(d.sizeSector+"\n"), 0o644); err != nil {
			t.Fatalf("write disk size: %v", err)
		}
		if d.serial != "" {
			if err := os.WriteFile(filepath.Join(diskDir, "serial"), []byte(d.serial+"\n"), 0o644); err != nil {
				t.Fatalf("write serial: %v", err)
			}
		}
		for partName, partSize := range d.parts {
			partDir := filepath.Join(diskDir, partName)
			if err := os.MkdirAll(partDir, 0o755); err != nil {
				t.Fatalf("create part dir: %v", err)
			}
			if err := os.WriteFile(filepath.Join(partDir, "partition"), []byte("1\n"), 0o644); err != nil {
				t.Fatalf("write partition marker: %v", err)
			}
			if err := os.WriteFile(filepath.Join(partDir, "size"), []byte(partSize+"\n"), 0o644); err != nil {
				t.Fatalf("write part size: %v", err)
			}
		}
	}

	dfScript := filepath.Join(binDir, "df")
	if err := os.WriteFile(dfScript, []byte("#!/bin/sh\ncat <<'EOF'\n"+dfOutput+"\nEOF\n"), 0o755); err != nil {
		t.Fatalf("write mock df: %v", err)
	}
	curlScript := filepath.Join(binDir, "curl")
	if err := os.WriteFile(curlScript, []byte("#!/bin/sh\nexit 1\n"), 0o755); err != nil {
		t.Fatalf("write mock curl: %v", err)
	}

	cmd := exec.Command("bash", "get_block_info.sh")
	cmd.Env = append(os.Environ(),
		"SYSBLOCK_DIR="+sysBlockDir,
		"PATH="+binDir+":"+os.Getenv("PATH"),
	)
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("run get_block_info.sh failed: %v", err)
	}

	var got ShellResCollection
	if err := json.Unmarshal(out, &got); err != nil {
		t.Fatalf("unmarshal script output failed: %v\noutput: %s", err, string(out))
	}
	return got
}

func TestGetBlockInfoScript(t *testing.T) {
	// 1GB = 2097152 sectors (512B each)
	const sectorPerGB = 2097152
	tests := []struct {
		name     string
		disks    []mockSysBlockDisk
		dfOutput string
		want     []DiskInfo
	}{
		{
			name: "整盘已挂载且存在未挂载残留分区时仅采集整盘",
			disks: []mockSysBlockDisk{
				{
					name:       "vdb",
					rotational: "1",
					sizeSector: "7500000000", // 3576 GB
					serial:     "ldisk-48u71g16",
					parts: map[string]string{
						"vdb1": "3280000000", // 1564 GB
						"vdb2": "4218000000", // 2011 GB
					},
				},
			},
			dfOutput: `Filesystem     Type  Size  Used Avail Use% Mounted on
/dev/vda1      ext4   50G   10G   38G  21% /
/dev/vdb       ext4  3.5T   69M  3.3T   1% /data`,
			want: []DiskInfo{
				{
					MountPoint: "/data",
					DiskDetail: DiskDetail{
						Size:     7500000000 * 512 / 1024 / 1024 / 1024,
						FileType: "ext4",
						DiskType: "HDD",
						DiskId:   "ldisk-48u71g16",
					},
				},
			},
		},
		{
			name: "整盘未挂载时正常采集各个已挂载分区",
			disks: []mockSysBlockDisk{
				{
					name:       "vdb",
					rotational: "1",
					sizeSector: "629145600",
					serial:     "ldisk-normal",
					parts: map[string]string{
						"vdb1": "209715200", // 100 GB
						"vdb2": "419430400", // 200 GB
					},
				},
			},
			dfOutput: `Filesystem     Type  Size  Used Avail Use% Mounted on
/dev/vdb1      xfs   100G   1G   99G   1% /data
/dev/vdb2      ext4  200G   2G  198G   1% /data1`,
			want: []DiskInfo{
				{
					MountPoint: "/data",
					DiskDetail: DiskDetail{Size: 100, FileType: "xfs", DiskType: "HDD", DiskId: "ldisk-normal"},
				},
				{
					MountPoint: "/data1",
					DiskDetail: DiskDetail{Size: 200, FileType: "ext4", DiskType: "HDD", DiskId: "ldisk-normal"},
				},
			},
		},
		{
			name: "设备名前缀重叠与diskId不跨盘泄漏",
			disks: []mockSysBlockDisk{
				{
					name:       "vdb",
					rotational: "0",
					sizeSector: "419430400",
					serial:     "ldisk-first",
					parts: map[string]string{
						"vdb1":  "209715200", // 100 GB
						"vdb10": "209715200", // 未挂载
					},
				},
				{
					name:       "vdc",
					rotational: "1",
					sizeSector: "629145600", // 300 GB, 无 serial
				},
			},
			dfOutput: `Filesystem     Type  Size  Used Avail Use% Mounted on
/dev/vdb1      ext4  100G   1G   99G   1% /data
/dev/vdc       xfs   300G   1G  299G   1% /data2`,
			want: []DiskInfo{
				{
					MountPoint: "/data",
					DiskDetail: DiskDetail{Size: 209715200 / sectorPerGB, FileType: "ext4", DiskType: "SSD", DiskId: "ldisk-first"},
				},
				{
					MountPoint: "/data2",
					DiskDetail: DiskDetail{Size: 629145600 / sectorPerGB, FileType: "xfs", DiskType: "HDD", DiskId: ""},
				},
			},
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got := runGetBlockInfoScript(t, tt.disks, tt.dfOutput)
			if !reflect.DeepEqual(got.Disk, tt.want) {
				t.Errorf("disk mismatch:\ngot:  %+v\nwant: %+v", got.Disk, tt.want)
			}
		})
	}
}
