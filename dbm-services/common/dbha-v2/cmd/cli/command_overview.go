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
	"dbm-services/common/dbha-v2/internal/cli/discover"
	"dbm-services/common/dbha-v2/internal/cli/handler"
	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/pkg/version"

	"github.com/spf13/cobra"
)

func newServersCmd(a *app) *cobra.Command {
	opts := handler.ServersOptions{}

	cmd := &cobra.Command{
		Use:   cmdUseServers,
		Short: cmdShortServers,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			opts.Output = outputOf(cmd)
			if err := opts.Validate(); err != nil {
				return err
			}

			sess, err := a.sessionFor(cmd.Context(), cmd, discover.NeedAdmin)
			if err != nil {
				return err
			}

			return handler.Servers(cmd.Context(), sess, cmd.OutOrStdout(), opts)
		},
	}

	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageServerStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageServerEnd)
	cmd.Flags().StringVar(&opts.Like, flagLike, "", flagUsageServerLike)

	return cmd
}

func newSummaryCmd(a *app) *cobra.Command {
	opts := handler.SummaryOptions{}

	cmd := &cobra.Command{
		Use:   cmdUseSummary,
		Short: cmdShortSummary,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			opts.Output = outputOf(cmd)
			opts.ActiveWithinSet = cmd.Flags().Changed(flagActiveWithin)
			opts.SwitchWithinSet = cmd.Flags().Changed(flagSwitchWithin)
			if err := opts.Validate(); err != nil {
				return err
			}

			sess, err := a.sessionFor(cmd.Context(), cmd, discover.NeedSummary)
			if err != nil {
				return err
			}

			return handler.Summary(cmd.Context(), sess, cmd.OutOrStdout(), opts)
		},
	}

	cmd.Flags().DurationVar(&opts.ActiveWithin, flagActiveWithin, defaultSummaryActiveWithin, flagUsageSummaryAct)
	cmd.Flags().DurationVar(&opts.SwitchWithin, flagSwitchWithin, defaultSummarySwitchWithin, flagUsageSwitchWithin)
	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageSummaryStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageSummaryEnd)

	return cmd
}

func newStatusCmd(a *app) *cobra.Command {
	opts := handler.StatusOptions{}
	var bkCloudID int

	cmd := &cobra.Command{
		Use:   cmdUseStatus,
		Short: cmdShortStatus,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			opts.Page.Output = outputOf(cmd)
			opts.BkCloudID = optionalInt(cmd, flagBkCloudID, bkCloudID)
			if err := opts.Validate(); err != nil {
				return err
			}

			if !opts.Precise() {
				if err := page.ValidateLimit(opts.Page.Limit); err != nil {
					return err
				}
			}

			sess, err := a.sessionFor(cmd.Context(), cmd, discover.NeedStorage)
			if err != nil {
				return err
			}

			if !opts.Precise() {
				attachPager(cmd, &opts.Page)
			}
			return handler.Status(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
		},
	}

	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().IntVar(&opts.Port, flagPort, 0, flagUsagePort)
	cmd.Flags().IntVar(&bkCloudID, flagBkCloudID, 0, flagUsageBkCloudID)
	cmd.Flags().StringVar(&opts.HarvestType, flagHarvestType, "", flagUsageHarvestType)
	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageStatusStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageStatusEnd)
	cmd.Flags().StringVar(&opts.Like, flagLike, "", flagUsageStatusLike)
	cmd.Flags().BoolVar(&opts.Raw, flagRaw, false, flagUsageRaw)
	addPageFlags(cmd, &opts.Page)

	return cmd
}

func newVersionCmd(*app) *cobra.Command {
	return &cobra.Command{
		Use:   cmdUseVersion,
		Short: cmdShortVersion,
		Args:  cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			version.Print(appName)
		},
	}
}
