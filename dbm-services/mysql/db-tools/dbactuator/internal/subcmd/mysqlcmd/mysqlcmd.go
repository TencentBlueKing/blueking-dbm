/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

// Package mysqlcmd TODO
package mysqlcmd

import (
	"dbm-services/mysql/db-tools/dbactuator/internal/subcmd/mysqlcmd/checksum"

	"github.com/spf13/cobra"

	"dbm-services/mysql/db-tools/dbactuator/internal/subcmd"
	v2 "dbm-services/mysql/db-tools/dbactuator/internal/subcmd/mysqlcmd/v2"
	"dbm-services/mysql/db-tools/dbactuator/internal/subcmd/mysqlcmd/v2/clone_grants_from_file"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/templates"
)

// NewMysqlCommand mysql子命令
func NewMysqlCommand() *cobra.Command {
	cmds := &cobra.Command{
		Use:   "mysql [mysql operation]",
		Short: "MySQL Operation Command Line Interface",
		RunE:  subcmd.ValidateSubCommand(),
	}
	groups := templates.CommandGroups{
		{
			Message: "mysql operation sets",
			Commands: []*cobra.Command{
				NewDeployMySQLInstanceCommand(),
				NewUnInstallMysqlCommand(),
				NewGrantReplCommand(),
				NewExecSQLFileCommand(),
				CloneClientGrantCommand(),
				NewUpgradeMySQLCommand(),
				MycnfChangeCommand(),
				FindLocalBackupCommand(),
				MycnfCloneCommand(),
				NewCutOverToSlaveCommand(),
				CleanMysqlCommand(),
				PtTableSyncCommand(),
				ParseBinlogTimeCommand(),
				// FlashbackBinlogCommand(),
				checksum.NewPtTableChecksumCommand(), // 灰度兼容, 临时保留
				checksum.NewChecksumGoCommand(),
				checksum.NewChecksumRsCommand(),
				NewInstallNewDbBackupCommand(), // 回档备份在用
				ClearInstanceConfigCommand(),
				NewExecPartitionSQLCommand(),
				NewBackupDemandCommand(),
				NewDropTableCommand(),
				NewDtsCutoverCommand(),
				NewEnableTokudbPluginCommand(),
				NewOpenAreaDumpSchemaCommand(),
				NewOpenAreaImportSchemaCommand(),
				NewOpenAreaDumpData(),
				NewOpenAreaImportData(),
				OSCmdRunCommand(),
				OSInfoGetCommand(),
				NewStandardizeMySQLCommand(),
				NewMysqlDataMigrateDumpCommand(),
				NewMysqlDataMigrateImportCommand(),
				NewDbConsoleDumpCommand(),
				NewTruncatePreDropStageOnRemoteCommand(),
				NewTruncateOnMySQLCommand(),
				NewRenameOnMySQLCommand(),
				NewTruncateDBsInUsingCommand(),
				NewRenameDBsInUsingCommand(),
				NewRenamePreDropToOnRemoteCommand(),
				NewCheckProcesslistExecSQLFilCommand(),
				ChangeServerIdCommand(),
				RestartMysqldCommand(),
				StopMysqldCommand(),
				GoFlashbackBinlogCommand(),
				NewFastExecuteSqlActCommand(),
				v2.NewPreparePeripheralToolsBinaryCommand(),
				v2.NewGenPeripheralToolsConfigCommand(),
				v2.NewReloadPeripheralToolsConfigCommand(),
				v2.NewInitCommonConfigCommand(),
				NewMysqlPartitionExec(),
				clone_grants_from_file.NewCloneGrantsDumpPrivCommand(),
				clone_grants_from_file.NewCloneGrantsParsePrivFileCommand(),
				clone_grants_from_file.NewCloneGrantsPrecheckCreateCommand(),
				clone_grants_from_file.NewCloneGrantsImportCreateCommand(),
				clone_grants_from_file.NewCloneGrantsImportGrantCommand(),
				clone_grants_from_file.NewCloneGrantsVerifyCreateCommand(),
				clone_grants_from_file.NewCloneGrantsVerifyGrantCommand(),
				NewPrivMergeDBCommand(),
			},
		},
		{
			Message: "mysql semantic check operation sets",
			Commands: []*cobra.Command{
				NewSenmanticDumpSchemaCommand(),
			},
		},
		{
			Message: "mysql slave operation  sets",
			Commands: []*cobra.Command{
				NewBuildMsRelatioCommand(),
				RestoreDRCommand(),
				RestoreDRAfterCommand(),
				RecoverBinlogCommand(),
				GoApplyBinlogCommand(),
			},
		},
		{
			Message: "mysql upgrade operation sets",
			Commands: []*cobra.Command{
				NewUpgradeRelinkMySQLCommand(),
				NewUpgradePrepareMySQLCommand(),
				NewUpgradeRestartMySQLCommand(),
				NewUpgradeStartMySQLCommand(),
				NewUpgradeCheckMySQLCommand(),
				NewUpgradeExecMySQLCommand(),
				NewUpgradeRelinkTdbctlCommand(),
			},
		},
	}
	groups.Add(cmds)
	return cmds
}
