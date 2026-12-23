package kafka

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestIsKRaftCluster(t *testing.T) {
	dir := t.TempDir()

	zkConf := filepath.Join(dir, "zk-server.properties")
	if err := os.WriteFile(zkConf, []byte("broker.id=1\nzookeeper.connect=127.0.0.1:2181/\n"), 0644); err != nil {
		t.Fatal(err)
	}
	if isKRaftCluster(zkConf, "3.8.0") {
		t.Fatal("expected 3.8.0 ZK config to be non-KRaft")
	}
	if isKRaftCluster(zkConf, "2.4.0") {
		t.Fatal("expected 2.4.0 ZK config to be non-KRaft")
	}

	kraftConf := filepath.Join(dir, "kraft-server.properties")
	if err := os.WriteFile(kraftConf, []byte("node.id=4\nprocess.roles=broker\n"), 0644); err != nil {
		t.Fatal(err)
	}
	if !isKRaftCluster(kraftConf, "4.1.0") {
		t.Fatal("expected 4.1.0 KRaft config to be KRaft")
	}
	if !isKRaftCluster(kraftConf, "3.8.0") {
		t.Fatal("expected 3.8.0 config with process.roles to be KRaft")
	}

	// Missing config falls back to version >= 4.0.0
	missing := filepath.Join(dir, "missing.properties")
	if !isKRaftCluster(missing, "4.1.0") {
		t.Fatal("expected missing config with version 4.1.0 to fall back to KRaft")
	}
	if isKRaftCluster(missing, "3.8.0") {
		t.Fatal("expected missing config with version 3.8.0 to fall back to non-KRaft")
	}
}

func TestShouldUseBootstrapForTopics(t *testing.T) {
	tests := []struct {
		name          string
		isKRaft       bool
		topicBinHasZk bool
		want          bool
	}{
		{name: "2.4 ZK with --zookeeper", isKRaft: false, topicBinHasZk: true, want: false},
		{name: "3.8 ZK without --zookeeper", isKRaft: false, topicBinHasZk: false, want: true},
		{name: "4.1 KRaft without --zookeeper", isKRaft: true, topicBinHasZk: false, want: true},
		{name: "KRaft forces bootstrap even if flag matched", isKRaft: true, topicBinHasZk: true, want: true},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if got := shouldUseBootstrapForTopics(tc.isKRaft, tc.topicBinHasZk); got != tc.want {
				t.Fatalf("shouldUseBootstrapForTopics(%v, %v) = %v, want %v", tc.isKRaft, tc.topicBinHasZk, got, tc.want)
			}
		})
	}
}

func TestPrepareClientProperties(t *testing.T) {
	dir := t.TempDir()
	jaasPath := filepath.Join(dir, "jaas.conf")
	clientPropsPath := filepath.Join(dir, "client.properties")
	jaasContent := `KafkaServer {
  org.apache.kafka.common.security.scram.ScramLoginModule required
  username="admin"
  password="secret";
};`
	if err := os.WriteFile(jaasPath, []byte(jaasContent), 0644); err != nil {
		t.Fatal(err)
	}

	// no_security=1 (PLAINTEXT) even with leftover JAAS file -> must return (false, nil) and NOT create client.properties
	plainCfg := filepath.Join(dir, "plain-server.properties")
	plainContent := `process.roles=broker
listeners=BROKER://127.0.0.1:9092
advertised.listeners=BROKER://127.0.0.1:9092
listener.security.protocol.map=CONTROLLER:PLAINTEXT,BROKER:PLAINTEXT
`
	if err := os.WriteFile(plainCfg, []byte(plainContent), 0644); err != nil {
		t.Fatal(err)
	}
	hasProps, err := prepareClientProperties(plainCfg, jaasPath, clientPropsPath)
	if err != nil {
		t.Fatalf("unexpected error for no_security cluster: %v", err)
	}
	if hasProps {
		t.Fatal("expected hasProps=false for PLAINTEXT cluster even when JAAS file exists")
	}
	if _, statErr := os.Stat(clientPropsPath); !os.IsNotExist(statErr) {
		t.Fatal("expected client.properties NOT to be created for PLAINTEXT cluster")
	}

	// SASL enabled + JAAS exists -> generates client.properties and returns (true, nil)
	saslCfg := filepath.Join(dir, "sasl-server.properties")
	saslContent := `process.roles=broker
listeners=BROKER://127.0.0.1:9092
advertised.listeners=BROKER://127.0.0.1:9092
listener.security.protocol.map=CONTROLLER:PLAINTEXT,BROKER:SASL_PLAINTEXT
sasl.enabled.mechanisms=SCRAM-SHA-512
`
	if err := os.WriteFile(saslCfg, []byte(saslContent), 0644); err != nil {
		t.Fatal(err)
	}
	hasProps, err = prepareClientProperties(saslCfg, jaasPath, clientPropsPath)
	if err != nil {
		t.Fatalf("unexpected error for SASL cluster: %v", err)
	}
	if !hasProps {
		t.Fatal("expected hasProps=true for SASL cluster")
	}
	raw, err := os.ReadFile(clientPropsPath)
	if err != nil {
		t.Fatalf("client.properties not created: %v", err)
	}
	if !strings.Contains(string(raw), `username="admin"`) || !strings.Contains(string(raw), `password="secret"`) {
		t.Fatalf("unexpected client.properties content: %s", string(raw))
	}

	// SASL enabled + neither JAAS nor client.properties exists -> must return explicit error
	if _, err := prepareClientProperties(
		saslCfg,
		filepath.Join(dir, "missing-jaas.conf"),
		filepath.Join(dir, "missing-client.properties"),
	); err == nil {
		t.Fatal("expected error when SASL is enabled but no credentials file exists")
	}
}

