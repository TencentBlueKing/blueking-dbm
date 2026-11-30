package restore

import (
	"reflect"
	"testing"
)

func newApplyBinlogWithFilter(databases, tables, excludeDatabases, excludeTables []string) *GoApplyBinlog {
	return &GoApplyBinlog{
		BinlogOpt: &GoMySQLBinlogUtil{
			Databases:        databases,
			Tables:           tables,
			ExcludeDatabases: excludeDatabases,
			ExcludeTables:    excludeTables,
		},
	}
}

// filterResult nil 和空切片都表示"没有过滤条件"，比较时统一成空切片
func filterResult(opt *GoMySQLBinlogUtil) [][]string {
	return [][]string{
		append([]string{}, opt.Databases...),
		append([]string{}, opt.Tables...),
		append([]string{}, opt.ExcludeDatabases...),
		append([]string{}, opt.ExcludeTables...),
	}
}

func TestMergeObjectFilter(t *testing.T) {
	cases := []struct {
		name    string
		opt     *GoApplyBinlog
		backup  *backupObjectFilter
		want    *GoApplyBinlog
		wantErr bool
	}{
		{
			name: "caller has no filter, use backup filter",
			opt:  newApplyBinlogWithFilter(nil, nil, nil, nil),
			backup: &backupObjectFilter{
				Databases:     []string{"db1"},
				ExcludeTables: []string{"tb_ex"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, nil, nil, []string{"tb_ex"}),
		},
		{
			name: "caller filter is subset of backup filter",
			opt:  newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"db1", "db2"},
				Tables:    []string{"tb1", "tb2"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
		},
		{
			name: "backup filter is subset of caller filter, use backup filter",
			opt:  newApplyBinlogWithFilter([]string{"db1", "db2"}, []string{"tb1", "tb2"}, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"db1"},
				Tables:    []string{"tb2"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, []string{"tb2"}, nil, nil),
		},
		{
			name: "caller wildcard is narrowed by backup exact list",
			opt:  newApplyBinlogWithFilter([]string{"db%"}, []string{"%"}, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"db1", "test"},
				Tables:    []string{"tb1"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
		},
		{
			name: "backup wildcard is narrowed by caller exact list",
			opt:  newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"db%"},
				Tables:    []string{"tb%"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
		},
		{
			name: "caller match all, use backup filter",
			opt:  newApplyBinlogWithFilter([]string{"*"}, []string{"*"}, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"db1"},
				Tables:    []string{"tb1"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
		},
		{
			name: "backup match all, keep caller filter",
			opt:  newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"*"},
				Tables:    []string{"*"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, []string{"tb1"}, nil, nil),
		},
		{
			name: "exclude filters are merged and deduplicated",
			opt:  newApplyBinlogWithFilter([]string{"db1"}, nil, []string{"db_x"}, []string{"tb_x"}),
			backup: &backupObjectFilter{
				Databases:        []string{"db1"},
				ExcludeDatabases: []string{"db_x", "db_y"},
				ExcludeTables:    []string{"tb_y"},
			},
			want: newApplyBinlogWithFilter([]string{"db1"}, nil, []string{"db_x", "db_y"}, []string{"tb_x", "tb_y"}),
		},
		{
			name: "no overlap between caller and backup databases",
			opt:  newApplyBinlogWithFilter([]string{"db1"}, nil, nil, nil),
			backup: &backupObjectFilter{
				Databases: []string{"db2"},
			},
			wantErr: true,
		},
		{
			name: "no overlap between caller and backup tables",
			opt:  newApplyBinlogWithFilter(nil, []string{"tb1"}, nil, nil),
			backup: &backupObjectFilter{
				Tables: []string{"tb2"},
			},
			wantErr: true,
		},
	}

	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			err := c.opt.mergeObjectFilter(c.backup)
			if c.wantErr {
				if err == nil {
					t.Fatalf("expect error, got nil, result: %+v", c.opt.BinlogOpt)
				}
				return
			}
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			got := filterResult(c.opt.BinlogOpt)
			want := filterResult(c.want.BinlogOpt)
			if !reflect.DeepEqual(got, want) {
				t.Fatalf("got %v, want %v", got, want)
			}
		})
	}
}

func TestObjectCoveredBy(t *testing.T) {
	cases := []struct {
		patterns []string
		item     string
		want     bool
	}{
		{[]string{"db1"}, "db1", true},
		{[]string{"db1"}, "db2", false},
		{[]string{"db%"}, "db1", true},
		{[]string{"db%"}, "test", false},
		{[]string{"%1"}, "db1", true},
		{[]string{"x%"}, "db1", false},
		// 通配符本身就是字面量时可互相匹配
		{[]string{"db%"}, "db%", true},
		// 更窄的模式不会覆盖更宽的模式
		{[]string{"db1"}, "db%", false},
		// * 单独使用表示全部
		{[]string{"*"}, "db%", true},
	}
	for _, c := range cases {
		if got := objectCoveredBy(c.patterns, c.item); got != c.want {
			t.Errorf("objectCoveredBy(%v, %q) = %v, want %v", c.patterns, c.item, got, c.want)
		}
	}
}
