package informers

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"testing/synctest"
	"time"

	metaentity "k8s-dbs/metadata/entity"

	"github.com/stretchr/testify/require"
)

func managerConfig(id uint64) *metaentity.K8sClusterConfigEntity {
	return &metaentity.K8sClusterConfigEntity{
		ID: id, ClusterName: fmt.Sprintf("cluster-%d", id), APIServerURL: "https://localhost", Token: "old", Active: true,
	}
}

func startTestManager(ctx context.Context, manager *InformerManager) <-chan struct{} {
	done := make(chan struct{})
	go func() {
		defer close(done)
		manager.Run(ctx)
	}()
	return done
}

func TestInformerManagerDynamicConfigurations(t *testing.T) {
	for _, initiallyFailing := range []bool{false, true} {
		name := "initially-empty"
		if initiallyFailing {
			name = "initially-failing"
		}
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				var configs []*metaentity.K8sClusterConfigEntity
				var queryErr error
				if initiallyFailing {
					queryErr = errors.New("database unavailable")
				}
				queries := 0
				started := make(chan metaentity.K8sClusterConfigEntity, 10)
				stopped := make(chan uint64, 10)
				manager := newInformerManager(func(ctx context.Context) ([]*metaentity.K8sClusterConfigEntity, error) {
					queries++
					_, hasDeadline := ctx.Deadline()
					if !hasDeadline {
						return nil, errors.New("missing query deadline")
					}
					return configs, queryErr
				}, func(ctx context.Context, config *metaentity.K8sClusterConfigEntity) error {
					started <- *config
					<-ctx.Done()
					stopped <- config.ID
					return nil
				})
				ctx, cancel := context.WithCancel(context.Background())
				defer func() { cancel(); synctest.Wait() }()
				done := startTestManager(ctx, manager)
				synctest.Wait()
				require.Equal(t, 1, queries)
				require.Empty(t, started)

				queryErr = nil
				config := managerConfig(1)
				configs = []*metaentity.K8sClusterConfigEntity{config}
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Len(t, started, 1)
				require.Equal(t, uint64(1), (<-started).ID)

				config.Description = "new description"
				config.ClusterAlias = "new alias"
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, started)
				require.Empty(t, stopped)

				config.Token = "rotated"
				config.APIServerURL = "https://changed"
				config.ID = 100
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, stopped)
				require.Empty(t, started)

				queryErr = errors.New("temporary database error")
				configs = nil
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, stopped)
				require.Empty(t, started)

				queryErr = nil
				config.Active = false
				configs = []*metaentity.K8sClusterConfigEntity{config}
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, stopped)
				require.Empty(t, started)

				configs = []*metaentity.K8sClusterConfigEntity{managerConfig(2)}
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, stopped)
				require.Len(t, started, 1)
				require.Equal(t, uint64(2), (<-started).ID)

				configs = nil
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, stopped)
				require.Empty(t, started)

				config.Active = true
				configs = []*metaentity.K8sClusterConfigEntity{config, managerConfig(2)}
				time.Sleep(configScanInterval)
				synctest.Wait()
				require.Empty(t, stopped)
				require.Empty(t, started)
				cancel()
				synctest.Wait()
				require.Len(t, stopped, 2)
				select {
				case <-done:
				default:
					t.Fatal("manager did not stop")
				}
			})
		})
	}
}

func TestInformerManagerShutdownWaitsForCleanup(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		allowExit := make(chan struct{})
		manager := newInformerManager(func(context.Context) ([]*metaentity.K8sClusterConfigEntity, error) {
			return []*metaentity.K8sClusterConfigEntity{managerConfig(1)}, nil
		}, func(ctx context.Context, _ *metaentity.K8sClusterConfigEntity) error {
			<-ctx.Done()
			<-allowExit
			return nil
		})
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		defer close(allowExit)
		done := startTestManager(ctx, manager)
		synctest.Wait()
		cancel()
		synctest.Wait()
		select {
		case <-done:
			t.Fatal("manager returned before worker cleanup")
		default:
		}
	})
}

