package dorisutil

import (
	"database/sql"
	"fmt"
	"net"
	"strconv"
	"time"

	"github.com/go-sql-driver/mysql"
)

// MySQLOptions 描述一条 Doris FE MySQL 协议连接。
// 零值与现有 actor 里 sql.Open("mysql", "user:pass@tcp(host:port)/") 的行为一致：
// 不设置超时、不 Ping、不开启多语句、不在客户端插值。慢查询需要超时时再显式填写。
type MySQLOptions struct {
	User     string
	Password string
	Host     string
	Port     int
	Database string
	// DialTimeout 限制 TCP 建连。ReadTimeout、WriteTimeout 限制单次读写。
	DialTimeout  time.Duration
	ReadTimeout  time.Duration
	WriteTimeout time.Duration
	// MultiStatements 默认关闭，避免一条语句里拼接多条 SQL。
	// 只有调用方确实要在一次 Exec 中发送分号分隔的多条语句时才打开。
	MultiStatements bool
	// InterpolateParams 在客户端转义占位符。Doris FE 对 COM_STMT_PREPARE 支持不稳定。
	InterpolateParams bool
	// MaxOpenConns、MaxIdleConns、ConnMaxLifetime 为 0 时保持 database/sql 的默认值。
	MaxOpenConns    int
	MaxIdleConns    int
	ConnMaxLifetime time.Duration
	// Ping 为 true 时建连后立即探测，失败则关闭连接。
	Ping bool
}

// OpenMySQL 用 mysql.Config 组装 DSN，避免把密码直接拼进连接串。
func OpenMySQL(opt MySQLOptions) (*sql.DB, error) {
	if opt.Host == "" || opt.Port <= 0 || opt.User == "" {
		return nil, fmt.Errorf("doris mysql connection requires host, port, and user")
	}
	cfg := mysql.NewConfig()
	cfg.User = opt.User
	cfg.Passwd = opt.Password
	cfg.Net = "tcp"
	cfg.Addr = net.JoinHostPort(opt.Host, strconv.Itoa(opt.Port))
	cfg.DBName = opt.Database
	cfg.Timeout = opt.DialTimeout
	cfg.ReadTimeout = opt.ReadTimeout
	cfg.WriteTimeout = opt.WriteTimeout
	cfg.MultiStatements = opt.MultiStatements
	cfg.InterpolateParams = opt.InterpolateParams

	db, err := sql.Open("mysql", cfg.FormatDSN())
	if err != nil {
		return nil, fmt.Errorf("open doris mysql %s: %w", cfg.Addr, err)
	}
	if opt.MaxOpenConns > 0 {
		db.SetMaxOpenConns(opt.MaxOpenConns)
	}
	if opt.MaxIdleConns > 0 {
		db.SetMaxIdleConns(opt.MaxIdleConns)
	}
	if opt.ConnMaxLifetime > 0 {
		db.SetConnMaxLifetime(opt.ConnMaxLifetime)
	}
	if !opt.Ping {
		return db, nil
	}
	if err = db.Ping(); err != nil {
		db.Close()
		return nil, fmt.Errorf("ping doris mysql %s: %w", cfg.Addr, err)
	}
	return db, nil
}
