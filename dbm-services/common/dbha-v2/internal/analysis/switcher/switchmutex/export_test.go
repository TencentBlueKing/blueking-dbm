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

// This file holds test-only accessors. They live here instead of in mutex.go so
// that the production build carries no test scaffolding: tests observe the
// mutex by polling these accessors rather than through an injected hook.

// queueLenOf returns the number of waiters queued on key, or -1 when the
// registry has no entry for it.
func (r *Registry) queueLenOf(key string) int {
	r.mu.Lock()
	e := r.entries[key]
	r.mu.Unlock()

	if e == nil {
		return -1
	}
	return e.m.queueLen()
}

// mutexOf returns the SwitchMutex currently published for key, or nil when the
// registry has no entry for it. Tests use pointer identity to detect an entry
// that was dropped and recreated while somebody still needed it.
func (r *Registry) mutexOf(key string) *SwitchMutex {
	r.mu.Lock()
	defer r.mu.Unlock()

	e := r.entries[key]
	if e == nil {
		return nil
	}
	return e.m
}

// refsOf returns key's reference count, or -1 when there is no entry for it.
func (r *Registry) refsOf(key string) int {
	r.mu.Lock()
	defer r.mu.Unlock()

	e := r.entries[key]
	if e == nil {
		return -1
	}
	return e.refs
}

// queueLen returns the number of waiters currently queued.
func (m *SwitchMutex) queueLen() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.waiters.Len()
}

// queueSnapshot returns the queued waiters in arrival order.
func (m *SwitchMutex) queueSnapshot() []*lockWaiter {
	m.mu.Lock()
	defer m.mu.Unlock()

	snapshot := make([]*lockWaiter, 0, m.waiters.Len())
	for e := m.waiters.Front(); e != nil; e = e.Next() {
		snapshot = append(snapshot, e.Value.(*lockWaiter))
	}
	return snapshot
}

// isQueued reports whether the waiter is still in the queue.
func (m *SwitchMutex) isQueued(waiter *lockWaiter) bool {
	for _, queued := range m.queueSnapshot() {
		if queued == waiter {
			return true
		}
	}
	return false
}

// isHeld reports whether the lock currently has an owner.
func (m *SwitchMutex) isHeld() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.owner != nil
}

// staleReleaseCount returns how many release attempts were rejected because
// they did not come from the current owner.
func (m *SwitchMutex) staleReleaseCount() uint64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.staleReleases
}

// ownerToken returns the current owner's token, or nil when the lock is free.
// Tests use it to assert to whom the lock was handed over.
func (m *SwitchMutex) ownerToken() *lockWaiter {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.owner
}

// enqueueForTest queues a fresh waiter and returns its token. It mirrors what
// the waiting branch of TryLockContext does, letting tests build a precise
// queue state without racing goroutines. The lock must already be held.
func (m *SwitchMutex) enqueueForTest() *lockWaiter {
	waiter := &lockWaiter{ready: make(chan struct{})}
	m.mu.Lock()
	defer m.mu.Unlock()
	waiter.elem = m.waiters.PushBack(waiter)
	return waiter
}

// handoffForTest performs a handoff exactly as a release would, without going
// through a Releaser. Tests use it to reproduce the race where a waiter is
// granted the lock at the same moment it gives up.
func (m *SwitchMutex) handoffForTest() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.handoffLocked()
}

// isReady reports whether the waiter has been granted the lock.
func (w *lockWaiter) isReady() bool {
	select {
	case <-w.ready:
		return true
	default:
		return false
	}
}
