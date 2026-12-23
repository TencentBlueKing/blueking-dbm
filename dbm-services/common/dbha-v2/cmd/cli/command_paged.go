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

	"github.com/spf13/cobra"
)

func newSwitchQueueCmd(a *app) *cobra.Command {
	opts := handler.SwitchQueueOptions{}

	cmd := &cobra.Command{
		Use:   cmdUseSwitchQueue,
		Short: cmdShortSwitchQueue,
		Long:  cmdLongSwitchQueue,
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			opts.Page.Output = outputOf(cmd)
			opts.AppSet = cmd.Flags().Changed(flagApp)
			if err := opts.Validate(); err != nil {
				return err
			}

			if err := page.ValidateLimit(opts.Page.Limit); err != nil {
				return err
			}

			req := discover.NeedAdmin
			if !opts.UseAdmin() {
				req = discover.NeedStorage
			}

			sess, err := a.sessionFor(cmd.Context(), cmd, req)
			if err != nil {
				return err
			}

			attachPager(cmd, &opts.Page)
			_, err = handler.SwitchQueue(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
			return err
		},
	}

	cmd.Flags().IntVar(&opts.App, flagApp, 0, flagUsageApp)
	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().IntVar(&opts.Port, flagPort, 0, flagUsagePort)
	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageEnd)
	cmd.Flags().StringVar(&opts.Like, flagLike, "", flagUsageQueueLike)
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
			opts.Page.Output = outputOf(cmd)
			opts.BkCloudID = optionalInt(cmd, flagBkCloudID, bkCloudID)
			if err := opts.Validate(); err != nil {
				return err
			}

			req := discover.NeedStorage
			if opts.Source() == handler.SwitchLogSourceAPI {
				req = discover.NeedAdmin
			} else if err := page.ValidateLimit(opts.Page.Limit); err != nil {
				return err
			}

			sess, err := a.sessionFor(cmd.Context(), cmd, req)
			if err != nil {
				return err
			}

			if req == discover.NeedStorage {
				attachPager(cmd, &opts.Page)
			}
			_, err = handler.SwitchLog(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
			return err
		},
	}

	cmd.Flags().IntVar(&opts.UID, flagUID, 0, flagUsageUID)
	cmd.Flags().StringVar(&opts.SwID, flagSwID, "", flagUsageSwID)
	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().IntVar(&opts.Port, flagPort, 0, flagUsagePort)
	cmd.Flags().IntVar(&opts.BkBizID, flagBkBizID, 0, flagUsageBkBizID)
	cmd.Flags().IntVar(&bkCloudID, flagBkCloudID, 0, flagUsageBkCloudID)
	cmd.Flags().StringVar(&opts.Cluster, flagCluster, "", flagUsageCluster)
	cmd.Flags().IntVar(&opts.ClusterID, flagClusterID, 0, flagUsageClusterID)
	cmd.Flags().StringVar(&opts.Level, flagLevel, "", flagUsageLevel)
	cmd.Flags().StringVar(&opts.ActionScope, flagActionScope, "", flagUsageActionScope)
	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageLogStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageLogEnd)
	cmd.Flags().StringVar(&opts.Like, flagLike, "", flagUsageLogLike)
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
			opts.Page.Output = outputOf(cmd)
			opts.BkCloudID = optionalInt(cmd, flagBkCloudID, bkCloudID)
			opts.ActiveWithinSet = cmd.Flags().Changed(flagActiveWithin)
			if err := opts.Validate(); err != nil {
				return err
			}

			if opts.List {
				if err := page.ValidateLimit(opts.Page.Limit); err != nil {
					return err
				}
			}

			sess, err := a.sessionFor(cmd.Context(), cmd, discover.NeedStorage)
			if err != nil {
				return err
			}

			if opts.List {
				attachPager(cmd, &opts.Page)
			}
			_, err = handler.ProbeVersion(cmd.Context(), sess, cmd.OutOrStdout(), cmd.ErrOrStderr(), opts)
			return err
		},
	}

	cmd.Flags().IntVar(&bkCloudID, flagBkCloudID, 0, flagUsageBkCloudID)
	cmd.Flags().DurationVar(&opts.ActiveWithin, flagActiveWithin, defaultProbeActiveWithin, flagUsageActiveWithin)
	cmd.Flags().StringVar(&opts.IP, flagIP, "", flagUsageIP)
	cmd.Flags().StringVar(&opts.Version, flagVersion, "", flagUsageVersion)
	cmd.Flags().StringVar(&opts.Start, flagStart, "", flagUsageProbeStart)
	cmd.Flags().StringVar(&opts.End, flagEnd, "", flagUsageProbeEnd)
	cmd.Flags().StringVar(&opts.Like, flagLike, "", flagUsageProbeLike)
	cmd.Flags().BoolVar(&opts.List, flagList, false, flagUsageList)
	addPageFlags(cmd, &opts.Page)

	return cmd
}
