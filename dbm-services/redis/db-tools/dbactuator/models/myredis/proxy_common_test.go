package myredis

import "testing"

func TestParsePredixyInfoServers(t *testing.T) {
	tests := []struct {
		name string
		raw  string
		want []PredixyInfoServer
	}{
		{
			name: "without slots",
			raw:  "# Servers\nServer:1.1.1.1:30000\nRole:master\nCurrentIsFail:0\nConnections:2\n\nServer:2.2.2.2:30000\nRole:slave\nCurrentIsFail:1\n",
			want: []PredixyInfoServer{
				{Server: "1.1.1.1:30000", Role: "master", CurrentIsFail: 0, Connections: 2},
				{Server: "2.2.2.2:30000", Role: "slave", CurrentIsFail: 1},
			},
		},
		{
			name: "with Slots and lowercase slot plus multi-segment CRLF",
			raw:  "# Servers\r\nServer: 1.1.1.1:30000\r\nSlots: 0-104999,210000-314999\r\nCurrentIsFail: 0\r\n\r\nServer:2.2.2.2:30000\r\nslot:315000-419999\r\nCurrentIsFail:0",
			want: []PredixyInfoServer{
				{Server: "1.1.1.1:30000", Slots: "0-104999,210000-314999"},
				{Server: "2.2.2.2:30000", Slots: "315000-419999"},
			},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := ParsePredixyInfoServers(tc.raw)
			if len(got) != len(tc.want) {
				t.Fatalf("len=%d, want %d", len(got), len(tc.want))
			}
			for i := range tc.want {
				if *got[i] != tc.want[i] {
					t.Errorf("[%d]=%+v, want %+v", i, *got[i], tc.want[i])
				}
			}
		})
	}
}

func TestPredixyServersMD5(t *testing.T) {
	a := []*PredixyInfoServer{
		{Server: "1.1.1.1:30000", Slots: "0-209999", CurrentIsFail: 0},
		{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 0},
	}
	reordered := []*PredixyInfoServer{
		nil,
		{Server: "2.2.2.2:30000", Slots: "210000-419999", CurrentIsFail: 1},
		{Server: "1.1.1.1:30000", Slots: "0-209999", CurrentIsFail: 0},
	}
	if PredixyServersMD5(a) != PredixyServersMD5(reordered) {
		t.Fatalf("md5 must ignore order, nil, and CurrentIsFail")
	}

	diffSlots := []*PredixyInfoServer{
		{Server: "1.1.1.1:30000", Slots: "0-104999"},
		{Server: "2.2.2.2:30000", Slots: "105000-419999"},
	}
	if PredixyServersMD5(a) == PredixyServersMD5(diffSlots) {
		t.Fatalf("different slots must produce different md5")
	}
}
