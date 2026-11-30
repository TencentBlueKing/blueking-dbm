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

package switchmutex

import (
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestTryLockServesWaitersInArrivalOrder(t *testing.T) {
	m := &SwitchMutex{}
	if !m.TryLock(time.Second) {
		t.Fatal("holder lock failed")
	}

	entered := make(chan struct{}, 2)
	served := make(chan string, 2)
	var wg sync.WaitGroup
	startWait := func(id string) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			entered <- struct{}{}
			if !m.TryLock(time.Second) {
				t.Errorf("%s failed to acquire the lock", id)
				return
			}
			served <- id
			m.Unlock()
		}()
		<-entered
		// Give the goroutine time to join the queue before the next waiter starts.
		time.Sleep(20 * time.Millisecond)
	}
	startWait("first")
	startWait("second")

	m.Unlock()
	wg.Wait()
	if got := <-served; got != "first" {
		t.Fatalf("first served = %s", got)
	}
	if got := <-served; got != "second" {
		t.Fatalf("second served = %s", got)
	}
}

func TestTryLockTimeoutDoesNotKeepTheLock(t *testing.T) {
	m := &SwitchMutex{}
	if !m.TryLock(time.Second) {
		t.Fatal("holder lock failed")
	}

	done := make(chan bool, 1)
	go func() {
		done <- m.TryLock(30 * time.Millisecond)
	}()
	if ok := <-done; ok {
		t.Fatal("timed-out waiter acquired the lock")
	}

	next := make(chan bool, 1)
	go func() {
		next <- m.TryLock(time.Second)
	}()
	time.Sleep(20 * time.Millisecond)
	m.Unlock()
	if ok := <-next; !ok {
		t.Fatal("next waiter did not acquire the lock")
	}
	m.Unlock()
}

func TestTryLockNoWaitWhenBusy(t *testing.T) {
	m := &SwitchMutex{}
	if !m.TryLock(0) {
		t.Fatal("holder lock failed")
	}
	if m.TryLock(0) {
		t.Fatal("busy lock was acquired without waiting")
	}
	m.Unlock()
}

// TestSameClusterLockLoad runs 1000 requesters against one lock, in number order.
// Each holder keeps the lock for 100ms. The wait limit is 30s, so later numbers time out.
// Run with: go test -v -count=1 -run TestSameClusterLockLoad ./internal/analysis/switcher/switchmutex/
func TestSameClusterLockLoad(t *testing.T) {
	const (
		requesters = 10
		hold       = 1000 * time.Millisecond
		wait       = 10 * time.Second
	)

	m := &SwitchMutex{}
	entered := make(chan struct{})
	type attempt struct {
		queued bool
	}
	var current atomic.Pointer[attempt]
	waiterQueuedHook = func() {
		if a := current.Load(); a != nil {
			a.queued = true
		}
		entered <- struct{}{}
	}
	defer func() { waiterQueuedHook = nil }()

	var wg sync.WaitGroup

	for i := 0; i < requesters; i++ {
		a := &attempt{}
		current.Store(a)
		wg.Add(1)
		go func(n int, a *attempt) {
			defer wg.Done()
			fmt.Printf("request lock, instance: %04d\n", n)
			ok := m.TryLock(wait)
			if !a.queued {
				entered <- struct{}{}
			}
			if ok {
				fmt.Printf("acquired lock, instance: %04d\n", n)
				time.Sleep(hold)
				m.Unlock()
				return
			}
			fmt.Printf("timeout waiting for lock, instance: %04d\n", n)
		}(i, a)

		<-entered
	}

	wg.Wait()
}

// TestSameClusterLockLoadCheckOrder is the checked load test. Hold time is short so the
// run finishes quickly. Acquisition order must be exactly the request order, and nobody times out.
func TestSameClusterLockLoadCheckOrder(t *testing.T) {
	const (
		requesters = 1000
		hold       = time.Millisecond
		wait       = 30 * time.Second
	)

	m := &SwitchMutex{}
	entered := make(chan struct{})
	type attempt struct {
		queued bool
	}
	var current atomic.Pointer[attempt]
	waiterQueuedHook = func() {
		if a := current.Load(); a != nil {
			a.queued = true
		}
		entered <- struct{}{}
	}
	defer func() { waiterQueuedHook = nil }()

	acquired := make([]int, 0, requesters)
	var resultMu sync.Mutex
	var timedOut atomic.Int32
	var wg sync.WaitGroup

	for i := 0; i < requesters; i++ {
		a := &attempt{}
		current.Store(a)
		wg.Add(1)
		go func(n int, a *attempt) {
			defer wg.Done()
			ok := m.TryLock(wait)
			if !a.queued {
				entered <- struct{}{}
			}
			if !ok {
				timedOut.Add(1)
				return
			}
			resultMu.Lock()
			acquired = append(acquired, n)
			resultMu.Unlock()
			time.Sleep(hold)
			m.Unlock()
		}(i, a)

		<-entered
	}

	wg.Wait()

	if n := timedOut.Load(); n != 0 {
		t.Fatalf("timed out: %d", n)
	}
	if len(acquired) != requesters {
		t.Fatalf("acquired %d, want %d", len(acquired), requesters)
	}
	for i, n := range acquired {
		if n != i {
			t.Fatalf("acquire order at %d: got instance %d", i, n)
		}
	}
}
