package kafkautil

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestParseKraftEndpoints_WithAndWithoutRack(t *testing.T) {
	output := `
SLF4J: Failed to load class "org.slf4j.impl.StaticLoggerBinder".
ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
4          127.0.0.1     9092       126547 unfenced   broker
5          127.0.0.2     9092       92533  fenced     broker
6          127.0.0.3     9092              unfenced   broker
`
	eps, err := ParseKraftEndpoints(output)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(eps) != 3 {
		t.Fatalf("expected 3 endpoints, got %d: %+v", len(eps), eps)
	}
	if eps[0].ID != "4" || eps[0].Host != "127.0.0.1" || eps[0].Rack != "126547" || eps[0].State != "unfenced" || eps[0].EndpointType != "broker" {
		t.Fatalf("unexpected ep[0]: %+v", eps[0])
	}
	if eps[1].ID != "5" || eps[1].Host != "127.0.0.2" || eps[1].State != "fenced" {
		t.Fatalf("unexpected ep[1]: %+v", eps[1])
	}
	if eps[2].ID != "6" || eps[2].Host != "127.0.0.3" || eps[2].Rack != "" || eps[2].State != "unfenced" || eps[2].EndpointType != "broker" {
		t.Fatalf("unexpected ep[2]: %+v", eps[2])
	}

	// KraftBrokerIDByIP finds both unfenced and fenced brokers
	idFenced, err := KraftBrokerIDByIP(output, "127.0.0.2")
	if err != nil || idFenced != "5" {
		t.Fatalf("expected fenced broker id 5, got %q (err=%v)", idFenced, err)
	}

	// KraftUnfencedBrokerIDs excludes fenced broker 5
	unfenced, err := KraftUnfencedBrokerIDs(output)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	wantUnfenced := []string{"4", "6"}
	if !reflect.DeepEqual(unfenced, wantUnfenced) {
		t.Fatalf("unfenced ids = %v, want %v", unfenced, wantUnfenced)
	}
}

func TestParseKafkaVersion(t *testing.T) {
	tests := []struct {
		name   string
		output string
		want   string
		wantOK bool
	}{
		{
			name:   "plain 4.1.0",
			output: "4.1.0\n",
			want:   "4.1.0",
			wantOK: true,
		},
		{
			name:   "4.0.0 with commit suffix stripped so CompareVersion >= 4.0.0",
			output: "4.0.0 (Commit:77a89fcf8d7fa018)\n",
			want:   "4.0.0",
			wantOK: true,
		},
		{
			name: "version preceded by Jolokia and SLF4J noise",
			output: `
Could not start Jolokia agent: java.net.BindException: Address already in use
SLF4J: Failed to load class "org.slf4j.impl.StaticLoggerBinder".
3.8.0 (Commit:771b9576b00ecf5b)
`,
			want:   "3.8.0",
			wantOK: true,
		},
		{
			name:   "version with prerelease/custom suffix",
			output: "2.4.0-bkbase (Commit:abcdef)\n",
			want:   "2.4.0-bkbase",
			wantOK: true,
		},
		{
			name: "0.10.2 egrep warning and UnrecognizedOptionException must not match",
			output: `egrep: warning: egrep is obsolescent; using grep -E
egrep: warning: egrep is obsolescent; using grep -E
Exception in thread "main" joptsimple.UnrecognizedOptionException: version is not a recognized option
  at joptsimple.OptionException.unrecognizedOption(OptionException.java:108)
`,
			want:   "",
			wantOK: false,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got, ok := ParseKafkaVersion(tc.output)
			if ok != tc.wantOK || got != tc.want {
				t.Fatalf("ParseKafkaVersion() = (%q, %v), want (%q, %v)", got, ok, tc.want, tc.wantOK)
			}
		})
	}

	// Verify CompareVersion works as expected with stripped 4.0.0 and 4-segment 0.10.2.1
	if cmp := CompareVersion("4.0.0", "4.0.0"); cmp != 0 {
		t.Fatalf("CompareVersion(4.0.0, 4.0.0) = %d, want 0", cmp)
	}
	if cmp := CompareVersion("0.10.2.1", "4.0.0"); cmp >= 0 {
		t.Fatalf("CompareVersion(0.10.2.1, 4.0.0) = %d, want < 0", cmp)
	}
}

