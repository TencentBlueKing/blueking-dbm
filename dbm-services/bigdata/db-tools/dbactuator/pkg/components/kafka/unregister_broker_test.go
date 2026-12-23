package kafka

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/kafkautil"
)

func TestMatchTargetBrokerIDs(t *testing.T) {
	endpoints := []kafkautil.KraftEndpoint{
		{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
		{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"},
		{ID: "6", Host: "127.0.0.3", State: "fenced", EndpointType: "broker"},
	}

	got, err := matchTargetBrokerIDs(endpoints, []string{"127.0.0.2", "127.0.0.99"}, []string{"6"})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	want := []string{"5", "6"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("matchTargetBrokerIDs = %v, want %v", got, want)
	}

	// Already removed -> empty slice without error
	empty, err := matchTargetBrokerIDs(endpoints, []string{"127.0.0.99"}, nil)
	if err != nil || len(empty) != 0 {
		t.Fatalf("expected empty target list, got %v (err=%v)", empty, err)
	}

	// Invalid explicit broker ID is rejected
	if _, err := matchTargetBrokerIDs(endpoints, nil, []string{"4;rm -rf /"}); err == nil {
		t.Fatal("expected error for invalid explicit broker ID")
	}
}

func TestWaitForBrokersFenced(t *testing.T) {
	attempt := 0
	comp := &UnregisterBrokerComp{
		maxRetries:    5,
		retryInterval: time.Millisecond,
	}
	endpoints, err := comp.waitForBrokersFenced(func() ([]kafkautil.KraftEndpoint, error) {
		attempt++
		state5 := "unfenced"
		if attempt >= 3 {
			state5 = "fenced"
		}
		return []kafkautil.KraftEndpoint{
			{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
			{ID: "5", Host: "127.0.0.2", State: state5, EndpointType: "broker"},
		}, nil
	}, []string{"5"})
	if err != nil {
		t.Fatalf("expected fenced on attempt 3, got err: %v", err)
	}
	if attempt != 3 {
		t.Fatalf("expected 3 attempts, got %d", attempt)
	}
	surviving := selectSurvivingUnfencedBrokerIDs(endpoints, map[string]bool{"5": true})
	if !reflect.DeepEqual(surviving, []string{"4"}) {
		t.Fatalf("surviving unfenced = %v, want [4]", surviving)
	}
}

func TestWaitForBrokersFenced_TimesOutIfStillUnfenced(t *testing.T) {
	comp := &UnregisterBrokerComp{
		maxRetries:    2,
		retryInterval: time.Millisecond,
	}
	_, err := comp.waitForBrokersFenced(func() ([]kafkautil.KraftEndpoint, error) {
		return []kafkautil.KraftEndpoint{
			{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
			{ID: "5", Host: "127.0.0.2", State: "unfenced", EndpointType: "broker"},
		}, nil
	}, []string{"5"})
	if err == nil || !strings.Contains(err.Error(), "did not become fenced") {
		t.Fatalf("expected timeout error, got: %v", err)
	}
}

func TestBuildUnregisterBrokerCmd_ArgumentOrder(t *testing.T) {
	cmdWithAuth := buildUnregisterBrokerCmd(
		"/data/kafkaenv/kafka/bin/kafka-cluster.sh",
		"127.0.0.1:9092,127.0.0.2:9092",
		"5",
		true,
		"/data/kafkaenv/kafka/client.properties",
	)
	wantWithAuth := "/data/kafkaenv/kafka/bin/kafka-cluster.sh unregister " +
		"--bootstrap-server '127.0.0.1:9092,127.0.0.2:9092' " +
		"--id 5 --config '/data/kafkaenv/kafka/client.properties'"
	if cmdWithAuth != wantWithAuth {
		t.Fatalf("got:  %s\nwant: %s", cmdWithAuth, wantWithAuth)
	}

	cmdNoAuth := buildUnregisterBrokerCmd(
		"/data/kafkaenv/kafka/bin/kafka-cluster.sh",
		"127.0.0.1:9092",
		"5",
		false,
		"/data/kafkaenv/kafka/client.properties",
	)
	wantNoAuth := "/data/kafkaenv/kafka/bin/kafka-cluster.sh unregister --bootstrap-server '127.0.0.1:9092' --id 5"
	if cmdNoAuth != wantNoAuth {
		t.Fatalf("got:  %s\nwant: %s", cmdNoAuth, wantNoAuth)
	}
}

func TestClassifyUnregisterResult(t *testing.T) {
	tests := []struct {
		name     string
		exitCode int
		output   string
		want     unregisterOutcome
	}{
		{name: "exit 0", exitCode: 0, output: "Broker 5 is no longer registered.", want: unregisterSuccess},
		{name: "exit 0 unsupported API message", exitCode: 0, output: "The target cluster does not support broker unregistration.", want: unregisterFatal},
		{name: "already not registered", exitCode: 1, output: "Broker 5 is not registered.", want: unregisterAlreadyRemoved},
		{name: "no broker with id", exitCode: 1, output: "No broker with id 5 found", want: unregisterAlreadyRemoved},
		{name: "not fenced retryable", exitCode: 1, output: "Broker 5 is not fenced", want: unregisterRetryable},
		{name: "timeout retryable", exitCode: 1, output: "org.apache.kafka.common.errors.TimeoutException", want: unregisterRetryable},
		{name: "sasl auth fatal", exitCode: 1, output: "SaslAuthenticationException: Authentication failed", want: unregisterFatal},
		{name: "acl authz fatal", exitCode: 1, output: "ClusterAuthorizationException: Cluster authorization failed", want: unregisterFatal},
		{name: "unrecognized arg fatal", exitCode: 2, output: "kafka-cluster: error: unrecognized arguments: '--bootstrap-server'", want: unregisterFatal},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if got := classifyUnregisterResult(tc.exitCode, tc.output); got != tc.want {
				t.Fatalf("classifyUnregisterResult(%d, %q) = %v, want %v", tc.exitCode, tc.output, got, tc.want)
			}
		})
	}
}

func TestUnregisterWithRetry_SucceedsAfterFenced(t *testing.T) {
	attempts := 0
	comp := &UnregisterBrokerComp{
		maxRetries:    5,
		retryInterval: time.Millisecond,
		execFn: func(cmd string) (string, string, int) {
			attempts++
			if attempts < 3 {
				return "", "Broker 5 is not fenced.", 1
			}
			return "Broker 5 is no longer registered.", "", 0
		},
	}
	if err := comp.unregisterWithRetry("mock-cmd", "5"); err != nil {
		t.Fatalf("expected success after retry, got err: %v", err)
	}
	if attempts != 3 {
		t.Fatalf("expected 3 attempts, got %d", attempts)
	}
}

func TestUnregisterWithRetry_IdempotentAlreadyRemoved(t *testing.T) {
	attempts := 0
	comp := &UnregisterBrokerComp{
		maxRetries:    3,
		retryInterval: time.Millisecond,
		execFn: func(cmd string) (string, string, int) {
			attempts++
			return "", "Broker 5 is not registered", 1
		},
	}
	if err := comp.unregisterWithRetry("mock-cmd", "5"); err != nil {
		t.Fatalf("expected idempotent nil error, got: %v", err)
	}
	if attempts != 1 {
		t.Fatalf("expected 1 attempt, got %d", attempts)
	}
}

func TestUnregisterWithRetry_FastFailsOnFatal(t *testing.T) {
	attempts := 0
	comp := &UnregisterBrokerComp{
		maxRetries:    5,
		retryInterval: time.Millisecond,
		execFn: func(cmd string) (string, string, int) {
			attempts++
			return "", "SaslAuthenticationException: Authentication failed", 1
		},
	}
	err := comp.unregisterWithRetry("mock-cmd", "5")
	if err == nil || !strings.Contains(err.Error(), "non-retryable") {
		t.Fatalf("expected non-retryable error, got: %v", err)
	}
	if attempts != 1 {
		t.Fatalf("expected fast-fail on attempt 1, got %d attempts", attempts)
	}
}

func TestUnregisterWithRetry_ExhaustsRetries(t *testing.T) {
	attempts := 0
	comp := &UnregisterBrokerComp{
		maxRetries:    3,
		retryInterval: time.Millisecond,
		execFn: func(cmd string) (string, string, int) {
			attempts++
			return "", "Broker 5 is not fenced.", 1
		},
	}
	err := comp.unregisterWithRetry("mock-cmd", "5")
	if err == nil || !strings.Contains(err.Error(), "after 3 attempts") {
		t.Fatalf("expected exhaustion error, got: %v", err)
	}
	if attempts != 3 {
		t.Fatalf("expected 3 attempts, got %d", attempts)
	}
}

func TestBuildResidualReassignmentPlansByTopic(t *testing.T) {
	t.Run("replaces only target replicas, preserves heterogeneous replication factors and untouched partitions", func(t *testing.T) {
		residuals := []kafkautil.TopicPartitionAssignment{
			// Topic with 1000 partitions where only p1 (RF=3) and p3 (RF=2) hit broker 5
			{Topic: "mixed_rf_topic", Partition: 1, Replicas: []int{4, 5, 6}},
			{Topic: "mixed_rf_topic", Partition: 3, Replicas: []int{5, 6}},
			{Topic: "window_topic", Partition: 0, Replicas: []int{5, 9}},
		}
		targetIDSet := map[int]bool{5: true, 9: true}
		surviving := []kafkautil.KraftEndpoint{
			{ID: "4", State: "unfenced", EndpointType: "broker"},
			{ID: "6", State: "unfenced", EndpointType: "broker"},
			{ID: "7", State: "unfenced", EndpointType: "broker"},
			{ID: "8", State: "unfenced", EndpointType: "broker"},
		}

		plans, err := buildResidualReassignmentPlansByTopic(residuals, targetIDSet, surviving)
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if len(plans) != 2 {
			t.Fatalf("expected 2 topic plans, got %d", len(plans))
		}

		// mixed_rf_topic: only partitions 1 (RF=3) and 3 (RF=2)
		pMixed := plans[0]
		if pMixed.Topic != "mixed_rf_topic" || len(pMixed.Plan.Partitions) != 2 {
			t.Fatalf("unexpected mixed_rf_topic plan: %+v", pMixed)
		}
		p1 := pMixed.Plan.Partitions[0]
		if p1.Partition != 1 || len(p1.Replicas) != 3 || p1.Replicas[0] != 4 || p1.Replicas[2] != 6 || targetIDSet[p1.Replicas[1]] {
			t.Fatalf("unexpected p1 replicas (must keep 4 and 6 at slots 0,2 and RF=3): %+v", p1)
		}
		p3 := pMixed.Plan.Partitions[1]
		if p3.Partition != 3 || len(p3.Replicas) != 2 || p3.Replicas[1] != 6 || targetIDSet[p3.Replicas[0]] || p3.Replicas[0] == 6 {
			t.Fatalf("unexpected p3 replicas (must keep 6 at slot 1 and RF=2): %+v", p3)
		}

		// window_topic: both replicas 5 and 9 replaced with two distinct surviving brokers
		pWin := plans[1].Plan.Partitions[0]
		if len(pWin.Replicas) != 2 || pWin.Replicas[0] == pWin.Replicas[1] || targetIDSet[pWin.Replicas[0]] || targetIDSet[pWin.Replicas[1]] {
			t.Fatalf("unexpected window_topic replicas: %+v", pWin)
		}

		// Verify serialized JSON omits log_dirs (no "log_dirs":null)
		raw, err := json.Marshal(pMixed.Plan)
		if err != nil {
			t.Fatal(err)
		}
		if strings.Contains(string(raw), "log_dirs") {
			t.Fatalf("plan JSON must omit log_dirs, got: %s", string(raw))
		}
	})

	t.Run("prefers uncovered rack over lower broker ID to preserve rack-aware fault tolerance", func(t *testing.T) {
		// Surviving: 4(Rack A, kept replica), 6(Rack A), 7(Rack B).
		// Replacing unregistered 5(Rack B) in [4, 5] must pick 7(Rack B), NOT 6(Rack A)!
		residuals := []kafkautil.TopicPartitionAssignment{
			{Topic: "rack_topic", Partition: 0, Replicas: []int{4, 5}},
		}
		surviving := []kafkautil.KraftEndpoint{
			{ID: "4", Rack: "A", State: "unfenced", EndpointType: "broker"},
			{ID: "6", Rack: "A", State: "unfenced", EndpointType: "broker"},
			{ID: "7", Rack: "B", State: "unfenced", EndpointType: "broker"},
		}
		plans, err := buildResidualReassignmentPlansByTopic(residuals, map[int]bool{5: true}, surviving)
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		got := plans[0].Plan.Partitions[0].Replicas
		want := []int{4, 7}
		if !reflect.DeepEqual(got, want) {
			t.Fatalf("rack-aware replicas = %v, want %v (must avoid same-rack broker 6)", got, want)
		}
	})

	t.Run("fails explicitly if surviving unfenced brokers cannot preserve original replication factor", func(t *testing.T) {
		residuals := []kafkautil.TopicPartitionAssignment{
			{Topic: "rf3_topic", Partition: 0, Replicas: []int{4, 5, 6}},
		}
		surviving := []kafkautil.KraftEndpoint{
			{ID: "4", State: "unfenced", EndpointType: "broker"},
			{ID: "6", State: "unfenced", EndpointType: "broker"},
		}
		_, err := buildResidualReassignmentPlansByTopic(residuals, map[int]bool{5: true}, surviving)
		if err == nil || !strings.Contains(err.Error(), "requires 3 replicas") {
			t.Fatalf("expected explicit RF preservation error, got: %v", err)
		}
	})
}

func TestRunUnregisterWorkflow_UnregisterBeforePostCheckAndTargetedDrain(t *testing.T) {
	stateFile := filepath.Join(t.TempDir(), "state.json")
	var events []string
	unregistered := map[string]bool{}
	residualDrained := false

	comp := &UnregisterBrokerComp{
		Params: &UnregisterBrokerParams{
			Host:           "127.0.0.1",
			ExcludeBrokers: []string{"127.0.0.2", "127.0.0.3"},
		},
		stateFilePath:    stateFile,
		maxRetries:       3,
		verifyMaxRetries: 3,
		retryInterval:    time.Millisecond,
		listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
			eps := []kafkautil.KraftEndpoint{
				{ID: "4", Host: "127.0.0.1", Rack: "A", State: "unfenced", EndpointType: "broker"},
				{ID: "7", Host: "127.0.0.4", Rack: "B", State: "unfenced", EndpointType: "broker"},
			}
			if !unregistered["5"] {
				eps = append(eps, kafkautil.KraftEndpoint{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"})
			}
			if !unregistered["6"] {
				eps = append(eps, kafkautil.KraftEndpoint{ID: "6", Host: "127.0.0.3", State: "fenced", EndpointType: "broker"})
			}
			return eps, nil
		},
		getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
			if !unregistered["5"] || !unregistered["6"] {
				// Step B.5 pre-check before unregister: no unrecoverable partitions yet
				events = append(events, "precheck-recoverable")
				return nil, nil
			}
			events = append(events, "check-residuals")
			if residualDrained {
				return nil, nil
			}
			return []kafkautil.TopicPartitionAssignment{
				{Topic: "big_topic", Partition: 42, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
			}, nil
		},
		execFn: func(cmd string) (string, string, int) {
			switch {
			case strings.Contains(cmd, " --list "):
				return "No partition reassignments found.", "", 0
			case strings.Contains(cmd, " unregister ") && strings.Contains(cmd, "--id 5"):
				events = append(events, "unregister-5")
				unregistered["5"] = true
				return "Broker 5 is no longer registered.", "", 0
			case strings.Contains(cmd, " unregister ") && strings.Contains(cmd, "--id 6"):
				events = append(events, "unregister-6")
				unregistered["6"] = true
				return "Broker 6 is no longer registered.", "", 0
			case strings.Contains(cmd, "--execute"):
				if strings.Contains(cmd, "--throttle") {
					t.Fatalf("post-unregister residual --execute must NOT pass --throttle (dead source broker causes AdminClient timeout): %s", cmd)
				}
				events = append(events, "reassign-execute")
				return "Successfully started partition reassignments", "", 0
			case strings.Contains(cmd, "--verify"):
				if !strings.Contains(cmd, "--preserve-throttles") {
					t.Fatalf("post-unregister residual --verify must pass --preserve-throttles: %s", cmd)
				}
				events = append(events, "reassign-verify")
				residualDrained = true
				return "Reassignment of partition big_topic-42 is complete.", "", 0
			default:
				t.Fatalf("unexpected command: %s", cmd)
				return "", "", 1
			}
		},
	}

	if err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, ""); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}

	wantOrder := []string{
		"precheck-recoverable",
		"unregister-5",
		"unregister-6",
		"check-residuals",
		"reassign-execute",
		"reassign-verify",
		"check-residuals",
	}
	if !reflect.DeepEqual(events, wantOrder) {
		t.Fatalf("workflow order = %v, want %v", events, wantOrder)
	}

	// State file must be cleaned up after verification passes
	if _, err := os.Stat(stateFile); !os.IsNotExist(err) {
		t.Fatalf("expected state file %s to be removed after success", stateFile)
	}
}

func TestRunUnregisterWorkflow_PartialBatchLostStateTriggersOrphanGuard(t *testing.T) {
	// Batch shrink of [127.0.0.2 (id=5), 127.0.0.3 (id=6)]:
	// Run 1 unregistered broker 5 (leaving orphan replica on 5), failed on broker 6, and state file was lost.
	// Run 2 only sees broker 6 in list-endpoints -> must still run orphan guard after draining 6 and block CleanData!
	stateFile := filepath.Join(t.TempDir(), "lost-state.json")
	broker6Removed := false

	comp := &UnregisterBrokerComp{
		Params: &UnregisterBrokerParams{
			Host:           "127.0.0.1",
			ExcludeBrokers: []string{"127.0.0.2", "127.0.0.3"},
		},
		stateFilePath: stateFile,
		maxRetries:    3,
		retryInterval: time.Millisecond,
		listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
			eps := []kafkautil.KraftEndpoint{
				{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
				{ID: "7", Host: "127.0.0.4", State: "unfenced", EndpointType: "broker"},
			}
			if !broker6Removed {
				eps = append(eps, kafkautil.KraftEndpoint{ID: "6", Host: "127.0.0.3", State: "fenced", EndpointType: "broker"})
			}
			return eps, nil
		},
		getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
			// Broker 6 has no residuals, only previously-unregistered broker 5 has an orphan replica
			return nil, nil
		},
		getOrphansFn: func(endpoint string, registeredIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, []string, error) {
			return []kafkautil.TopicPartitionAssignment{
				{Topic: "orphan_from_broker5", Partition: 0, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
			}, []string{"5"}, nil
		},
		execFn: func(cmd string) (string, string, int) {
			if strings.Contains(cmd, " --list ") {
				return "No partition reassignments found.", "", 0
			}
			if strings.Contains(cmd, " unregister ") && strings.Contains(cmd, "--id 6") {
				broker6Removed = true
				return "Broker 6 is no longer registered.", "", 0
			}
			t.Fatalf("unexpected command: %s", cmd)
			return "", "", 1
		},
	}

	err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
	if err == nil || !strings.Contains(err.Error(), "refusing to proceed to CleanData") || !strings.Contains(err.Error(), "5") {
		t.Fatalf("expected orphan guard to block CleanData for broker 5, got: %v", err)
	}
}

func TestRunUnregisterWorkflow_BlocksUnrecoverablePartitionsBeforeUnregister(t *testing.T) {
	t.Run("all replicas on target brokers blocks before unregister", func(t *testing.T) {
		stateFile := filepath.Join(t.TempDir(), "unrec-all.json")
		unregisterCalled := false
		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2", "127.0.0.3"},
			},
			stateFilePath: stateFile,
			maxRetries:    2,
			retryInterval: time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"},
					{ID: "9", Host: "127.0.0.3", State: "fenced", EndpointType: "broker"},
				}, nil
			},
			getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "only_on_targets", Partition: 0, Leader: -1, Replicas: []int{5, 9}, ISR: nil},
				}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				if strings.Contains(cmd, " --list ") {
					return "No partition reassignments found.", "", 0
				}
				unregisterCalled = true
				return "", "", 0
			},
		}

		err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
		if err == nil || !strings.Contains(err.Error(), "unrecoverable partition") {
			t.Fatalf("expected unrecoverable partition error before unregister, got: %v", err)
		}
		if unregisterCalled {
			t.Fatal("unregister must NOT be called when unrecoverable partitions exist")
		}
	})

	t.Run("surviving replica not in ISR blocks before unregister", func(t *testing.T) {
		stateFile := filepath.Join(t.TempDir(), "unrec-isr.json")
		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath: stateFile,
			maxRetries:    2,
			retryInterval: time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"},
				}, nil
			},
			getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
				return []kafkautil.TopicPartitionAssignment{
					// Broker 4 is a replica, but only broker 5 was in ISR -> no live in-sync leader source
					{Topic: "stale_follower", Partition: 0, Leader: -1, Replicas: []int{4, 5}, ISR: []int{5}},
				}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				if strings.Contains(cmd, " --list ") {
					return "No partition reassignments found.", "", 0
				}
				return "", "", 0
			},
		}

		err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
		if err == nil || !strings.Contains(err.Error(), "unrecoverable partition") {
			t.Fatalf("expected unrecoverable partition error when surviving replica not in ISR, got: %v", err)
		}
	})

	t.Run("insufficient surviving brokers to preserve RF blocks before unregister", func(t *testing.T) {
		stateFile := filepath.Join(t.TempDir(), "unrec-rf.json")
		unregisterCalled := false
		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath: stateFile,
			maxRetries:    2,
			retryInterval: time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"},
					{ID: "6", Host: "127.0.0.3", State: "unfenced", EndpointType: "broker"},
				}, nil
			},
			getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
				// RF=3 with live ISR [4, 6], but only 2 surviving brokers remain after unregistering 5
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "rf3_window_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5, 6}, ISR: []int{4, 6}},
				}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				if strings.Contains(cmd, " --list ") {
					return "No partition reassignments found.", "", 0
				}
				unregisterCalled = true
				return "", "", 0
			},
		}

		err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
		if err == nil || !strings.Contains(err.Error(), "insufficient surviving unfenced brokers") {
			t.Fatalf("expected insufficient surviving brokers error before unregister, got: %v", err)
		}
		if unregisterCalled {
			t.Fatal("unregister must NOT be called when surviving brokers cannot preserve replication factor")
		}
	})
}

