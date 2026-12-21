// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

// Package mainloop 主循环
package mainloop

import (
	"fmt"
	"log/slog"
	"math/rand"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/mysql-monitor/pkg"
	"dbm-services/mysql/db-tools/mysql-monitor/pkg/itemscollect/update_monitor_config"

	"dbm-services/mysql/db-tools/mysql-monitor/pkg/config"
	"dbm-services/mysql/db-tools/mysql-monitor/pkg/itemscollect"
	"dbm-services/mysql/db-tools/mysql-monitor/pkg/monitoriteminterface"
	"dbm-services/mysql/db-tools/mysql-monitor/pkg/utils"

	_ "github.com/go-sql-driver/mysql" // mysql TODO
	"github.com/gofrs/flock"
	"github.com/pkg/errors"
	"github.com/spf13/viper"
)

// Run TODO
func Run(hardcode bool) error {
	iNames := loadItems(hardcode)

	fl, err := getLocker(iNames)
	if err != nil {
		return err
	}
	defer func() {
		_ = fl.Unlock()
	}()

	cc, err := monitoriteminterface.NewConnectionCollect()
	defer func() {
		if cc != nil {
			cc.Close() // 可以随便调用, 内部已经兼容句柄为 nil 的情况
		}
	}()

	if cc == nil {
		slog.Error("failed to instantiate connection collect", slog.String("err", err.Error()))
		utils.SendMonitorEvent(
			"monitor-internal-error",
			fmt.Sprintf("failed to instantiate connection collect. err: %s", err.Error()),
			nil,
		)
		return err
	}

	if hardcode {
		if err != nil && slices.Index(iNames, "db-up") >= 0 {
			eventSent := false
			for _, h := range []*pkg.MySQLMonitorDBH{cc.MySqlDB, cc.ProxyDB, cc.ProxyAdminDB, cc.CtlDB} {
				if h != nil && h.DB == nil {
					eventSent = true
					utils.SendMonitorEvent(
						"db-up", err.Error(), map[string]interface{}{
							"instance_host": h.Host,
							"instance_port": h.Port,
							"instance":      fmt.Sprintf("%s-%d", h.Host, h.Port),
						},
					)
					// db_up 优先级很高，报 -1 上去，提高告警策略的优先级
					utils.SendMonitorMetrics(
						"db_up", -1, map[string]interface{}{
							"instance_host": h.Host,
							"instance_port": h.Port,
							"instance":      fmt.Sprintf("%s-%d", h.Host, h.Port),
							"error_msg":     sanitizeConnErrMsg(err.Error()),
						},
					)
				}
			}
			if !eventSent {
				utils.SendMonitorEvent("db-up", err.Error(), nil) // 兜底
				utils.SendMonitorMetrics("db_up", -1, map[string]interface{}{
					"error_msg": sanitizeConnErrMsg(err.Error()),
				})
			}
		}

		return hardcodeRun(iNames)
	}

	// 普通执行时忽略连接错误
	if err != nil {
		return nil
	}
	cc.InitItemOptions() // set item custom options to runner

	return itemsRun(iNames, cc)
}

func hardcodeRun(iNames []string) error {
	slog.Info("main loop hardcode-run")

	if slices.Index(iNames, "update-monitor-config") >= 0 {
		_, msg, err := (&update_monitor_config.Checker{}).Run()
		if err != nil {
			slog.Error(
				"main loop",
				slog.String("error", err.Error()),
			)
			utils.SendMonitorEvent(
				"monitor-internal-error",
				fmt.Sprintf("update-monitor-config failed, %s", err.Error()),
				nil,
			)
		}
		if msg != "" {
			slog.Info("main loop", slog.String("msg", msg))
			utils.SendMonitorEvent("update-monitor-config", msg, nil)
		}
	}

	if slices.Index(iNames, config.HeartBeatName) >= 0 {
		utils.SendMonitorMetrics(config.HeartBeatName, 1, nil)
	}

	slog.Info("main loop hardcode-run finish")
	return nil
}

func itemsRun(iNames []string, cc *monitoriteminterface.ConnectionCollect) error {
	slog.Info("main loop items-run")

	// 不延迟的采集项立即执行, 其余采集项按各自 delay_random 抽一个延迟, 从小到大依次执行
	type delayedItem struct {
		name  string
		delay time.Duration
	}
	var delayedItems []delayedItem
	for _, iName := range iNames {
		delay := itemDelay(iName)
		if delay <= 0 {
			runItem(iName, cc)
			continue
		}
		delayedItems = append(delayedItems, delayedItem{name: iName, delay: delay})
	}

	slices.SortStableFunc(
		delayedItems, func(a, b delayedItem) int {
			return int(a.delay - b.delay)
		},
	)

	var waited time.Duration
	for _, d := range delayedItems {
		if d.delay > waited {
			slog.Info(
				"run monitor items",
				slog.String("name", d.name), slog.Int("randSleepN", int(d.delay.Seconds())),
			)
			time.Sleep(d.delay - waited)
			waited = d.delay
		}
		runItem(d.name, cc)
	}

	// 还原 logger
	slog.SetDefault(config.Logger)

	slog.Info("main loop items-run finish")
	return nil
}

