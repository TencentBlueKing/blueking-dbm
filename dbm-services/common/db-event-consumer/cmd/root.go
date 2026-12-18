// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package cmd

import (
	"context"
	"fmt"
	"net/http"
	"net/http/pprof"
	"os"
	"sync"
	"time"

	"dbm-services/common/db-event-consumer/pkg/base"
	"dbm-services/common/db-event-consumer/pkg/config"
	"dbm-services/common/db-event-consumer/pkg/consumer"
	sinkerPkg "dbm-services/common/db-event-consumer/pkg/sinker"

	"github.com/spf13/cobra"
	"golang.org/x/exp/slog"
)

var rootCmd = &cobra.Command{
	Use:   "db-event-consumer",
	Short: "db-event-consumer",
	Long:  "db-event-consumer",
	RunE: func(cmd *cobra.Command, args []string) error {
		if err := config.InitConfig(configFile, enableDefaults); err != nil {
			return err
		}
		initLogger(config.MainConfig.Log)
		// KMS：开启后加载失败即停止启动，不回退配置文件中的旧凭证
		credentials, err := config.LoadRuntimeCredentials()
		if err != nil {
			return fmt.Errorf("load KMS runtime credentials failed: %w", err)
		}
		if credentials != nil {
			config.ApplyRuntimeCredentials(config.MainConfig, credentials)
		}
		if err := sinkerPkg.InitDatasource(); err != nil {
			return err
		}
		if credentials != nil {
			if err := config.ApplyDatasourceCredentials(sinkerPkg.DatasourceMap, credentials); err != nil {
				return fmt.Errorf("apply KMS runtime credentials failed: %w", err)
			}
			slog.Info("KMS runtime credentials applied")
		}
		slog.Info("effective sinkers config",
			slog.Int("count", len(config.SinkerConfigs)),
			slog.String("keys", config.SinkerKeys()),
			slog.String("sinkers", config.EffectiveSinkersYaml()))

		base.GetTopicMetrics()
		initMetricsReporter()
		initHTTPServer()

		// 全局获取一次 collectors 列表，供 BkCollectorName 匹配使用
		var collectorsMap map[string]*config.BkDataConfig
		if config.MainConfig.BkmApiInfo != nil && config.MainConfig.BkmApiInfo.BklogApiUrl != "" {
			var err error
			collectorsMap, err = consumer.ListBkDataId(config.MainConfig.BkmApiInfo)
			if err != nil {
				slog.Warn("list bk_data_id from collectors failed", slog.Any("err", err))
				// ListBkDataId 当做启动的关键路径
				// 虽然如果直接配置了 topic，可以不用依赖 ListBkDataId 来获取 kafka信息，但现在实际使用都会配 collect_name/data_id
				return err
			}
		}

		wg := &sync.WaitGroup{}
		// 同一张表可能被多个 sinker 引用(group_id_suffix 不同)，过期清理只调度一次
		expireScheduled := make(map[string]bool)
		for _, sink := range config.SinkerConfigs {
			ds, ok := sinkerPkg.DatasourceMap[sink.Datasource]
			if !ok {
				// datasource 未配置：按 on_missing_datasource 策略处理
				if config.MainConfig.OnMissingDatasource == config.OnMissingDatasourceFail {
					return fmt.Errorf("datasource %q not found, please check datasource name in config", sink.Datasource)
				}
				slog.Warn("datasource not found, skip this sinker",
					slog.String("datasource", sink.Datasource),
					slog.String("table", sink.ModelTable))
				continue
			}
			// 创建 DSWriter 是致命错误（配置问题），失败则退出程序
			dsWriter, err := sinkerPkg.GetDSWriter(ds)
			if err != nil {
				return err
			}
			dsWriter.SetWriteMode(sink.WriteMode)

			if !sink.IsEnabled() {
				// 禁用的 sinker 不启动 kafka consumer，但仍注册 handler 到 ModelDSWriterMap
				// 供 retry_event 路由时使用，避免仅消费 retry_event 时需要启用所有其它 event_type
				registerSinkerHandler(sink, dsWriter, collectorsMap)
				continue
			}
			startSinkerConsumer(sink, dsWriter, collectorsMap, wg)
			if !expireScheduled[sink.ModelTable] {
				expireScheduled[sink.ModelTable] = true
				startExpireScheduler(sink, dsWriter, wg)
			}
		}
		wg.Wait()
		return nil
	},
}