func TestBuildBootstrapEndpoint(t *testing.T) {
	withAuth := buildBootstrapEndpoint("127.0.0.1:9092", true, "--command-config", "/data/kafkaenv/kafka/client.properties")
	wantWithAuth := "--bootstrap-server '127.0.0.1:9092' --command-config '/data/kafkaenv/kafka/client.properties'"
	if withAuth != wantWithAuth {
		t.Fatalf("got %s, want %s", withAuth, wantWithAuth)
	}

	noAuth := buildBootstrapEndpoint("127.0.0.1:9092", false, "--command-config", "/data/kafkaenv/kafka/client.properties")
	wantNoAuth := "--bootstrap-server '127.0.0.1:9092'"
	if noAuth != wantNoAuth {
		t.Fatalf("got %s, want %s", noAuth, wantNoAuth)
	}
}

func TestBuildListEndpointsCmd_ArgumentOrder(t *testing.T) {
	// kafka-cluster.sh 要求子命令 list-endpoints 必须在 --bootstrap-server 之前
	cmd := buildListEndpointsCmd(
		"/data/kafkaenv/kafka/bin/kafka-cluster.sh",
		"127.0.0.1:9092",
		true,
		true,
		"/data/kafkaenv/kafka/client.properties",
	)
	want := "/data/kafkaenv/kafka/bin/kafka-cluster.sh list-endpoints " +
		"--bootstrap-server '127.0.0.1:9092' --include-fenced-brokers " +
		"--config '/data/kafkaenv/kafka/client.properties'"
	if cmd != want {
		t.Fatalf("got:  %s\nwant: %s", cmd, want)
	}

	cmdNoFencedNoAuth := buildListEndpointsCmd(
		"/data/kafkaenv/kafka/bin/kafka-cluster.sh",
		"127.0.0.1:9092",
		false,
		false,
		"/data/kafkaenv/kafka/client.properties",
	)
	wantFallback := "/data/kafkaenv/kafka/bin/kafka-cluster.sh list-endpoints --bootstrap-server '127.0.0.1:9092'"
	if cmdNoFencedNoAuth != wantFallback {
		t.Fatalf("got:  %s\nwant: %s", cmdNoFencedNoAuth, wantFallback)
	}
}

func TestWaitForBrokerDataDirsEmpty(t *testing.T) {
	// Empty on first check -> returns immediately without waiting
	calls := 0
	empty, err := waitForBrokerDataDirsEmpty(func() (bool, error) {
		calls++
		return true, nil
	}, 50*time.Millisecond, 10*time.Millisecond)
	if err != nil || !empty || calls != 1 {
		t.Fatalf("expected immediate empty on call 1, got empty=%v err=%v calls=%d", empty, err, calls)
	}

	// Becomes empty on 3rd check
	calls = 0
	empty, err = waitForBrokerDataDirsEmpty(func() (bool, error) {
		calls++
		return calls >= 3, nil
	}, 200*time.Millisecond, 5*time.Millisecond)
	if err != nil || !empty || calls != 3 {
		t.Fatalf("expected empty on call 3, got empty=%v err=%v calls=%d", empty, err, calls)
	}

	// Never becomes empty -> times out and returns false, nil
	empty, err = waitForBrokerDataDirsEmpty(func() (bool, error) {
		return false, nil
	}, 20*time.Millisecond, 5*time.Millisecond)
	if err != nil || empty {
		t.Fatalf("expected false, nil on timeout, got empty=%v err=%v", empty, err)
	}
}

