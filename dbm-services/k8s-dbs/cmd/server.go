/*
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.

Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.

Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.

You may obtain a copy of the License at
https://opensource.org/licenses/MIT

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

// Package main 是 k8s-dbs 服务的入口包
package main

import (
	"context"
	"errors"
	_ "k8s-dbs/common/validator"
	"k8s-dbs/config"
	"k8s-dbs/core"
	_ "k8s-dbs/core/checker/addonoperation"
	"k8s-dbs/core/util"
	dbsinformer "k8s-dbs/informers"
	"k8s-dbs/router"
	_ "k8s-dbs/router/core"
	_ "k8s-dbs/router/dataweb"
	_ "k8s-dbs/router/metadata"
	_ "k8s-dbs/router/terminal"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/gin-gonic/gin"

	dbslogger "k8s-dbs/logger"
	middleHelper "k8s-dbs/middleware"
)

// main 函数是程序的入口点，执行以下步骤：
// 1. 初始化系统核心配置
// 2. 创建并配置 Gin 路由引擎
// 3. 启动 HTTP 服务并监听终止信号
// 4. 在接收到终止信号时优雅关闭服务器
func main() {
	dbslogger.InitSlog()
	slog.Info("Dbs server starting...")
	jwtConfig, err := config.LoadGatewayJWTConfig()
	if err != nil {
		slog.Error("Failed to load gateway JWT configuration", "error", err, dbslogger.ErrorSource(err))
		os.Exit(1)
	}
	verifier, err := middleHelper.NewGatewayJWTVerifier(jwtConfig)
	if err != nil {
		slog.Error("Failed to initialize gateway JWT verifier", "error", err, dbslogger.ErrorSource(err))
		os.Exit(1)
	}
	// 初始化核心配置
	if err := core.Init(); err != nil {
		slog.Error("Failed to initialize core", "error", err, dbslogger.ErrorSource(err))
		os.Exit(1)
	}
	slog.Info("Finish initial configuration...")

	engine := gin.New()
	// 注册中间件
	middleHelper.RegisterMiddleWare(engine, verifier)

	// 构建路由
	router.BuildRouter(engine, util.Db.DbsGormDb)
	slog.Info("Finish initial router...")

	// 启动 informers
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	informersDone := dbsinformer.StartInformers(ctx)

	// 启动 server
	startServer(engine, cancel)
	shutdownTimer := time.NewTimer(30 * time.Second)
	defer shutdownTimer.Stop()
	select {
	case <-informersDone:
	case <-shutdownTimer.C:
		slog.Error("Timed out waiting for informers to stop")
	}
	slog.Info("Dbs server stopped.")

}

// startServer 启动 HTTP 服务并处理优雅关闭
func startServer(r *gin.Engine, cancel context.CancelFunc) {
	server := &http.Server{
		Addr:    ":8000",
		Handler: r,
	}

	go func() {
		slog.Info("Start server...")
		if err := server.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			slog.Error("Failed to start server", "error", err)
		}
	}()

	quit := make(chan os.Signal, 1)
	signal.Notify(quit, syscall.SIGINT, syscall.SIGTERM)
	sig := <-quit

	slog.Info("Shutdown Server ...", "signal", sig)

	ctx, cancelTimeout := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancelTimeout()

	if err := server.Shutdown(ctx); err != nil {
		slog.Error("Server forced to shutdown", "error", err)
	}

	cancel()
	slog.Info("Server exited properly")
}
