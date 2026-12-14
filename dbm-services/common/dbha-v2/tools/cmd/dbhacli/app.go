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
	"sync"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/config"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/handler"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/session"

	"github.com/mattn/go-isatty"
	"github.com/spf13/cobra"
	"github.com/spf13/pflag"
)

type app struct {
	configFile string
	overrides  config.Overrides
	output     string

	stdin      io.Reader
	stdout     io.Writer
	stderr     io.Writer
	isTerminal func() bool
	exit       func(code int)
	// stopSignals unregisters the process-level signal handler before the console
	// takes over SIGINT handling for interactive commands.
	stopSignals func()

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
		exit:        os.Exit,
		stopSignals: func() {},
		newSession:  session.New,
	}
}

func (a *app) execute(ctx context.Context) error {
	return a.newRootCmd().ExecuteContext(ctx)
}

// newRootCmd builds the non-interactive command tree.
func (a *app) newRootCmd() *cobra.Command {
	root := &cobra.Command{
		Use:               appName,
		Short:             cmdShortRoot,
		Long:              cmdLongRoot,
		SilenceUsage:      true,
		SilenceErrors:     true,
		PersistentPreRunE: validateOutputFlag,
		RunE: func(cmd *cobra.Command, args []string) error {
			if !a.isTerminal() {
				return cmd.Help()
			}

			return a.runShell(cmd)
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
	flags.StringVarP(&a.output, flagOutput, flagOutputShort, handler.OutputTable, flagUsageOutput)

	for _, factory := range commandFactories() {
		root.AddCommand(factory(a))
	}
	root.AddCommand(newShellCmd(a))

	return root
}

// newShellRootCmd builds the command tree used for every interactive or piped shell line.
// Connection flags are not registered so a session keeps the connection it started with.
func (a *app) newShellRootCmd() *cobra.Command {
	root := &cobra.Command{
		Use:               appName,
		Short:             cmdShortRoot,
		SilenceUsage:      true,
		SilenceErrors:     true,
		PersistentPreRunE: validateOutputFlag,
	}
	root.CompletionOptions.DisableDefaultCmd = true
	root.SetIn(a.stdin)
	root.SetOut(a.stdout)
	root.SetErr(a.stderr)
	root.PersistentFlags().StringP(flagOutput, flagOutputShort, a.output, flagUsageOutput)

	for _, factory := range commandFactories() {
		root.AddCommand(factory(a))
	}
	root.AddCommand(newExitCmd(a), newNextCmd(a))

	registerCompletions(root)

	return root
}

// session loads the configuration once and returns the shared session.
func (a *app) session() (*session.Session, error) {
	a.mu.Lock()
	defer a.mu.Unlock()

	if a.sess != nil {
		return a.sess, nil
	}

	cfg, warnings, err := config.Load(a.configFile, a.overrides)
	if err != nil {
		return nil, err
	}

	for _, w := range warnings {
		fmt.Fprintf(a.stderr, "warning: %s\n", w)
	}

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

// recordPage remembers a paginated command so the shell 'next' command can continue it.
func (a *app) recordPage(cmd *cobra.Command, meta handler.PageMeta) {
	if !meta.Paged {
		return
	}

	sess, err := a.session()
	if err != nil {
		return
	}

	args := []string{cmd.Name()}
	cmd.Flags().Visit(func(f *pflag.Flag) {
		if f.Name == flagCursor || f.Name == flagAll {
			return
		}
		args = append(args, "--"+f.Name+"="+f.Value.String())
	})

	sess.SetLastPage(session.LastPage{Args: args, NextCursor: meta.NextCursor, HasMore: meta.HasMore})
}

func validateOutputFlag(cmd *cobra.Command, _ []string) error {
	output, err := cmd.Flags().GetString(flagOutput)
	if err != nil {
		return err
	}

	return handler.ValidateOutput(output)
}

func outputOf(cmd *cobra.Command) string {
	output, _ := cmd.Flags().GetString(flagOutput)
	return output
}
