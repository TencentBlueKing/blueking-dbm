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
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func mustAcquire(t *testing.T, r *Registry, key string) Releaser {
	t.Helper()

	releaser, ok := r.AcquireLockWithTimeout(key, 5*time.Second)
	if !ok {
		t.Fatalf("failed to acquire a free lock for key %q", key)
	}
	return releaser
}

// assertEmpty is the acceptance criterion of the whole registry: once the work
// is done, no entry may be left behind.
func assertEmpty(t *testing.T, r *Registry) {
	t.Helper()
	if n := r.Len(); n != 0 {
		t.Fatalf("registry holds %d entries, want 0", n)
	}
}

func TestRegistryDropsEntriesOnceUnused(t *testing.T) {
	r := NewRegistry()
	assertEmpty(t, r)

	releaser := mustAcquire(t, r, "cluster-a")
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries while locked, want 1", n)
	}

	releaser.Unlock()
	assertEmpty(t, r)
}

func TestRegistryKeepsOneEntryPerKey(t *testing.T) {
	r := NewRegistry()

	first := mustAcquire(t, r, "cluster-a")
	second := mustAcquire(t, r, "cluster-b")
	if n := r.Len(); n != 2 {
		t.Fatalf("registry holds %d entries for 2 keys, want 2", n)
	}

	first.Unlock()
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries after releasing one key, want 1", n)
	}

	second.Unlock()
	assertEmpty(t, r)
}

// TestRegistryReusesTheSameMutexForOneKey is the test that rules out the worst
// failure mode of per-key reference counting: if a concurrent acquirer were
// handed a second mutex for a key that is already locked, both callers would
// run the same cluster's switch flow at once.
func TestRegistryReusesTheSameMutexForOneKey(t *testing.T) {
	r := NewRegistry()
	holder := mustAcquire(t, r, "cluster-a")

	// A second acquirer for the same key must block rather than succeed.
	acquired := make(chan Releaser, 1)
	go func() {
		releaser, ok := r.AcquireLockWithTimeout("cluster-a", 5*time.Second)
		if !ok {
			acquired <- nil
			return
		}
		acquired <- releaser
	}()

	select {
	case releaser := <-acquired:
		if releaser != nil {
			releaser.Unlock()
		}
		t.Fatal("a second caller acquired a key that was already locked")
	case <-time.After(100 * time.Millisecond):
		// Still blocked, as it must be.
	}

	// Both callers share one entry, and the waiter keeps it alive.
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries for one contended key, want 1", n)
	}

	holder.Unlock()
	next := <-acquired
	if next == nil {
		t.Fatal("the waiter did not acquire the lock after it was released")
	}
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries while the waiter owns the lock, want 1", n)
	}

	next.Unlock()
	assertEmpty(t, r)
}

// TestRegistryKeepsEntryAliveForWaiters pins down why refs counts waiters too:
// releasing the holder must not evict an entry that queued callers still need.
func TestRegistryKeepsEntryAliveForWaiters(t *testing.T) {
	r := NewRegistry()
	holder := mustAcquire(t, r, "cluster-a")

	const waiters = 4
	served := make(chan int, waiters)
	var wg sync.WaitGroup
	for i := 0; i < waiters; i++ {
		wg.Add(1)
		go func(n int) {
			defer wg.Done()

			releaser, ok := r.AcquireLockWithTimeout("cluster-a", 10*time.Second)
			if !ok {
				t.Errorf("waiter %d failed to acquire the lock", n)
				return
			}
			served <- n
			releaser.Unlock()
		}(i)
	}

	// Let every waiter queue up before the holder leaves.
	waitUntil(t, "all waiters to queue up", func() bool {
		return r.queueLenOf("cluster-a") == waiters
	})
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries, want 1", n)
	}
	// The holder plus every waiter hold a reference.
	if n := r.refsOf("cluster-a"); n != waiters+1 {
		t.Fatalf("entry has %d references, want %d", n, waiters+1)
	}

	holder.Unlock()
	wg.Wait()

	if n := len(served); n != waiters {
		t.Fatalf("%d waiters were served, want %d", n, waiters)
	}
	assertEmpty(t, r)
}

