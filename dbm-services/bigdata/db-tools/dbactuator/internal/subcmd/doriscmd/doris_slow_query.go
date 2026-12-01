package doriscmd

import (
	"encoding/base64"
	"encoding/json"
	"fmt"

	"dbm-services/bigdata/db-tools/dbactuator/internal/subcmd"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/components/doris"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/validate"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/pkg/errors"
	"github.com/spf13/cobra"
)

// SlowQueryAct executes one of the fixed Doris slow-query analysis actions.
type SlowQueryAct struct {
	*subcmd.BaseOptions
	Service doris.SlowQueryService
}

// SlowQueryCommand creates the Doris slow-query analysis command.
func SlowQueryCommand() *cobra.Command {
	act := SlowQueryAct{BaseOptions: subcmd.GBaseOptions}
	cmd := &cobra.Command{
		Use:     "slow_query",
		Short:   "执行 Doris 慢查询分析固定查询（审计日志或建表语句）",
		Example: fmt.Sprintf(`dbactuator doris slow_query %s`, subcmd.CmdBaseExampleStr),
		Run: func(cmd *cobra.Command, args []string) {
			util.CheckErr(act.Validate())
			util.CheckErr(act.Init())
			util.CheckErr(act.Run())
		},
	}
	return cmd
}

// Validate validates the common actuator arguments.
func (d *SlowQueryAct) Validate() error {
	return d.BaseOptions.Validate()
}

// Init decodes and validates the JSON payload without logging raw credentials.
func (d *SlowQueryAct) Init() error {
	logger.Info("SlowQueryAct Init")
	var body []byte
	var err error
	if d.PayloadFormat == subcmd.PayloadFormatRaw {
		body = []byte(d.Payload)
	} else {
		body, err = base64.StdEncoding.DecodeString(d.Payload)
		if err != nil {
			return errors.WithMessage(err, "参数 base64 解码错误")
		}
	}
	params := &doris.SlowQueryParams{}
	if err = json.Unmarshal(body, params); err != nil {
		return errors.WithMessage(err, "参数解析错误")
	}
	if err = validate.GoValidateStruct(params, false, true); err != nil {
		return errors.WithMessage(err, "参数输入错误")
	}
	logger.Info("SlowQueryAct parsed: %s", params.String())
	d.Service.Params = params
	d.Service.GeneralParam = subcmd.GeneralRuntimeParam
	return nil
}

// Run executes the fixed slow-query action.
func (d *SlowQueryAct) Run() error {
	return d.Service.SlowQuery()
}
