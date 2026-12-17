package mysql

import (
	"bytes"
	"fmt"
	"strings"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql-priv-tidy/pkg/dbmerge"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/common"
)

// PrivMergeDBComp 调用 mysql-priv-tidy 的 dbmerge 逻辑, 整理账号的库级权限
type PrivMergeDBComp struct {
	GeneralParam *components.GeneralParam `json:"general"`
	Params       PrivMergeDBParam         `json:"extend"`
}

// PrivMergeDBParam 是 mysql-priv-tidy dbmerge 的输入参数, 原样透传
type PrivMergeDBParam struct {
	Host              string `json:"host" validate:"omitempty,ip"`
	Port              int    `json:"port" validate:"omitempty,lt=65536,gte=3306"`
	LoginUser         string `json:"login_user"`     // 为空时使用 general.runtime_account.admin_user
	LoginPassword     string `json:"login_password"` // 为空时使用 general.runtime_account.admin_pwd
	TargetUser        string `json:"target_user" validate:"required"`
	TargetDbPattern   string `json:"target_db_pattern" validate:"required"`
	DryRun            bool   `json:"dry_run"`
	Execute           bool   `json:"execute"`
	AllowUnknownGrant bool   `json:"allow_unknown_grant"`
	Output            string `json:"output" validate:"omitempty,oneof=line json"`
}

// Example TODO
func (c *PrivMergeDBComp) Example() interface{} {
	return PrivMergeDBComp{
		Params: PrivMergeDBParam{
			Host:            "1.1.1.1",
			Port:            3306,
			TargetUser:      "demo_user@'1.1.1.1'",
			TargetDbPattern: "db%",
			DryRun:          true,
			Output:          "line",
		},
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				MySQLAccountParam: common.AccountAdminExample,
			},
		},
	}
}

// Init 补全默认的连接参数和登录账号: host/port 与命令行默认值一致, 登录账号默认使用 general 里的 admin
func (c *PrivMergeDBComp) Init() error {
	if c.Params.Host == "" {
		c.Params.Host = "127.0.0.1"
	}
	if c.Params.Port == 0 {
		c.Params.Port = 3306
	}
	if c.GeneralParam != nil {
		if c.Params.LoginUser == "" {
			c.Params.LoginUser = c.GeneralParam.RuntimeAccountParam.AdminUser
		}
		if c.Params.LoginPassword == "" {
			c.Params.LoginPassword = c.GeneralParam.RuntimeAccountParam.AdminPwd
		}
	}
	logger.Info("priv-mergedb params: host=%s port=%d target_user=%s target_db_pattern=%s dry_run=%v execute=%v output=%s",
		c.Params.Host, c.Params.Port, c.Params.TargetUser, c.Params.TargetDbPattern,
		c.Params.DryRun, c.Params.Execute, c.Params.Output)
	return nil
}

// Run 调用 mysql-priv-tidy 的 dbmerge 流程, 按 output(line/json) 输出结果
// json 输出会包在 <ctx> 中, 便于上层从日志里提取结构化结果
func (c *PrivMergeDBComp) Run() error {
	output := c.Params.Output
	if output == "" {
		output = dbmerge.OutputLine
	}

	var buf bytes.Buffer
	err := dbmerge.Run(dbmerge.Options{
		Host:              c.Params.Host,
		Port:              c.Params.Port,
		LoginUser:         c.Params.LoginUser,
		LoginPassword:     c.Params.LoginPassword,
		TargetUser:        c.Params.TargetUser,
		TargetDbPattern:   c.Params.TargetDbPattern,
		DryRun:            c.Params.DryRun,
		Execute:           c.Params.Execute,
		AllowUnknownGrant: c.Params.AllowUnknownGrant,
		Output:            output,
		Out:               &buf,
	})
	if buf.Len() > 0 {
		if output == dbmerge.OutputJSON {
			fmt.Println(components.WrapperOutputString(strings.TrimSpace(buf.String())))
		} else {
			fmt.Print(buf.String())
		}
	}
	return err
}