func TestRunUnregisterWorkflow_VerifyDisappearanceBlocksIfStillRegistered(t *testing.T) {
	stateFile := filepath.Join(t.TempDir(), "still-reg.json")
	comp := &UnregisterBrokerComp{
		Params: &UnregisterBrokerParams{
			Host:           "127.0.0.1",
			ExcludeBrokers: []string{"127.0.0.2"},
		},
		stateFilePath: stateFile,
		maxRetries:    2,
		retryInterval: time.Millisecond,
		listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
			// Broker 5 stays registered even though unregister command exited 0
			return []kafkautil.KraftEndpoint{
				{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
				{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"},
			}, nil
		},
		getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
			return nil, nil
		},
		execFn: func(cmd string) (string, string, int) {
			return "OK", "", 0
		},
	}

	err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
	if err == nil || !strings.Contains(err.Error(), "still registered in controller metadata") {
		t.Fatalf("expected error when broker stays registered after unregister, got: %v", err)
	}
}

func TestExecuteTargetedPlan_VerifyTimesOutInsteadOfInfiniteLoop(t *testing.T) {
	verifyCalls := 0
	comp := &UnregisterBrokerComp{
		verifyMaxRetries: 3,
		retryInterval:    time.Millisecond,
		execFn: func(cmd string) (string, string, int) {
			if strings.Contains(cmd, "--execute") {
				return "Successfully started partition reassignments", "", 0
			}
			verifyCalls++
			return "Reassignment of partition stuck_topic-0 is still in progress.", "", 0
		},
	}

	plan := residualReassignmentPlan{
		Version:    1,
		Partitions: []residualPartition{{Topic: "stuck_topic", Partition: 0, Replicas: []int{4, 7}}},
	}
	err := comp.executeTargetedPlan(t.TempDir(), "stuck_topic", plan, "--bootstrap-server '127.0.0.1:9092'")
	if err == nil || !strings.Contains(err.Error(), "timed out after 3 verify attempts") {
		t.Fatalf("expected verify timeout error, got: %v", err)
	}
	if verifyCalls != 3 {
		t.Fatalf("expected 3 verify calls, got %d", verifyCalls)
	}
}

