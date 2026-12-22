package informers

import (
	"context"
	"log/slog"
	"sync"
	"time"

	"k8s-dbs/logger"
	metaentity "k8s-dbs/metadata/entity"

	"github.com/pkg/errors"
)

const (
	configScanInterval = 30 * time.Second
	configQueryTimeout = 10 * time.Second
	informerRetryDelay = 5 * time.Second
	informerRetryMax   = 5 * time.Minute
)

type clusterConfigLister func(context.Context) ([]*metaentity.K8sClusterConfigEntity, error)
type clusterInformerRunner func(context.Context, *metaentity.K8sClusterConfigEntity) error

// InformerManager 只启动新增的 cluster_name，不处理已有配置的变更或缺失。
// Run 只能调用一次；名称集合由 Run 所在 goroutine 独占。
type InformerManager struct {
	list         clusterConfigLister
	runCluster   clusterInformerRunner
	scanInterval time.Duration
	retryDelay   time.Duration
	retryMax     time.Duration
	running      map[string]struct{}
	workers      sync.WaitGroup
}

func newInformerManager(list clusterConfigLister, run clusterInformerRunner) *InformerManager {
	return &InformerManager{
		list:         list,
		runCluster:   run,
		scanInterval: configScanInterval,
		retryDelay:   informerRetryDelay,
		retryMax:     informerRetryMax,
		running:      make(map[string]struct{}),
	}
}

// Run 首次立即扫描，之后定期发现新增集群；服务退出时统一停止。
func (m *InformerManager) Run(ctx context.Context) {
	ctx, cancel := context.WithCancel(ctx)
	defer func() {
		cancel()
		m.workers.Wait()
	}()
	ticker := time.NewTicker(m.scanInterval)
	defer ticker.Stop()

	for ctx.Err() == nil {
		m.startNewClusters(ctx)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (m *InformerManager) startNewClusters(ctx context.Context) {
	queryCtx, cancel := context.WithTimeout(ctx, configQueryTimeout)
	defer cancel()
	configs, err := m.list(queryCtx)
	if err != nil {
		if ctx.Err() == nil {
			slog.Error("failed to refresh informer cluster configurations", "error", err, logger.ErrorSource(err))
		}
		return
	}

	for _, config := range configs {
		if ctx.Err() != nil {
			return
		}
		if config == nil || config.ClusterName == "" || !config.Active {
			continue
		}
		if _, exists := m.running[config.ClusterName]; exists {
			continue
		}
		m.running[config.ClusterName] = struct{}{}
		m.workers.Go(func() {
			m.supervise(ctx, config)
		})
	}
}

func (m *InformerManager) supervise(ctx context.Context, config *metaentity.K8sClusterConfigEntity) {
	delay := m.retryDelay
	for ctx.Err() == nil {
		started := time.Now()
		slog.Info("Starting cluster informers", "config_id", config.ID, "k8sClusterName", config.ClusterName)
		err := m.runCluster(ctx, config)
		if ctx.Err() != nil {
			return
		}
		if err == nil {
			err = errors.New("cluster informers exited unexpectedly")
		}
		if time.Since(started) >= m.retryMax {
			delay = m.retryDelay
		}
		slog.Error("cluster informers failed; retry scheduled", "config_id", config.ID,
			"retry_after", delay, "error", err, logger.ErrorSource(err))
		timer := time.NewTimer(delay)
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-timer.C:
		}
		delay = min(delay*2, m.retryMax)
	}
}
