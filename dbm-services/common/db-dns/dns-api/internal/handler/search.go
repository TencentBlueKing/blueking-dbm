package handler

import (
	"bk-dnsapi/internal/domain/repo/domain"
	"fmt"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"
)

const (
	// defaultPage 不传 page 时的默认页码
	defaultPage = 0
	// defaultPageSize 不传 page_size 时的默认每页条数
	defaultPageSize = 20
	maxPageSize     = 200
)

// parsePage 解析分页参数 page(从1开始)、page_size，返回 limit、offset。
// 两者都不传时取 defaultPage、defaultPageSize；offset 不会为负数
func parsePage(c *gin.Context) (limit, offset int, err error) {
	page, pageSize := defaultPage, defaultPageSize
	if s := strings.TrimSpace(c.Query("page")); s != "" {
		if page, err = strconv.Atoi(s); err != nil || page < 1 {
			return 0, 0, fmt.Errorf("page[%s] must be a positive integer", s)
		}
	}
	if s := strings.TrimSpace(c.Query("page_size")); s != "" {
		if pageSize, err = strconv.Atoi(s); err != nil || pageSize < 1 || pageSize > maxPageSize {
			return 0, 0, fmt.Errorf("page_size[%s] must be an integer in [1,%d]", s, maxPageSize)
		}
	}
	if offset = (page - 1) * pageSize; offset < 0 {
		offset = 0
	}
	return pageSize, offset, nil
}

// parseExact 解析可选参数 exact：传了且为真值表示其他参数按精确匹配，不传或为假值按原有的模糊匹配。
// 接受 1/true/t/yes/y/on 及其大小写形式为真，0/false/f/no/n/off 为假，其它值报错
func parseExact(c *gin.Context) (bool, error) {
	s := strings.TrimSpace(c.Query("exact"))
	if s == "" {
		return false, nil
	}
	switch strings.ToLower(s) {
	case "1", "true", "t", "yes", "y", "on":
		return true, nil
	case "0", "false", "f", "no", "n", "off":
		return false, nil
	}
	return false, fmt.Errorf("exact[%s] must be a boolean", s)
}

// normalizeExactDomain 精确匹配时把域名补成与库中一致的格式（带尾部的点），已带则不变。
// 模糊匹配不做补点，否则用户输入域名片段会匹配不到
func normalizeExactDomain(domainName string, exact bool) string {
	if !exact || domainName == "" || strings.HasSuffix(domainName, ".") {
		return domainName
	}
	return domainName + "."
}

// SearchDns 检索域名，一行一个域名，返回维护方式、实例列表、管理人、更新人、更新时间。
// 支持域名、维护方式(domain_type: 0集群托管 1自主维护)、负责人(manager)，条件之间为 and 关系，都不传返回全部。
// exact 非必传，传了表示按精确匹配查询（目前作用于 domain_name，走索引，大表上明显更快），不传则域名为模糊匹配
func (h *Handler) SearchDns(c *gin.Context) {
	defer recoverPanic(c)

	q := domain.DomainSearchQuery{
		DomainName: strings.TrimSpace(c.Query("domain_name")),
		Manager:    strings.TrimSpace(c.Query("manager")),
	}
	var err error
	if q.DomainExact, err = parseExact(c); err != nil {
		SendResponse(c, err, Data{})
		return
	}
	q.DomainName = normalizeExactDomain(q.DomainName, q.DomainExact)
	// domain_type 传了就按值查询，没有匹配数据则返回空结果；不传则不过滤。
	// 非整数的值不可能匹配任何记录，直接返回空结果
	if s := strings.TrimSpace(c.Query("domain_type")); s != "" {
		t, err := strconv.ParseInt(s, 10, 64)
		if err != nil {
			SendResponse(c, nil, Data{Detail: []domain.DomainSearchResult{}, RowsNum: 0})
			return
		}
		q.DomainType = &t
	}
	if q.Limit, q.Offset, err = parsePage(c); err != nil {
		SendResponse(c, err, Data{})
		return
	}

	rs, total, err := domain.DnsDomainMgrResource().Search(c.Request.Context(), q)
	if err != nil {
		SendResponse(c, err, Data{})
		return
	}
	SendResponse(c, nil, Data{Detail: rs, RowsNum: total})
}
