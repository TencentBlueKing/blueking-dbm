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

// Package discover locates a local rendered etc/admin.yaml on Linux terminals and writes
// missing fields into the dbha-cli configuration file after explicit user confirmation.
package discover

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"dbm-services/common/dbha-v2/internal/cli/config"
)

// Requirement describes which backends a dbha-cli command needs.
type Requirement int

const (
	// NeedAdmin requires admin.endpoint.
	NeedAdmin Requirement = iota + 1
	// NeedStorage requires storage.endpoint and storage.user.
	NeedStorage
	// NeedSummary uses both backends when available and degrades when one side is already configured.
	NeedSummary
)

const confirmYes = "yes"

// Request holds the parameters for loading and optionally discovering dbha-cli configuration.
type Request struct {
	Requirement    Requirement
	ConfigFile     string
	ConfigExplicit bool
	Overrides      config.Overrides
}

type lineReadResult struct {
	line string
	err  error
}

// MissingFields returns the required configuration field names still missing for req.
func MissingFields(req Requirement, cfg *config.Config) []string {
	var missing []string

	if req == NeedAdmin || req == NeedSummary {
		if cfg.Admin.Endpoint == "" {
			missing = append(missing, fieldAdminEndpoint)
		}
	}

	if req == NeedStorage || req == NeedSummary {
		if cfg.Storage.Endpoint == "" {
			missing = append(missing, fieldStorageEndpoint)
		}

		if cfg.Storage.User == "" {
			missing = append(missing, fieldStorageUser)
		}
	}

	return missing
}

// PrepareConfig loads configuration and, when required fields are missing on a Linux terminal,
// discovers values from a local rendered etc/admin.yaml and persists them after a "yes" answer.
func PrepareConfig(ctx context.Context, req Request, env Env) (*config.Config, error) {
	loadPath := ResolveConfigPath(req.ConfigExplicit, req.ConfigFile, env)

	fileCfg, warnings, err := config.LoadFile(loadPath)
	if err != nil {
		return nil, err
	}

	effectiveCfg, err := config.Resolve(fileCfg, req.Overrides)
	if err != nil {
		return nil, err
	}

	missing := MissingFields(req.Requirement, effectiveCfg)
	if len(missing) == 0 {
		printWarnings(env.Stderr, warnings)
		return effectiveCfg, nil
	}

	partial := isPartialSummary(req.Requirement, effectiveCfg)
	displayPath := displayConfigPath(req, loadPath)

	if gateErr := checkGates(req, displayPath, missing, env); gateErr != nil {
		if partial {
			printWarnings(env.Stderr, warnings)
			return effectiveCfg, nil
		}

		return nil, gateErr
	}

	return discoverAndPersist(ctx, req, env, loadPath, fileCfg, effectiveCfg, warnings, missing, partial)
}

func discoverAndPersist(ctx context.Context, req Request, env Env, loadPath string,
	fileCfg, effectiveCfg *config.Config, warnings, missing []string,
	partial bool) (*config.Config, error) {
	allowPartial := func() (*config.Config, error) {
		printWarnings(env.Stderr, warnings)
		return effectiveCfg, nil
	}

	adminPath, adminRoot, checked := findAdminConfig(env)
	if adminPath == "" {
		if partial {
			return allowPartial()
		}

		return nil, fmt.Errorf("rendered admin config not found, checked: %s", formatChecked(checked))
	}

	discovered, err := LoadAdminConfig(adminPath)
	if err != nil {
		if partial {
			return allowPartial()
		}

		return nil, err
	}

	patchedFile, preview, afterEffective, stillMissing, err := evaluatePatch(req, fileCfg, effectiveCfg, discovered)
	if err != nil {
		return nil, err
	}

	if len(stillMissing) > 0 || len(preview) == 0 {
		if partial {
			return allowPartial()
		}

		return nil, fmt.Errorf("discovered admin config is incomplete, path: %s, missing: %s",
			adminPath, strings.Join(stillMissing, ", "))
	}

	writePath := targetWritePath(req, loadPath, adminRoot)
	accepted, err := promptAndConfirm(ctx, env, adminPath, writePath, preview)
	if err != nil {
		return nil, err
	}

	if !accepted {
		if partial {
			return allowPartial()
		}

		return nil, fmt.Errorf("discovery declined, path: %s, missing: %s; please complete the config file",
			writePath, strings.Join(missing, ", "))
	}

	if err := ctx.Err(); err != nil {
		return nil, err
	}

	if err := config.SaveAtomic(writePath, patchedFile); err != nil {
		return nil, err
	}

	return afterEffective, nil
}

