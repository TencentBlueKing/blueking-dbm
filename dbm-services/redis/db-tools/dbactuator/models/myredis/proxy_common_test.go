package myredis

import "testing"

func TestParsePredixyInfoServers(t *testing.T) {
	tests := []struct {
		name string
		raw  string
		want []PredixyInfoServer
	}{
		{
			name: "without slots and with trailing blank line",
			raw: `# Servers
Server:1.1.1.1:30000
Role:master
Group:0
DC:0
CurrentIsFail:0
Connections:2

Server:2.2.2.2:30000
Role:slave
Group:0
DC:0
CurrentIsFail:1
Connections:0
`,
			want: []PredixyInfoServer{
				{Server: "1.1.1.1:30000", Slots: "", Role: "master", Group: "0", DC: "0", CurrentIsFail: 0, Connections: 2},
				{Server: "2.2.2.2:30000", Slots: "", Role: "slave", Group: "0", DC: "0", CurrentIsFail: 1, Connections: 0},
			},
		},
		{
			name: "with slots and no trailing blank line",
			raw: `# Servers
Server:1.1.1.1:30000
Slots:0-209999
Role:master
CurrentIsFail:0

Server:2.2.2.2:30000
slot:210000-419999
Role:master
CurrentIsFail:0`,
			want: []PredixyInfoServer{
				{Server: "1.1.1.1:30000", Slots: "0-209999", Role: "master", CurrentIsFail: 0},
				{Server: "2.2.2.2:30000", Slots: "210000-419999", Role: "master", CurrentIsFail: 0},
			},
		},
		{
			name: "multi-segment slots with whitespace",
			raw:  "# Servers\r\nServer: 1.1.1.1:30000\r\nSlots: 0-104999,210000-314999\r\nRole: master\r\nCurrentIsFail: 0\r\n",
			want: []PredixyInfoServer{
				{Server: "1.1.1.1:30000", Slots: "0-104999,210000-314999", Role: "master", CurrentIsFail: 0},
			},
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := ParsePredixyInfoServers(tc.raw)
			if len(got) != len(tc.want) {
				t.Fatalf("len=%d, want %d: %+v", len(got), len(tc.want), got)
			}
			for i := range tc.want {
				if *got[i] != tc.want[i] {
					t.Errorf("entry[%d]=%+v, want %+v", i, *got[i], tc.want[i])
				}
			}
		})
	}
}

func TestPredixyServersMD5(t *testing.T) {
	a := ParsePredixyInfoServers(`# Servers
Server:1.1.1.1:30000
Slots:0-209999
CurrentIsFail:0

Server:2.2.2.2:30000
Slots:210000-419999
CurrentIsFail:0
`)
	reordered := ParsePredixyInfoServers(`# Servers
Server:2.2.2.2:30000
Slots:210000-419999
CurrentIsFail:1

Server:1.1.1.1:30000
Slots:0-209999
CurrentIsFail:0
`)
	if PredixyServersMD5(a) != PredixyServersMD5(reordered) {
		t.Fatalf("md5 must ignore server order and CurrentIsFail: %s vs %s",
			PredixyServersMD5(a), PredixyServersMD5(reordered))
	}

	withNil := append([]*PredixyInfoServer{nil}, a...)
	if PredixyServersMD5(withNil) != PredixyServersMD5(a) {
		t.Fatalf("md5 must ignore nil entries")
	}

	diffSlots := ParsePredixyInfoServers(`# Servers
Server:1.1.1.1:30000
Slots:0-104999
CurrentIsFail:0

Server:2.2.2.2:30000
Slots:105000-419999
CurrentIsFail:0
`)
	if PredixyServersMD5(a) == PredixyServersMD5(diffSlots) {
		t.Fatalf("different slots must produce different md5")
	}

	noSlots := ParsePredixyInfoServers(`# Servers
Server:1.1.1.1:30000
CurrentIsFail:0

Server:2.2.2.2:30000
CurrentIsFail:0
`)
	if PredixyServersMD5(a) == PredixyServersMD5(noSlots) {
		t.Fatalf("empty slots vs populated slots must produce different md5")
	}
}