func TestDetectKafkaVersionFromLibs(t *testing.T) {
	t.Run("prefers main kafka jar over javadoc/sources/test/asc", func(t *testing.T) {
		root := t.TempDir()
		binPath := filepath.Join(root, "bin", "kafka-topics.sh")
		libsDir := filepath.Join(root, "libs")
		if err := os.MkdirAll(libsDir, 0755); err != nil {
			t.Fatal(err)
		}
		jars := []string{
			"kafka_2.12-0.10.2.1-javadoc.jar",
			"kafka_2.12-0.10.2.1-javadoc.jar.asc",
			"kafka_2.12-0.10.2.1-scaladoc.jar",
			"kafka_2.12-0.10.2.1-sources.jar",
			"kafka_2.12-0.10.2.1-test.jar",
			"kafka_2.12-0.10.2.1.jar.asc",
			"kafka_2.12-0.10.2.1.jar",
			"kafka-clients-0.10.2.1.jar",
		}
		for _, name := range jars {
			if err := os.WriteFile(filepath.Join(libsDir, name), nil, 0644); err != nil {
				t.Fatal(err)
			}
		}

		got, ok := detectKafkaVersionFromLibs(binPath)
		if !ok || got != "0.10.2.1" {
			t.Fatalf("detectKafkaVersionFromLibs() = (%q, %v), want (0.10.2.1, true)", got, ok)
		}
	})

	t.Run("falls back to kafka-clients jar", func(t *testing.T) {
		root := t.TempDir()
		binPath := filepath.Join(root, "bin", "kafka-topics.sh")
		libsDir := filepath.Join(root, "libs")
		if err := os.MkdirAll(libsDir, 0755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(libsDir, "kafka-clients-4.1.0.jar"), nil, 0644); err != nil {
			t.Fatal(err)
		}

		got, ok := detectKafkaVersionFromLibs(binPath)
		if !ok || got != "4.1.0" {
			t.Fatalf("detectKafkaVersionFromLibs() = (%q, %v), want (4.1.0, true)", got, ok)
		}
	})
}

func TestGetKafkaVersion_FallbackToLibsWhenVersionFlagUnsupported(t *testing.T) {
	root := t.TempDir()
	binDir := filepath.Join(root, "bin")
	libsDir := filepath.Join(root, "libs")
	if err := os.MkdirAll(binDir, 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(libsDir, 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(libsDir, "kafka_2.12-0.10.2.1.jar"), nil, 0644); err != nil {
		t.Fatal(err)
	}

	fakeBin := filepath.Join(binDir, "kafka-topics.sh")
	script := `#!/usr/bin/env bash
echo "egrep: warning: egrep is obsolescent; using grep -E" >&2
echo 'Exception in thread "main" joptsimple.UnrecognizedOptionException: version is not a recognized option' >&2
exit 1
`
	if err := os.WriteFile(fakeBin, []byte(script), 0755); err != nil {
		t.Fatal(err)
	}

	ver, err := GetKafkaVersion(fakeBin)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if ver != "0.10.2.1" {
		t.Fatalf("GetKafkaVersion() = %q, want 0.10.2.1", ver)
	}
}

func TestIsSASLAuthEnabled(t *testing.T) {
	tests := []struct {
		name    string
		content string
		want    bool
	}{
		{
			name: "kafka 4.1 BROKER with SASL_PLAINTEXT map",
			content: `process.roles=broker
listeners=BROKER://127.0.0.1:9092
advertised.listeners=BROKER://127.0.0.1:9092
listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT,BROKER:SASL_PLAINTEXT
sasl.enabled.mechanisms=SCRAM-SHA-512
`,
			want: true,
		},
		{
			name: "kafka 4.1 no_security BROKER with PLAINTEXT map",
			content: `process.roles=broker
listeners=BROKER://127.0.0.1:9092
advertised.listeners=BROKER://127.0.0.1:9092
listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT,BROKER:PLAINTEXT
`,
			want: false,
		},
		{
			name: "kafka 3.8 SASL_PLAINTEXT listener",
			content: `listeners=SASL_PLAINTEXT://127.0.0.1:9092
advertised.listeners=SASL_PLAINTEXT://127.0.0.1:9092
sasl.enabled.mechanisms=SCRAM-SHA-512
`,
			want: true,
		},
		{
			name: "kafka 3.8 no_security PLAINTEXT listener",
			content: `listeners=PLAINTEXT://127.0.0.1:9092
advertised.listeners=PLAINTEXT://127.0.0.1:9092
`,
			want: false,
		},
		{
			name: "combined node skips CONTROLLER and checks BROKER",
			content: `process.roles=broker,controller
listeners=BROKER://127.0.0.1:9092,CONTROLLER://127.0.0.1:9093
advertised.listeners=BROKER://127.0.0.1:9092
listener.security.protocol.map=CONTROLLER:PLAINTEXT,BROKER:SASL_PLAINTEXT
`,
			want: true,
		},
	}

	dir := t.TempDir()
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			cfg := filepath.Join(dir, tc.name+".properties")
			if err := os.WriteFile(cfg, []byte(tc.content), 0644); err != nil {
				t.Fatal(err)
			}
			got, err := IsSASLAuthEnabled(cfg)
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if got != tc.want {
				t.Fatalf("IsSASLAuthEnabled() = %v, want %v", got, tc.want)
			}
		})
	}
}

