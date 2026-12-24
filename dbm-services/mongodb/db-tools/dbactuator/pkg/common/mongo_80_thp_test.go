package common

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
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
		fmt.Sprintf(`MAX_MAP_COUNT_MIN=%d`, mongo80MaxMapCount),
		`sysctl -w "vm.max_map_count=$MAX_MAP_COUNT_MIN"`,
		`vm.max_map_count = $EFFECTIVE_MAX_MAP_COUNT`,
		`VM_MAX_MAP_COUNT=`,
		`flock -x 9`,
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

type mongo80THPScriptEnv struct {
	root       string
	thp        string
	proc       string
	etcMongo   string
	sysctlDir  string
	sysctlLog  string
	scriptPath string
}

func setupMongo80THPScriptEnv(t *testing.T, maxMapCount string) mongo80THPScriptEnv {
	t.Helper()
	root := t.TempDir()
	env := mongo80THPScriptEnv{
		root:       root,
		thp:        filepath.Join(root, "thp"),
		proc:       filepath.Join(root, "proc"),
		etcMongo:   filepath.Join(root, "etc_mongodb"),
		sysctlDir:  filepath.Join(root, "sysctl.d"),
		sysctlLog:  filepath.Join(root, "sysctl.log"),
		scriptPath: filepath.Join(root, mongo80THPScriptName),
	}
	if err := os.MkdirAll(filepath.Join(env.thp, "khugepaged"), 0755); err != nil {
		t.Fatalf("mkdir thp: %v", err)
	}
	if err := os.MkdirAll(env.proc, 0755); err != nil {
		t.Fatalf("mkdir proc: %v", err)
	}
	write := func(path, content string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(content), 0644); err != nil {
			t.Fatalf("write %s: %v", path, err)
		}
	}
	write(filepath.Join(env.thp, "enabled"), "always [madvise] never\n")
	write(filepath.Join(env.thp, "defrag"), "always defer defer+madvise [madvise] never\n")
	write(filepath.Join(env.thp, "khugepaged", "max_ptes_none"), "511\n")
	write(filepath.Join(env.proc, "overcommit_memory"), "0\n")
	write(filepath.Join(env.proc, "max_map_count"), maxMapCount+"\n")

	fakeSysctl := filepath.Join(root, "sysctl")
	script := fmt.Sprintf(`#!/bin/sh
echo "$@" >> %s
if [ "$1" = "-w" ]; then
    key=${2%%%%=*}
    val=${2#*=}
    case "$key" in
        vm.overcommit_memory) echo "$val" > %s ;;
        vm.max_map_count) echo "$val" > %s ;;
    esac
fi
`, env.sysctlLog, filepath.Join(env.proc, "overcommit_memory"), filepath.Join(env.proc, "max_map_count"))
	if err := os.WriteFile(fakeSysctl, []byte(script), 0755); err != nil {
		t.Fatalf("write fake sysctl: %v", err)
	}

	patched := mongo80THPScript()
	repls := [][2]string{
		{`THP=/sys/kernel/mm/transparent_hugepage`, "THP=" + env.thp},
		{`[ -d "$THP" ] || THP=/sys/kernel/mm/redhat_transparent_hugepage`, ":"},
		{`/etc/mongodb/thp.orig`, filepath.Join(env.etcMongo, "thp.orig")},
		{`/etc/mongodb/.thp.orig.lock`, filepath.Join(env.etcMongo, ".thp.orig.lock")},
		{`mkdir -p /etc/mongodb`, "mkdir -p " + env.etcMongo},
		{`/proc/sys/vm/overcommit_memory`, filepath.Join(env.proc, "overcommit_memory")},
		{`/proc/sys/vm/max_map_count`, filepath.Join(env.proc, "max_map_count")},
		{`mkdir -p /etc/sysctl.d`, "mkdir -p " + env.sysctlDir},
		{`/etc/sysctl.d/99-mongodb80.conf`, filepath.Join(env.sysctlDir, "99-mongodb80.conf")},
		{`export PATH=/usr/sbin:/sbin:/usr/bin:/bin:$PATH`, "export PATH=" + root + ":/usr/sbin:/sbin:/usr/bin:/bin:$PATH"},
	}
	for _, repl := range repls {
		patched = strings.ReplaceAll(patched, repl[0], repl[1])
	}
	if err := os.WriteFile(env.scriptPath, []byte(patched), 0755); err != nil {
		t.Fatalf("write patched script: %v", err)
	}
	return env
}

func (e mongo80THPScriptEnv) run(t *testing.T) {
	t.Helper()
	cmd := exec.Command("/bin/sh", e.scriptPath)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("run script: %v\n%s", err, out)
	}
}

