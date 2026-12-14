/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package analysis

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"sync"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/apm"
	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/workflow"
	"dbm-services/common/dbha-v2/pkg/constant"
	"dbm-services/common/dbha-v2/pkg/discovery"
	"dbm-services/common/dbha-v2/pkg/gerrors"
	"dbm-services/common/dbha-v2/pkg/haapm"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/machine"
	"dbm-services/common/dbha-v2/pkg/monitor"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/go-pubpkg/apm/trace"

	"github.com/google/uuid"
	"github.com/hako/durafmt"
	"go.uber.org/zap"
)

// Name returns the process name from the current executable (same as Makefile binary name).
// When Makefile BIN_PREFIX or service name changes, this automatically reflects it.
func Name() string {
	return "analysis"
}

// Service is the analysis service runtime.
type Service struct {
	quit             chan struct{}
	info             discovery.ServiceInfo
	apmSvr           *haapm.Server
	discoveryCli     *discovery.Client
	discovery        *discovery.Discovery
	regCli           *discovery.Registry
	wflow            *workflow.Workflow
	db               *hamysql.GormDB
	wg               sync.WaitGroup
	etcdLogger       *zap.Logger
	gormLogger       logger.Logger
	swSnapshotLogger logger.Logger
}

// Run starts analysis service components and blocks until context cancelled or service closed.
func (s *Service) Run(ctx context.Context) error {
	ips, err := machine.GetLocalIPs()
	if err != nil {
		return err
	}

	s.info.Name = Name()
	s.info.ID = uuid.New().String()
	s.info.StartTime = time.Now().Local()
	s.info.IPs = ips

	// create discovery client
	if err := s.createDiscovery(); err != nil {
		return err
	}

	// create db storage
	if err := s.createStorage(); err != nil {
		return err
	}

	// create notifier
	if err := s.createNotifier(); err != nil {
		return err
	}

	// create apm server
	if err := s.createApmServer(); err != nil {
		return err
	}

	// create workflow
	if err := s.createWorkflow(ctx); err != nil {
		return err
	}

	if err := haapm.AppStartupMetric.Set(float64(s.info.StartTime.Unix())); err != nil {
		logger.Warn("failed to update the startup time for this process, errmsg: %s", err)
	}

	if s.quit == nil {
		s.quit = make(chan struct{})
	}

	timerTimeout := config.Cfg.Discovery.ServiceTimerInterval
	if timerTimeout == 0 {
		timerTimeout = constant.DefaultServiceTimerInterval
	}
	timer := time.NewTimer(timerTimeout)
	defer timer.Stop()

	for {
		select {
		case <-s.quit:
			return nil

		case <-ctx.Done():
			return nil

		case <-timer.C:
			s.updateInfo()
			timer.Reset(timerTimeout)
		}
	}
}

// Close gracefully shuts down analysis service resources.
func (s *Service) Close() {
	s.wflow.Close()
	workflow.UninstallDBMetadataStatusUpdater()
	if s.discovery != nil {
		s.discovery.Close()
		s.discovery = nil
	}
	if s.apmSvr != nil {
		_ = s.apmSvr.Stop()
		s.apmSvr = nil
	}

	s.wg.Wait()
	logger.Info("exited from the analysis service")
}

func (s *Service) createDiscovery() error {
	discoveryTLSEnabled := config.Cfg.Discovery.CertFile != "" && config.Cfg.Discovery.KeyFile != ""
	etcdEndpoints, err := discovery.ParseEtcdEndpoints(config.Cfg.Discovery.Endpoint, discoveryTLSEnabled)
	if err != nil {
		return err
	}

	opts := []discovery.Option{
		discovery.OptionEndpoints(etcdEndpoints),
		discovery.OptionUser(config.Cfg.Discovery.User),
		discovery.OptionPassword(config.Cfg.Discovery.Password),
		discovery.OptionServiceName(s.info.Name),
		discovery.OptionServiceID(s.info.ID),
		discovery.OptionLogger(s.etcdLogger),
	}

	if config.Cfg.Discovery.CertFile != "" {
		opts = append(opts, discovery.OptionCertFile(config.Cfg.Discovery.CertFile))
	}
	if config.Cfg.Discovery.KeyFile != "" {
		opts = append(opts, discovery.OptionKeyFile(config.Cfg.Discovery.KeyFile))
	}
	if config.Cfg.Discovery.TrustedCAFile != "" {
		opts = append(opts, discovery.OptionTrustedCAFile(config.Cfg.Discovery.TrustedCAFile))
	}

	cli, err := discovery.NewClientWithOptions(opts...)
	if err != nil {
		return err
	}
	s.discoveryCli = cli

	disc, err := cli.CreateDiscovery()
	if err != nil {
		return err
	}
	s.discovery = disc

	s.regCli = cli.CreateRegistry()
	s.updateInfo()
	return nil
}

