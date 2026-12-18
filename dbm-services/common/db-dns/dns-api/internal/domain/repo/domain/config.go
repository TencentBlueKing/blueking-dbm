package domain

import (
	"bk-dnsapi/internal/dao"
	"bk-dnsapi/internal/domain/entity"
	"context"
	"fmt"
	"time"

	"bk-dnsapi/pkg/logger"

	"github.com/jinzhu/gorm"
)

// DnsConfigRepo dns_config接口方法
type DnsConfigRepo interface {
	Get(ctx context.Context, query map[string]interface{}) ([]interface{}, error)
	Update(ctx context.Context, name string, value map[string]interface{}) (rowsAffected int64, err error)
	UpdateLaseUpdateTime(ctx context.Context) (rowsAffected int64, err error)
}

// DnsConfigImpl dns_config实现类
type DnsConfigImpl struct {
}

// DnsDomainResource 构造类
func DnsConfigResource() DnsConfigRepo {
	return &DnsConfigImpl{}
}

// Get 查询
func (dci *DnsConfigImpl) Get(ctx context.Context, query map[string]interface{}) (
	[]interface{}, error) {
	rs := []interface{}{}
	var err error
	where := "1 = 1"
	args := []interface{}{}
	for k, v := range query {
		where = fmt.Sprintf("%s and %s = ? ", where, k)
		args = append(args, v)
	}

	q := fmt.Sprintf("select * from %s where %s", new(entity.TbDnsConfig).TableName(), where)
	logger.InfoCtx(ctx, "query sql is [%+v], args[%+v]", q, args)
	var l []entity.TbDnsConfig
	if err := dao.DB(ctx).Raw(q, args...).Scan(&l).Error; err == nil || entity.IsNoRowFoundError(err) {
		for _, v := range l {
			rs = append(rs, v)
		}
		return rs, nil
	}

	return rs, err
}

// UpdateLaseUpdateTime 更新最后修改时间，多个地方需要，所以单独封装一下
func (dci *DnsConfigImpl) UpdateLaseUpdateTime(ctx context.Context) (rowsAffected int64, err error) {
	return dci.Update(ctx, "last_modified_time", map[string]interface{}{
		"paravalue": time.Now().Format("2006-01-02 15:04:05")})
}

// Update 更新
func (dci *DnsConfigImpl) Update(ctx context.Context, name string, values map[string]interface{}) (
	rowsAffected int64, err error) {
	var c entity.TbDnsConfig
	if values["update_counter"] == nil {
		values["update_counter"] = gorm.Expr("update_counter + ?", 1)
	}
	r := dao.DB(ctx).Model(&c).Where("paraname = ?", name).Update(values)
	return r.RowsAffected, r.Error
}
