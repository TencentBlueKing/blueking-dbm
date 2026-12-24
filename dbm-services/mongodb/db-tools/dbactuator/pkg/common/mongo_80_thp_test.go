package common

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestMongoNeeds80THP(t *testing.T) {
	cases := []struct {
		version string
		want    bool
	}{
		{"8.0", true},
		{"8.0.32", true},
		{"mongodb-8.0.4", true},
		{"MongoDB-8.0", true},
		{"Mongodb-8.0.1", true},
		{"MONGODB-8.0.4", true},
		{"9.0.0", true},
		{"7.0.14", false},
		{"mongodb-7.0", false},
		{"4.4.29", false},
		{"", false},
		{"invalid", false},
	}
	for _, tc := range cases {
		t.Run(tc.version, func(t *testing.T) {
			if got := MongoNeeds80THP(tc.version); got != tc.want {
				t.Fatalf("MongoNeeds80THP(%q)=%v, want %v", tc.version, got, tc.want)
			}
		})
	}
}

func TestInsertMongo80THPRcLocalCases(t *testing.T) {
	scriptPath := "/etc/mongodb/mongo-80-thp.sh"
	wantLine := formatMongo80THPRcLocalLine(scriptPath)

	t.Run("before trailing exit 0 and idempotent", func(t *testing.T) {
		orig := "#!/bin/bash\ntouch /var/lock/subsys/local\nexit 0\n"
		updated, changed := insertMongo80THPRcLocal(orig, scriptPath)
		if !changed {
			t.Fatalf("expected changed=true on first insert")
		}
		want := "#!/bin/bash\ntouch /var/lock/subsys/local\n" + wantLine + "\nexit 0\n"
		if updated != want {
			t.Fatalf("updated=\n%s\nwant=\n%s", updated, want)
		}
		again, changed := insertMongo80THPRcLocal(updated, scriptPath)
		if changed || again != updated {
			t.Fatalf("expected idempotent second insert, changed=%v, content=\n%s", changed, again)
		}
	})

	t.Run("without exit 0 appends to end", func(t *testing.T) {
		orig := "#!/bin/bash\ntouch /var/lock/subsys/local\n"
		updated, changed := insertMongo80THPRcLocal(orig, scriptPath)
		if !changed {
			t.Fatalf("expected changed=true")
		}
		want := "#!/bin/bash\ntouch /var/lock/subsys/local\n" + wantLine + "\n"
		if updated != want {
			t.Fatalf("updated=\n%s\nwant=\n%s", updated, want)
		}
	})

	t.Run("empty file initializes shebang and exit 0", func(t *testing.T) {
		updated, changed := insertMongo80THPRcLocal("", scriptPath)
		if !changed {
			t.Fatalf("expected changed=true")
		}
		want := "#!/bin/bash\n" + wantLine + "\nexit 0\n"
		if updated != want {
			t.Fatalf("updated=\n%s\nwant=\n%s", updated, want)
		}
	})

	t.Run("commented entry does not block insertion", func(t *testing.T) {
		orig := "#!/bin/bash\n# /etc/mongodb/mongo-80-thp.sh\nexit 0\n"
		updated, changed := insertMongo80THPRcLocal(orig, scriptPath)
		if !changed {
			t.Fatalf("expected commented entry to still trigger insert")
		}
		want := "#!/bin/bash\n# /etc/mongodb/mongo-80-thp.sh\n" + wantLine + "\nexit 0\n"
		if updated != want {
			t.Fatalf("updated=\n%s\nwant=\n%s", updated, want)
		}
	})

	t.Run("inserts before first top-level exit in middle", func(t *testing.T) {
		orig := "#!/bin/bash\necho init\nexit $?\necho unreachable\n"
		updated, changed := insertMongo80THPRcLocal(orig, scriptPath)
		if !changed {
			t.Fatalf("expected changed=true")
		}
		want := "#!/bin/bash\necho init\n" + wantLine + "\nexit $?\necho unreachable\n"
		if updated != want {
			t.Fatalf("updated=\n%s\nwant=\n%s", updated, want)
		}
	})

	t.Run("ignores indented exit inside if block", func(t *testing.T) {
		orig := "#!/bin/bash\nif [ -f /etc/foo ]; then\n    exit 1\nfi\ntouch /var/lock/subsys/local\n"
		updated, changed := insertMongo80THPRcLocal(orig, scriptPath)
		if !changed {
			t.Fatalf("expected changed=true")
		}
		want := orig + wantLine + "\n"
		if updated != want {
			t.Fatalf("updated=\n%s\nwant=\n%s", updated, want)
		}
	})
}