func TestRunUnregisterWorkflow_MissingStateBlocksIfOrphanPartitionsExist(t *testing.T) {
	// Simulates state file lost (or retry switched to another host) after broker 5 was already unregistered
	stateFile := filepath.Join(t.TempDir(), "missing-state.json")

	t.Run("refuses to proceed to CleanData when orphan partitions reference unregistered broker", func(t *testing.T) {
		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath: stateFile,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "7", Host: "127.0.0.4", State: "unfenced", EndpointType: "broker"},
				}, nil
			},
			getOrphansFn: func(endpoint string, registeredIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, []string, error) {
				if !registeredIDSet["4"] || !registeredIDSet["7"] || registeredIDSet["5"] {
					t.Fatalf("unexpected registeredIDSet: %v", registeredIDSet)
				}
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "orphan_topic", Partition: 0, Replicas: []int{4, 5}},
				}, []string{"5"}, nil
			},
		}
		err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
		if err == nil || !strings.Contains(err.Error(), "refusing to proceed to CleanData") {
			t.Fatalf("expected error blocking CleanData when orphan partitions exist, got: %v", err)
		}
	})

	t.Run("succeeds idempotently when zero orphan partitions exist", func(t *testing.T) {
		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath: stateFile,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "7", Host: "127.0.0.4", State: "unfenced", EndpointType: "broker"},
				}, nil
			},
			getOrphansFn: func(endpoint string, registeredIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, []string, error) {
				return nil, nil, nil
			},
		}
		if err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, ""); err != nil {
			t.Fatalf("expected idempotent success when zero orphans exist, got: %v", err)
		}
	})
}

