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
	"runtime"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// waitUntil polls cond until it holds, failing the test when it does not.
// Tests use polling instead of an injected hook so that production code carries
// no test scaffolding.
func waitUntil(t *testing.T, what string, cond func() bool) {
	t.Helper()

	deadline := time.Now().Add(5 * time.Second)
	for i := 0; !cond(); i++ {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		// Spin briefly first: a goroutine that is about to queue usually gets
		// there within a scheduling round, so this keeps the big ordering test
		// fast while still yielding to it.
		if i < 1000 {
			runtime.Gosched()
			continue
		}
		time.Sleep(200 * time.Microsecond)
	}
}

// waitQueueLen waits until exactly want waiters are queued.
func waitQueueLen(t *testing.T, m *SwitchMutex, want int) {
	t.Helper()
	waitUntil(t, "the waiter queue to settle", func() bool { return m.queueLen() == want })
}

// assertIdle checks the invariant that a fully drained mutex holds nothing and
// queues nobody, which is what proves no acquisition leaked the lock.
func assertIdle(t *testing.T, m *SwitchMutex) {
	t.Helper()
	waitUntil(t, "the mutex to become idle", func() bool { return !m.isHeld() && m.queueLen() == 0 })
}

func mustLock(t *testing.T, m *SwitchMutex) Releaser {
	t.Helper()

	releaser, ok := m.TryLock(5 * time.Second)
	if !ok {
		t.Fatal("failed to acquire a free lock")
	}
	return releaser
}

func TestTryLockServesWaitersInArrivalOrder(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	const waiters = 4
	served := make(chan int, waiters)
	var wg sync.WaitGroup

	for i := 0; i < waiters; i++ {
		wg.Add(1)
		go func(n int) {
			defer wg.Done()

			releaser, ok := m.TryLock(5 * time.Second)
			if !ok {
				t.Errorf("waiter %d failed to acquire the lock", n)
				return
			}
			served <- n
			releaser.Unlock()
		}(i)

		// Only start the next waiter once this one is queued, so the arrival
		// order is the loop order and the expected service order is exact.
		waitQueueLen(t, m, i+1)
	}

	holder.Unlock()
	wg.Wait()
	close(served)

	for want := 0; want < waiters; want++ {
		got, ok := <-served
		if !ok {
			t.Fatalf("only %d waiters were served", want)
		}
		if got != want {
			t.Fatalf("service position %d went to waiter %d", want, got)
		}
	}
	assertIdle(t, m)
}

func TestTryLockTimeoutDoesNotKeepTheLock(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	if releaser, ok := m.TryLock(30 * time.Millisecond); ok {
		releaser.Unlock()
		t.Fatal("a timed-out waiter acquired the lock")
	}

	// The failed waiter must leave no trace behind, and must not have disturbed
	// the current owner.
	if n := m.queueLen(); n != 0 {
		t.Fatalf("queue length after a timeout = %d, want 0", n)
	}
	if !m.isHeld() {
		t.Fatal("a timed-out waiter released the holder's lock")
	}

	// The lock is still usable: the next waiter gets it when the holder leaves.
	next := make(chan Releaser, 1)
	go func() {
		releaser, ok := m.TryLock(5 * time.Second)
		if !ok {
			next <- nil
			return
		}
		next <- releaser
	}()
	waitQueueLen(t, m, 1)

	holder.Unlock()
	releaser := <-next
	if releaser == nil {
		t.Fatal("the next waiter did not acquire the lock")
	}
	releaser.Unlock()
	assertIdle(t, m)
}