// initMetricsReporter 启动指标上报器
func initMetricsReporter() {
	if config.MainConfig.BkmReport != nil && config.MainConfig.BkmReport.ReportUrl != "" {
		reporter := base.NewMetricsReporter(config.MainConfig.BkmReport)
		reporter.StartReporting(1 * time.Minute)
		slog.Info("metrics reporter started",
			slog.String("report_url", config.MainConfig.BkmReport.ReportUrl),
			slog.Int("data_id", config.MainConfig.BkmReport.DataID))
	} else {
		slog.Warn("metrics reporter not configured, skipping")
	}
}

// initHTTPServer 启动 HTTP 服务（健康检查 + pprof）
func initHTTPServer() {
	if config.MainConfig.OtelPort <= 0 {
		return
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/ping", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("pong"))
	})
	// 合并后最终生效的入库项配置，不含 datasource dsn 等敏感信息
	mux.HandleFunc("/debug/config", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		_, _ = w.Write([]byte(config.EffectiveSinkersYaml()))
	})

	mux.HandleFunc("/debug/pprof/", pprof.Index)
	mux.HandleFunc("/debug/pprof/cmdline", pprof.Cmdline)
	mux.HandleFunc("/debug/pprof/profile", pprof.Profile)
	mux.HandleFunc("/debug/pprof/symbol", pprof.Symbol)
	mux.HandleFunc("/debug/pprof/trace", pprof.Trace)
	mux.Handle("/debug/pprof/allocs", pprof.Handler("allocs"))
	mux.Handle("/debug/pprof/block", pprof.Handler("block"))
	mux.Handle("/debug/pprof/goroutine", pprof.Handler("goroutine"))
	mux.Handle("/debug/pprof/heap", pprof.Handler("heap"))
	mux.Handle("/debug/pprof/mutex", pprof.Handler("mutex"))
	mux.Handle("/debug/pprof/threadcreate", pprof.Handler("threadcreate"))

	go func() {
		addr := fmt.Sprintf("127.0.0.1:%d", config.MainConfig.OtelPort)
		slog.Info("http server starting", slog.String("addr", addr))
		if err := http.ListenAndServe(addr, mux); err != nil {
			slog.Error("http server failed", slog.String("error", err.Error()))
		}
	}()
}

// registerSinkerHandler 为禁用的 sinker 注册 handler 到 ModelDSWriterMap，
// 使其可通过 retry_event 路由转发，但不启动 kafka consumer 也不消费 kafka 数据
func registerSinkerHandler(sink *config.SinkerConfig, dsWriter base.DSWriter, collectorsMap map[string]*config.BkDataConfig) {
	sinkerObj := consumer.Sinker{
		RuntimeConfig: sink,
		DSWriter:      dsWriter,
	}

	// 解析 kafka 元信息以获取 topic name
	if err := resolveKafkaMeta(&sinkerObj, sink, collectorsMap); err != nil {
		slog.Warn("resolve kafka meta for disabled sink failed, skip handler registration",
			slog.String("table", sink.ModelTable), slog.Any("error", err))
		return
	}

	consumerHandler, err := sinkerObj.NewSinkHandler()
	if err != nil {
		slog.Warn("new sink handler for disabled sink failed, skip handler registration",
			slog.String("table", sink.ModelTable), slog.Any("error", err))
		return
	}

	// 触发 schema migration，确保目标表存在（因为不启动 consumer group，Setup 不会被自动调用）
	// retry event 不做 migrate
	/*
		if err := consumerHandler.Setup(nil); err != nil {
			slog.Warn("migrate schema for disabled sink failed",
				slog.String("table", sink.ModelTable), slog.Any("error", err))
			// 不 return，继续注册 handler（表可能已存在）
		}
	*/

	if handler, ok := consumerHandler.(base.MessageHandler); ok {
		sinkerPkg.ModelDSWriterMap[sink.Topic] = sinkerPkg.ModelSinkEntry{
			Writer:  dsWriter,
			Model:   sinkerPkg.ModelSinkerRegistered[sink.ModelTable],
			Handler: handler,
		}
		slog.Info("registered handler for disabled sink (retry_event routing only)",
			slog.String("topic", sink.Topic), slog.String("table", sink.ModelTable))
	}
}

