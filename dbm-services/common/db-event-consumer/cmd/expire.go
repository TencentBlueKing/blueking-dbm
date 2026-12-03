// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package cmd

import (
	"sync"
	"time"

	"golang.org/x/exp/slog"

	"dbm-services/common/db-event-consumer/pkg/base"
	"dbm-services/common/db-event-consumer/pkg/config"
	sinkerPkg "dbm-services/common/db-event-consumer/pkg/sinker"
)

const (
	// expireFirstRunDelay 启动后首次执行过期清理的延迟。
	// 目标表由 consumer group join 时的 MigrateSchema 创建，留出时间让表先建好
	expireFirstRunDelay = 5 * time.Minute
	// expireInterval 过期清理执行间隔。分区会提前创建，失败一两天不影响写入，所以每天一次即可
	expireInterval = 24 * time.Hour
)

// startExpireScheduler 为实现了 base.DataExpirer 的 model 启动数据过期清理：
// 启动后延迟执行一次，之后每天执行一次。
// 执行出错只记日志，不影响消费；下次调度会再试。
// 只应在 sinker 启用后调用，禁用的 sinker 不清理数据。
func startExpireScheduler(sink *config.SinkerConfig, dsWriter base.DSWriter, wg *sync.WaitGroup) {
	expirer, ok := sinkerPkg.ModelSinkerRegistered[sink.ModelTable].(base.DataExpirer)
	if !ok {
		return
	}
	expireDays := config.DefaultExpireDays
	if sink.ExpireDays != nil {
		expireDays = *sink.ExpireDays
	}
	if expireDays == 0 {
		slog.Info("data expire disabled by expire_days=0",
			slog.String("table", sink.ModelTable))
		return
	}

	wg.Add(1)
	slog.Info("data expire scheduler started",
		slog.String("table", sink.ModelTable),
		slog.Int("expire_days", expireDays),
		slog.String("first_run_at", time.Now().Add(expireFirstRunDelay).Format(time.DateTime)))

	runOnce := func() {
		defer func() {
			if r := recover(); r != nil {
				slog.Error("data expire panic", slog.Any("panic", r), slog.String("table", sink.ModelTable))
			}
		}()
		start := time.Now()
		if err := expirer.ExpireData(dsWriter, expireDays); err != nil {
			slog.Error("data expire failed",
				slog.String("table", sink.ModelTable),
				slog.Int("expire_days", expireDays),
				slog.String("error", err.Error()))
			return
		}
		slog.Info("data expire finished",
			slog.String("table", sink.ModelTable),
			slog.String("cost", time.Since(start).String()))
	}

	go func() {
		defer wg.Done()
		time.Sleep(expireFirstRunDelay)
		runOnce()
		ticker := time.NewTicker(expireInterval)
		defer ticker.Stop()
		for range ticker.C {
			runOnce()
		}
	}()
}