func TestTryLockWithoutWaiting(t *testing.T) {
	m := &SwitchMutex{}

	// A non-positive timeout still succeeds when the lock is free.
	holder, ok := m.TryLock(0)
	if !ok {
		t.Fatal("a free lock was not acquired with a zero timeout")
	}

	for _, timeout := range []time.Duration{0, -time.Second} {
		if releaser, ok := m.TryLock(timeout); ok {
			releaser.Unlock()
			t.Fatalf("a busy lock was acquired with timeout %s", timeout)
		}
		if n := m.queueLen(); n != 0 {
			t.Fatalf("a non-waiting attempt queued itself, queue length = %d", n)
		}
	}

	holder.Unlock()
	if releaser, ok := m.TryLock(0); !ok {
		t.Fatal("the lock was not free again after unlock")
	} else {
		releaser.Unlock()
	}
	assertIdle(t, m)
}

// TestUnlockIsIdempotent pins down the main reason releasing goes through a
// token: a releaser that is used twice must not hand the lock over again and
// take it away from whoever owns it by then.
func TestUnlockIsIdempotent(t *testing.T) {
	m := &SwitchMutex{}
	first := mustLock(t, m)

	acquired := make(chan Releaser, 1)
	go func() {
		releaser, ok := m.TryLock(5 * time.Second)
		if !ok {
			acquired <- nil
			return
		}
		acquired <- releaser
	}()
	waitQueueLen(t, m, 1)

	first.Unlock()
	second := <-acquired
	if second == nil {
		t.Fatal("the waiter did not acquire the lock")
	}
	ownerAfterHandoff := m.ownerToken()

	// Releasing the already-released token must be a no-op.
	first.Unlock()
	first.Unlock()

	if m.ownerToken() != ownerAfterHandoff {
		t.Fatal("a repeated unlock stole the lock from the current owner")
	}
	if n := m.staleReleaseCount(); n != 0 {
		t.Fatalf("stale release count = %d, want 0: repeats must be swallowed by the releaser", n)
	}

	second.Unlock()
	assertIdle(t, m)
}

// TestReleaseByNonOwnerIsIgnored covers the defence against a stale token being
// used to release a lock it does not own, which would let two callers run the
// same cluster's switch flow at once.
func TestReleaseByNonOwnerIsIgnored(t *testing.T) {
	m := &SwitchMutex{}
	owner := mustLock(t, m)
	ownerToken := m.ownerToken()

	foreign := m.newReleaser(&lockWaiter{ready: make(chan struct{})})
	foreign.Unlock()

	if m.ownerToken() != ownerToken {
		t.Fatal("a non-owner released the lock")
	}
	if n := m.staleReleaseCount(); n != 1 {
		t.Fatalf("stale release count = %d, want 1", n)
	}

	owner.Unlock()
	assertIdle(t, m)
}

// TestAbandonPassesOnALockGrantedAtTheSameMoment covers the trickiest path:
// a waiter is granted the lock at the very moment it gives up. The lock must
// move on to the next waiter instead of being leaked. The state is built
// directly so the race is reproduced deterministically rather than by luck.
func TestAbandonPassesOnALockGrantedAtTheSameMoment(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	givingUp := m.enqueueForTest()
	next := m.enqueueForTest()

	// The holder leaves and the lock lands on the first waiter...
	holder.Unlock()
	if !givingUp.isReady() {
		t.Fatal("the lock was not handed to the first waiter")
	}
	if m.ownerToken() != givingUp {
		t.Fatal("the first waiter did not become the owner")
	}

	// ...but that waiter had already stopped waiting.
	m.abandon(givingUp)

	if !next.isReady() {
		t.Fatal("the lock was not passed on to the next waiter")
	}
	if m.ownerToken() != next {
		t.Fatal("the next waiter did not become the owner")
	}
	if n := m.queueLen(); n != 0 {
		t.Fatalf("queue length = %d, want 0", n)
	}

	// Drain the last owner to confirm the mutex returns to a clean state.
	m.handoffForTest()
	assertIdle(t, m)
}

// TestAbandonOfTheOnlyWaiterFreesTheLock is the same race with an empty queue:
// the lock must become free rather than stay owned by a gone waiter.
func TestAbandonOfTheOnlyWaiterFreesTheLock(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	givingUp := m.enqueueForTest()
	holder.Unlock()
	if m.ownerToken() != givingUp {
		t.Fatal("the lock was not handed to the only waiter")
	}

	m.abandon(givingUp)
	assertIdle(t, m)
}