// startSinkerConsumer 启动单个 sinker 的消费者，内部错误均为非致命（跳过该 sinker）
func startSinkerConsumer(sink *config.SinkerConfig, dsWriter base.DSWriter, collectorsMap map[string]*config.BkDataConfig, wg *sync.WaitGroup) {
	sinker := consumer.Sinker{
		RuntimeConfig: sink,
		DSWriter:      dsWriter,
	}

	// 解析 kafka 连接信息
	if err := resolveKafkaMeta(&sinker, sink, collectorsMap); err != nil {
		return // 非致命错误，跳过该 sinker
	}

	cg, err := sinker.NewConsumerGroup()
	if err != nil {
		slog.Error("new consumer group", err,
			slog.String("topic", sinker.RuntimeConfig.Topic),
			slog.String("groupId", sinker.RuntimeConfig.Topic+sinker.RuntimeConfig.GroupIdSuffix))
		return
	}
	go func() {
		for err := range cg.Errors() {
			slog.Error("consumer group error",
				slog.Any("error", err),
				slog.String("topic", sinker.RuntimeConfig.Topic),
				slog.String("groupId", sinker.RuntimeConfig.Topic+sinker.RuntimeConfig.GroupIdSuffix),
				slog.String("model", sinker.RuntimeConfig.ModelTable))
		}
	}()
	consumerHandler, err := sinker.NewSinkHandler()
	if err != nil {
		slog.Error("new sink handler", slog.String("error", err.Error()),
			slog.String("topic", sinker.RuntimeConfig.Topic),
			slog.String("groupId", sinker.RuntimeConfig.Topic+sinker.RuntimeConfig.GroupIdSuffix))
		return
	}

	// 注册 topic 对应的完整消费处理器，供 retry_event 路由时通过 event_type(=topic) 直接复用
	if handler, ok := consumerHandler.(base.MessageHandler); ok {
		sinkerPkg.ModelDSWriterMap[sink.Topic] = sinkerPkg.ModelSinkEntry{
			Writer:  dsWriter,
			Model:   sinkerPkg.ModelSinkerRegistered[sink.ModelTable], // FakeModel 时为 nil
			Handler: handler,
		}
	}

	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			ctx := context.Background()
			err := cg.Consume(ctx, []string{sinker.RuntimeConfig.Topic}, consumerHandler)
			if err != nil {
				slog.Error("consume message", err)
				break
			} else {
				slog.Info("re-consume message", slog.String("topic", sinker.RuntimeConfig.Topic))
			}
			if err := ctx.Err(); err != nil {
				slog.Error("consume context", err)
				break
			}
		}
		_ = cg.Close()
	}()
}

// resolveKafkaMeta 根据配置解析 kafka 连接信息
func resolveKafkaMeta(sinker *consumer.Sinker, sink *config.SinkerConfig, collectorsMap map[string]*config.BkDataConfig) error {
	if sink.BkDataId > 0 {
		sinker.RuntimeConfig.Topic = ""
		if err := consumer.QueryKafkaMetaWithBkDataId(sinker, config.MainConfig.BkmApiInfo); err != nil {
			slog.Error("get kafka meta", err, slog.Int("bk_data_id", sink.BkDataId))
			return err
		}
		if sinker.RuntimeConfig.Topic == "" {
			slog.Error("topic is empty", slog.String("table", sink.ModelTable))
			return fmt.Errorf("topic is empty for table %s", sink.ModelTable)
		}
	} else if sink.BkCollectorName != "" {
		if collectorsMap == nil {
			slog.Error("collectors map is nil, cannot resolve bk_collector_name",
				slog.String("bk_collector_name", sink.BkCollectorName))
			return fmt.Errorf("collectors map is nil")
		}
		collectorCfg, ok := collectorsMap[sink.BkCollectorName]
		if !ok {
			slog.Error("collector not found in list",
				slog.String("bk_collector_name", sink.BkCollectorName))
			return fmt.Errorf("collector not found: %s", sink.BkCollectorName)
		}
		sink.BkDataId = collectorCfg.BkDataId
		slog.Info("resolved bk_data_id from collector",
			slog.String("bk_collector_name", sink.BkCollectorName),
			slog.Int("bk_data_id", sink.BkDataId))
		sinker.RuntimeConfig.Topic = ""
		if err := consumer.QueryKafkaMetaWithBkDataId(sinker, config.MainConfig.BkmApiInfo); err != nil {
			slog.Error("get kafka meta", err, slog.Int("bk_data_id", sink.BkDataId))
			return err
		}
		if sinker.RuntimeConfig.Topic == "" {
			slog.Error("topic is empty", slog.String("table", sink.ModelTable))
			return fmt.Errorf("topic is empty for table %s", sink.ModelTable)
		}
	} else {
		// 只配置了 topic 的入库项直接使用配置文件里的 kafka_info，连接信息缺失时给出明确错误
		if err := config.MainConfig.KafkaInfo.Validate(); err != nil {
			slog.Error("invalid kafka_info", slog.String("error", err.Error()),
				slog.String("table", sink.ModelTable))
			return err
		}
		sinker.MetaInfo = config.MainConfig.KafkaInfo
	}
	return nil
}

func Execute() {
	err := rootCmd.Execute()
	if err != nil {
		slog.Error("start", err)
		os.Exit(1)
	}
}
