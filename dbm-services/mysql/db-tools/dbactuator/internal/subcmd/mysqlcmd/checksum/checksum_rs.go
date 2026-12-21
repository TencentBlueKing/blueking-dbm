package checksum

import (
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/internal/subcmd"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/checksum"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"
	"fmt"

	"github.com/spf13/cobra"
)

// noinspection GoNameStartsWithPackageName
type ChecksumRsAct struct {
	*subcmd.BaseOptions
	Service checksum.ChecksumRsComp
}

const checksumRs = "checksum-rs"

func NewChecksumRsCommand() *cobra.Command {
	act := ChecksumRsAct{
		BaseOptions: subcmd.GBaseOptions,
	}

	cmd := &cobra.Command{
		Use:   checksumRs,
		Short: "数据校验",
		Example: fmt.Sprintf(
			`dbactuator mysql checksum-rs %s %s`,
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

func (c *ChecksumRsAct) Validate() (err error) {
	return c.BaseOptions.Validate()
}

func (c *ChecksumRsAct) Init() (err error) {
	if err = c.Deserialize(&c.Service.Params); err != nil {
		logger.Error("DeserializeAndValidate err %s", err.Error())
		return err
	}
	c.Service.GeneralParam = subcmd.GeneralRuntimeParam
	logger.Info("extend params: %s", c.Service.Params)
	return nil
}

func (c *ChecksumRsAct) Run() (err error) {
	steps := subcmd.Steps{
		{
			FunName: "初始化",
			Func: func() error {
				return c.Service.Init(c.Uid)
			},
		},
		{
			FunName: "生成配置",
			Func:    c.Service.GenerateConfig,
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
