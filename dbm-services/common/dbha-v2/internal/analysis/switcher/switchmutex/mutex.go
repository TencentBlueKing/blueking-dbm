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
	"container/list"
	"context"
	"sync"
	"time"

	"dbm-services/common/dbha-v2/pkg/logger"
)

type lockWaiter struct {
	ready chan struct{}
}

// SwitchMutex is an in-memory mutex. Waiters acquire it in arrival order.
type SwitchMutex struct {
	mu      sync.Mutex
	held    bool
	owner   *lockWaiter
	waiters []*lockWaiter
}

var mutexes sync.Map

// waiterQueuedHook, when set, runs after a waiter joins the queue and before it blocks.
// The mutex is not held. Tests use it to release the next requester only after this one is queued.
var waiterQueuedHook func()

// Get returns a mutex by key, creating it if needed.
func Get(key string) *SwitchMutex {
	mutex, _ := mutexes.LoadOrStore(key, &SwitchMutex{})
	return mutex.(*SwitchMutex)
}

// TryLock acquires the mutex within timeout. Waiters are served FIFO.
// A non-positive timeout does not wait. A timed-out waiter leaves the queue.
// If the lock was granted at the same moment, it is passed to the next waiter
// and TryLock still returns false.
func (m *SwitchMutex) TryLock(timeout time.Duration) bool {
	waiter := &lockWaiter{ready: make(chan struct{})}

	m.mu.Lock()
	if !m.held && len(m.waiters) == 0 {
		m.held = true
		m.owner = waiter
		m.mu.Unlock()
		return true
	}
	if timeout <= 0 {
		m.mu.Unlock()
		return false
	}
	m.waiters = append(m.waiters, waiter)
	m.mu.Unlock()
	if waiterQueuedHook != nil {
		waiterQueuedHook()
	}

	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	return m.TryLockContext(ctx)
}

// TryLockContext acquires the mutex, giving up as soon as ctx is done. Prefer
// it wherever a context is available, so a cancelled flow stops waiting at once
// instead of holding its place in the queue until the timeout expires.
func (m *SwitchMutex) TryLockContext(ctx context.Context) (Releaser, bool) {
	waiter := &lockWaiter{ready: make(chan struct{})}

	m.mu.Lock()
	if m.owner == nil {
		m.owner = waiter
		m.mu.Unlock()
		return m.newReleaser(waiter), true
	}
	// Busy, and the caller is already done waiting: queueing it here would only
	// mean abandoning it on the next line.
	if ctx.Err() != nil {
		m.mu.Unlock()
		return nil, false
	}
	waiter.elem = m.waiters.PushBack(waiter)
	m.mu.Unlock()

	select {
	case <-waiter.ready:
		return true
	case <-timer.C:
		m.abandon(waiter)
		return false
	}
}

// abandon removes a timed-out waiter. If the lock was handed to it in the same
// moment, the lock is passed to the next waiter.
func (m *SwitchMutex) abandon(waiter *lockWaiter) {
	m.mu.Lock()
	defer m.mu.Unlock()

	for i, cur := range m.waiters {
		if cur != waiter {
			continue
		}
		m.waiters = append(m.waiters[:i], m.waiters[i+1:]...)
		return
	}
	if m.owner == waiter {
		m.handoffLocked()
	}
}

// Unlock releases the mutex and wakes the earliest remaining waiter.
func (m *SwitchMutex) Unlock() {
	m.mu.Lock()
	defer m.mu.Unlock()
	if !m.held {
		return
	}
	m.handoffLocked()
}

func (m *SwitchMutex) handoffLocked() {
	if len(m.waiters) == 0 {
		m.held = false
		m.owner = nil
		return
	}
	next := m.waiters[0]
	m.waiters = m.waiters[1:]
	m.held = true
	m.owner = next
	close(next.ready)
}
