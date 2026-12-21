package checksum

import (
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/checksum"
	"fmt"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/internal/subcmd"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"

	"github.com/spf13/cobra"
)

// noinspection GoNameStartsWithPackageName
type ChecksumGoAct struct {
	*subcmd.BaseOptions
	Service checksum.ChecksumGoComp
}

const (
	ptTableChecksum = "pt-table-checksum"
	checksumGo      = "checksum-go"
)

// NewPtTableChecksumCommand 灰度兼容
func NewPtTableChecksumCommand() *cobra.Command {
	act := ChecksumGoAct{
		BaseOptions: subcmd.GBaseOptions,
	}

	cmd := &cobra.Command{
		Use:   ptTableChecksum,
		Short: "数据校验",
		Example: fmt.Sprintf(
			`dbactuator mysql pt-table-checksum %s %s`,
			subcmd.CmdBaseExampleStr, subcmd.ToPrettyJson(act.Service.Example()),
		),
		Run: func(cmd *cobra.Command, args []string) {
			util.CheckErr(act.Validate())
			util.CheckErr(act.Init())
			util.CheckErr(act.Run())
		},
	}
	return cmd
}

func NewChecksumGoCommand() *cobra.Command {
	act := ChecksumGoAct{
		BaseOptions: subcmd.GBaseOptions,
	}

	cmd := &cobra.Command{
		Use:   checksumGo,
		Short: "数据校验",
		Example: fmt.Sprintf(
			`dbactuator mysql checksum-go %s %s`,
			subcmd.CmdBaseExampleStr, subcmd.ToPrettyJson(act.Service.Example()),
		),
		Run: func(cmd *cobra.Command, args []string) {
			util.CheckErr(act.Validate())
			util.CheckErr(act.Init())
			util.CheckErr(act.Run())
		},
	}
	return cmd
}

// Validate 基本验证
func (c *ChecksumGoAct) Validate() (err error) {
	return c.BaseOptions.Validate()
}

// Init 初始化
func (c *ChecksumGoAct) Init() (err error) {
	if err = c.Deserialize(&c.Service.Params); err != nil {
		logger.Error("DeserializeAndValidate err %s", err.Error())
		return err
	}
	c.Service.GeneralParam = subcmd.GeneralRuntimeParam
	logger.Info("extend params: %s", c.Service.Params)
	return nil
}

// Run 执行序列
func (c *ChecksumGoAct) Run() (err error) {
	steps := subcmd.Steps{
		{
			FunName: "初始化",
			Func: func() error {
				return c.Service.Init(c.Uid)
			},
		},
		{
			FunName: "执行前检查",
			Func:    c.Service.Precheck,
		},
		{
			FunName: "预清理校验结果表",
			Func:    c.Service.CleanLegacy,
		},
		{
			FunName: "生成配置文件",
			Func:    c.Service.GenerateConfigFile,
		},
		{
			FunName: "执行校验",
			Func:    c.Service.DoChecksum,
		},
	}
	if err := steps.Run(); err != nil {
		return err
	}
	logger.Info("校验完成")
	return nil
}
