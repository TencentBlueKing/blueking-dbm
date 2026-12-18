package dao

import (
	"context"
	"net"
	"time"

	"bk-dnsapi/internal/domain/entity"
	"bk-dnsapi/pkg/logger"
	"dbm-services/common/go-pubpkg/kms"

	"github.com/go-sql-driver/mysql"
	"github.com/jinzhu/gorm"
	_ "github.com/jinzhu/gorm/dialects/mysql"
	"github.com/pkg/errors"
	"github.com/spf13/viper"
)

var (
	DnsDB *gorm.DB
)

// Init 初始化
func Init() error {
	if err := InitDnsDB(); err != nil {
		return err
	}
	return nil
}

// InitDnsDB 初始化DB
func InitDnsDB() error {
	for _, key := range []string{"db.host", "db.port", "db.name", "db.username", "db.password"} {
		if viper.GetString(key) == "" {
			return errors.Errorf("config %s must not be empty", key)
		}
	}

	username := viper.GetString("db.username")
	password := viper.GetString("db.password")
	credentials, err := loadRuntimeCredentials()
	if err != nil {
		return errors.Wrap(err, "load DNS API KMS credentials failed")
	}
	if credentials != nil {
		username = credentials.MySQL.DbDnsApi.Username
		password = credentials.MySQL.DbDnsApi.Password
	}

	config := mysql.NewConfig()
	config.User = username
	config.Passwd = password
	config.Net = "tcp"
	config.Addr = net.JoinHostPort(viper.GetString("db.host"), viper.GetString("db.port"))
	config.DBName = viper.GetString("db.name")
	config.Params = map[string]string{"charset": "utf8"}
	config.ParseTime = true
	config.Loc = time.Local

	db, err := gorm.Open("mysql", config.FormatDSN())
	if err != nil {
		return errors.Wrap(err, "init config db failed")
	}
	// 所有实际执行的 SQL 都打印到应用日志，便于排查慢查询。
	// gorm 只有 LogMode 为 detailed 时才会回调 logger，输出格式由 NewSQLLogger 决定
	db.LogMode(true)
	db.SetLogger(NewSQLLogger())

	// 自动建表
	if viper.GetBool("db.auto_migration") {
		db.Set("gorm:table_options", "ENGINE=InnoDB").
			Set("gorm:table_options", "CHARSET=utf8").AutoMigrate(
			&entity.TbDnsBase{},
			&entity.TbDnsIdcMap{},
			&entity.TbDnsServer{},
			&entity.TbDnsConfig{},
			&entity.TbDnsOpLog{},
			&entity.TbDnsDomainInfo{})
		// 创建索引
		db.Table("tb_dns_base").AddIndex("idx_ip_port", "ip", "port")
		db.Table("tb_dns_base").AddIndex("idx_domain_name_app", "domain_name", "app")
		db.Table("tb_dns_base").AddIndex("idx_app_manager", "app", "manager")
		db.Table("tb_dns_base").AddUniqueIndex("uidx_domain_name_ip_port", "domain_name", "ip", "port")

		db.Table("tb_dns_server").AddUniqueIndex("uidx_ip", "ip")
		db.Table("tb_dns_config").AddUniqueIndex("inx_p", "paraname")

		db.Table("tb_dns_op_log").AddIndex("idx_domain_name_op_time", "domain_name", "op_time")
		db.Table("tb_dns_op_log").AddIndex("idx_op_time", "op_time")

		db.Table("tb_dns_domain_info").AddUniqueIndex("uidx_domain_name", "domain_name")
	}
	DnsDB = db
	return nil
}

type RuntimeCredentials struct {
	MySQL struct {
		DbDnsApi struct {
			Username string `json:"username"`
			Password string `json:"password"`
		} `json:"dbDnsApi"`
	} `json:"mysql"`
}

func loadRuntimeCredentials() (*RuntimeCredentials, error) {
	enabled, err := kms.Enabled()
	if err != nil || !enabled {
		return nil, err
	}

	plaintext, enabled, err := kms.LoadEnvelope(kms.LoadOptions{
		CredentialDirEnv: "DB_DNS_API_KMS_CREDENTIAL_DIR",
	})
	if err != nil {
		return nil, err
	}
	if !enabled {
		return nil, errors.New("KMS disabled while loading DNS API credentials")
	}

	var credentials RuntimeCredentials
	if err := kms.DecodeJSON(plaintext, &credentials); err != nil {
		return nil, err
	}
	for _, field := range []struct{ name, value string }{
		{"mysql.dbDnsApi.username", credentials.MySQL.DbDnsApi.Username},
		{"mysql.dbDnsApi.password", credentials.MySQL.DbDnsApi.Password},
	} {
		if err := kms.RequireNonEmpty(field.value, field.name); err != nil {
			return nil, err
		}
	}
	return &credentials, nil
}

// Close 关闭连接
func Close() error {
	if err := DnsDB.Close(); err != nil {
		return errors.Wrap(err, "close config db failed")
	}

	return nil
}

// DB 返回本次请求使用的 gorm 会话，SQL 日志会带上 context 中的 trace id，
// 便于按一次接口调用追踪其中的所有 SQL。会话的 logger 只作用于本次调用，
// 不影响全局 DnsDB；context 中没有 trace id 时行为与原 DnsDB 一致
func DB(ctx context.Context) *gorm.DB {
	db := DnsDB.New()
	if traceID := logger.TraceID(ctx); traceID != "" {
		db.SetLogger(NewSQLLoggerWithTrace(traceID))
	}
	return db
}
