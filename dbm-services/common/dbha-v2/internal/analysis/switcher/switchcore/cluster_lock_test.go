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

package switchcore

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchlogger"
)

// clusterLockSlack is how far a real event may land from the time predicted
// from observed arrivals. Planned scenarios keep success and timeout at least
// twice this far apart, so scheduling delay cannot flip the expected result.
const clusterLockSlack = 250 * time.Millisecond

// clusterLockClusters and clusterLockInstances are the fixed shape of every
// scenario: three clusters, three switch goroutines each.
const (
	clusterLockClusters  = 3
	clusterLockInstances = 3
)

// clusterLockPlan is one instance's schedule. The goroutine waits arrive, then
// locks, holds for hold, and unlocks. Every instance in a scenario shares one
// lock wait timeout.
type clusterLockPlan struct {
	arrive time.Duration
	hold   time.Duration
}

// clusterLockCase is one timing scenario. plans[c][i] is instance i of cluster c.
type clusterLockCase struct {
	name    string
	timeout time.Duration
	plans   [clusterLockClusters][clusterLockInstances]clusterLockPlan
}

// clusterLockObs is what one switch goroutine actually did.
type clusterLockObs struct {
	requested time.Time
	acquired  time.Time
	released  time.Time
	failed    bool
	failAt    time.Time
}

// clusterLockExpect is the FIFO outcome for one instance, derived from the
// observed request times of its cluster. at is the acquire time on success and
// the timeout time on failure.
type clusterLockExpect struct {
	success bool
	at      time.Time
	release time.Time
}

// clusterLockLog collects LockClusterWithTimeout logs so a case can print them
// in arrival order after every goroutine has finished.
type clusterLockLog struct {
	mu     sync.Mutex
	events []clusterLockLogEvent
}

type clusterLockLogEvent struct {
	at      time.Time
	cluster int
	inst    int
	message string
}

func (l *clusterLockLog) forInstance(cluster, inst int) switchlogger.SwitchLogFunc {
	return func(_ switchlogger.SwitchLogLevel, format string, args ...any) bool {
		l.mu.Lock()
		l.events = append(l.events, clusterLockLogEvent{
			at:      time.Now(),
			cluster: cluster,
			inst:    inst,
			message: fmt.Sprintf(format, args...),
		})
		l.mu.Unlock()
		return true
	}
}

func (l *clusterLockLog) inArrivalOrder() []clusterLockLogEvent {
	l.mu.Lock()
	events := append([]clusterLockLogEvent(nil), l.events...)
	l.mu.Unlock()

	sort.SliceStable(events, func(a, b int) bool {
		if !events[a].at.Equal(events[b].at) {
			return events[a].at.Before(events[b].at)
		}
		if events[a].cluster != events[b].cluster {
			return events[a].cluster < events[b].cluster
		}
		return events[a].inst < events[b].inst
	})
	return events
}

func runClusterLockCase(t *testing.T, tc clusterLockCase) {
	t.Helper()

	origin := time.Now().Add(200 * time.Millisecond)
	logs := &clusterLockLog{}

	var obs [clusterLockClusters][clusterLockInstances]clusterLockObs
	var wg sync.WaitGroup
	for c := 0; c < clusterLockClusters; c++ {
		key := GenerateClusterKey(0, c+1)
		for i := 0; i < clusterLockInstances; i++ {
			wg.Add(1)
			go func(c, i int, key ClusterKey, plan clusterLockPlan) {
				defer wg.Done()

				if d := time.Until(origin.Add(plan.arrive)); d > 0 {
					time.Sleep(d)
				}
				obs[c][i].requested = time.Now()

				unlock, err := LockClusterWithTimeout(context.Background(), logs.forInstance(c+1, i+1), key, tc.timeout)
				if err != nil {
					obs[c][i].failed = true
					obs[c][i].failAt = time.Now()
					return
				}
				obs[c][i].acquired = time.Now()
				time.Sleep(plan.hold)
				unlock()
				obs[c][i].released = time.Now()
			}(c, i, key, tc.plans[c][i])
		}
	}
	wg.Wait()

	var errs []string
	for c := 0; c < clusterLockClusters; c++ {
		if err := checkClusterLockTimeline(tc, c, origin, obs[c]); err != nil {
			errs = append(errs, err.Error())
		}
	}
	reportClusterLockCase(t, tc, origin, logs, errs)
}

