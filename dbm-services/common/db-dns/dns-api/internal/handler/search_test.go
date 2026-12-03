package handler

import (
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
)

func TestParsePage(t *testing.T) {
	cases := []struct {
		name       string
		query      string
		wantLimit  int
		wantOffset int
		wantErr    bool
	}{
		// 不传分页参数：取 defaultPage、defaultPageSize；page 为 0 时 offset 不为负
		{"default", "", 20, 0, false},
		{"blank values use default", "?page=%20&page_size=%20", 20, 0, false},
		{"page only", "?page=1", 20, 0, false},
		{"page size only", "?page_size=10", 10, 0, false},
		{"both", "?page=2&page_size=10", 10, 10, false},
		{"max page size", "?page_size=200", 200, 0, false},
		{"page zero", "?page=0", 0, 0, true},
		{"page negative", "?page=-1", 0, 0, true},
		{"page not integer", "?page=abc", 0, 0, true},
		{"page size zero", "?page_size=0", 0, 0, true},
		{"page size too large", "?page_size=201", 0, 0, true},
		{"page size not integer", "?page_size=1.5", 0, 0, true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			ctx, _ := gin.CreateTestContext(httptest.NewRecorder())
			ctx.Request = httptest.NewRequest("GET", "/domain/nodb/search"+c.query, nil)
			limit, offset, err := parsePage(ctx)
			if (err != nil) != c.wantErr {
				t.Fatalf("err got %v, wantErr %v", err, c.wantErr)
			}
			if c.wantErr {
				return
			}
			if limit != c.wantLimit || offset != c.wantOffset {
				t.Fatalf("got limit[%d] offset[%d], want limit[%d] offset[%d]",
					limit, offset, c.wantLimit, c.wantOffset)
			}
		})
	}
}

func TestParseExact(t *testing.T) {
	cases := []struct {
		name    string
		query   string
		want    bool
		wantErr bool
	}{
		// 非必传，不传表示模糊匹配
		{"absent", "", false, false},
		{"blank", "?exact=%20", false, false},
		{"one", "?exact=1", true, false},
		{"true", "?exact=true", true, false},
		{"true upper case", "?exact=TRUE", true, false},
		{"yes", "?exact=yes", true, false},
		{"on", "?exact=on", true, false},
		{"zero", "?exact=0", false, false},
		{"false", "?exact=false", false, false},
		{"no", "?exact=no", false, false},
		{"invalid", "?exact=maybe", false, true},
		{"invalid number", "?exact=2", false, true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			ctx, _ := gin.CreateTestContext(httptest.NewRecorder())
			ctx.Request = httptest.NewRequest("GET", "/domain/nodb/search"+c.query, nil)
			got, err := parseExact(ctx)
			if (err != nil) != c.wantErr {
				t.Fatalf("err got %v, wantErr %v", err, c.wantErr)
			}
			if !c.wantErr && got != c.want {
				t.Fatalf("got %v, want %v", got, c.want)
			}
		})
	}
}

func TestNormalizeExactDomain(t *testing.T) {
	cases := []struct {
		name       string
		domainName string
		exact      bool
		want       string
	}{
		// 精确匹配：没带尾点的补上，已带的不变
		{"exact without dot", "a.test.db", true, "a.test.db."},
		{"exact with dot", "a.test.db.", true, "a.test.db."},
		{"exact empty", "", true, ""},
		// 模糊匹配：保持原样，补点会导致域名片段匹配不到
		{"fuzzy without dot", "a.test.db", false, "a.test.db"},
		{"fuzzy with dot", "a.test.db.", false, "a.test.db."},
		{"fuzzy fragment", "5003.wdzykuafuzhan", false, "5003.wdzykuafuzhan"},
		{"fuzzy empty", "", false, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := normalizeExactDomain(c.domainName, c.exact); got != c.want {
				t.Fatalf("got [%s], want [%s]", got, c.want)
			}
		})
	}
}
