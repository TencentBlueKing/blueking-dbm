package domain

import (
	"bk-dnsapi/internal/domain/entity"
	"reflect"
	"testing"
	"time"
)

func TestDiffInstances(t *testing.T) {
	existing := []entity.TbDnsBase{
		{Uid: 1, Ip: "1.1.1.1", Port: 3306},
		{Uid: 2, Ip: "1.1.1.2", Port: 3306},
		{Uid: 3, Ip: "1.1.1.3", Port: 0},
	}
	cases := []struct {
		name    string
		want    []DomainInstance
		wantAdd []DomainInstance
		wantDel []int64
	}{
		{"unchanged", []DomainInstance{{"1.1.1.1", 3306}, {"1.1.1.2", 3306}, {"1.1.1.3", 0}}, nil, nil},
		{"replace one", []DomainInstance{{"1.1.1.1", 3306}, {"1.1.1.9", 3306}, {"1.1.1.3", 0}},
			[]DomainInstance{{"1.1.1.9", 3306}}, []int64{2}},
		{"shrink", []DomainInstance{{"1.1.1.1", 3306}}, nil, []int64{2, 3}},
		{"grow", []DomainInstance{{"1.1.1.1", 3306}, {"1.1.1.2", 3306}, {"1.1.1.3", 0}, {"1.1.1.4", 3306}},
			[]DomainInstance{{"1.1.1.4", 3306}}, nil},
		{"same ip different port is new", []DomainInstance{{"1.1.1.1", 3307}, {"1.1.1.2", 3306}, {"1.1.1.3", 0}},
			[]DomainInstance{{"1.1.1.1", 3307}}, []int64{1}},
		{"duplicate want", []DomainInstance{{"1.1.1.1", 3306}, {"1.1.1.2", 3306}, {"1.1.1.3", 0}, {"1.1.1.4", 1},
			{"1.1.1.4", 1}}, []DomainInstance{{"1.1.1.4", 1}}, nil},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			add, del := diffInstances(existing, c.want)
			if !reflect.DeepEqual(add, c.wantAdd) {
				t.Fatalf("add got %v, want %v", add, c.wantAdd)
			}
			var uids []int64
			for _, d := range del {
				uids = append(uids, d.Uid)
			}
			if !reflect.DeepEqual(uids, c.wantDel) {
				t.Fatalf("del got %v, want %v", uids, c.wantDel)
			}
		})
	}
}

func TestDomainNameCond(t *testing.T) {
	cases := []struct {
		name     string
		q        DomainSearchQuery
		wantCond string
		wantArgs []interface{}
	}{
		{"empty domain", DomainSearchQuery{}, "", nil},
		{"empty domain with exact", DomainSearchQuery{DomainExact: true}, "", nil},
		{
			"fuzzy",
			DomainSearchQuery{DomainName: "a.test.db."},
			" and b.domain_name like ?",
			[]interface{}{"%a.test.db.%"},
		},
		{
			// 模糊匹配时用户输入的通配符按字面值处理
			"fuzzy escapes wildcard",
			DomainSearchQuery{DomainName: "a%_b"},
			" and b.domain_name like ?",
			[]interface{}{`%a\%\_b%`},
		},
		{
			// 精确匹配用 =，参数不加通配符、不转义
			"exact",
			DomainSearchQuery{DomainName: "a.test.db.", DomainExact: true},
			" and b.domain_name = ?",
			[]interface{}{"a.test.db."},
		},
		{
			"exact keeps raw wildcard",
			DomainSearchQuery{DomainName: "a%_b", DomainExact: true},
			" and b.domain_name = ?",
			[]interface{}{"a%_b"},
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cond, args := domainNameCond("b.domain_name", c.q)
			if cond != c.wantCond {
				t.Fatalf("cond got [%s], want [%s]", cond, c.wantCond)
			}
			if !reflect.DeepEqual(args, c.wantArgs) {
				t.Fatalf("args got %#v, want %#v", args, c.wantArgs)
			}
		})
	}
}

