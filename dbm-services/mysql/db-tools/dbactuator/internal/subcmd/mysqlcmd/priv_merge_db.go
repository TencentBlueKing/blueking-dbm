package mysqlcmd

import (
	"fmt"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/internal/subcmd"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"

	"github.com/spf13/cobra"
)

// PrivMergeDBAct 整理账号的库级权限
type PrivMergeDBAct struct {
	*subcmd.BaseOptions
	Payload mysql.PrivMergeDBComp
}

// NewPrivMergeDBCommand godoc
//
// @Summary      整理 MySQL 账号库级权限
// @Description  调用 mysql-priv-tidy dbmerge, 把一个账号在目标库模式范围内的库级权限合并成一条 GRANT
// @Tags         mysql
// @Accept       json
// @Param        body body      mysql.PrivMergeDBComp  true  "short description"
// @Router       /mysql/priv-mergedb [post]
func NewPrivMergeDBCommand() *cobra.Command {
	act := PrivMergeDBAct{
		BaseOptions: subcmd.GBaseOptions,
		Payload: mysql.PrivMergeDBComp{
			Params: mysql.PrivMergeDBParam{},
		},
	}
	cmd := &cobra.Command{
		Use:   "priv-mergedb",
		Short: "整理 MySQL 账号库级权限",
		Example: fmt.Sprintf(
			`dbactuator mysql priv-mergedb %s %s`,
			subcmd.CmdBaseExampleStr, subcmd.ToPrettyJson(act.Payload.Example()),
		),
		Run: func(cmd *cobra.Command, args []string) {
			util.CheckErr(act.Validate())
			util.CheckErr(act.Init())
			util.CheckErr(act.Run())
		},
	}
	return cmd
}

// Validate TODO
func (p *PrivMergeDBAct) Validate() error {
	return p.BaseOptions.Validate()
}

// Init TODO
func (p *PrivMergeDBAct) Init() error {
	if err := p.Deserialize(&p.Payload.Params); err != nil {
		logger.Error("DeserializeAndValidate err %s", err.Error())
		return err
	}
	p.Payload.GeneralParam = subcmd.GeneralRuntimeParam
	return nil
}

// Run TODO
func (p *PrivMergeDBAct) Run() (err error) {
	defer util.LoggerErrorStack(logger.Error, err)
	steps := subcmd.Steps{
		{
			FunName: "初始化参数",
			Func:    p.Payload.Init,
		},
		{
			FunName: "整理账号库级权限",
			Func:    p.Payload.Run,
		},
	}
	if err = steps.Run(); err != nil {
		return err
	}
	logger.Info("priv-mergedb done")
	return nil
}