func checkClusterLockTimeline(tc clusterLockCase, cluster int, origin time.Time,
	obs [clusterLockInstances]clusterLockObs) error {
	var errs []string

	arrivals := [clusterLockInstances]time.Time{}
	holds := [clusterLockInstances]time.Duration{}
	for i := 0; i < clusterLockInstances; i++ {
		arrivals[i] = obs[i].requested
		holds[i] = tc.plans[cluster][i].hold
		wantArrive := origin.Add(tc.plans[cluster][i].arrive)
		if !nearTime(obs[i].requested, wantArrive, clusterLockSlack) {
			errs = append(errs, fmt.Sprintf("cluster%d inst%d arrived at %s, plan was %s from origin",
				cluster+1, i+1, obs[i].requested.Sub(origin), tc.plans[cluster][i].arrive))
		}
	}

	expect := forecastClusterLock(arrivals, holds, tc.timeout)
	for i := 0; i < clusterLockInstances; i++ {
		if expect[i].success == obs[i].failed {
			outcome := "timeout"
			if expect[i].success {
				outcome = "acquire"
			}
			errs = append(errs, fmt.Sprintf("cluster%d inst%d: want %s, got the other result",
				cluster+1, i+1, outcome))
		}
		if expect[i].success {
			if !obs[i].failed && !nearTime(obs[i].acquired, expect[i].at, clusterLockSlack) {
				errs = append(errs, fmt.Sprintf("cluster%d inst%d acquired at %s, want %s",
					cluster+1, i+1, obs[i].acquired.Sub(origin), expect[i].at.Sub(origin)))
			}
			if !obs[i].failed && !nearTime(obs[i].released, expect[i].release, clusterLockSlack) {
				errs = append(errs, fmt.Sprintf("cluster%d inst%d released at %s, want %s",
					cluster+1, i+1, obs[i].released.Sub(origin), expect[i].release.Sub(origin)))
			}
			continue
		}
		if obs[i].failed && !nearTime(obs[i].failAt, expect[i].at, clusterLockSlack) {
			errs = append(errs, fmt.Sprintf("cluster%d inst%d timed out at %s, want %s",
				cluster+1, i+1, obs[i].failAt.Sub(origin), expect[i].at.Sub(origin)))
		}
	}

	if overlap := overlappingHolds(obs); overlap != "" {
		errs = append(errs, fmt.Sprintf("cluster%d holds overlap: %s", cluster+1, overlap))
	}
	if len(errs) == 0 {
		return nil
	}
	return fmt.Errorf("%s", strings.Join(errs, "\n"))
}

func reportClusterLockCase(t *testing.T, tc clusterLockCase, origin time.Time, logs *clusterLockLog, errs []string) {
	t.Helper()

	t.Logf("case %q", tc.name)
	for _, ev := range logs.inArrivalOrder() {
		t.Logf("  +%s cluster%d inst%d %s", ev.at.Sub(origin).Round(time.Millisecond), ev.cluster, ev.inst, ev.message)
	}
	if len(errs) == 0 {
		t.Logf("case %q matched expectation", tc.name)
		return
	}
	reason := strings.Join(errs, "\n")
	t.Logf("case %q did not match expectation:\n%s", tc.name, reason)
	t.Fatal(reason)
}

// forecastClusterLock applies the lock's rules to one cluster: a request gets
// the lock at the later of its arrival and the moment the previous holder
// releases, and only if that is still within the wait timeout. A timeout
// removes the waiter and does not move the free time.
func forecastClusterLock(arrivals [clusterLockInstances]time.Time, holds [clusterLockInstances]time.Duration,
	timeout time.Duration) [clusterLockInstances]clusterLockExpect {
	order := make([]int, clusterLockInstances)
	for i := range order {
		order[i] = i
	}
	sort.SliceStable(order, func(a, b int) bool {
		ia, ib := order[a], order[b]
		if arrivals[ia].Equal(arrivals[ib]) {
			return ia < ib
		}
		return arrivals[ia].Before(arrivals[ib])
	})

	var (
		expect clusterLockExpect
		out    [clusterLockInstances]clusterLockExpect
		freeAt time.Time
	)
	for _, i := range order {
		grant := arrivals[i]
		if !freeAt.IsZero() && freeAt.After(grant) {
			grant = freeAt
		}
		if grant.Sub(arrivals[i]) <= timeout {
			expect.success = true
			expect.at = grant
			expect.release = grant.Add(holds[i])
			freeAt = expect.release
		} else {
			expect.success = false
			expect.at = arrivals[i].Add(timeout)
			expect.release = time.Time{}
		}
		out[i] = expect
	}
	return out
}