func TestKraftUnfencedBrokerIDByIP(t *testing.T) {
	output := `ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
2          127.0.0.4     9092       100    fenced     broker
4          127.0.0.1     9092       100    unfenced   broker
5          127.0.0.2     9092       100    fenced     broker
8          127.0.0.4     9092       100    unfenced   broker
`
	// Same IP with historical fenced id=2 and new unfenced id=8 -> must pick unfenced id=8
	id, err := KraftUnfencedBrokerIDByIP(output, "127.0.0.4")
	if err != nil || id != "8" {
		t.Fatalf("expected unfenced id=8 for 127.0.0.4, got (%q, %v)", id, err)
	}

	// Only fenced broker -> must fail explicitly
	if _, err := KraftUnfencedBrokerIDByIP(output, "127.0.0.2"); err == nil {
		t.Fatal("expected error when IP only has fenced broker")
	}

	// Missing IP -> must fail
	if _, err := KraftUnfencedBrokerIDByIP(output, "127.0.0.99"); err == nil {
		t.Fatal("expected error when IP is absent")
	}
}

func TestKraftBrokerIDByIP_PrefersUnfencedAndRejectsAmbiguousFenced(t *testing.T) {
	output := `ID         HOST          PORT       RACK   STATE      ENDPOINT_TYPE
2          127.0.0.4     9092       100    fenced     broker
8          127.0.0.4     9092       100    unfenced   broker
5          127.0.0.2     9092       100    fenced     broker
10         127.0.0.9     9092       100    fenced     broker
11         127.0.0.9     9092       100    fenced     broker
`
	// Same IP with historical fenced id=2 and live unfenced id=8 -> must pick unfenced id=8
	id, err := KraftBrokerIDByIP(output, "127.0.0.4")
	if err != nil || id != "8" {
		t.Fatalf("expected unfenced id=8 for 127.0.0.4, got (%q, %v)", id, err)
	}

	// Single fenced broker (offline old broker) -> fallback succeeds
	idFenced, err := KraftBrokerIDByIP(output, "127.0.0.2")
	if err != nil || idFenced != "5" {
		t.Fatalf("expected unique fenced id=5 for 127.0.0.2, got (%q, %v)", idFenced, err)
	}

	// Multiple fenced brokers with no unfenced broker -> ambiguous, must error
	if _, err := KraftBrokerIDByIP(output, "127.0.0.9"); err == nil {
		t.Fatal("expected error for ambiguous multiple fenced brokers on same IP")
	}
}

func TestParseOrphanPartitionAssignments(t *testing.T) {
	describeOutput := `
Topic: clean_topic	TopicId: id1	PartitionCount: 1	ReplicationFactor: 2	Configs:
	Topic: clean_topic	Partition: 0	Leader: 4	Replicas: 4,6	Isr: 4,6
Topic: orphan_topic	TopicId: id2	PartitionCount: 2	ReplicationFactor: 2	Configs:
	Topic: orphan_topic	Partition: 0	Leader: 4	Replicas: 4,5	Isr: 4
	Topic: orphan_topic	Partition: 1	Leader: none	Replicas: 5,9	Isr: 
`
	registered := map[string]bool{"4": true, "6": true, "7": true}
	parts, orphanIDs := ParseOrphanPartitionAssignments(describeOutput, registered)
	wantParts := []TopicPartitionAssignment{
		{Topic: "orphan_topic", Partition: 0, Leader: 4, Replicas: []int{4, 5}, ISR: []int{4}},
		{Topic: "orphan_topic", Partition: 1, Leader: -1, Replicas: []int{5, 9}, ISR: nil},
	}
	wantOrphans := []string{"5", "9"}
	if !reflect.DeepEqual(parts, wantParts) {
		t.Fatalf("orphan partitions = %+v, want %+v", parts, wantParts)
	}
	if !reflect.DeepEqual(orphanIDs, wantOrphans) {
		t.Fatalf("orphan IDs = %v, want %v", orphanIDs, wantOrphans)
	}
}