func TestInformerManagerRetriesWithCappedBackoff(t *testing.T) {
	for _, runErr := range []error{errors.New("startup failed"), nil} {
		synctest.Test(t, func(t *testing.T) {
			attempts := 0
			manager := newInformerManager(nil, func(context.Context, *metaentity.K8sClusterConfigEntity) error {
				attempts++
				return runErr
			})
			manager.retryDelay = 5 * time.Second
			manager.retryMax = 20 * time.Second
			ctx, cancel := context.WithCancel(context.Background())
			defer func() { cancel(); synctest.Wait() }()
			go manager.supervise(ctx, managerConfig(1))
			synctest.Wait()
			require.Equal(t, 1, attempts)
			for index, delay := range []time.Duration{5, 10, 20, 20} {
				time.Sleep(delay*time.Second - time.Second)
				synctest.Wait()
				require.Equal(t, index+1, attempts)
				time.Sleep(time.Second)
				synctest.Wait()
				require.Equal(t, index+2, attempts)
			}
			cancel()
			synctest.Wait()
			time.Sleep(time.Minute)
			require.Equal(t, 5, attempts)
		})
	}
}

func TestInformerManagerQueryTimeoutKeepsRunningClusters(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		manager := newInformerManager(func(ctx context.Context) ([]*metaentity.K8sClusterConfigEntity, error) {
			<-ctx.Done()
			return nil, ctx.Err()
		}, nil)
		manager.running["cluster-1"] = struct{}{}
		started := time.Now()
		manager.startNewClusters(context.Background())
		require.Equal(t, configQueryTimeout, time.Since(started))
		require.Equal(t, map[string]struct{}{"cluster-1": {}}, manager.running)
	})
}

func TestInformerManagerCancelsPendingQuery(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		manager := newInformerManager(func(ctx context.Context) ([]*metaentity.K8sClusterConfigEntity, error) {
			<-ctx.Done()
			return nil, ctx.Err()
		}, nil)
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		done := startTestManager(ctx, manager)
		synctest.Wait()
		cancel()
		synctest.Wait()
		select {
		case <-done:
		default:
			t.Fatal("manager did not cancel pending configuration query")
		}
	})
}

func TestInformerManagerMoreThanOneHundredClusters(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		var configs []*metaentity.K8sClusterConfigEntity
		for id := uint64(1); id <= 125; id++ {
			configs = append(configs, managerConfig(id))
		}
		started := make(chan uint64, len(configs))
		manager := newInformerManager(func(context.Context) ([]*metaentity.K8sClusterConfigEntity, error) {
			return configs, nil
		}, func(ctx context.Context, config *metaentity.K8sClusterConfigEntity) error {
			started <- config.ID
			<-ctx.Done()
			return nil
		})
		ctx, cancel := context.WithCancel(context.Background())
		defer func() { cancel(); synctest.Wait() }()
		startTestManager(ctx, manager)
		synctest.Wait()
		require.Len(t, started, 125)
		time.Sleep(configScanInterval)
		synctest.Wait()
		require.Len(t, started, 125)
	})
}

func TestInformerManagerSkipsInvalidInactiveAndDuplicateNames(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		duplicate := managerConfig(3)
		duplicate.ClusterName = managerConfig(2).ClusterName
		inactive := managerConfig(4)
		inactive.Active = false
		started := make(chan uint64, 4)
		manager := newInformerManager(func(context.Context) ([]*metaentity.K8sClusterConfigEntity, error) {
			return []*metaentity.K8sClusterConfigEntity{nil, {}, inactive, managerConfig(2), duplicate}, nil
		}, func(ctx context.Context, config *metaentity.K8sClusterConfigEntity) error {
			started <- config.ID
			<-ctx.Done()
			return nil
		})
		ctx, cancel := context.WithCancel(context.Background())
		defer func() { cancel(); synctest.Wait() }()
		startTestManager(ctx, manager)
		synctest.Wait()
		require.Len(t, started, 1)
		require.Equal(t, uint64(2), <-started)
	})
}
