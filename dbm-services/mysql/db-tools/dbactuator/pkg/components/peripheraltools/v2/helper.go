package peripheraltools

import (
	"dbm-services/common/go-pubpkg/logger"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/gofrs/flock"
)

func acquireLock(name string, waitTime time.Duration, retryInterval time.Duration) (l *flock.Flock, err error) {
	filePath := filepath.Join("/tmp", name+".lock")

	lock := flock.New(filePath, flock.SetPermissions(0o666))
	defer func() {
		if err != nil {
			_ = lock.Unlock()
		}
	}()

	_ = os.Chmod(filePath, 0o666)

	deadline := time.Now().Add(waitTime)
	for time.Now().Before(deadline) {
		locked, err := lock.TryLock()
		if err != nil {
			logger.Error(err.Error())
			return nil, fmt.Errorf("try lock %s failed: %w", name, err)
		}
		if locked {
			return lock, nil
		}

		logger.Info("another %s is running", name)
		time.Sleep(retryInterval)
	}
	return nil, fmt.Errorf("try lock %s failed: timeout after %s", filePath, waitTime)
}