// TestRegistryEntryIdentityIsStableWhileInUse is the direct check of the
// invariant the whole design rests on: an entry must never be dropped and
// recreated while somebody holds or awaits that key. If it were, the newcomer
// would get a second mutex and run concurrently with the existing holder.
// Pointer identity is asserted at each step of a full handoff.
func TestRegistryEntryIdentityIsStableWhileInUse(t *testing.T) {
	r := NewRegistry()

	holder := mustAcquire(t, r, "cluster-a")
	original := r.mutexOf("cluster-a")
	if original == nil {
		t.Fatal("no entry was published for a locked key")
	}

	// A waiter queues on the very same mutex.
	acquired := make(chan Releaser, 1)
	go func() {
		releaser, ok := r.AcquireLockWithTimeout("cluster-a", 10*time.Second)
		if !ok {
			acquired <- nil
			return
		}
		acquired <- releaser
	}()
	waitUntil(t, "the waiter to queue up", func() bool {
		return r.queueLenOf("cluster-a") == 1
	})

	if got := r.mutexOf("cluster-a"); got != original {
		t.Fatal("the entry was replaced while a waiter was queued")
	}

	// Releasing the holder hands the lock over; the entry must survive, because
	// the waiter's own reference keeps it alive.
	holder.Unlock()
	next := <-acquired
	if next == nil {
		t.Fatal("the waiter did not acquire the lock")
	}
	if got := r.mutexOf("cluster-a"); got != original {
		t.Fatal("the entry was replaced during the handoff")
	}

	next.Unlock()
	assertEmpty(t, r)
}

func TestRegistryDropsEntriesWhenAcquisitionFails(t *testing.T) {
	t.Run("timeout", func(t *testing.T) {
		r := NewRegistry()
		holder := mustAcquire(t, r, "cluster-a")

		const attempts = 50
		var wg sync.WaitGroup
		for i := 0; i < attempts; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()

				if releaser, ok := r.AcquireLockWithTimeout("cluster-a", 20*time.Millisecond); ok {
					releaser.Unlock()
					t.Error("a waiter acquired a lock that was never released")
				}
			}()
		}
		wg.Wait()

		// Only the holder's reference is left.
		if n := r.Len(); n != 1 {
			t.Fatalf("registry holds %d entries after %d timeouts, want 1", n, attempts)
		}

		holder.Unlock()
		assertEmpty(t, r)
	})

	t.Run("cancel", func(t *testing.T) {
		r := NewRegistry()
		holder := mustAcquire(t, r, "cluster-a")

		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan struct{})
		go func() {
			defer close(done)
			if releaser, ok := r.AcquireLock(ctx, "cluster-a"); ok {
				releaser.Unlock()
				t.Error("a cancelled caller acquired the lock")
			}
		}()

		waitUntil(t, "the waiter to queue up", func() bool {
			return r.queueLenOf("cluster-a") == 1
		})
		cancel()
		<-done

		if n := r.Len(); n != 1 {
			t.Fatalf("registry holds %d entries after a cancel, want 1", n)
		}

		holder.Unlock()
		assertEmpty(t, r)
	})

	t.Run("no wait on a busy key", func(t *testing.T) {
		r := NewRegistry()
		holder := mustAcquire(t, r, "cluster-a")

		if releaser, ok := r.AcquireLockWithTimeout("cluster-a", 0); ok {
			releaser.Unlock()
			t.Fatal("a busy key was acquired without waiting")
		}
		if n := r.Len(); n != 1 {
			t.Fatalf("registry holds %d entries, want 1", n)
		}

		holder.Unlock()
		assertEmpty(t, r)
	})
}

func TestRegistryUnlockIsIdempotent(t *testing.T) {
	r := NewRegistry()

	releaser := mustAcquire(t, r, "cluster-a")
	releaser.Unlock()
	releaser.Unlock()
	releaser.Unlock()
	assertEmpty(t, r)

	// The key is still usable, and the stale releases did not corrupt anything.
	again := mustAcquire(t, r, "cluster-a")
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries, want 1", n)
	}
	again.Unlock()
	assertEmpty(t, r)
}

