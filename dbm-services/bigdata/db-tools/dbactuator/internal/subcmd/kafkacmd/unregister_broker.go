package kafkacmd

import (
	"encoding/json"
	"fmt"

	"dbm-services/bigdata/db-tools/dbactuator/internal/subcmd"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/components/kafka"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/rollback"
	"dbm-services/bigdata/db-tools/dbactuator/pkg/util"
	"dbm-services/common/go-pubpkg/logger"

	"github.com/spf13/cobra"
)

// UnregisterBrokerAct 从 KRaft controller 元数据中注销已停机的 broker
type UnregisterBrokerAct struct {
	*subcmd.BaseOptions
	Service kafka.UnregisterBrokerComp
}

// UnregisterBrokerCommand 创建 unregister_broker 子命令
func UnregisterBrokerCommand() *cobra.Command {
	act := UnregisterBrokerAct{
		BaseOptions: subcmd.GBaseOptions,
	}
	cmd := &cobra.Command{
		Use:     "unregister_broker",
		Short:   "从KRaft集群注销已下线Broker",
		Example: fmt.Sprintf(`dbactuator kafka unregister_broker %s`, subcmd.CmdBaseExapmleStr),
		Run: func(cmd *cobra.Command, args []string) {
			util.CheckErr(act.Validate())
			if act.RollBack {
				util.CheckErr(act.Rollback())
				return
			}
			util.CheckErr(act.Init())
			util.CheckErr(act.Run())
		},
	}
	return cmd
}

// Validate 验证参数
func (u *UnregisterBrokerAct) Validate() (err error) {
	return u.BaseOptions.Validate()
}

// Init 初始化
func (u *UnregisterBrokerAct) Init() (err error) {
	logger.Info("UnregisterBrokerAct Init")
	if err = u.Deserialize(&u.Service.Params); err != nil {
		logger.Error("Deserialize failed, %v", err)
		return err
	}
	u.Service.GeneralParam = subcmd.GeneralRuntimeParam
	u.Service.RootID = u.BaseOptions.RootId
	return u.Service.Init()
}

// Rollback 执行回滚
func (u *UnregisterBrokerAct) Rollback() (err error) {
	var r rollback.RollBackObjects
	if err = u.DeserializeAndValidate(&r); err != nil {
		logger.Error("DeserializeAndValidate failed, %v", err)
		return err
	}
	if err = r.RollBack(); err != nil {
		logger.Error("roll back failed %s", err.Error())
	}
	return
}

// Run 执行注销
func (u *UnregisterBrokerAct) Run() (err error) {
	steps := subcmd.Steps{
		{
			FunName: "从KRaft集群注销Broker",
			Func:    u.Service.UnregisterBroker,
		},
	}

	if err := steps.Run(); err != nil {
		rollbackCtxb, rerr := json.Marshal(u.Service.RollBackContext)
		if rerr != nil {
			logger.Error("json Marshal %s", err.Error())
			fmt.Printf("<ctx>Can't RollBack<ctx>\n")
		}
		fmt.Printf("<ctx>%s<ctx>\n", string(rollbackCtxb))
		return err
	}

	logger.Info("unregister_broker successfully")
	return nil
}
