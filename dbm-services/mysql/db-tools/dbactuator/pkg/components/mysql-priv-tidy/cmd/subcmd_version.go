package main

import (
	"fmt"

	"github.com/spf13/cobra"
)

// version / gitHash 由编译时 -ldflags "-X main.version=... -X main.gitHash=..." 注入
var (
	version string
	gitHash string
)

var subCmdVersion = &cobra.Command{
	Use:   "version",
	Short: "print version information",
	Run: func(cmd *cobra.Command, args []string) {
		fmt.Printf("Version: %s, GitHash: %s\n", version, gitHash)
	},
}

func init() {
	rootCmd.AddCommand(subCmdVersion)
}