func (s *Service) createApmServer() error {
	trace.Setup()
	apm.InitAPM(s.info.ID, s.info.Name)

	ep, err := hanet.Parse(config.Cfg.Apm.ListenAddress, "http")
	if err != nil {
		logger.Error("invalid analysis apm listen address, errmsg: %s", err)
		return gerrors.Newf(gerrors.InvalidConfiguration, "invalid analysis apm listen address, errmsg: %s", err)
	}

	s.apmSvr, err = haapm.Serve(haapm.ServerConfig{
		Addr:         ep.HostPort(),
		Subsystem:    "dbha-v2-analysis",
		ReadTimeout:  config.Cfg.Apm.ReadTimeout,
		WriteTimeout: config.Cfg.Apm.WriteTimeout,
	})
	if err != nil {
		return err
	}
	return nil
}

func (s *Service) updateInfo() {
	s.info.UpdatedAt = time.Now().Local()
	s.info.Uptime = durafmt.Parse(time.Now().Local().Sub(s.info.StartTime)).String()

	data, err := json.Marshal(s.info)
	if err != nil {
		logger.Warn("failed to marshal service info to json, errmsg: %s", err)
		return
	}

	updateTimeout := config.Cfg.Discovery.ServiceUpdateTimeout
	if updateTimeout == 0 {
		updateTimeout = constant.DefaultServiceUpdateTimeout
	}
	ctx, cancel := context.WithTimeout(context.Background(), updateTimeout)
	defer cancel()

	if err = s.regCli.SetService(ctx, string(data)); err != nil {
		logger.Warn("failed to update the service info in the registry, errmsg: %s", err)
	}
}

func (s *Service) createStorage() error {
	epoint, err := hanet.Parse(config.Cfg.Storage.Endpoint, "tcp")
	if err != nil {
		logger.Error("invalid storage configuration, errmsg: %s", err)
		return gerrors.Newf(gerrors.InvalidConfiguration, "invalid storage configuration, errmsg: %s", err)
	}

	db, err := hamysql.NewGormDB(
		hamysql.OptionProto(epoint.Proto),
		hamysql.OptionIP(epoint.Host),
		hamysql.OptionPort(epoint.Port),
		hamysql.OptionDBName(hamodel.DatabaseName),
		hamysql.OptionUser(config.Cfg.Storage.User),
		hamysql.OptionPassword(config.Cfg.Storage.Password),
		hamysql.OptionLogger(s.gormLogger),
	)

	if err != nil {
		logger.Warn("create mysql storage failed, errmsg: %s", err)
		return err
	}

	s.db = db
	return nil
}

func (s *Service) createNotifier() error {
	monitor.SetDataID(config.Cfg.Monitor.DataID)

	if raw := config.Cfg.Monitor.BkMonitorEndpoint; raw != "" {
		endpoint, err := resolveBkMonitorEndpoint(raw)
		if err != nil {
			logger.Error("invalid bk monitor endpoint, endpoint: %s, errmsg: %s", raw, err)
			return gerrors.Newf(
				gerrors.InvalidConfiguration,
				"invalid bk monitor endpoint, endpoint: %s, errmsg: %s",
				raw, err,
			)
		}

		monitor.SetEndpoint(endpoint)
	}

	monitor.SetBkMonitorBeat(config.Cfg.Monitor.BkMonitorBeat)
	monitor.SetAccessToken(config.Cfg.Monitor.AccessToken)
	return nil
}

func (s *Service) createWorkflow(ctx context.Context) error {
	if err := workflow.InstallDBMetadataStatusUpdater(s.db, s.info.ID); err != nil {
		return err
	}

	wflow, err := workflow.New(s.discoveryCli, s.db, s.discovery, s.discoveryCli.GetSelfPrefix(),
		s.info.ID, s.swSnapshotLogger)
	if err != nil {
		return err
	}
	s.wflow = wflow

	return s.wflow.Run(ctx)
}

func resolveBkMonitorEndpoint(raw string) (string, error) {
	endpoint := strings.TrimSpace(raw)
	if endpoint == "" {
		return "", errors.New("empty endpoint")
	}

	if strings.HasPrefix(endpoint, "/") {
		return endpoint, nil
	}

	ep, err := hanet.Parse(endpoint, "http")
	if err != nil {
		return "", err
	}

	return ep.HostPort(), nil
}
