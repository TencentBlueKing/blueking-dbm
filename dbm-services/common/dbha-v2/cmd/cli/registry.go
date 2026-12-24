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
	"dbm-services/common/dbha-v2/internal/cli/handler"
	"dbm-services/common/dbha-v2/internal/cli/page"

	"github.com/spf13/cobra"
)

type commandFactory func(*app) *cobra.Command

// commandFactories lists the subcommands registered on the root command.
func commandFactories() []commandFactory {
	return []commandFactory{
		newSummaryCmd,
		newServersCmd,
		newSwitchQueueCmd,
		newSwitchLogCmd,
		newStatusCmd,
		newProbeVersionCmd,
		newVersionCmd,
	}
}

func addPageFlags(cmd *cobra.Command, opts *handler.PageOptions) {
	if cmd.Long == "" {
		cmd.Long = cmd.Short
	}
	cmd.Long += cmdPagerHelp
	cmd.Flags().IntVar(&opts.Limit, flagLimit, page.DefaultLimit, flagUsageLimit)
	cmd.Flags().StringVar(&opts.Cursor, flagCursor, "", flagUsageCursor)
	cmd.Flags().BoolVar(&opts.All, flagAll, false, flagUsageAll)
	cmd.Flags().BoolVar(&opts.NoPager, flagNoPager, false, flagUsageNoPager)
}

// optionalInt returns a pointer to v only when the flag was set explicitly.
func optionalInt(cmd *cobra.Command, name string, v int) *int {
	if !cmd.Flags().Changed(name) {
		return nil
	}

	return &v
}
