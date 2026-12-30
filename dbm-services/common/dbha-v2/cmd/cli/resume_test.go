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

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/spf13/cobra"
	"github.com/spf13/pflag"
)

// TestResumeRoundTrip checks POSIX quoting and Cobra's explicit flag semantics.
func TestResumeRoundTrip(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("requires a POSIX shell")
	}
	dir := t.TempDir()
	file := "dbha 'cli"
	path := filepath.Join(dir, file)
	if err := os.WriteFile(path, []byte("#!/bin/sh\nprintf '%s\\0' \"$@\"\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{
		{"status", "--ip", "127.0.0.1", "--bk-cloud-id", "0", "--harvest-type", "heartbeat"},
		{"status", "--port", "3306"},
		{"switch-queue", "--app", "1", "--ip", "127.0.0.1", "--port", "3306"},
		{"switch-queue", "--start", "2026-01-01T10:00:00.012300+08:00"},
		{"switch-log", "--uid", "2", "--ip", "127.0.0.1", "--port", "3306", "--bk-cloud-id", "0"},
		{"switch-log", "--sw-id", "a", "--bk-biz-id", "2", "--cluster", "a b", "--cluster-id", "4",
			"--level", "info", "--action-scope", "host"},
		{"probe-version", "--list", "--bk-cloud-id", "0", "--active-within", "0", "--version", "v1"},
		{"probe-version", "--list", "--ip", "127.0.0.1", "--start", "2026-01-02T00:00:00Z",
			"--end", "2026-01-03T00:00:00Z"},
	} {
		args = append(args, "-c", "./a b.yaml", "-o", "table", "--limit", "17", "--cursor", "old", "--no-pager",
			"--storage-user", "user", "--storage-endpoint", "127.0.0.1:3306", "--admin-endpoint", "http://[::1]:50060",
			"--storage-timeout", "2s", "--admin-timeout", "1m", "--like", `-a '$(echo bad); $HOME \ "中文`)
		before := parseResumeArgs(t, args)
		for _, exe := range []string{path, "./" + file} {
			for _, cursor := range []string{"", "next-_"} {
				line := resumeCommand(before, exe, cursor, runtime.GOOS)
				shell := exec.Command("/bin/sh", "-c", line)
				shell.Dir = dir
				out, err := shell.Output()
				if err != nil {
					t.Fatalf("execute %q: %s", line, err)
				}
				after := parseResumeArgs(t, strings.Split(strings.TrimSuffix(string(out), "\x00"), "\x00"))
				checkResumeFlags(t, before, after, cursor, line)
			}
		}
	}
}

// TestResumeSafety verifies that unsafe options result in a hint, never a partial command.
func TestResumeSafety(t *testing.T) {
	for _, extra := range [][]string{
		{"--storage-password", "secret"}, {"--storage-user", "a:secret"},
		{"--storage-endpoint", "user:secret@127.0.0.1:3306"},
		{"--admin-endpoint", "http://user:secret@localhost"},
		{"--admin-endpoint", "https://localhost/?key=secret"},
		{"--like", "secret\n"}, {"--config", "\x1bsecret"},
	} {
		cmd := parseResumeArgs(t, append([]string{"status"}, extra...))
		line := resumeCommand(cmd, appName, "next", "linux")
		if line != resumeHint("next") || strings.ContainsAny(line, "\n\x1b") || strings.Contains(line, "secret") {
			t.Fatal("unsafe resume output")
		}
	}
	cmd := parseResumeArgs(t, []string{"status", "--like", "it's $x", "--all", "--raw"})
	if line := resumeCommand(cmd, `C:\dbha cli.exe`, "", "windows"); line !=
		`& 'C:\dbha cli.exe' 'status' '--like' 'it''s $x'` {
		t.Fatalf("PowerShell quoting: %s", line)
	}
	if line := resumeCommand(cmd, appName, "\x1b", "linux"); strings.Contains(line, "\x1b") {
		t.Fatal("control character in resume output")
	}
}

// TestResumeExecutable verifies that a mismatched entry falls back to the running binary.
func TestResumeExecutable(t *testing.T) {
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	if resumeExecutable("not-this-program") != exe || resumeExecutable(exe) != exe {
		t.Fatal("expected trusted executable")
	}
	if runtime.GOOS == "windows" {
		return
	}
	dir := t.TempDir()
	if err := os.Symlink(exe, filepath.Join(dir, appName)); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir)
	if resumeExecutable(appName) != appName {
		t.Fatal("verified PATH entry not preserved")
	}
}

func parseResumeArgs(t *testing.T, args []string) *cobra.Command {
	t.Helper()
	root := newApp().newRootCmd()
	for _, sub := range root.Commands() {
		sub.RunE = func(*cobra.Command, []string) error { return nil }
	}
	root.SetArgs(args)
	cmd, err := root.ExecuteC()
	if err != nil {
		t.Fatal(err)
	}
	return cmd
}

func checkResumeFlags(t *testing.T, before, after *cobra.Command, cursor, line string) {
	t.Helper()
	got, want := after.Flags(), before.Flags()
	if before.Name() != after.Name() || got.Changed(flagNoPager) || got.Changed(flagAll) {
		t.Fatalf("unexpected command: %s", line)
	}
	if got.Lookup(flagCursor).Value.String() != cursor || got.Changed(flagCursor) != (cursor != "") ||
		strings.Count(line, "--cursor") > 1 {
		t.Fatalf("unexpected cursor: %s", line)
	}
	for _, name := range []string{
		flagConfig, flagStorageEndpoint, flagStorageUser, flagStorageTimeout, flagAdminEndpoint, flagAdminTimeout,
		flagTimezone, flagLimit, flagOutput, flagApp, flagIP, flagPort, flagStart, flagEnd, flagSwID, flagUID, flagCluster,
		flagClusterID, flagLevel, flagActionScope, flagBkBizID, flagBkCloudID, flagHarvestType, flagActiveWithin,
		flagVersion, flagList, flagLike,
	} {
		if got.Changed(name) != want.Changed(name) ||
			want.Changed(name) && got.Lookup(name).Value.String() != want.Lookup(name).Value.String() {
			t.Fatalf("changed --%s: %s", name, line)
		}
	}
}

func TestResumeFlagsComplete(t *testing.T) {
	root := newApp().newRootCmd()
	excluded := map[string]struct{}{
		flagAll: {}, flagNoPager: {}, flagCursor: {}, flagRaw: {}, flagStoragePassword: {}, "help": {},
	}
	for _, name := range []string{cmdUseStatus, cmdUseSwitchQueue, cmdUseSwitchLog, cmdUseProbeVersion} {
		cmd, _, err := root.Find([]string{name})
		if err != nil || cmd == nil || cmd.Name() != name {
			t.Fatalf("cannot find command %q: %v", name, err)
		}
		allowed := make(map[string]struct{}, len(resumeSharedFlags)+len(resumeFlags[name]))
		for _, flag := range append([]string{}, resumeSharedFlags...) {
			allowed[flag] = struct{}{}
		}
		for _, flag := range resumeFlags[name] {
			allowed[flag] = struct{}{}
		}
		cmd.Flags().VisitAll(func(f *pflag.Flag) {
			if _, ok := allowed[f.Name]; ok {
				return
			}
			if _, ok := excluded[f.Name]; ok {
				return
			}
			t.Errorf("command %s flag --%s is missing from resume rules or exclusions", name, f.Name)
		})
	}
}