func TestDomainNameCondUsesGivenColumn(t *testing.T) {
	cond, _ := domainNameCond("domain_name", DomainSearchQuery{DomainName: "a.test.db.", DomainExact: true})
	if want := " and domain_name = ?"; cond != want {
		t.Fatalf("cond got [%s], want [%s]", cond, want)
	}
}

func TestMergeDomainResults(t *testing.T) {
	baseTime := time.Date(2026, 11, 1, 10, 0, 0, 0, time.Local)
	infoTime := time.Date(2026, 12, 2, 16, 0, 0, 0, time.Local)
	names := []string{"a.test.db.", "b.test.db."}
	aggs := []domainAggRow{
		{DomainName: "b.test.db.", DomainType: 1, App: "app-b", BkCloudId: 2, LastChangeTime: baseTime, Manager: "bob"},
		{DomainName: "a.test.db.", DomainType: 0, App: "app-a", BkCloudId: 1, LastChangeTime: baseTime, Manager: "base-man"},
	}
	infos := []entity.TbDnsDomainInfo{
		{DomainName: "a.test.db.", Manager: "zhangsan,lisi", Remark: "r", Updater: "u", UpdateTime: infoTime},
	}

	rs := mergeDomainResults(names, aggs, infos)
	if len(rs) != 2 {
		t.Fatalf("got %d rows, want 2", len(rs))
	}
	// 按 names 顺序返回，不按 aggs 顺序
	if rs[0].DomainName != "a.test.db." || rs[1].DomainName != "b.test.db." {
		t.Fatalf("order got [%s %s]", rs[0].DomainName, rs[1].DomainName)
	}
	// 有 tb_dns_domain_info 记录：取该表
	if rs[0].Manager != "zhangsan,lisi" || rs[0].Updater != "u" || rs[0].Remark != "r" ||
		!rs[0].UpdateTime.Equal(infoTime) {
		t.Fatalf("a got %+v", rs[0])
	}
	// 维护方式、app、bk_cloud_id 仍取 tb_dns_base 的聚合值
	if rs[0].DomainType != 0 || rs[0].App != "app-a" || rs[0].BkCloudId != 1 {
		t.Fatalf("a agg got %+v", rs[0])
	}
	// 没有记录：manager、update_time 取 tb_dns_base，updater/remark 为空
	if rs[1].Manager != "bob" || rs[1].Updater != "" || rs[1].Remark != "" ||
		!rs[1].UpdateTime.Equal(baseTime) || rs[1].DomainType != 1 {
		t.Fatalf("b got %+v", rs[1])
	}
}

func TestMergeDomainResultsEmpty(t *testing.T) {
	rs := mergeDomainResults(nil, nil, nil)
	if rs == nil || len(rs) != 0 {
		t.Fatalf("got %#v, want empty non-nil slice", rs)
	}
}

func TestAttachInstances(t *testing.T) {
	rs := []DomainSearchResult{{DomainName: "a.test.db."}, {DomainName: "b.test.db."}, {DomainName: "c.test.db."}}
	records := []entity.TbDnsBase{
		{DomainName: "a.test.db.", Ip: "1.1.1.2", Port: 3306},
		{DomainName: "b.test.db.", Ip: "2.2.2.2", Port: 0},
		{DomainName: "a.test.db.", Ip: "1.1.1.1", Port: 3307},
		{DomainName: "a.test.db.", Ip: "1.1.1.1", Port: 3306},
	}
	attachInstances(rs, records)
	if want := []string{"1.1.1.1#3306", "1.1.1.1#3307", "1.1.1.2#3306"}; !reflect.DeepEqual(rs[0].Instances, want) {
		t.Fatalf("a got %v, want %v", rs[0].Instances, want)
	}
	if want := []string{"2.2.2.2#0"}; !reflect.DeepEqual(rs[1].Instances, want) {
		t.Fatalf("b got %v, want %v", rs[1].Instances, want)
	}
	if rs[2].Instances == nil || len(rs[2].Instances) != 0 {
		t.Fatalf("c should be empty non-nil slice, got %#v", rs[2].Instances)
	}
}