func TestUnregisterStateFilePath_ScopedByRootID(t *testing.T) {
	dir := t.TempDir()
	p1 := unregisterStateFilePathInDir(dir, "root-ticket-100", []string{"127.0.0.2"}, nil)
	p2 := unregisterStateFilePathInDir(dir, "root-ticket-200", []string{"127.0.0.2"}, nil)
	if p1 == p2 {
		t.Fatalf("different rootIDs must produce distinct state file paths, both got %s", p1)
	}
	if !strings.Contains(filepath.Base(p1), "root-ticket-100") {
		t.Fatalf("expected state file name to include rootID, got %s", p1)
	}
}

func TestRunUnregisterWorkflow_RetryRecoversPersistedIDsAfterUnregister(t *testing.T) {
	stateFile := filepath.Join(t.TempDir(), "retry-state.json")
	broker5Removed := false
	failExecuteOnce := true
	residualDrained := false

	newComp := func() *UnregisterBrokerComp {
		return &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath:    stateFile,
			maxRetries:       3,
			verifyMaxRetries: 3,
			retryInterval:    time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				eps := []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "7", Host: "127.0.0.4", State: "unfenced", EndpointType: "broker"},
				}
				if !broker5Removed {
					eps = append(eps, kafkautil.KraftEndpoint{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"})
				}
				return eps, nil
			},
			getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
				if !targetIDSet["5"] {
					t.Fatalf("expected broker 5 in targetIDSet on retry, got %v", targetIDSet)
				}
				if residualDrained {
					return nil, nil
				}
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "late_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
				}, nil
			},
			getOrphansFn: func(endpoint string, registeredIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, []string, error) {
				if residualDrained {
					return nil, nil, nil
				}
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "late_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
				}, []string{"5"}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				switch {
				case strings.Contains(cmd, " --list "):
					return "No partition reassignments found.", "", 0
				case strings.Contains(cmd, " unregister ") && strings.Contains(cmd, "--id 5"):
					if !broker5Removed {
						broker5Removed = true
						return "Broker 5 is no longer registered.", "", 0
					}
					return "", "Broker 5 is not registered.", 1
				case strings.Contains(cmd, "--execute"):
					if failExecuteOnce {
						failExecuteOnce = false
						return "", "transient network error", 1
					}
					return "Successfully started partition reassignments", "", 0
				case strings.Contains(cmd, "--verify"):
					residualDrained = true
					return "Reassignment of partition late_topic-0 is complete.", "", 0
				default:
					t.Fatalf("unexpected command: %s", cmd)
					return "", "", 1
				}
			},
		}
	}

	// Run 1: unregister succeeds (broker 5 disappears from list-endpoints), but residual reassignment fails
	if err := newComp().runUnregisterWorkflow("127.0.0.1:9092", false, ""); err == nil {
		t.Fatal("expected error on first run when residual reassignment fails")
	}
	// Persisted state must still exist and hold ["5"]
	saved, err := loadPersistedTargetIDs(stateFile)
	if err != nil || !reflect.DeepEqual(saved, []string{"5"}) {
		t.Fatalf("expected persisted target IDs [5], got %v (err=%v)", saved, err)
	}

	// Run 2 (retry): broker 5 is no longer in list-endpoints, must recover from state file, drain residual, then delete state
	if err := newComp().runUnregisterWorkflow("127.0.0.1:9092", false, ""); err != nil {
		t.Fatalf("expected retry run to succeed, got: %v", err)
	}
	if !residualDrained {
		t.Fatal("expected residual partition to be drained on retry")
	}
	if _, err := os.Stat(stateFile); !os.IsNotExist(err) {
		t.Fatalf("expected state file %s to be deleted after retry succeeded", stateFile)
	}
}