func overlappingHolds(obs [clusterLockInstances]clusterLockObs) string {
	for a := 0; a < clusterLockInstances; a++ {
		if obs[a].failed {
			continue
		}
		for b := a + 1; b < clusterLockInstances; b++ {
			if obs[b].failed {
				continue
			}
			if obs[a].acquired.Before(obs[b].released) && obs[b].acquired.Before(obs[a].released) {
				return fmt.Sprintf("inst%d [%s,%s) and inst%d [%s,%s)",
					a+1, obs[a].acquired, obs[a].released, b+1, obs[b].acquired, obs[b].released)
			}
		}
	}
	return ""
}

func nearTime(got, want time.Time, slack time.Duration) bool {
	d := got.Sub(want)
	if d < 0 {
		d = -d
	}
	return d <= slack
}

func TestClusterLockTimeline(t *testing.T) {
	const (
		ms = time.Millisecond
		s  = time.Second
	)

	cases := []clusterLockCase{
		{
			// No instance waits. The three clusters run their instances in parallel,
			// each instance arriving only after the previous hold on that cluster
			// has finished.
			name:    "no wait, every instance acquires at its arrival",
			timeout: 400 * ms,
			plans: [clusterLockClusters][clusterLockInstances]clusterLockPlan{
				{{0, 80 * ms}, {350 * ms, 80 * ms}, {700 * ms, 80 * ms}},
				{{0, 80 * ms}, {350 * ms, 80 * ms}, {700 * ms, 80 * ms}},
				{{0, 80 * ms}, {350 * ms, 80 * ms}, {700 * ms, 80 * ms}},
			},
		},
		{
			// Each cluster queues its three instances. Later arrivals wait for the
			// earlier holds and still acquire, in arrival order, before the timeout.
			name:    "fifo queue, every waiter acquires in arrival order",
			timeout: 2 * s,
			plans: [clusterLockClusters][clusterLockInstances]clusterLockPlan{
				{{0, 400 * ms}, {250 * ms, 400 * ms}, {500 * ms, 400 * ms}},
				{{0, 400 * ms}, {250 * ms, 400 * ms}, {500 * ms, 400 * ms}},
				{{0, 400 * ms}, {250 * ms, 400 * ms}, {500 * ms, 400 * ms}},
			},
		},
		{
			// cluster1's first hold outlasts the other two waiters' deadlines.
			// Those two time out while cluster2 and cluster3 still acquire on time.
			name:    "waiters time out while another cluster is unaffected",
			timeout: 400 * ms,
			plans: [clusterLockClusters][clusterLockInstances]clusterLockPlan{
				{{0, 900 * ms}, {100 * ms, 50 * ms}, {200 * ms, 50 * ms}},
				{{0, 80 * ms}, {500 * ms, 80 * ms}, {900 * ms, 80 * ms}},
				{{0, 80 * ms}, {500 * ms, 80 * ms}, {900 * ms, 80 * ms}},
			},
		},
		{
			// cluster1: inst2 times out and leaves the queue; inst3 is still waiting
			// when inst1 releases, so inst3 acquires. A timed-out waiter must not
			// keep the lock or block the next arrival.
			name:    "timed out waiter does not block the next arrival",
			timeout: 800 * ms,
			plans: [clusterLockClusters][clusterLockInstances]clusterLockPlan{
				{{0, 1200 * ms}, {150 * ms, 50 * ms}, {700 * ms, 100 * ms}},
				{{0, 80 * ms}, {400 * ms, 80 * ms}, {800 * ms, 80 * ms}},
				{{0, 80 * ms}, {400 * ms, 80 * ms}, {800 * ms, 80 * ms}},
			},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			runClusterLockCase(t, tc)
		})
	}
}
