package dbmerge

import (
	"bufio"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/merger"

	"github.com/go-sql-driver/mysql"
	"github.com/jmoiron/sqlx"
)

// openDB 按参数连接 mysql
func openDB(opts Options) (*sqlx.DB, error) {
	cfg := mysql.NewConfig()
	cfg.User, cfg.Passwd = opts.LoginUser, opts.LoginPassword
	cfg.Net, cfg.Addr = "tcp", net.JoinHostPort(opts.Host, strconv.Itoa(opts.Port))
	db, err := sqlx.Open("mysql", cfg.FormatDSN())
	if err != nil {
		return nil, err
	}
	if err = db.Ping(); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("connect mysql %s:%d as %s: %w", opts.Host, opts.Port, opts.LoginUser, err)
	}
	return db, nil
}

// showGrantsFor 返回账号当前的 SHOW GRANTS 输出
func showGrantsFor(db *sqlx.DB, account merger.Account) ([]string, error) {
	var grants []string
	err := db.Select(&grants, fmt.Sprintf("SHOW GRANTS FOR %s", account))
	if err != nil {
		return nil, fmt.Errorf("show grants for %s: %w", account, err)
	}
	return grants, nil
}

// readGrantsFile 从 SHOW GRANTS 的输出文件里读取权限行, 用于离线计算
func readGrantsFile(path string) (grants []string, err error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer func() { _ = f.Close() }()

	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(scanner.Text()), "|"))
		// 允许直接粘贴 mysql 客户端的表格输出, 跳过边框和表头
		// REVOKE 行是 partial_revokes 的权限限制, 要保留下来交给 BuildPlan 报错
		upper := strings.ToUpper(line)
		if !strings.HasPrefix(upper, "GRANT ") && !strings.HasPrefix(upper, "REVOKE ") {
			continue
		}
		if i := strings.LastIndex(line, "|"); i >= 0 {
			line = strings.TrimSpace(line[:i])
		}
		grants = append(grants, line)
	}
	return grants, scanner.Err()
}

// queryInstance 读取实例上与权限整理相关的信息
func queryInstance(db *sqlx.DB) (*merger.Instance, error) {
	inst := &merger.Instance{}
	err := db.Select(&inst.Databases,
		"SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME <> 'information_schema'")
	if err != nil {
		return nil, fmt.Errorf("show databases: %w", err)
	}

	// partial_revokes(8.0.16+) 和 mandatory_roles(8.0+) 在低版本上不存在, 视为未开启
	var partialRevokes, mandatoryRoles string
	if err = db.Get(&partialRevokes, "SELECT @@partial_revokes"); err != nil && !isUnknownSystemVariable(err) {
		return nil, fmt.Errorf("get partial_revokes: %w", err)
	}
	if err = db.Get(&mandatoryRoles, "SELECT @@mandatory_roles"); err != nil && !isUnknownSystemVariable(err) {
		return nil, fmt.Errorf("get mandatory_roles: %w", err)
	}
	// SELECT @@var 返回 1/0, SHOW VARIABLES 才返回 ON/OFF, ToBoolExt 两种都支持
	inst.PartialRevokes = cmutil.ToBoolExt(partialRevokes)
	inst.MandatoryRoles = strings.TrimSpace(mandatoryRoles)
	return inst, nil
}

// isUnknownSystemVariable 判断是否是低版本 MySQL 不认识某个系统变量的错误
func isUnknownSystemVariable(err error) bool {
	var me *mysql.MySQLError
	return errors.As(err, &me) && me.Number == 1193
}