func runItem(iName string, cc *monitoriteminterface.ConnectionCollect) {
	itemLogger := slog.New(config.Logger.Handler())
	itemLogger = itemLogger.With("current item", iName)
	slog.SetDefault(itemLogger)

	idx := slices.IndexFunc(
		config.ItemsConfig, func(item *config.MonitorItem) bool {
			return item.Name == iName
		},
	)
	if idx < 0 {
		err := fmt.Errorf("item %s not found in items config", iName)
		slog.Error("run monitor item", slog.String("error", err.Error()))
		utils.SendMonitorEvent(
			"monitor-internal-error",
			fmt.Sprintf("item %s not found in items config", iName),
			nil,
		)
		return
	}
	itemConfig := config.ItemsConfig[idx]
	if !itemConfig.IsMatchRole() {
		slog.Info("run monitor item role not match, skipped")
		return
	}

	constructor, ok := itemscollect.RegisteredItemConstructor()[iName]
	if !ok {
		err := errors.Errorf("%s not registered", iName)
		slog.Error("run monitor item", slog.String("error", err.Error()))
		return
	}

	warnDB, msg, err := constructor(cc).Run()
	var customDim map[string]interface{}
	if warnDB != nil {
		customDim = map[string]interface{}{
			"instance_port": warnDB.Port,
			"instance_host": warnDB.Host,
		}
	}

	if err != nil {
		slog.Error("run monitor item", slog.String("error", err.Error()), slog.String("name", iName))
		utils.SendMonitorEvent(
			"monitor-internal-error",
			fmt.Sprintf("run monitor item %s failed: %s", iName, err.Error()),
			customDim,
		)
		return
	}

	if msg != "" {
		slog.Info(
			"run monitor items",
			slog.String("msg", msg),
		)
		utils.SendMonitorEvent(iName, msg, customDim)
		return
	}
	slog.Info("run monitor item pass")
}

// defaultDelayRandom 未配置 delay_random 时的随机延迟上限(秒)
const defaultDelayRandom = 5

// itemDelay 返回采集项本轮执行前的随机延迟, 取 [0, delay_random) 秒
// delay_random 不配置用默认值 5, 配置 0 不延迟
// 手动执行时可以用 --no-delay 全部跳过, 避免排查问题时白等
func itemDelay(iName string) time.Duration {
	if viper.GetBool("run-no-delay") {
		return 0
	}

	upper := defaultDelayRandom
	idx := slices.IndexFunc(
		config.ItemsConfig, func(item *config.MonitorItem) bool {
			return item.Name == iName
		},
	)
	if idx >= 0 && config.ItemsConfig[idx].DelayRandom != nil {
		upper = *config.ItemsConfig[idx].DelayRandom
	}

	if upper <= 0 {
		return 0
	}
	return time.Duration(rand.Intn(upper)) * time.Second
}

func getLocker(iNames []string) (*flock.Flock, error) {
	lockFileName := fmt.Sprintf("%d-%s.lock", config.MonitorConfig.Port, strings.Join(iNames, "."))
	lockFileBasePath := filepath.Join(cst.MySQLMonitorInstallPath, "locks")

	err := os.MkdirAll(lockFileBasePath, os.ModePerm)
	if err != nil {
		slog.Error(
			"main loop",
			slog.String("lock file base dir", lockFileBasePath),
			slog.String("err", err.Error()),
		)
		return nil, errors.WithStack(err)
	}

	lockFilePath := filepath.Join(lockFileBasePath, lockFileName)

	slog.Info("main loop", slog.String("lockFilePath", lockFilePath))

	//goland:noinspection GoResourceLeak
	fl := flock.New(lockFilePath) // 不会 leak

	locked, err := fl.TryLock()
	if err != nil {
		slog.Error(
			"main loop",
			slog.String("error", err.Error()),
		)
		_ = fl.Unlock()
		return nil, errors.WithStack(err)
	}

	if !locked {
		utils.SendMonitorEvent(
			"db-hang",
			fmt.Sprintf("last round %s not finish, db may be hang", strings.Join(iNames, ",")),
			nil,
		)
		_ = fl.Unlock()
		// TryLock 在锁被占用时 err 为 nil，不能用 Wrapf(err, ...)
		return nil, errors.Errorf("main loop lock file %s failed, may be last round not finish", lockFilePath)
	}

	slog.Info("main loop get lock success", slog.String("lockFilePath", lockFilePath))

	return fl, nil
}

func loadItems(hardcode bool) (iNames []string) {
	if hardcode {
		iNames = viper.GetStringSlice("hardcode-items")
	} else {
		iNames = viper.GetStringSlice("run-items")
	}
	slog.Info("main loop", slog.String("items", strings.Join(iNames, ",")))
	config.Logger = config.Logger.With("items", strings.Join(iNames, ","))
	slog.SetDefault(config.Logger)
	return iNames
}

var reIP = regexp.MustCompile(`\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b`)

// sanitizeConnErrMsg 清洗连接错误信息用于上报监控维度
// 有明确 MySQL 错误码的，使用 cmutil.MySQLError.Message 作为归类标签
// 其他情况取最后一个冒号之后的内容，并将 IP 替换为 xx
/*
清洗效果：
- `Error 1040: Too many connections` -> `Too many connections`
- `Error 1045 (28000): Access denied for user 'yw'@'localhost' (using password: YES)` -> `Access denied`
- `Error 1130: Host '1.1.1.1' is not allowed to connect...` -> `Host is not allowed to connect`
- `dial tcp 1.1.1.1:20000: connect: connection refused` -> `connection refused`
- `dial tcp 1.1.1.1:10000: i/o timeout` -> `i/o timeout`
- `driver: bad connection` -> `bad connection`
*/
func sanitizeConnErrMsg(errMsg string) string {
	myErr := cmutil.NewMySQLError(fmt.Errorf("%s", errMsg))
	// Code > 1 表示解析到了明确的 MySQL 错误码，直接用 Message
	if myErr.Code > 1 && myErr.Message != "Undocumented" {
		return myErr.Message
	}

	// 非已知 MySQL Error，取最后一个冒号之后的内容
	if idx := strings.LastIndex(errMsg, ":"); idx >= 0 {
		errMsg = strings.TrimSpace(errMsg[idx+1:])
	}
	return reIP.ReplaceAllString(errMsg, "xx")
}
