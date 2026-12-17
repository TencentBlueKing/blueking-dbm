package mysqlcmd

import "testing"

func TestPrivMergeDBCommandRegistered(t *testing.T) {
	cmd := NewMysqlCommand()
	for _, c := range cmd.Commands() {
		if c.Name() != "priv-mergedb" {
			continue
		}
		if c.Use != "priv-mergedb" {
			t.Fatalf("use = %q, want priv-mergedb", c.Use)
		}
		return
	}
	t.Fatal("priv-mergedb command is not registered")
}
