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
	"dbm-services/common/dbha-v2/pkg/version"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/handler"

	"github.com/spf13/cobra"
)

func newServersCmd(a *app) *cobra.Command {
	return &cobra.Command{
		Use:   cmdUseServers,
		Short: cmdShortServers,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			return handler.Servers(cmd.Context(), sess, cmd.OutOrStdout(), outputOf(cmd))
		},
	}
}

func newSummaryCmd(a *app) *cobra.Command {
	opts := handler.SummaryOptions{}

	cmd := &cobra.Command{
		Use:   cmdUseSummary,
		Short: cmdShortSummary,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			opts.Output = outputOf(cmd)

			return handler.Summary(cmd.Context(), sess, cmd.OutOrStdout(), opts)
		},
	}

	cmd.Flags().DurationVar(&opts.ActiveWithin, flagActiveWithin, defaultSummaryActiveWithin, flagUsageSummaryAct)
	cmd.Flags().DurationVar(&opts.SwitchWithin, flagSwitchWithin, defaultSummarySwitchWithin, flagUsageSwitchWithin)

	return cmd
}

func newStatusCmd(a *app) *cobra.Command {
	opts := handler.StatusOptions{}

	cmd := &cobra.Command{
		Use:   cmdUseStatus,
		Short: cmdShortStatus,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			opts.Output = outputOf(cmd)

			return handler.Status(cmd.Context(), sess, cmd.OutOrStdout(), opts)
		},
	}

	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().IntVar(&opts.Port, flagPort, 0, flagUsagePort)
	cmd.Flags().IntVar(&opts.BkCloudID, flagBkCloudID, 0, flagUsageBkCloudID)
	cmd.Flags().StringVar(&opts.HarvestType, flagHarvestType, "", flagUsageHarvestType)
	cmd.Flags().BoolVar(&opts.Raw, flagRaw, false, flagUsageRaw)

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
