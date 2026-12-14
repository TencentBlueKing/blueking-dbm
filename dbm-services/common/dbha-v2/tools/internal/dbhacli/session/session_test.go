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

package session

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/config"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

func storageConfig() *config.Config {
	return &config.Config{Storage: config.StorageConfig{Endpoint: "127.0.0.1:3306", User: "u", Timeout: time.Second}}
}

func TestStoreOpenedOnceConcurrently(t *testing.T) {
	t.Parallel()

	var opened, closed atomic.Int32
	sess := New(storageConfig())
	sess.SetStoreOpener(func(context.Context, config.StorageConfig) (*storage.Store, error) {
		opened.Add(1)
		return storage.NewWithDB(nil, time.Second, func() { closed.Add(1) }), nil
	})

	var wg sync.WaitGroup
	for range 16 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := sess.Store(context.Background()); err != nil {
				t.Errorf("Store failed: %v", err)
			}
		}()
	}
	wg.Wait()

	if opened.Load() != 1 {
		t.Fatalf("store opened %d times, want 1", opened.Load())
	}

	sess.Close()
	sess.Close()

	if closed.Load() != 1 {
		t.Fatalf("store closed %d times, want 1", closed.Load())
	}
}

func TestStoreOpenErrorIsRetried(t *testing.T) {
	t.Parallel()

	calls := 0
	sess := New(storageConfig())
	sess.SetStoreOpener(func(context.Context, config.StorageConfig) (*storage.Store, error) {
		calls++
		if calls == 1 {
			return nil, errors.New("down")
		}
		return storage.NewWithDB(nil, time.Second, nil), nil
	})

	if _, err := sess.Store(context.Background()); err == nil {
		t.Fatal("first open must fail")
	}

	if _, err := sess.Store(context.Background()); err != nil || calls != 2 {
		t.Fatalf("second open err: %v, calls: %d", err, calls)
	}
}

func TestBackendsAreValidatedSeparately(t *testing.T) {
	t.Parallel()

	sess := New(storageConfig())
	sess.SetStoreOpener(func(context.Context, config.StorageConfig) (*storage.Store, error) {
		return storage.NewWithDB(nil, time.Second, nil), nil
	})

	if _, err := sess.Admin(); err == nil {
		t.Fatal("Admin must fail without admin.endpoint")
	}

	if _, err := sess.Store(context.Background()); err != nil {
		t.Fatalf("Store must not require admin config: %v", err)
	}

	adminOnly := New(&config.Config{Admin: config.AdminConfig{Endpoint: "127.0.0.1:50060"}})
	if _, err := adminOnly.Admin(); err != nil {
		t.Fatalf("Admin failed: %v", err)
	}

	if _, err := adminOnly.Store(context.Background()); err == nil {
		t.Fatal("Store must fail without storage config")
	}
}

func TestLastPageIsCopied(t *testing.T) {
	t.Parallel()

	sess := New(storageConfig())
	if sess.GetLastPage() != nil {
		t.Fatal("no page recorded yet")
	}

	sess.SetLastPage(LastPage{Args: []string{"switch-log"}, NextCursor: "c", HasMore: true})

	p := sess.GetLastPage()
	p.NextCursor = "changed"

	if sess.GetLastPage().NextCursor != "c" {
		t.Fatal("GetLastPage must return a copy")
	}
}
