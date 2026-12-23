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
	"context"
	"fmt"
	"io"
	"os"
	"runtime"
	"sync"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/config"
	"dbm-services/common/dbha-v2/internal/cli/discover"
	"dbm-services/common/dbha-v2/internal/cli/handler"
	"dbm-services/common/dbha-v2/internal/cli/pager"
	"dbm-services/common/dbha-v2/internal/cli/session"

	"github.com/mattn/go-isatty"
	"github.com/spf13/cobra"
)

type app struct {
	configFile string
	overrides  config.Overrides
	output     string

	stdin      io.Reader
	stdout     io.Writer
	stderr     io.Writer
	isTerminal func() bool

	// discoverEnv builds the discovery environment; replaced by tests.
	discoverEnv func(a *app) discover.Env
	// newSession builds the session from the loaded config; replaced by tests.
	newSession func(cfg *config.Config) *session.Session

	mu   sync.Mutex
	sess *session.Session
}

func newApp() *app {
	return &app{
		output: handler.OutputTable,
		stdin:  os.Stdin,
		stdout: os.Stdout,
		stderr: os.Stderr,
		isTerminal: func() bool {
			fd := os.Stdin.Fd()
			return isatty.IsTerminal(fd) || isatty.IsCygwinTerminal(fd)
		},
		discoverEnv: func(a *app) discover.Env {
			return discover.DefaultEnv(a.stdin, a.stderr, a.isTerminal)
		},
		newSession: session.New,
	}
}

func (a *app) execute(ctx context.Context) error {
	return a.newRootCmd().ExecuteContext(ctx)
}

// newRootCmd builds the dbha-cli command tree.
func (a *app) newRootCmd() *cobra.Command {
	root := &cobra.Command{
		Use:               appName,
		Short:             cmdShortRoot,
		Long:              cmdLongRoot,
		SilenceUsage:      true,
		SilenceErrors:     true,
		PersistentPreRunE: a.validatePersistentFlags,
		RunE: func(cmd *cobra.Command, args []string) error {
			return cmd.Help()
		},
	}
	root.CompletionOptions.DisableDefaultCmd = true
	root.SetIn(a.stdin)
	root.SetOut(a.stdout)
	root.SetErr(a.stderr)

	flags := root.PersistentFlags()
	flags.StringVarP(&a.configFile, flagConfig, flagConfigShort, config.DefaultConfigFile, flagUsageConfig)
	flags.StringVar(&a.overrides.AdminEndpoint, flagAdminEndpoint, "", flagUsageAdminEndpoint)
	flags.StringVar(&a.overrides.AdminTimeout, flagAdminTimeout, "", flagUsageAdminTimeout)
	flags.StringVar(&a.overrides.StorageEndpoint, flagStorageEndpoint, "", flagUsageStorageEndpoint)
	flags.StringVar(&a.overrides.StorageUser, flagStorageUser, "", flagUsageStorageUser)
	flags.StringVar(&a.overrides.StoragePassword, flagStoragePassword, "", flagUsageStoragePassword)
	flags.StringVar(&a.overrides.StorageTimeout, flagStorageTimeout, "", flagUsageStorageTimeout)
	flags.StringVar(&a.overrides.Timezone, flagTimezone, "", flagUsageTimezone)
	flags.StringVarP(&a.output, flagOutput, flagOutputShort, handler.OutputTable, flagUsageOutput)

	for _, factory := range commandFactories() {
		root.AddCommand(factory(a))
	}

	return root
}

// sessionFor loads (and when needed discovers) the configuration once and returns the shared session.
func (a *app) sessionFor(ctx context.Context, cmd *cobra.Command, req discover.Requirement) (*session.Session, error) {
	a.mu.Lock()
	defer a.mu.Unlock()

	if a.sess != nil {
		return a.sess, nil
	}

	cfg, err := discover.PrepareConfig(ctx, discover.Request{
		ConfigFile:     a.configFile,
		ConfigExplicit: isConfigExplicit(cmd),
		Overrides:      a.overrides,
		Requirement:    req,
	}, a.discoverEnv(a))
	if err != nil {
		return nil, err
	}
	loc, err := cfg.TimeLocation()
	if err != nil {
		return nil, err
	}
	handler.ConfigureTimeLocation(loc)

	a.sess = a.newSession(cfg)

	return a.sess, nil
}

func (a *app) closeSession() {
	a.mu.Lock()
	defer a.mu.Unlock()

	if a.sess != nil {
		a.sess.Close()
	}
}

func attachPager(cmd *cobra.Command, opts *handler.PageOptions) {
	if opts.NoPager || opts.All || opts.Output != handler.OutputTable {
		return
	}

	terminal := pager.New(cmd.InOrStdin(), cmd.OutOrStdout())
	if terminal != nil {
		_, height, err := terminal.Size()
		opts.Limit = resolveAdaptivePageLimit(*opts, cmd.Flags().Changed(flagLimit), height, err)
		opts.Pager = &handler.Pager{
			Terminal: terminal,
			ResumeCommand: func(cursor string) string {
				return resumeCommand(cmd, resumeExecutable(os.Args[0]), cursor, runtime.GOOS)
			},
		}
	}
}

func isConfigExplicit(cmd *cobra.Command) bool {
	if cmd == nil {
		return false
	}

	return cmd.Flags().Changed(flagConfig) ||
		cmd.InheritedFlags().Changed(flagConfig) ||
		cmd.Root().PersistentFlags().Changed(flagConfig)
}

func validateOutputFlag(cmd *cobra.Command, _ []string) error {
	output, err := cmd.Flags().GetString(flagOutput)
	if err != nil {
		return err
	}

	return handler.ValidateOutput(output)
}

func (a *app) validatePersistentFlags(cmd *cobra.Command, args []string) error {
	if err := validateOutputFlag(cmd, args); err != nil {
		return err
	}

	return a.validateTimezoneSetting()
}

func (a *app) validateTimezoneSetting() error {
	timezone := ""
	if a.overrides.Timezone != "" {
		timezone = a.overrides.Timezone
	} else if env := os.Getenv(config.EnvTimezone); env != "" {
		timezone = env
	}
	if timezone == "" {
		return nil
	}

	if _, err := time.LoadLocation(timezone); err != nil {
		return fmt.Errorf("invalid timezone: %s", timezone)
	}

	return nil
}

func outputOf(cmd *cobra.Command) string {
	output, _ := cmd.Flags().GetString(flagOutput)
	return output
}