// TestRegistryUnrefChecksEntryIdentity covers the guard against a surplus unref
// evicting a newer entry that another caller just created for the same key.
func TestRegistryUnrefChecksEntryIdentity(t *testing.T) {
	r := NewRegistry()

	stale := r.ref("cluster-a")
	r.unref("cluster-a", stale) // entry is now gone
	assertEmpty(t, r)

	current := mustAcquire(t, r, "cluster-a")
	if n := r.Len(); n != 1 {
		t.Fatalf("registry holds %d entries, want 1", n)
	}

	// A surplus unref of the stale entry must leave the live one alone.
	r.unref("cluster-a", stale)
	if n := r.Len(); n != 1 {
		t.Fatalf("a stale unref evicted the live entry, registry holds %d entries", n)
	}

	current.Unlock()
	assertEmpty(t, r)
}

// TestRegistryConcurrentAcquireIsBoundedAndExclusive is the acceptance test:
// many goroutines race over a small key space, and afterwards the registry must
// be empty. Throughout, each key must have at most one holder — that is what
// proves entries are never duplicated while being recycled.
// Run with: go test -race -count=5 -run TestRegistryConcurrentAcquire ./internal/analysis/switcher/switchmutex/
func TestRegistryConcurrentAcquireIsBoundedAndExclusive(t *testing.T) {
	const (
		keys       = 8
		goroutines = 48
		rounds     = 40
	)

	r := NewRegistry()
	inCriticalSection := make([]atomic.Int32, keys)
	var wg sync.WaitGroup

	for i := 0; i < goroutines; i++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()

			for round := 0; round < rounds; round++ {
				n := (id + round) % keys
				key := fmt.Sprintf("cluster-%d", n)

				releaser, ok := r.AcquireLockWithTimeout(key, 30*time.Second)
				if !ok {
					t.Errorf("goroutine %d timed out on %s", id, key)
					return
				}
				if live := inCriticalSection[n].Add(1); live != 1 {
					t.Errorf("%d goroutines held %s at once", live, key)
				}
				inCriticalSection[n].Add(-1)
				releaser.Unlock()
			}
		}(i)
	}
	wg.Wait()

	// The bound this whole change is about: nothing accumulates.
	assertEmpty(t, r)
}

// TestRegistryMixedOutcomesLeaveNothingBehind mixes successes, timeouts and
// cancellations over one key, which is the realistic shape of a switch storm.
func TestRegistryMixedOutcomesLeaveNothingBehind(t *testing.T) {
	const goroutines = 60

	r := NewRegistry()
	var wg sync.WaitGroup

	for i := 0; i < goroutines; i++ {
		wg.Add(1)
		go func(n int) {
			defer wg.Done()

			switch n % 3 {
			case 0:
				if releaser, ok := r.AcquireLockWithTimeout("cluster-a", 30*time.Second); ok {
					releaser.Unlock()
				}
			case 1:
				if releaser, ok := r.AcquireLockWithTimeout("cluster-a", time.Millisecond); ok {
					releaser.Unlock()
				}
			default:
				ctx, cancel := context.WithTimeout(context.Background(), time.Millisecond)
				defer cancel()
				if releaser, ok := r.AcquireLock(ctx, "cluster-a"); ok {
					releaser.Unlock()
				}
			}
		}(i)
	}
	wg.Wait()

	assertEmpty(t, r)
}

func TestPackageLevelHelpersShareOneRegistry(t *testing.T) {
	const key = "switchmutex-package-level-key"

	before := Len()
	releaser, ok := AcquireLockWithTimeout(key, 5*time.Second)
	if !ok {
		t.Fatal("failed to acquire a free key through the package-level helper")
	}
	if n := Len(); n != before+1 {
		t.Fatalf("the default registry holds %d entries, want %d", n, before+1)
	}

	// The same key must be busy for the context-based helper too.
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if other, ok := AcquireLock(ctx, key); ok {
		other.Unlock()
		t.Fatal("the package-level helpers did not share one registry")
	}

	releaser.Unlock()
	if n := Len(); n != before {
		t.Fatalf("the default registry holds %d entries, want %d", n, before)
	}
}