func TestHasOngoingReassignments(t *testing.T) {
	tests := []struct {
		name string
		out  string
		want bool
	}{
		{
			name: "no ongoing reassignments",
			out:  "No partition reassignments found.\n",
			want: false,
		},
		{
			name: "no ongoing with egrep noise",
			out:  "egrep: warning: egrep is obsolescent; using grep -E\nNo partition reassignments found.\n",
			want: false,
		},
		{
			name: "active reassignment output (Kafka 4.0/4.1 official format)",
			out: "Current partition reassignments:\n" +
				"late_topic-0: replicas: 4,7,5. adding: 7. removing: 5.\n",
			want: true,
		},
		{
			name: "active reassignment line without header (Kafka 4.0/4.1 official format)",
			out:  "late_topic-0: replicas: 4,7,5. adding: 7. removing: 5.\n",
			want: true,
		},
		{
			name: "empty output",
			out:  "",
			want: false,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := hasOngoingReassignments(tt.out); got != tt.want {
				t.Fatalf("hasOngoingReassignments(%q) = %v, want %v", tt.out, got, tt.want)
			}
		})
	}
}

func TestRunUnregisterWorkflow_RetryAfterExecuteSuccessVerifyFailure(t *testing.T) {
	stateFile := filepath.Join(t.TempDir(), "retry-inflight.json")
	broker5Removed := false
	inFlight := false
	inFlightPolls := 0
	executeCount := 0
	residualDrained := false

	newComp := func() *UnregisterBrokerComp {
		return &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath:    stateFile,
			maxRetries:       3,
			verifyMaxRetries: 4,
			retryInterval:    time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				eps := []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "7", Host: "127.0.0.4", State: "unfenced", EndpointType: "broker"},
				}
				if !broker5Removed {
					eps = append(eps, kafkautil.KraftEndpoint{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"})
				}
				return eps, nil
			},
			getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
				if inFlight {
					// During active reassignment Kafka temporarily expands Replicas to [4, 7, 5] (len 3 > 2 surviving brokers).
					// waitForNoOngoingReassignments MUST finish before precheck/drain scans so this transient state is never observed.
					t.Fatal("getResidualsFn must not be called while a partition reassignment is still in flight")
				}
				if residualDrained {
					return nil, nil
				}
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "late_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
				}, nil
			},
			getOrphansFn: func(endpoint string, registeredIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, []string, error) {
				if residualDrained {
					return nil, nil, nil
				}
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "late_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
				}, []string{"5"}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				switch {
				case strings.Contains(cmd, " --list "):
					if inFlight {
						inFlightPolls++
						if inFlightPolls >= 2 {
							inFlight = false
							residualDrained = true
							return "No partition reassignments found.", "", 0
						}
						return "Current partition reassignments:\nlate_topic-0: replicas: 4,7,5. adding: 7. removing: 5.", "", 0
					}
					return "No partition reassignments found.", "", 0
				case strings.Contains(cmd, " unregister ") && strings.Contains(cmd, "--id 5"):
					if !broker5Removed {
						broker5Removed = true
						return "Broker 5 is no longer registered.", "", 0
					}
					return "", "Broker 5 is not registered.", 1
				case strings.Contains(cmd, "--execute"):
					executeCount++
					inFlight = true
					return "Successfully started partition reassignments", "", 0
				case strings.Contains(cmd, "--verify"):
					// Simulate verify failing right after --execute succeeded
					return "", "transient controller timeout during verify", 1
				default:
					t.Fatalf("unexpected command: %s", cmd)
					return "", "", 1
				}
			},
		}
	}

	// Run 1: unregister + --execute succeed, then --verify fails while reassignment is still in-flight
	if err := newComp().runUnregisterWorkflow("127.0.0.1:9092", false, ""); err == nil {
		t.Fatal("expected error on Run 1 when --verify fails")
	}
	if executeCount != 1 {
		t.Fatalf("expected executeCount=1 after Run 1, got %d", executeCount)
	}

	// Run 2 (retry): waits via --list for the in-flight reassignment to finish, sees 0 residuals,
	// does NOT call --execute a second time, and cleans up the state file.
	if err := newComp().runUnregisterWorkflow("127.0.0.1:9092", false, ""); err != nil {
		t.Fatalf("expected retry after --verify failure to succeed, got: %v", err)
	}
	if inFlightPolls < 2 {
		t.Fatalf("expected retry to poll --list until in-flight reassignment finished, got %d polls", inFlightPolls)
	}
	if executeCount != 1 {
		t.Fatalf("retry must NOT re-run --execute when in-flight reassignment already drained residuals, got executeCount=%d", executeCount)
	}
	if _, err := os.Stat(stateFile); !os.IsNotExist(err) {
		t.Fatalf("expected state file %s to be deleted after retry succeeded", stateFile)
	}
}

