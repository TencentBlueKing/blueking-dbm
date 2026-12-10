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

// Package main implements a compiled server binary stub for start-server.sh and
// stop-server.sh target-service and process-classification tests.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const envGuardProcess = "DBHA_GUARD_PROCESS"

func resolveIdentity() (string, string) {
	exe, err := os.Executable()
	if err != nil {
		return ".", "unknown"
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		exe = resolved
	}
	base := strings.TrimPrefix(filepath.Base(exe), "dbha-")
	root := filepath.Clean(filepath.Join(filepath.Dir(exe), ".."))
	return root, base
}

func appendLineLocked(path, line string) {
	if path == "" {
		return
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return
	}
	defer func() { _ = f.Close() }()
	_ = syscall.Flock(int(f.Fd()), syscall.LOCK_EX)
	_, _ = fmt.Fprintln(f, line)
	_ = syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
}

func waitForStopSignal() {
	if os.Getenv("FAKE_SERVER_IGNORE_TERM") == "1" {
		signal.Ignore(syscall.SIGTERM)
		for {
			time.Sleep(time.Hour)
		}
	}
	ch := make(chan os.Signal, 1)
	signal.Notify(ch, syscall.SIGTERM, syscall.SIGINT)
	<-ch
}

func sleepIfConfigured() {
	raw := os.Getenv("FAKE_SERVER_SLEEP_MS")
	if raw == "" {
		return
	}
	ms, err := strconv.Atoi(raw)
	if err == nil && ms > 0 {
		time.Sleep(time.Duration(ms) * time.Millisecond)
	}
}

func envWithout(dropKey string) []string {
	prefix := dropKey + "="
	out := make([]string, 0, len(os.Environ()))
	for _, kv := range os.Environ() {
		if strings.HasPrefix(kv, prefix) {
			continue
		}
		out = append(out, kv)
	}
	return out
}

func detachDevNull(cmd *exec.Cmd) (*os.File, error) {
	devNull, err := os.OpenFile(os.DevNull, os.O_RDWR, 0)
	if err != nil {
		return nil, err
	}
	cmd.Stdin = devNull
	cmd.Stdout = devNull
	cmd.Stderr = devNull
	return devNull, nil
}

func runGuardProcess(root, svc string) {
	pidDir := filepath.Join(root, "pids")
	_ = os.MkdirAll(pidDir, 0o755)
	pidFile := filepath.Join(pidDir, svc+".pid")
	_ = os.WriteFile(pidFile, []byte(strconv.Itoa(os.Getpid())), 0o644)

	var worker *exec.Cmd
	if exe, err := os.Executable(); err == nil {
		worker = exec.Command(exe, "-c", "./etc/"+svc+".yaml")
		worker.Dir = root
		worker.Env = envWithout(envGuardProcess)
		worker.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if devNull, err := detachDevNull(worker); err == nil {
			_ = worker.Start()
			_ = devNull.Close()
		}
	}

	waitForStopSignal()
	if worker != nil && worker.Process != nil {
		_ = worker.Process.Signal(syscall.SIGTERM)
	}
	_ = os.Remove(pidFile)
}

func launchGuardDaemon(root, svc string, args []string) {
	sleepIfConfigured()
	if _, err := os.Stat(filepath.Join(root, "fail-"+svc)); err == nil {
		fmt.Fprintf(os.Stderr, "daemon-start forced failure, service: %s, errmsg: fail marker present\n", svc)
		os.Exit(1)
	}

	exe, err := os.Executable()
	if err != nil {
		fmt.Fprintf(os.Stderr, "resolve executable failed, errmsg: %s\n", err)
		os.Exit(1)
	}

	cmd := exec.Command(exe, args...)
	cmd.Dir = root
	cmd.Env = append(envWithout(envGuardProcess), envGuardProcess+"=1")
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	devNull, err := detachDevNull(cmd)
	if err != nil {
		fmt.Fprintf(os.Stderr, "open devnull failed, errmsg: %s\n", err)
		os.Exit(1)
	}
	err = cmd.Start()
	_ = devNull.Close()
	if err != nil {
		fmt.Fprintf(os.Stderr, "spawn guard failed, errmsg: %s\n", err)
		os.Exit(1)
	}

	pidFile := filepath.Join(root, "pids", svc+".pid")
	for i := 0; i < 50; i++ {
		if _, err := os.Stat(pidFile); err == nil {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func recordStopCronOrder(svc string) {
	cronFile := os.Getenv("FAKE_SERVER_CRON_SNAPSHOT_SRC")
	orderLog := os.Getenv("FAKE_SERVER_ORDER_LOG")
	if cronFile == "" || orderLog == "" {
		return
	}
	marker := "DBHA_V2_SERVER_GUARD_" + strings.ToUpper(svc)
	data, _ := os.ReadFile(cronFile)
	present := "absent"
	if strings.Contains(string(data), marker) {
		present = "present"
	}
	appendLineLocked(orderLog, fmt.Sprintf("%s cron_at_stop:%s", svc, present))
}

func firstSubcommand(args []string) string {
	expectVal := false
	for _, tok := range args {
		if expectVal {
			expectVal = false
			continue
		}
		switch {
		case tok == "-c" || tok == "--config":
			expectVal = true
		case strings.HasPrefix(tok, "--config="):
		default:
			return tok
		}
	}
	return ""
}

func main() {
	root, svc := resolveIdentity()
	sub := firstSubcommand(os.Args[1:])

	if sub == "daemon-start" && os.Getenv(envGuardProcess) == "1" {
		runGuardProcess(root, svc)
		return
	}

	if sub != "" {
		appendLineLocked(os.Getenv("FAKE_SERVER_CALL_LOG"), svc+" "+strings.Join(os.Args[1:], " "))
	}

	switch sub {
	case "":
		waitForStopSignal()
	case "daemon-start":
		launchGuardDaemon(root, svc, os.Args[1:])
	case "stop":
		sleepIfConfigured()
		recordStopCronOrder(svc)
	case "migrate", "health", "reload", "version":
		if os.Getenv("FAKE_SERVER_HOLD") == "1" {
			waitForStopSignal()
		}
	default:
		if os.Getenv("FAKE_SERVER_HOLD") == "1" {
			waitForStopSignal()
		}
	}
}
