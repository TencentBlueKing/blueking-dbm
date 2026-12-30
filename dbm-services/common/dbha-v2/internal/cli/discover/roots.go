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

package discover

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"runtime"

	"dbm-services/common/dbha-v2/internal/cli/config"
)

const (
	// DefaultInstallRoot is the fallback installation root on Linux.
	DefaultInstallRoot = "/usr/local/dbha-v2"
	// AdminConfigRelPath is the rendered admin config path under an installation root.
	AdminConfigRelPath = "etc/admin.yaml"

	osLinux   = "linux"
	dirBin    = "bin"
	rootSlash = "/"
)

// Env provides host and I/O dependencies for configuration discovery.
// Tests replace these fields to isolate discovery from the host filesystem and OS.
type Env struct {
	GOOS         string
	Executable   func() (string, error)
	EvalSymlinks func(string) (string, error)
	Getwd        func() (string, error)
	DefaultRoot  string
	IsTerminal   func() bool
	Stdin        io.Reader
	Stderr       io.Writer
}

// DefaultEnv constructs the production discovery environment bound to stdin, stderr and isTerminal.
func DefaultEnv(stdin io.Reader, stderr io.Writer, isTerminal func() bool) Env {
	return Env{
		GOOS:         runtime.GOOS,
		Executable:   os.Executable,
		EvalSymlinks: filepath.EvalSymlinks,
		Getwd:        os.Getwd,
		DefaultRoot:  DefaultInstallRoot,
		IsTerminal:   isTerminal,
		Stdin:        stdin,
		Stderr:       stderr,
	}
}

// CandidateRoots returns deduplicated installation root candidates in lookup order:
// executable install root, symlink-resolved executable install root, working directory
// (excluding "/"), and DefaultRoot on Linux.
func CandidateRoots(env Env) []string {
	var roots []string
	seen := make(map[string]struct{}, 4)

	add := func(dir string) {
		if dir == "" {
			return
		}

		clean := filepath.Clean(dir)
		if clean == "" || clean == rootSlash {
			return
		}

		if _, ok := seen[clean]; ok {
			return
		}
		seen[clean] = struct{}{}
		roots = append(roots, clean)
	}

	if env.Executable != nil {
		if exe, err := env.Executable(); err == nil && exe != "" {
			add(installRootFromBinary(exe))

			if env.EvalSymlinks != nil {
				if resolved, symErr := env.EvalSymlinks(exe); symErr == nil && resolved != "" {
					add(installRootFromBinary(resolved))
				}
			}
		}
	}

	if env.Getwd != nil {
		if wd, err := env.Getwd(); err == nil {
			add(wd)
		}
	}

	if env.GOOS == osLinux && env.DefaultRoot != "" {
		add(env.DefaultRoot)
	}

	return roots
}

// ResolveConfigPath returns the config file path to load.
// When explicit is true, flagPath is returned unchanged. Otherwise the first existing regular
// <root>/etc/cli.yaml among CandidateRoots is returned, or "" if none exists yet.
func ResolveConfigPath(explicit bool, flagPath string, env Env) string {
	if explicit {
		return flagPath
	}

	for _, root := range CandidateRoots(env) {
		candidate := filepath.Join(root, config.ConfigRelPath)
		if info, err := os.Stat(candidate); err == nil && info.Mode().IsRegular() {
			return candidate
		}
	}

	return ""
}

func installRootFromBinary(binPath string) string {
	clean := filepath.Clean(binPath)
	parent := filepath.Dir(clean)
	parentBase := filepath.Base(parent)
	if parentBase != dirBin {
		return ""
	}

	root := filepath.Dir(parent)
	if root == "" || root == "." || root == clean || root == parent {
		return ""
	}

	return root
}

// findAdminConfig returns the first candidate <root>/etc/admin.yaml that exists (or fails stat
// with a non-NotExist error such as permission denied, locking that root without falling back).
func findAdminConfig(env Env) (adminPath, installRoot string, checked []string) {
	roots := CandidateRoots(env)
	checked = make([]string, 0, len(roots))

	for _, root := range roots {
		candidate := filepath.Join(root, AdminConfigRelPath)
		checked = append(checked, candidate)

		info, err := os.Stat(candidate)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}

		if err != nil {
			return candidate, root, checked
		}

		if info.Mode().IsRegular() {
			return candidate, root, checked
		}
	}

	return "", "", checked
}