func TestParseResidualPartitionAssignments(t *testing.T) {
	describeOutput := `
Topic: big_topic	TopicId: id1	PartitionCount: 3	ReplicationFactor: 2	Configs:
	Topic: big_topic	Partition: 0	Leader: 4	Replicas: 4,6	Isr: 4,6
	Topic: big_topic	Partition: 1	Leader: 4	Replicas: 4,5,6	Isr: 4,6
	Topic: big_topic	Partition: 2	Leader: 6	Replicas: 6,4	Isr: 6,4
Topic: new_topic	TopicId: id2	PartitionCount: 2	ReplicationFactor: 2	Configs:
	Topic: new_topic	Partition: 0	Leader: none	Replicas: 5,6	Isr: 6
	Topic: new_topic	Partition: 1	Leader: 6	Replicas: 6,4	Isr: 6,4
`
	got := ParseResidualPartitionAssignments(describeOutput, map[string]bool{"5": true})
	want := []TopicPartitionAssignment{
		{Topic: "big_topic", Partition: 1, Leader: 4, Replicas: []int{4, 5, 6}, ISR: []int{4, 6}},
		{Topic: "new_topic", Partition: 0, Leader: -1, Replicas: []int{5, 6}, ISR: []int{6}},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("ParseResidualPartitionAssignments = %+v, want %+v", got, want)
	}
}

func TestCreateServerPropertiesFile_ReplicaFetchPlaceholders(t *testing.T) {
	jsonCfg := []byte(`{
		"num.network.threads": "{{.NumNetWorkThreads}}",
		"num.io.threads": "{{.NumIOThreads}}",
		"num.replica.fetchers": "{{.NumReplicaFetchers}}",
		"replica.fetch.max.bytes": "{{.ReplicaFetchMaxBytes}}",
		"replica.fetch.response.max.bytes": "{{.ReplicaFetchResponseMaxBytes}}",
		"replica.socket.receive.buffer.bytes": "-1",
		"socket.send.buffer.bytes": "-1",
		"socket.receive.buffer.bytes": "-1",
		"replica.lag.time.max.ms": "30000"
	}`)
	outPath := filepath.Join(t.TempDir(), "server.properties")
	data := TemplateData{
		NumNetWorkThreads:            8,
		NumIOThreads:                 16,
		NumReplicaFetchers:           4,
		ReplicaFetchMaxBytes:         33554432,
		ReplicaFetchResponseMaxBytes: 104857600,
	}
	if err := CreateServerPropertiesFile(jsonCfg, data, outPath); err != nil {
		t.Fatalf("CreateServerPropertiesFile failed: %v", err)
	}
	raw, err := os.ReadFile(outPath)
	if err != nil {
		t.Fatalf("read rendered file: %v", err)
	}
	got := string(raw)
	for _, want := range []string{
		"num.network.threads=8\n",
		"num.io.threads=16\n",
		"num.replica.fetchers=4\n",
		"replica.fetch.max.bytes=33554432\n",
		"replica.fetch.response.max.bytes=104857600\n",
		"replica.socket.receive.buffer.bytes=-1\n",
		"socket.send.buffer.bytes=-1\n",
		"socket.receive.buffer.bytes=-1\n",
		"replica.lag.time.max.ms=30000\n",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("rendered server.properties missing %q, got:\n%s", want, got)
		}
	}

	// Explicit numeric override in dbconfig must be preserved verbatim
	overrideCfg := []byte(`{"replica.fetch.max.bytes": "67108864", "replica.fetch.response.max.bytes": "134217728"}`)
	overridePath := filepath.Join(t.TempDir(), "override.properties")
	if err := CreateServerPropertiesFile(overrideCfg, data, overridePath); err != nil {
		t.Fatalf("CreateServerPropertiesFile override failed: %v", err)
	}
	overrideRaw, err := os.ReadFile(overridePath)
	if err != nil {
		t.Fatalf("read override file: %v", err)
	}
	if !strings.Contains(string(overrideRaw), "replica.fetch.max.bytes=67108864\n") ||
		!strings.Contains(string(overrideRaw), "replica.fetch.response.max.bytes=134217728\n") {
		t.Fatalf("expected explicit override values preserved, got:\n%s", string(overrideRaw))
	}
}