func TestIsIncludeFencedUnsupportedErr(t *testing.T) {
	tests := []struct {
		name string
		out  string
		err  error
		want bool
	}{
		{
			name: "argparse4j unrecognized arguments for include-fenced-brokers",
			out:  "usage: kafka-cluster list-endpoints ...\nkafka-cluster list-endpoints: error: unrecognized arguments: '--include-fenced-brokers'",
			err:  errors.New("exit status 2"),
			want: true,
		},
		{
			name: "joptsimple not a recognized option for include-fenced-brokers",
			out:  "Exception in thread \"main\" joptsimple.UnrecognizedOptionException: include-fenced-brokers is not a recognized option",
			err:  errors.New("exit status 1"),
			want: true,
		},
		{
			name: "unknown option for include-fenced-brokers",
			out:  "unknown option: --include-fenced-brokers",
			err:  errors.New("exit status 1"),
			want: true,
		},
		{
			name: "UnknownHostException must NOT trigger fallback",
			out:  "java.net.UnknownHostException: kafka-node.local",
			err:  errors.New("exit status 1"),
			want: false,
		},
		{
			name: "UnknownServerException must NOT trigger fallback",
			out:  "org.apache.kafka.common.errors.UnknownServerException: The server experienced an unexpected error",
			err:  errors.New("exit status 1"),
			want: false,
		},
		{
			name: "network timeout must NOT trigger fallback",
			out:  "org.apache.kafka.common.errors.TimeoutException: Timed out waiting for a node assignment",
			err:  errors.New("exit status 1"),
			want: false,
		},
		{
			name: "unrecognized other flag must NOT trigger fallback",
			out:  "error: unrecognized arguments: '--some-other-flag'",
			err:  errors.New("exit status 2"),
			want: false,
		},
		{
			name: "nil error",
			out:  "unrecognized arguments: '--include-fenced-brokers'",
			err:  nil,
			want: false,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := isIncludeFencedUnsupportedErr(tt.out, tt.err); got != tt.want {
				t.Fatalf("isIncludeFencedUnsupportedErr(%q, %v) = %v, want %v", tt.out, tt.err, got, tt.want)
			}
		})
	}
}

func TestListKraftEndpointsWithExec(t *testing.T) {
	t.Run("strict mode never falls back even when include-fenced-brokers is unsupported", func(t *testing.T) {
		calls := 0
		_, err := listKraftEndpointsWithExec(func(cmd string) (string, error) {
			calls++
			if !strings.Contains(cmd, "--include-fenced-brokers") {
				t.Fatalf("strict mode must always pass --include-fenced-brokers, got: %s", cmd)
			}
			return "error: unrecognized arguments: '--include-fenced-brokers'", errors.New("exit status 2")
		}, "127.0.0.1:9092", false, "", false)
		if err == nil {
			t.Fatal("expected error in strict mode")
		}
		if calls != 1 {
			t.Fatalf("expected exactly 1 call in strict mode without fallback, got %d", calls)
		}
	})

	t.Run("fallback mode does NOT fall back on UnknownHostException", func(t *testing.T) {
		calls := 0
		_, err := listKraftEndpointsWithExec(func(cmd string) (string, error) {
			calls++
			return "java.net.UnknownHostException: broker-1", errors.New("exit status 1")
		}, "127.0.0.1:9092", false, "", true)
		if err == nil {
			t.Fatal("expected error on UnknownHostException")
		}
		if calls != 1 {
			t.Fatalf("expected 1 call without fallback on UnknownHostException, got %d", calls)
		}
	})

	t.Run("fallback mode retries without flag when include-fenced-brokers is explicitly unsupported", func(t *testing.T) {
		var cmds []string
		out, err := listKraftEndpointsWithExec(func(cmd string) (string, error) {
			cmds = append(cmds, cmd)
			if len(cmds) == 1 {
				return "kafka-cluster list-endpoints: error: unrecognized arguments: '--include-fenced-brokers'", errors.New("exit status 2")
			}
			return "ID  HOST  PORT  RACK  STATE  ENDPOINT_TYPE\n4   127.0.0.1  9092  null  unfenced  broker\n", nil
		}, "127.0.0.1:9092", false, "", true)
		if err != nil {
			t.Fatalf("expected fallback to succeed, got err=%v", err)
		}
		if len(cmds) != 2 {
			t.Fatalf("expected 2 calls (initial + fallback), got %d", len(cmds))
		}
		if !strings.Contains(cmds[0], "--include-fenced-brokers") {
			t.Fatalf("first call must include --include-fenced-brokers, got: %s", cmds[0])
		}
		if strings.Contains(cmds[1], "--include-fenced-brokers") {
			t.Fatalf("fallback call must omit --include-fenced-brokers, got: %s", cmds[1])
		}
		if !strings.Contains(out, "127.0.0.1") {
			t.Fatalf("unexpected fallback output: %s", out)
		}
	})
}
