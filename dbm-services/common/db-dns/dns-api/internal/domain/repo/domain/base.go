package domain

import (
	"bk-dnsapi/internal/dao"
	"bk-dnsapi/internal/domain/entity"
	"context"
	"fmt"
	"reflect"
	"strconv"
	"strings"

	"bk-dnsapi/pkg/logger"
)

// DnsDomainBaseRepo dns_base方法接口
type DnsDomainBaseRepo interface {
	Get(ctx context.Context, query map[string]interface{}, fields []string) ([]interface{}, error)
	Insert(ctx context.Context, d []*entity.TbDnsBase) (num int64, err error)
	Delete(ctx context.Context, tableName, app, domainName string, bkCloudId int64, ins []string) (
		rowsAffected int64, err error)
	Update(ctx context.Context, d *entity.TbDnsBase, newIP string, newPort int) (rowsAffected int64, err error)
	UpdateDomainBatch(ctx context.Context, bs []UpdateBatchDnsBase) (rowsAffected int64, err error)
	UpdateFieldsByDomain(ctx context.Context, name string, bkCloudId int64, value map[string]interface{}) (
		rowsAffected int64, err error)
}

// DnsDomainBaseImpl dns_base方法实现
type DnsDomainBaseImpl struct {
}

// UpdateBatchDnsBase 批量update参数
type UpdateBatchDnsBase struct {
	App        string
	DomainName string
	OIp        string
	OPort      int
	NIp        string
	NPort      int
	BkCloudId  int64
}

// DnsDomainResource dns表构建类
func DnsDomainResource() DnsDomainBaseRepo {
	return &DnsDomainBaseImpl{}
}

// Get 查询域名
func (base *DnsDomainBaseImpl) Get(ctx context.Context, query map[string]interface{}, fields []string) (
	[]interface{}, error) {
	rs := []interface{}{}
	var err error
	where := "1 = 1"
	args := []interface{}{}
	for k, v := range query {
		if k == "ins" || k == "ip" {
			continue
		}
		switch v.(type) {
		case []string:
			if len(v.([]string)) != 0 {
				where = fmt.Sprintf("%s and %s in (?)", where, k)
				args = append(args, v.([]string))
			}
		case string:
			where = fmt.Sprintf("%s and %s = ? ", where, k)
			args = append(args, v)
		default:
			continue
		}
	}
	var insList, ipList []string
	if ins, _ok := query["ins"].([]string); _ok {
		insList = ins
	}
	if ip, _ok := query["ip"].([]string); _ok {
		ipList = ip
	}
	if len(insList) != 0 || len(ipList) != 0 {
		cond, condArgs := buildMatchCond(insList, ipList)
		where = fmt.Sprintf("%s and %s", where, cond)
		args = append(args, condArgs...)
	}

	q := fmt.Sprintf("select * from %s where %s", new(entity.TbDnsBase).TableName(), where)
	logger.InfoCtx(ctx, "query sql is [%+v], args[%+v]", q, args)
	var l []entity.TbDnsBase
	if err := dao.DB(ctx).Raw(q, args...).Scan(&l).Error; err == nil || entity.IsNoRowFoundError(err) {
		// rs = append(rs, l)
		if len(fields) == 0 {
			for _, v := range l {
				rs = append(rs, v)
			}
		} else {
			// trim unused fields
			for _, v := range l {
				m := make(map[string]interface{})
				val := reflect.ValueOf(v)
				s := reflect.TypeOf(&v).Elem()
				for _, fname := range fields {
					for i := 0; i < s.NumField(); i++ {
						if s.Field(i).Tag.Get("json") == fname {
							m[fname] = val.FieldByName(s.Field(i).Name).Interface()
						}
					}
				}
				rs = append(rs, m)
			}
		}
		return rs, nil
	}

	return rs, err
}

// Insert 插入域名
func (base *DnsDomainBaseImpl) Insert(ctx context.Context, dnsList []*entity.TbDnsBase) (num int64, err error) {
	tx := dao.DB(ctx).Begin()
	for _, l := range dnsList {
		logger.InfoCtx(ctx, "insert op:[%+v]", l)
		r := tx.Create(&l)
		if r.Error != nil {
			tx.Rollback()
			return 0, r.Error
		}
		num += r.RowsAffected
	}
	if err = tx.Commit().Error; err != nil {
		return 0, err
	}
	return
}