func evaluatePatch(req Request, fileCfg, effectiveCfg *config.Config, d Discovered) (
	patchedFile *config.Config, preview []string, afterEffective *config.Config,
	stillMissing []string, err error) {
	patchedFile, preview = buildPatch(req.Requirement, fileCfg, effectiveCfg, d)
	afterEffective, err = config.Resolve(patchedFile, req.Overrides)
	if err != nil {
		return nil, nil, nil, nil, err
	}

	stillMissing = MissingFields(req.Requirement, afterEffective)

	return patchedFile, preview, afterEffective, stillMissing, nil
}

func checkGates(req Request, displayPath string, missing []string, env Env) error {
	missingList := strings.Join(missing, ", ")

	if env.GOOS != osLinux {
		return fmt.Errorf("config incomplete, path: %s, missing: %s; "+
			"auto discovery is only supported on linux, please complete the config file", displayPath, missingList)
	}

	if env.IsTerminal == nil || !env.IsTerminal() {
		return fmt.Errorf("config incomplete, path: %s, missing: %s; "+
			"auto discovery needs a terminal to confirm, please complete the config file", displayPath, missingList)
	}

	if !req.ConfigExplicit {
		return nil
	}

	if req.ConfigFile == "" {
		return fmt.Errorf("config file path is empty, cannot write discovered config")
	}

	dir := filepath.Dir(req.ConfigFile)
	info, err := os.Stat(dir)
	if err != nil || !info.IsDir() {
		return fmt.Errorf("config directory does not exist, dir: %s; "+
			"please pass -c with an existing directory or complete the config file", dir)
	}

	return nil
}

func promptAndConfirm(ctx context.Context, env Env, adminPath, writePath string, preview []string) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}

	out := env.Stderr
	if out == nil {
		out = io.Discard
	}

	fmt.Fprintf(out, "dbha-cli config is incomplete. Discovered from %s:\n", adminPath)
	for _, line := range preview {
		fmt.Fprintln(out, line)
	}
	fmt.Fprintf(out, "Write these values to %s? [yes/no]: ", writePath)

	ch := make(chan lineReadResult, 1)
	go func() {
		if env.Stdin == nil {
			ch <- lineReadResult{err: io.EOF}
			return
		}

		line, err := bufio.NewReader(env.Stdin).ReadString('\n')
		ch <- lineReadResult{line: line, err: err}
	}()

	select {
	case <-ctx.Done():
		return false, ctx.Err()

	case res := <-ch:
		if res.err != nil && !errors.Is(res.err, io.EOF) {
			return false, fmt.Errorf("read confirmation failed, errmsg: %s", res.err)
		}

		if res.line == "" && errors.Is(res.err, io.EOF) {
			return false, nil
		}

		return strings.EqualFold(strings.TrimSpace(res.line), confirmYes), nil
	}
}

func isPartialSummary(req Requirement, cfg *config.Config) bool {
	if req != NeedSummary {
		return false
	}

	adminOK := cfg.ValidateAdmin() == nil
	storageOK := cfg.ValidateStorage() == nil

	return adminOK != storageOK
}

func displayConfigPath(req Request, loadPath string) string {
	if req.ConfigExplicit {
		return req.ConfigFile
	}

	if loadPath != "" {
		return loadPath
	}

	return config.DefaultConfigFile
}

func targetWritePath(req Request, loadPath, adminRoot string) string {
	if req.ConfigExplicit {
		return req.ConfigFile
	}

	if loadPath != "" {
		return loadPath
	}

	return filepath.Join(adminRoot, config.ConfigRelPath)
}

func formatChecked(checked []string) string {
	if len(checked) == 0 {
		return "(none)"
	}

	return strings.Join(checked, ", ")
}

func printWarnings(w io.Writer, warnings []string) {
	if w == nil {
		return
	}

	for _, msg := range warnings {
		fmt.Fprintf(w, "warning: %s\n", msg)
	}
}