func TestTryLockContextStopsOnCancel(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)
	defer holder.Unlock()

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan bool, 1)
	go func() {
		releaser, ok := m.TryLockContext(ctx)
		if ok {
			releaser.Unlock()
		}
		done <- ok
	}()
	waitQueueLen(t, m, 1)

	cancel()
	select {
	case ok := <-done:
		if ok {
			t.Fatal("a cancelled waiter acquired the lock")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("cancelling the context did not stop the waiter")
	}

	waitQueueLen(t, m, 0)
	if !m.isHeld() {
		t.Fatal("a cancelled waiter released the holder's lock")
	}
}

func TestTryLockContextWithAlreadyCancelledContext(t *testing.T) {
	m := &SwitchMutex{}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	// Nothing to wait for, so a free lock is still acquired.
	holder, ok := m.TryLockContext(ctx)
	if !ok {
		t.Fatal("a free lock was not acquired with a cancelled context")
	}

	// A busy lock must fail immediately, without joining the queue.
	if releaser, ok := m.TryLockContext(ctx); ok {
		releaser.Unlock()
		t.Fatal("a busy lock was acquired with a cancelled context")
	}
	if n := m.queueLen(); n != 0 {
		t.Fatalf("a cancelled attempt queued itself, queue length = %d", n)
	}

	holder.Unlock()
	assertIdle(t, m)
}

// TestWaitersTimeOutWhileTheLockStaysHeld checks that a long-running holder
// makes waiters fail cleanly: they all report failure, none of them steals or
// loses the lock, and the queue drains.
func TestWaitersTimeOutWhileTheLockStaysHeld(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	const waiters = 8
	var timedOut atomic.Int32
	var wg sync.WaitGroup

	for i := 0; i < waiters; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()

			releaser, ok := m.TryLock(20 * time.Millisecond)
			if ok {
				releaser.Unlock()
				t.Error("a waiter acquired a lock that was never released")
				return
			}
			timedOut.Add(1)
		}()
	}
	wg.Wait()

	if n := timedOut.Load(); n != waiters {
		t.Fatalf("%d waiters timed out, want %d", n, waiters)
	}
	if n := m.queueLen(); n != 0 {
		t.Fatalf("queue length = %d, want 0 after every waiter timed out", n)
	}
	if !m.isHeld() {
		t.Fatal("the holder's lock was lost")
	}

	holder.Unlock()
	assertIdle(t, m)
}

// TestAbandonUnlinksFromAnyQueuePosition covers the intrusive queue: a waiter
// that gives up must be unlinked wherever it sits — front, middle or back —
// without disturbing the arrival order of the others.
func TestAbandonUnlinksFromAnyQueuePosition(t *testing.T) {
	for _, tc := range []struct {
		name  string
		drop  int
		order []int
	}{
		{name: "front", drop: 0, order: []int{1, 2, 3, 4}},
		{name: "middle", drop: 2, order: []int{0, 1, 3, 4}},
		{name: "back", drop: 4, order: []int{0, 1, 2, 3}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m := &SwitchMutex{}
			holder := mustLock(t, m)

			const queued = 5
			waiters := make([]*lockWaiter, queued)
			for i := range waiters {
				waiters[i] = m.enqueueForTest()
			}

			dropped := waiters[tc.drop]
			m.abandon(dropped)

			if n := m.queueLen(); n != queued-1 {
				t.Fatalf("queue length = %d, want %d", n, queued-1)
			}
			if m.isQueued(dropped) {
				t.Fatal("the abandoned waiter is still in the queue")
			}

			// The survivors must still be queued in their original order.
			snapshot := m.queueSnapshot()
			if len(snapshot) != len(tc.order) {
				t.Fatalf("snapshot has %d waiters, want %d", len(snapshot), len(tc.order))
			}
			for i, want := range tc.order {
				if snapshot[i] != waiters[want] {
					t.Fatalf("queue position %d holds waiter %d", i, want)
				}
			}

			// And they must be served in that same order.
			holder.Unlock()
			for i, want := range tc.order {
				if !waiters[want].isReady() {
					t.Fatalf("waiter %d was not served at position %d", want, i)
				}
				m.handoffForTest()
			}
			assertIdle(t, m)
		})
	}
}

