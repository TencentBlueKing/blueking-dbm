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

	"dbm-services/common/dbha-v2/pkg/version"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/shell"

	"github.com/spf13/cobra"
)

func newShellCmd(a *app) *cobra.Command {
	return &cobra.Command{
		Use:   cmdUseShell,
		Short: cmdShortShell,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			return a.runShell(cmd)
		},
	}
}

// runShell runs the interactive console on a terminal and the line executor otherwise.
func (a *app) runShell(cmd *cobra.Command) error {
	sess, err := a.session()
	if err != nil {
		return err
	}

	if !a.isTerminal() {
		return shell.RunPipe(cmd.Context(), a.stdin, a.stdout, a.stderr, a.newShellRootCmd)
	}

	a.stopSignals()

	return shell.RunInteractive(context.Background(), a.newShellRootCmd, shell.InteractiveOptions{
		AppName: appName,
		Prompt:  shellPrompt,
		Banner: fmt.Sprintf("%s %s, type 'help' for commands, 'next' for the next page, 'exit' to quit",
			appName, version.Get().Version),
		OnExit: func() {
			sess.Close()
			a.exit(0)
		},
		ErrOut: a.stderr,
	})
}

func newExitCmd(a *app) *cobra.Command {
	return &cobra.Command{
		Use:     cmdUseExit,
		Aliases: []string{"quit"},
		Short:   cmdShortExit,
		Args:    cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			a.closeSession()
			a.exit(0)
		},
	}
}

func newNextCmd(a *app) *cobra.Command {
	return &cobra.Command{
		Use:     cmdUseNext,
		Aliases: []string{"n"},
		Short:   cmdShortNext,
		Args:    cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			last := sess.GetLastPage()
			if last == nil {
				return fmt.Errorf("no previous paginated command")
			}

			if !last.HasMore {
				_, err := fmt.Fprintln(cmd.OutOrStdout(), "no more results")
				return err
			}

			root := a.newShellRootCmd()
			root.SetArgs(append(append([]string{}, last.Args...), "--"+flagCursor+"="+last.NextCursor))
			root.SetOut(cmd.OutOrStdout())
			root.SetErr(cmd.ErrOrStderr())

			return root.ExecuteContext(cmd.Context())
		},
	}
}