// Delete 删除域名
func (base *DnsDomainBaseImpl) Delete(ctx context.Context, tableName, app, domainName string, bkCloudId int64,
	ins []string) (rowsAffected int64, err error) {
	execSql := fmt.Sprintf("delete from %s where  app = ? and bk_cloud_id = ?", tableName)
	args := []interface{}{app, bkCloudId}
	if domainName != "" {
		execSql = fmt.Sprintf("%s and domain_name = ?", execSql)
		args = append(args, domainName)
	}
	if len(ins) != 0 {
		cond, condArgs := buildInsCond(ins)
		execSql = fmt.Sprintf("%s and %s", execSql, cond)
		args = append(args, condArgs...)
	} else {
		execSql = fmt.Sprintf("delete from %s where  domain_name = ? and app = ? and bk_cloud_id = ?", tableName)
		args = []interface{}{domainName, app, bkCloudId}
	}
	logger.InfoCtx(ctx, "delete sql:[%+v], args:[%+v]", execSql, args)
	r := dao.DB(ctx).Exec(execSql, args...)

	if r.Error != nil {
		return 0, r.Error
	}
	return r.RowsAffected, nil
}

// buildInsCond 将实例列表转换为可走 (domain_name, ip, port) 索引的等值条件。
// 实例格式为 ip#port；ip#0 表示不限端口，只按 ip 匹配（与原 concat(ip,'#',port) 逻辑保持一致）。
func buildInsCond(ins []string) (string, []interface{}) {
	var exact, ips []string
	for _, i := range ins {
		if strings.HasSuffix(i, "#0") {
			ips = append(ips, strings.Split(i, "#")[0])
			continue
		}
		exact = append(exact, i)
	}
	return buildMatchCond(exact, ips)
}

// buildMatchCond 将精确实例条件（ip#port）与仅按 ip 匹配的条件转换为等值条件，
// 使 domain_name/ip/port 能命中索引；与原
// (ip in (?) or concat(ip,'#',port) in (?)) 语义一致。
func buildMatchCond(exact, ips []string) (string, []interface{}) {
	var conds []string
	var args []interface{}
	for _, ip := range ips {
		if ip == "" {
			continue
		}
		conds = append(conds, "ip = ?")
		args = append(args, ip)
	}
	for _, i := range exact {
		parts := strings.SplitN(i, "#", 2)
		if len(parts) != 2 {
			continue
		}
		port, err := strconv.Atoi(parts[1])
		if err != nil {
			continue
		}
		// 与原 concat(ip,'#',port) 保持一致：MySQL 拼接 int 端口不带前导零，
		// 因此 'ip#053' 这类非规范写法在原逻辑下永远匹配不到记录
		if strconv.Itoa(port) != parts[1] {
			continue
		}
		conds = append(conds, "(ip = ? and port = ?)")
		args = append(args, parts[0], port)
	}
	// 全部条件都无法解析时，原逻辑不会命中任何记录，这里用恒假条件保持语义
	if len(conds) == 0 {
		return "1 = 0", nil
	}
	if len(conds) == 1 {
		return strings.Trim(conds[0], "()"), args
	}
	return fmt.Sprintf("(%s)", strings.Join(conds, " or ")), args
}

// Update 更新单个域名
func (base *DnsDomainBaseImpl) Update(ctx context.Context, d *entity.TbDnsBase, newIP string, newPort int) (
	rowsAffected int64, err error) {
	logger.InfoCtx(ctx, "update op:{[%+v], newIp:%+v, nowPort:%+v}", d, newIP, newPort)
	r := dao.DB(ctx).Model(d).Update(map[string]interface{}{"ip": newIP, "port": newPort})
	return r.RowsAffected, r.Error
}

// UpdateDomainBatch 批量更新域名
func (base *DnsDomainBaseImpl) UpdateDomainBatch(ctx context.Context, bs []UpdateBatchDnsBase) (
	rowsAffected int64, err error) {
	rowsAffected = 0
	tx := dao.DB(ctx).Begin()

	for _, b := range bs {
		logger.InfoCtx(ctx, "update op:{[%+v]}", b)
		r := tx.Model(&entity.TbDnsBase{}).Where("app = ? and bk_cloud_id = ?", b.App, b.BkCloudId).
			Where("domain_name = ? and ip = ? and port = ?", b.DomainName, b.OIp, b.OPort).
			Update(map[string]interface{}{"ip": b.NIp, "port": b.NPort})
		if r.Error != nil {
			tx.Rollback()
			return 0, r.Error
		}
		rowsAffected += r.RowsAffected
	}
	if err = tx.Commit().Error; err != nil {
		return 0, err
	}
	return
}

// UpdateFieldsByDomain 根据域名和bkID更新对应字段
func (base *DnsDomainBaseImpl) UpdateFieldsByDomain(ctx context.Context, name string, bkCloudId int64,
	values map[string]interface{}) (rowsAffected int64, err error) {
	var c entity.TbDnsBase
	r := dao.DB(ctx).Model(&c).Where("domain_name = ? and bk_cloud_id = ? ", name, bkCloudId).Update(values)
	return r.RowsAffected, r.Error
}
