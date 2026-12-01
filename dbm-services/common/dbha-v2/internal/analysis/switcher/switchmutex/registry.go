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
	"context"
	"sync"
	"time"
)

// Registry hands out one SwitchMutex per key and keeps an entry only while
// somebody holds or awaits that key's lock, so the live count is bounded by the
// switch flows running at the same time instead of growing once per cluster
// ever switched.
//
// Dropping an entry someone still references would hand out two mutexes for one
// key and silently break mutual exclusion. Reference counting and the map
// lookup therefore share one critical section — which a bare sync.Map cannot
// provide.
//
// The zero value is not usable; use NewRegistry.
type Registry struct {
	mu      sync.Mutex
	entries map[string]*entry
}

// entry is one key's mutex and its reference count: the current holder plus
// every caller queued for the lock.
type entry struct {
	m    *SwitchMutex
	refs int
}

// NewRegistry creates an empty registry.
func NewRegistry() *Registry {
	return &Registry{entries: make(map[string]*entry)}
}

var defaultRegistry = NewRegistry()

// AcquireLock locks key through the default registry.
func AcquireLock(ctx context.Context, key string) (Releaser, bool) {
	return defaultRegistry.AcquireLock(ctx, key)
}

// AcquireLockWithTimeout locks key through the default registry.
func AcquireLockWithTimeout(key string, timeout time.Duration) (Releaser, bool) {
	return defaultRegistry.AcquireLockWithTimeout(key, timeout)
}

// Len returns the number of live entries in the default registry.
func Len() int { return defaultRegistry.Len() }

// AcquireLock locks key, giving up as soon as ctx is done. On failure it
// returns nil and the caller holds nothing. Waiters on one key are served in
// arrival order, as described on SwitchMutex.
func (r *Registry) AcquireLock(ctx context.Context, key string) (Releaser, bool) {
	e := r.ref(key)

	// Outside r.mu: this waits for as long as the caller's timeout, and must
	// not block other keys.
	inner, acquired := e.m.TryLockContext(ctx)
	if !acquired {
		r.unref(key, e)
		return nil, false
	}
	return &entryReleaser{registry: r, key: key, entry: e, inner: inner}, true
}

// AcquireLockWithTimeout locks key, waiting at most timeout for its turn.
// A non-positive timeout does not wait, but still succeeds on a free lock.
func (r *Registry) AcquireLockWithTimeout(key string, timeout time.Duration) (Releaser, bool) {
	e := r.ref(key)

	inner, acquired := e.m.TryLock(timeout)
	if !acquired {
		r.unref(key, e)
		return nil, false
	}
	return &entryReleaser{registry: r, key: key, entry: e, inner: inner}, true
}

// Len returns the number of live entries.
func (r *Registry) Len() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return len(r.entries)
}

// ref returns key's entry, creating it if needed, with its reference count
// already incremented. Incrementing under r.mu is what keeps the entry alive:
// from here on, no concurrent unref can drop it.
func (r *Registry) ref(key string) *entry {
	r.mu.Lock()
	defer r.mu.Unlock()

	e := r.entries[key]
	if e == nil {
		e = &entry{m: &SwitchMutex{key: key}}
		r.entries[key] = e
	}
	e.refs++
	return e
}

// unref drops one reference and removes the entry once it is unused. The
// identity check stops a surplus unref from evicting a newer entry that another
// goroutine meanwhile created for the same key.
func (r *Registry) unref(key string, e *entry) {
	r.mu.Lock()
	defer r.mu.Unlock()

	e.refs--
	if e.refs <= 0 && r.entries[key] == e {
		delete(r.entries, key)
	}
}

type entryReleaser struct {
	once     sync.Once
	registry *Registry
	key      string
	entry    *entry
	inner    Releaser
}

// Unlock releases the lock, then drops this caller's entry reference.
//
// The handoff is safe because refs counts waiters: the entry cannot reach zero
// while anyone is queued, so the lock always lands on a waiter whose entry is
// still the one published in the map.
func (x *entryReleaser) Unlock() {
	x.once.Do(func() {
		x.inner.Unlock()
		x.registry.unref(x.key, x.entry)
	})
}
