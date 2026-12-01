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

// lockWaiter is one acquisition attempt. The pointer itself is the ownership
// token: only the Releaser bound to it can release the lock it was granted.
type lockWaiter struct {
	// ready is closed, under m.mu, when the lock is handed over to this waiter.
	ready chan struct{}
	elem  *list.Element
}

// SwitchMutex is an in-memory mutex whose waiters acquire it in arrival order.
// The zero value is ready to use.
//
// Invariants, all protected by mu:
//
//   - owner == nil implies an empty queue: waiters are only ever queued while
//     the lock is held, and handoffLocked clears owner only when the queue is
//     already empty. So the fast path cannot jump ahead of a queued waiter,
//     which is what makes the order strict (no barging).
//
//   - A waiter leaves the queue at the moment it is granted the lock, so it is
//     never both queued and owner. abandon relies on this.
//
//   - The lock passes straight from the owner to the first waiter, never going
//     free while the queue is non-empty. Nobody starves, at the cost of the
//     lock idling until the woken goroutine is scheduled. A switch request must
//     not starve behind newer ones, which here outweighs raw throughput.
//
// A failed acquisition never leaves the caller holding the lock.
//
// SwitchMutex is NOT reentrant: locking a key already held by the caller blocks
// until that caller's own timeout expires.
type SwitchMutex struct {
	mu      sync.Mutex
	key     string
	owner   *lockWaiter
	waiters list.List

	// staleReleases counts releases attempted by a non-owner. Any non-zero
	// value means the calling code is buggy.
	staleReleases uint64
}

// Releaser releases a lock acquired from a SwitchMutex.
type Releaser interface {
	// Unlock releases the lock and hands it to the earliest remaining waiter.
	// It is idempotent and safe to call from any goroutine.
	Unlock()
}

type releaser struct {
	once   sync.Once
	mutex  *SwitchMutex
	waiter *lockWaiter
}

func (r *releaser) Unlock() {
	r.once.Do(func() { r.mutex.release(r.waiter) })
}

// TryLock acquires the mutex, waiting at most timeout for its turn.
// A non-positive timeout does not wait, but still succeeds on a free lock.
// On failure it returns nil and the caller holds nothing.
func (m *SwitchMutex) TryLock(timeout time.Duration) (Releaser, bool) {
	if timeout <= 0 {
		return m.tryLockNoWait()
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
		return m.newReleaser(waiter), true
	case <-ctx.Done():
		m.abandon(waiter)
		return nil, false
	}
}

func (m *SwitchMutex) tryLockNoWait() (Releaser, bool) {
	waiter := &lockWaiter{ready: make(chan struct{})}

	m.mu.Lock()
	defer m.mu.Unlock()
	if m.owner != nil {
		return nil, false
	}
	m.owner = waiter
	return m.newReleaser(waiter), true
}

func (m *SwitchMutex) newReleaser(waiter *lockWaiter) Releaser {
	return &releaser{mutex: m, waiter: waiter}
}

// release is the owner-checked unlock behind Releaser.Unlock. Handing the lock
// over for a stale token would take it from the goroutine that legitimately
// holds it, letting two callers switch the same cluster at once, so such an
// attempt is reported and ignored.
func (m *SwitchMutex) release(waiter *lockWaiter) {
	m.mu.Lock()
	if m.owner != waiter {
		m.staleReleases++
		m.mu.Unlock()
		// Logged outside m.mu: no I/O under the hot lock.
		logger.Error("switchmutex: ignored a release from a non-owner, key: %q", m.key)
		return
	}
	m.handoffLocked()
	m.mu.Unlock()
}

// abandon handles a waiter that gave up. Owner and queued being mutually
// exclusive, one comparison separates the two cases: either the handoff won the
// race and the lock must be passed on rather than lost, or the waiter is still
// queued and is simply removed. Removing an element twice is a no-op, so this
// is safe to call repeatedly.
func (m *SwitchMutex) abandon(waiter *lockWaiter) {
	m.mu.Lock()
	defer m.mu.Unlock()

	if m.owner == waiter {
		m.handoffLocked()
		return
	}
	if waiter.elem != nil {
		m.waiters.Remove(waiter.elem)
	}
}

// handoffLocked passes the lock to the earliest waiter, or frees it when the
// queue is empty. m.mu must be held.
func (m *SwitchMutex) handoffLocked() {
	front := m.waiters.Front()
	if front == nil {
		m.owner = nil
		return
	}

	m.waiters.Remove(front)
	next := front.Value.(*lockWaiter)
	m.owner = next
	close(next.ready)
}