func TestMongo80THPScriptRaisesLowMaxMapCount(t *testing.T) {
	env := setupMongo80THPScriptEnv(t, "65530")
	env.run(t)

	orig, err := os.ReadFile(filepath.Join(env.etcMongo, "thp.orig"))
	if err != nil {
		t.Fatalf("read orig: %v", err)
	}
	if !strings.Contains(string(orig), "VM_MAX_MAP_COUNT=65530") {
		t.Fatalf("orig missing snapshot, content=%s", orig)
	}
	got, err := os.ReadFile(filepath.Join(env.proc, "max_map_count"))
	if err != nil {
		t.Fatalf("read max_map_count: %v", err)
	}
	if strings.TrimSpace(string(got)) != fmt.Sprintf("%d", mongo80MaxMapCount) {
		t.Fatalf("max_map_count=%s, want %d", strings.TrimSpace(string(got)), mongo80MaxMapCount)
	}
	conf, err := os.ReadFile(filepath.Join(env.sysctlDir, "99-mongodb80.conf"))
	if err != nil {
		t.Fatalf("read sysctl conf: %v", err)
	}
	if !strings.Contains(string(conf), fmt.Sprintf("vm.max_map_count = %d", mongo80MaxMapCount)) {
		t.Fatalf("sysctl conf=%s", conf)
	}

	env.run(t)
	origAgain, err := os.ReadFile(filepath.Join(env.etcMongo, "thp.orig"))
	if err != nil {
		t.Fatalf("read orig again: %v", err)
	}
	if string(origAgain) != string(orig) {
		t.Fatalf("snapshot changed on rerun:\n%s\nwant:\n%s", origAgain, orig)
	}
}

func TestMongo80THPScriptKeepsHigherMaxMapCount(t *testing.T) {
	env := setupMongo80THPScriptEnv(t, "2000000")
	env.run(t)

	got, err := os.ReadFile(filepath.Join(env.proc, "max_map_count"))
	if err != nil {
		t.Fatalf("read max_map_count: %v", err)
	}
	if strings.TrimSpace(string(got)) != "2000000" {
		t.Fatalf("higher max_map_count was changed to %s", strings.TrimSpace(string(got)))
	}
	log, err := os.ReadFile(env.sysctlLog)
	if err != nil {
		t.Fatalf("read sysctl log: %v", err)
	}
	if strings.Contains(string(log), "vm.max_map_count=") {
		t.Fatalf("should not rewrite higher max_map_count, log=%s", log)
	}
	conf, err := os.ReadFile(filepath.Join(env.sysctlDir, "99-mongodb80.conf"))
	if err != nil {
		t.Fatalf("read sysctl conf: %v", err)
	}
	if !strings.Contains(string(conf), "vm.max_map_count = 2000000") {
		t.Fatalf("sysctl conf should persist higher value, conf=%s", conf)
	}
}

func TestMongo80THPScriptBackfillsLegacySnapshot(t *testing.T) {
	env := setupMongo80THPScriptEnv(t, "65530")
	if err := os.MkdirAll(env.etcMongo, 0755); err != nil {
		t.Fatalf("mkdir etcMongo: %v", err)
	}
	legacy := "THP_ENABLED=madvise\nVM_OVERCOMMIT_MEMORY=0"
	if err := os.WriteFile(filepath.Join(env.etcMongo, "thp.orig"), []byte(legacy), 0644); err != nil {
		t.Fatalf("write legacy orig: %v", err)
	}

	env.run(t)
	orig, err := os.ReadFile(filepath.Join(env.etcMongo, "thp.orig"))
	if err != nil {
		t.Fatalf("read orig: %v", err)
	}
	if !strings.Contains(string(orig), "VM_MAX_MAP_COUNT=65530") {
		t.Fatalf("legacy orig not backfilled, content=%s", orig)
	}
	if strings.Count(string(orig), "VM_MAX_MAP_COUNT=") != 1 {
		t.Fatalf("expected one VM_MAX_MAP_COUNT line, content=%s", orig)
	}

	env.run(t)
	origAgain, err := os.ReadFile(filepath.Join(env.etcMongo, "thp.orig"))
	if err != nil {
		t.Fatalf("read orig again: %v", err)
	}
	if string(origAgain) != string(orig) {
		t.Fatalf("backfill not idempotent:\n%s\nwant:\n%s", origAgain, orig)
	}
}

func TestMongo80THPScriptSnapshotLockSerializesAppend(t *testing.T) {
	env := setupMongo80THPScriptEnv(t, "65530")
	if err := os.MkdirAll(env.etcMongo, 0755); err != nil {
		t.Fatalf("mkdir etcMongo: %v", err)
	}
	if err := os.WriteFile(filepath.Join(env.etcMongo, "thp.orig"), []byte("THP_ENABLED=madvise\n"), 0644); err != nil {
		t.Fatalf("write legacy orig: %v", err)
	}

	var wg sync.WaitGroup
	errCh := make(chan error, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			cmd := exec.Command("/bin/sh", env.scriptPath)
			if out, err := cmd.CombinedOutput(); err != nil {
				errCh <- fmt.Errorf("run script: %v\n%s", err, out)
			}
		}()
	}
	wg.Wait()
	close(errCh)
	for err := range errCh {
		t.Fatal(err)
	}

	orig, err := os.ReadFile(filepath.Join(env.etcMongo, "thp.orig"))
	if err != nil {
		t.Fatalf("read orig: %v", err)
	}
	if strings.Count(string(orig), "VM_MAX_MAP_COUNT=") != 1 {
		t.Fatalf("concurrent append produced duplicates, content=%s", orig)
	}
	if !strings.Contains(string(orig), "VM_MAX_MAP_COUNT=65530") {
		t.Fatalf("concurrent append lost original value, content=%s", orig)
	}
}