// TestAbandonIsIdempotent makes sure a second abandon of the same waiter cannot
// corrupt the queue counters, which is what the explicit state guards against.
func TestAbandonIsIdempotent(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	first := m.enqueueForTest()
	second := m.enqueueForTest()

	m.abandon(first)
	m.abandon(first)
	m.abandon(first)

	if n := m.queueLen(); n != 1 {
		t.Fatalf("queue length = %d, want 1", n)
	}

	holder.Unlock()
	if !second.isReady() {
		t.Fatal("the remaining waiter was not served")
	}
	m.handoffForTest()
	assertIdle(t, m)
}

// TestQueueSurvivesManySimultaneousTimeouts is the burst this optimisation
// targets: a long-running holder makes a large batch of waiters time out at
// once. Every removal must be independent, leaving a consistent queue and an
// undisturbed owner.
func TestQueueSurvivesManySimultaneousTimeouts(t *testing.T) {
	m := &SwitchMutex{}
	holder := mustLock(t, m)

	const (
		doomed    = 200
		survivors = 3
	)

	// Waiters that will be served once the holder leaves.
	kept := make([]*lockWaiter, survivors)
	for i := range kept {
		kept[i] = m.enqueueForTest()
	}

	// Waiters that all give up while the lock stays held.
	var timedOut atomic.Int32
	var wg sync.WaitGroup
	for i := 0; i < doomed; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()

			releaser, ok := m.TryLock(30 * time.Millisecond)
			if ok {
				releaser.Unlock()
				t.Error("a waiter acquired a lock that was never released")
				return
			}
			timedOut.Add(1)
		}()
	}
	wg.Wait()

	if n := timedOut.Load(); n != doomed {
		t.Fatalf("%d waiters timed out, want %d", n, doomed)
	}
	if n := m.queueLen(); n != survivors {
		t.Fatalf("queue length = %d, want %d: only the timed-out waiters must be gone", n, survivors)
	}
	if !m.isHeld() {
		t.Fatal("the holder's lock was lost")
	}

	// The surviving waiters kept their arrival order.
	snapshot := m.queueSnapshot()
	for i := range kept {
		if snapshot[i] != kept[i] {
			t.Fatalf("queue position %d does not hold the expected survivor", i)
		}
	}

	holder.Unlock()
	for i := range kept {
		if !kept[i].isReady() {
			t.Fatalf("survivor %d was not served", i)
		}
		m.handoffForTest()
	}
	assertIdle(t, m)
}

// BenchmarkAbandonAllWaiters measures the cost of a full queue draining through
// timeouts, which is the pattern that used to be quadratic.
// Run with: go test -bench BenchmarkAbandonAllWaiters -benchtime 20x ./internal/analysis/switcher/switchmutex/
func BenchmarkAbandonAllWaiters(b *testing.B) {
	const queued = 20000

	for i := 0; i < b.N; i++ {
		m := &SwitchMutex{}
		releaser, ok := m.TryLock(time.Second)
		if !ok {
			b.Fatal("failed to acquire a free lock")
		}

		waiters := make([]*lockWaiter, queued)
		for j := range waiters {
			waiters[j] = m.enqueueForTest()
		}

		// Abandon from the front: the worst case for a slice-based queue, as
		// every removal had to shift the whole remaining queue.
		for _, waiter := range waiters {
			m.abandon(waiter)
		}
		releaser.Unlock()
	}
}

