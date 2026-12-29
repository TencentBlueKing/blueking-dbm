package atomredis

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"testing"
)

func writeFakeProc(t *testing.T, root string, pid int, state byte, comm string, cmdline []byte) {
	t.Helper()
	dir := filepath.Join(root, strconv.Itoa(pid))
	if err := os.MkdirAll(dir, 0755); err != nil {
		t.Fatal(err)
	}
	stat := fmt.Sprintf("%d (%s) %c 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 100 0 0", pid, comm, state)
	if err := os.WriteFile(filepath.Join(dir, "stat"), []byte(stat), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "comm"), []byte(comm+"\n"), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "cmdline"), cmdline, 0644); err != nil {
		t.Fatal(err)
	}
}

func TestIsLocalRedisProcessAlive(t *testing.T) {
	origProcRoot := redisProcRoot
	t.Cleanup(func() { redisProcRoot = origProcRoot })

	t.Run("tendisplus_cmdline_matches_conf_symlink_variants", func(t *testing.T) {
		t.Setenv("REDIS_DATA_DIR", t.TempDir())
		procDir := t.TempDir()
		redisProcRoot = procDir
		writeFakeProc(t, procDir, 1001, 'S', "tendisplus",
			[]byte("/usr/local/redis/bin/tendisplus\x00/data1/redis/30000/redis.conf\x00"))

		alive, err := isLocalRedisProcessAlive("1.1.1.1", 30000)
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if !alive {
			t.Fatal("expected tendisplus process for port 30000 to be detected alive")
		}
	})

	t.Run("redis_and_valkey_setproctitle_matches", func(t *testing.T) {
		t.Setenv("REDIS_DATA_DIR", t.TempDir())
		for _, tc := range []struct {
			name    string
			comm    string
			cmdline string
		}{
			{"redis_cluster_ip", "redis-server", "/usr/local/redis/bin/redis-server 1.1.1.1:30000 [cluster]\x00"},
			{"valkey_wildcard", "valkey-server", "/usr/local/redis/bin/valkey-server *:30000\x00"},
		} {
			t.Run(tc.name, func(t *testing.T) {
				procDir := t.TempDir()
				redisProcRoot = procDir
				writeFakeProc(t, procDir, 2002, 'S', tc.comm, []byte(tc.cmdline))

				alive, err := isLocalRedisProcessAlive("1.1.1.1", 30000)
				if err != nil {
					t.Fatalf("unexpected err: %v", err)
				}
				if !alive {
					t.Fatalf("expected %s to be detected alive", tc.name)
				}
			})
		}
	})

	t.Run("port_prefix_does_not_collide_3000_vs_30000", func(t *testing.T) {
		t.Setenv("REDIS_DATA_DIR", t.TempDir())
		procDir := t.TempDir()
		redisProcRoot = procDir
		writeFakeProc(t, procDir, 3000, 'S', "redis-server",
			[]byte("/usr/local/redis/bin/redis-server 1.1.1.1:30000 [cluster]\x00"))
		writeFakeProc(t, procDir, 3001, 'S', "tendisplus",
			[]byte("/usr/local/redis/bin/tendisplus\x00/data1/redis/30000/redis.conf\x00"))

		alive, err := isLocalRedisProcessAlive("1.1.1.1", 3000)
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if alive {
			t.Fatal("port 30000 process or PID 3000 must not match port 3000")
		}
	})

	t.Run("zombie_and_unrelated_processes_ignored", func(t *testing.T) {
		t.Setenv("REDIS_DATA_DIR", t.TempDir())
		procDir := t.TempDir()
		redisProcRoot = procDir
		writeFakeProc(t, procDir, 4001, 'Z', "tendisplus",
			[]byte("/usr/local/redis/bin/tendisplus\x00/data1/redis/30000/redis.conf\x00"))
		writeFakeProc(t, procDir, 4002, 'S', "redis_exporter",
			[]byte("/usr/local/bin/redis_exporter\x00-redis.addr=1.1.1.1:30000\x00"))
		writeFakeProc(t, procDir, 4003, 'S', "tendisplus",
			[]byte("/usr/local/redis/bin/tendisplus\x00/data1/redis/30001/redis.conf\x00"))

		alive, err := isLocalRedisProcessAlive("1.1.1.1", 30000)
		if err != nil {
			t.Fatalf("unexpected err: %v", err)
		}
		if alive {
			t.Fatal("zombie, exporter, and other-port processes must not be treated as alive")
		}
	})

	t.Run("pidfile_fallback_detects_live_redis_and_ignores_recycled_non_redis_pid", func(t *testing.T) {
		dataDir := t.TempDir()
		t.Setenv("REDIS_DATA_DIR", dataDir)
		instDir := filepath.Join(dataDir, "redis", "30000")
		if err := os.MkdirAll(instDir, 0755); err != nil {
			t.Fatal(err)
		}
		pidFile := filepath.Join(instDir, "redis.pid")
		conf := fmt.Sprintf("port 30000\npidfile %s\n", pidFile)
		if err := os.WriteFile(filepath.Join(instDir, "redis.conf"), []byte(conf), 0644); err != nil {
			t.Fatal(err)
		}

		procDir := t.TempDir()
		redisProcRoot = procDir
		// Custom cmdline without port or conf suffix, covered by pidfile fallback
		writeFakeProc(t, procDir, 5001, 'S', "redis-server", []byte("/usr/local/redis/bin/redis-server\x00"))
		if err := os.WriteFile(pidFile, []byte("5001\n"), 0644); err != nil {
			t.Fatal(err)
		}
		alive, err := isLocalRedisProcessAlive("1.1.1.1", 30000)
		if err != nil || !alive {
			t.Fatalf("expected pidfile fallback to detect live redis-server, alive=%v err=%v", alive, err)
		}

		// Recycled PID belonging to a non-redis binary must not match
		writeFakeProc(t, procDir, 5002, 'S', "bash", []byte("/bin/bash\x00"))
		if err := os.WriteFile(pidFile, []byte("5002\n"), 0644); err != nil {
			t.Fatal(err)
		}
		alive, err = isLocalRedisProcessAlive("1.1.1.1", 30000)
		if err != nil || alive {
			t.Fatalf("expected recycled non-redis pid to be ignored, alive=%v err=%v", alive, err)
		}
	})

	t.Run("unreadable_proc_root_returns_error", func(t *testing.T) {
		redisProcRoot = filepath.Join(t.TempDir(), "does-not-exist")
		alive, err := isLocalRedisProcessAlive("1.1.1.1", 30000)
		if err == nil {
			t.Fatalf("expected error when proc root is unreadable, got alive=%v err=nil", alive)
		}
	})
}