func TestResolveRcLocalPathFrom(t *testing.T) {
	dir := t.TempDir()
	realFile := filepath.Join(dir, "rc.d.rc.local")
	if err := os.WriteFile(realFile, []byte("#!/bin/bash\n"), 0755); err != nil {
		t.Fatalf("write realFile: %v", err)
	}
	goodLink := filepath.Join(dir, "good-rc.local")
	if err := os.Symlink(realFile, goodLink); err != nil {
		t.Fatalf("create good symlink: %v", err)
	}
	badLink := filepath.Join(dir, "bad-rc.local")
	if err := os.Symlink(filepath.Join(dir, "missing"), badLink); err != nil {
		t.Fatalf("create bad symlink: %v", err)
	}

	got := resolveRcLocalPathFrom([]string{goodLink, realFile}, "/fallback")
	if got != realFile {
		t.Fatalf("good symlink resolved=%s, want %s", got, realFile)
	}
	got = resolveRcLocalPathFrom([]string{badLink, realFile}, "/fallback")
	if got != realFile {
		t.Fatalf("bad symlink should fall through to %s, got %s", realFile, got)
	}
	got = resolveRcLocalPathFrom([]string{badLink}, "/fallback")
	if got != "/fallback" {
		t.Fatalf("only bad symlink should return fallback, got %s", got)
	}
}

func TestWriteMongo80THPScriptRestoresExecutableMode(t *testing.T) {
	dir := t.TempDir()
	scriptPath := filepath.Join(dir, mongo80THPScriptName)
	if err := os.WriteFile(scriptPath, []byte("old"), 0644); err != nil {
		t.Fatalf("seed 0644 script: %v", err)
	}
	if err := writeMongo80THPScript(scriptPath); err != nil {
		t.Fatalf("writeMongo80THPScript: %v", err)
	}
	info, err := os.Stat(scriptPath)
	if err != nil {
		t.Fatalf("stat script: %v", err)
	}
	if info.Mode().Perm()&0111 == 0 {
		t.Fatalf("expected executable script mode, got %o", info.Mode().Perm())
	}
}

func TestEnsureMongo80THPSkipsLegacyVersion(t *testing.T) {
	if err := EnsureMongo80THP(nil, "7.0.14"); err != nil {
		t.Fatalf("legacy version should skip: %v", err)
	}
}

func TestEnsureMongo80THPInstallsScriptAndRcLocal(t *testing.T) {
	dir := t.TempDir()
	opts := mongo80THPOptions{
		ScriptPath:  filepath.Join(dir, mongo80THPScriptName),
		RcLocalPath: filepath.Join(dir, "rc.local"),
		SkipApply:   true,
	}
	if err := ensureMongo80THP(nil, "8.0.32", opts); err != nil {
		t.Fatalf("ensureMongo80THP: %v", err)
	}

	script, err := os.ReadFile(opts.ScriptPath)
	if err != nil {
		t.Fatalf("read script: %v", err)
	}
	for _, want := range []string{
		`export PATH=/usr/sbin:/sbin:/usr/bin:/bin:$PATH`,
		`ORIG_FILE=/etc/mongodb/thp.orig`,
		`echo always > "$THP/enabled"`,
		`grep -qw 'defer+madvise' "$THP/defrag"`,
		`echo 0 > "$THP/khugepaged/max_ptes_none"`,
		`sysctl -w vm.overcommit_memory=1`,
		`/etc/sysctl.d/99-mongodb80.conf`,
		`mongod/mongos`,
	} {
		if !strings.Contains(string(script), want) {
			t.Fatalf("script missing %q", want)
		}
	}

	if err := ensureMongo80THP(nil, "8.0.32", opts); err != nil {
		t.Fatalf("second ensureMongo80THP: %v", err)
	}
	rcLocal, err := os.ReadFile(opts.RcLocalPath)
	if err != nil {
		t.Fatalf("read rc.local: %v", err)
	}
	if got := strings.Count(string(rcLocal), mongo80THPRcMarker); got != 1 {
		t.Fatalf("rc.local marker count=%d, want 1, content=%s", got, rcLocal)
	}
}

func TestMongo80THPScriptPath(t *testing.T) {
	if got := Mongo80THPScriptPath(); got != "/etc/mongodb/mongo-80-thp.sh" {
		t.Fatalf("Mongo80THPScriptPath=%s", got)
	}
}
