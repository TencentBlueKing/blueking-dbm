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
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/handler"

	"github.com/spf13/cobra"
)

func newSwitchQueueCmd(a *app) *cobra.Command {
	opts := handler.SwitchQueueOptions{}

	cmd := &cobra.Command{
		Use:   cmdUseSwitchQueue,
		Short: cmdShortSwitchQueue,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			opts.Page.Output = outputOf(cmd)

			meta, err := handler.SwitchQueue(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
			if err != nil {
				return err
			}

			a.recordPage(cmd, meta)

			return nil
		},
	}

	cmd.Flags().IntVar(&opts.App, flagApp, 0, flagUsageApp)
	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().IntVar(&opts.Port, flagPort, 0, flagUsagePort)
	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageEnd)
	addPageFlags(cmd, &opts.Page)

	return cmd
}

func newSwitchLogCmd(a *app) *cobra.Command {
	opts := handler.SwitchLogOptions{}
	var bkCloudID int

	cmd := &cobra.Command{
		Use:   cmdUseSwitchLog,
		Short: cmdShortSwitchLog,
		Long:  cmdLongSwitchLog,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			opts.Page.Output = outputOf(cmd)
			opts.BkCloudID = optionalInt(cmd, flagBkCloudID, bkCloudID)

			meta, err := handler.SwitchLog(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
			if err != nil {
				return err
			}

			a.recordPage(cmd, meta)

			return nil
		},
	}

	cmd.Flags().IntVar(&opts.SwID, flagSwID, 0, flagUsageSwID)
	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().IntVar(&opts.Port, flagPort, 0, flagUsagePort)
	cmd.Flags().IntVar(&opts.BkBizID, flagBkBizID, 0, flagUsageBkBizID)
	cmd.Flags().IntVar(&bkCloudID, flagBkCloudID, 0, flagUsageBkCloudID)
	addPageFlags(cmd, &opts.Page)

	return cmd
}

func newProbeVersionCmd(a *app) *cobra.Command {
	opts := handler.ProbeVersionOptions{}
	var bkCloudID int

	cmd := &cobra.Command{
		Use:   cmdUseProbeVersion,
		Short: cmdShortProbeVersion,
		Long:  cmdLongProbeVersion,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			sess, err := a.session()
			if err != nil {
				return err
			}

			opts.Page.Output = outputOf(cmd)
			opts.BkCloudID = optionalInt(cmd, flagBkCloudID, bkCloudID)

			meta, err := handler.ProbeVersion(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
			if err != nil {
				return err
			}

			a.recordPage(cmd, meta)

			return nil
		},
	}

	cmd.Flags().IntVar(&bkCloudID, flagBkCloudID, 0, flagUsageBkCloudID)
	cmd.Flags().DurationVar(&opts.ActiveWithin, flagActiveWithin, defaultProbeActiveWithin, flagUsageActiveWithin)
	cmd.Flags().StringVar(&opts.Version, flagVersion, "", flagUsageVersion)
	cmd.Flags().BoolVar(&opts.List, flagList, false, flagUsageList)
	addPageFlags(cmd, &opts.Page)

	return cmd
}