func TestWaitForNoOngoingReassignments_Timeout(t *testing.T) {
	comp := &UnregisterBrokerComp{
		verifyMaxRetries: 2,
		retryInterval:    time.Millisecond,
		execFn: func(cmd string) (string, string, int) {
			if !strings.Contains(cmd, " --list ") {
				t.Fatalf("unexpected command: %s", cmd)
			}
			return "Current partition reassignments:\nlate_topic-0: replicas: 4,7,5. adding: 7. removing: 5.", "", 0
		},
	}
	err := comp.waitForNoOngoingReassignments("--bootstrap-server 127.0.0.1:9092")
	if err == nil || !strings.Contains(err.Error(), "ongoing partition reassignments did not complete") {
		t.Fatalf("expected timeout error for stuck ongoing reassignment, got: %v", err)
	}
}

func TestRunUnregisterWorkflow_RefreshesEndpointsAfterWaitingOngoingReassignment(t *testing.T) {
	t.Run("target broker restarts to unfenced during ongoing reassignment wait", func(t *testing.T) {
		stateFile := filepath.Join(t.TempDir(), "refresh-unfenced.json")
		ongoingDone := false
		unregisterCalled := false
		listPolls := 0

		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath:    stateFile,
			maxRetries:       2,
			verifyMaxRetries: 3,
			retryInterval:    time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				state5 := "fenced"
				if ongoingDone {
					// Broker 5 unexpectedly restarted while waiting for ongoing reassignment
					state5 = "unfenced"
				}
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "5", Host: "127.0.0.2", State: state5, EndpointType: "broker"},
					{ID: "6", Host: "127.0.0.3", State: "unfenced", EndpointType: "broker"},
				}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				if strings.Contains(cmd, " --list ") {
					listPolls++
					if listPolls == 1 {
						return "Current partition reassignments:\nlate_topic-0: replicas: 4,6,5. adding: 6. removing: 5.", "", 0
					}
					ongoingDone = true
					return "No partition reassignments found.", "", 0
				}
				unregisterCalled = true
				return "", "", 0
			},
		}

		err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
		if err == nil || !strings.Contains(err.Error(), "did not become fenced") || !strings.Contains(err.Error(), "5") {
			t.Fatalf("expected error detecting restarted unfenced target broker after reassignment wait, got: %v", err)
		}
		if unregisterCalled {
			t.Fatal("unregister must NOT be called when target broker restarted to unfenced during reassignment wait")
		}
	})

	t.Run("surviving broker becomes fenced during ongoing reassignment wait", func(t *testing.T) {
		stateFile := filepath.Join(t.TempDir(), "refresh-surviving.json")
		ongoingDone := false
		unregisterCalled := false
		listPolls := 0

		comp := &UnregisterBrokerComp{
			Params: &UnregisterBrokerParams{
				Host:           "127.0.0.1",
				ExcludeBrokers: []string{"127.0.0.2"},
			},
			stateFilePath:    stateFile,
			maxRetries:       2,
			verifyMaxRetries: 3,
			retryInterval:    time.Millisecond,
			listEndpointsFn: func() ([]kafkautil.KraftEndpoint, error) {
				state6 := "unfenced"
				if ongoingDone {
					// Surviving broker 6 failed while waiting for ongoing reassignment -> only 2 surviving left for RF=3
					state6 = "fenced"
				}
				return []kafkautil.KraftEndpoint{
					{ID: "4", Host: "127.0.0.1", State: "unfenced", EndpointType: "broker"},
					{ID: "5", Host: "127.0.0.2", State: "fenced", EndpointType: "broker"},
					{ID: "6", Host: "127.0.0.3", State: state6, EndpointType: "broker"},
					{ID: "7", Host: "127.0.0.4", State: "unfenced", EndpointType: "broker"},
				}, nil
			},
			getResidualsFn: func(endpoint string, targetIDSet map[string]bool) ([]kafkautil.TopicPartitionAssignment, error) {
				return []kafkautil.TopicPartitionAssignment{
					{Topic: "rf3_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5, 7}, ISR: []int{4, 7}},
				}, nil
			},
			execFn: func(cmd string) (string, string, int) {
				if strings.Contains(cmd, " --list ") {
					listPolls++
					if listPolls == 1 {
						return "Current partition reassignments:\nother_topic-0: replicas: 4,7,5. adding: 7. removing: 5.", "", 0
					}
					ongoingDone = true
					return "No partition reassignments found.", "", 0
				}
				unregisterCalled = true
				return "", "", 0
			},
		}

		err := comp.runUnregisterWorkflow("127.0.0.1:9092", false, "")
		if err == nil || !strings.Contains(err.Error(), "insufficient surviving unfenced brokers") {
			t.Fatalf("expected insufficient surviving brokers error using refreshed endpoints, got: %v", err)
		}
		if unregisterCalled {
			t.Fatal("unregister must NOT be called when surviving broker failed during reassignment wait")
		}
	})
}
