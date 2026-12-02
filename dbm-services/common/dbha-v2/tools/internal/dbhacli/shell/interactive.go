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

package shell

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"github.com/reeflective/console"
	"github.com/spf13/cobra"
)

const (
	historyFileName = ".dbha_cli_history"
	historyFileMode = 0o600
	historySource   = "dbha-cli history"
)

// InteractiveOptions configures the interactive shell.
type InteractiveOptions struct {
	AppName string
	Prompt  string
	Banner  string
	// OnExit releases resources and terminates the process; console.StartContext never returns
	// normally, so exit and Ctrl+D must end the process from inside the loop.
	OnExit func()
	ErrOut io.Writer
}

// RunInteractive starts the console REPL. Each line gets a fresh command tree from factory.
func RunInteractive(ctx context.Context, factory Factory, opts InteractiveOptions) error {
	app := console.New(opts.AppName)

	menu := app.ActiveMenu()
	menu.SetCommands(func() *cobra.Command { return factory() })
	menu.Prompt().Primary = func() string { return opts.Prompt }
	menu.AddInterrupt(io.EOF, func(*console.Console) { opts.OnExit() })
	menu.ErrorHandler = func(err error) error {
		fmt.Fprintf(opts.ErrOut, "errmsg: %s\n", err)
		return nil
	}

	if path, err := prepareHistoryFile(); err != nil {
		fmt.Fprintf(opts.ErrOut, "history disabled, errmsg: %s\n", err)
	} else {
		menu.AddHistorySourceFile(historySource, path)
	}

	app.SetPrintLogo(func(*console.Console) { fmt.Println(opts.Banner) })

	return app.StartContext(ctx)
}

// prepareHistoryFile creates the history file with owner-only permissions.
func prepareHistoryFile() (string, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}

	path := filepath.Join(home, historyFileName)

	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, historyFileMode)
	if err != nil {
		return "", err
	}

	if err := f.Close(); err != nil {
		return "", err
	}

	if err := os.Chmod(path, historyFileMode); err != nil {
		return "", err
	}

	return path, nil
}