// TestConcurrentAcquireUpholdsMutualExclusion is the real concurrency test:
// no hook serialises the requesters, so goroutines genuinely race. It asserts
// the invariants rather than an order — at most one holder at any time, nobody
// times out, and the mutex ends up idle.
// Run with: go test -race -count=10 -run TestConcurrentAcquire ./internal/analysis/switcher/switchmutex/
func TestConcurrentAcquireUpholdsMutualExclusion(t *testing.T) {
	const (
		goroutines = 64
		rounds     = 50
	)

	m := &SwitchMutex{}
	var inCriticalSection atomic.Int32
	var acquisitions atomic.Int64
	var wg sync.WaitGroup

	for i := 0; i < goroutines; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()

			for r := 0; r < rounds; r++ {
				releaser, ok := m.TryLock(30 * time.Second)
				if !ok {
					t.Error("a requester timed out although every holder releases immediately")
					return
				}
				if n := inCriticalSection.Add(1); n != 1 {
					t.Errorf("%d goroutines were in the critical section at once", n)
				}
				acquisitions.Add(1)
				inCriticalSection.Add(-1)
				releaser.Unlock()
			}
		}()
	}
	wg.Wait()

	if got, want := acquisitions.Load(), int64(goroutines*rounds); got != want {
		t.Fatalf("the lock was acquired %d times, want %d", got, want)
	}
	assertIdle(t, m)
}

// TestTimeoutRacingWithHandoffNeverLosesTheLock hammers the handoff/timeout
// race with real goroutines and a real timer. Either outcome is acceptable, but
// the lock must never be leaked: a leak would wedge the cluster permanently.
func TestTimeoutRacingWithHandoffNeverLosesTheLock(t *testing.T) {
	const attempts = 300

	for i := 0; i < attempts; i++ {
		m := &SwitchMutex{}
		holder := mustLock(t, m)

		result := make(chan bool, 1)
		go func() {
			releaser, ok := m.TryLock(time.Millisecond)
			if ok {
				releaser.Unlock()
			}
			result <- ok
		}()

		// Release around the moment the waiter's timer fires.
		time.Sleep(time.Millisecond)
		holder.Unlock()

		<-result
		assertIdle(t, m)
	}
}

// TestSameClusterLockLoadCheckOrder is the load test for strict ordering:
// 1000 requesters queue up in number order and must be served in exactly that
// order, with nobody timing out.
// Run with: go test -v -count=1 -run TestSameClusterLockLoadCheckOrder ./internal/analysis/switcher/switchmutex/
func TestSameClusterLockLoadCheckOrder(t *testing.T) {
	const (
		requesters = 1000
		hold       = time.Millisecond
		wait       = 30 * time.Second
	)

	m := &SwitchMutex{}
	holder := mustLock(t, m)

	acquired := make([]int, 0, requesters)
	var resultMu sync.Mutex
	var timedOut atomic.Int32
	var wg sync.WaitGroup

	for i := 0; i < requesters; i++ {
		wg.Add(1)
		go func(n int) {
			defer wg.Done()

			releaser, ok := m.TryLock(wait)
			if !ok {
				timedOut.Add(1)
				return
			}

			resultMu.Lock()
			acquired = append(acquired, n)
			resultMu.Unlock()

			time.Sleep(hold)
			releaser.Unlock()
		}(i)

		// Queue the requesters one by one so their arrival order is known.
		waitQueueLen(t, m, i+1)
	}

	holder.Unlock()
	wg.Wait()

	if n := timedOut.Load(); n != 0 {
		t.Fatalf("timed out: %d", n)
	}
	if len(acquired) != requesters {
		t.Fatalf("acquired %d, want %d", len(acquired), requesters)
	}
	for i, n := range acquired {
		if n != i {
			t.Fatalf("acquire order at %d: got requester %d", i, n)
		}
	}
	assertIdle(t, m)
}
