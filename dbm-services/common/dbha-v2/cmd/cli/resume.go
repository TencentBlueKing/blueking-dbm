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
	"net"
	"net/url"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/spf13/cobra"
)

var (
	resumeWord        = regexp.MustCompile(`^[a-zA-Z0-9_./:+@-]+$`)
	resumeUser        = regexp.MustCompile(`^[a-zA-Z0-9_.-]+$`)
	resumeSharedFlags = []string{
		flagConfig, flagAdminEndpoint, flagAdminTimeout, flagStorageEndpoint, flagStorageUser,
		flagStorageTimeout, flagTimezone, flagOutput, flagLimit, flagStart, flagEnd, flagLike,
	}
	resumeFlags = map[string][]string{
		cmdUseStatus:      {flagIP, flagPort, flagBkCloudID, flagHarvestType},
		cmdUseSwitchQueue: {flagApp, flagIP, flagPort},
		cmdUseSwitchLog: {flagUID, flagSwID, flagIP, flagPort, flagBkBizID, flagBkCloudID,
			flagCluster, flagClusterID, flagLevel, flagActionScope},
		cmdUseProbeVersion: {flagList, flagBkCloudID, flagActiveWithin, flagIP, flagVersion},
	}
)

// Preserve the invocation spelling only if it resolves to the running binary.
func resumeExecutable(entry string) string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	actual, err := os.Stat(exe)
	if err != nil {
		return ""
	}
	if entry != appName && !strings.ContainsAny(entry, `/\`) || strings.HasPrefix(entry, "-") {
		return exe
	}
	path, err := exec.LookPath(entry)
	if err != nil {
		return exe
	}
	if info, err := os.Stat(path); err == nil && os.SameFile(info, actual) {
		return entry
	}
	return exe
}

func resumeCommand(cmd *cobra.Command, exe, cursor, platform string) string {
	flags := cmd.Flags()
	business, ok := resumeFlags[cmd.Name()]
	if !ok || exe == "" || flags.Changed(flagStoragePassword) {
		return resumeHint(cursor)
	}

	args := []string{exe, cmd.Name()}
	for _, name := range append(resumeSharedFlags, business...) {
		if !flags.Changed(name) {
			continue
		}
		value := flags.Lookup(name).Value.String()
		switch name {
		case flagList:
			if value == "true" {
				args = append(args, "--"+name)
			}
			continue
		case flagAdminEndpoint, flagStorageEndpoint:
			if !safeEndpoint(name, value) {
				return resumeHint(cursor)
			}
		case flagStorageUser:
			if !resumeUser.MatchString(value) {
				return resumeHint(cursor)
			}
		}
		args = append(args, "--"+name, value)
	}
	if cursor != "" {
		args = append(args, "--"+flagCursor, cursor)
	}
	for i, arg := range args {
		word, ok := quoteResumeWord(arg, platform)
		if !ok {
			return resumeHint(cursor)
		}
		args[i] = word
	}
	if platform == "windows" {
		return "& " + strings.Join(args, " ")
	}
	return strings.Join(args, " ")
}

// Only include plain host addresses, never credentials, paths or query parameters.
func safeEndpoint(name, value string) bool {
	if name == flagAdminEndpoint {
		if !strings.Contains(value, "://") {
			value = "http://" + value
		}
		u, err := url.Parse(value)
		return err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Hostname() != "" &&
			u.User == nil && (u.Path == "" || u.Path == "/") && u.RawQuery == "" && u.Fragment == ""
	}

	host, port, err := net.SplitHostPort(value)
	return err == nil && (resumeUser.MatchString(host) || net.ParseIP(host) != nil) &&
		port != "" && strings.Trim(port, "0123456789") == ""
}

func quoteResumeWord(value, platform string) (string, bool) {
	if !utf8.ValidString(value) || strings.IndexFunc(value, func(r rune) bool {
		return !unicode.IsPrint(r)
	}) >= 0 {
		return "", false
	}
	switch platform {
	case "linux", "darwin":
		if resumeWord.MatchString(value) {
			return value, true
		}
		return "'" + strings.ReplaceAll(value, "'", `'\''`) + "'", true
	case "windows":
		// PowerShell treats typographic quotes as delimiters too.
		if strings.ContainsAny(value, "‘’‚‛“”„‟") {
			return "", false
		}
		return "'" + strings.ReplaceAll(value, "'", "''") + "'", true
	default:
		return "", false
	}
}

func resumeHint(cursor string) string {
	const hint = "Reuse the original configuration, connection settings and filters"
	if cursor == "" {
		return hint + " without --cursor."
	}
	if !resumeWord.MatchString(cursor) {
		return hint + "; unable to display the cursor safely."
	}
	return hint + " with --cursor " + cursor
}
