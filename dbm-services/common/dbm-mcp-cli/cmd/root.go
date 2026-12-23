package cmd

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime/debug"
	"strings"

	"github.com/spf13/cobra"
)

var (
	cfgFile    string
	rootDir    string
	jsonOutput bool
)

var rootCmd = &cobra.Command{
	Short:        "MCP, made portable — Go implementation",
	SilenceUsage: true,
}

func Execute() {
	if err := rootCmd.Execute(); err != nil {
		os.Exit(1)
	}
}

func commandName() string {
	for _, path := range []string{os.Args[0], executablePath()} {
		if path == "" {
			continue
		}
		name := cleanBaseName(path)
		if !isEphemeralGoBinary(name, path) {
			return name
		}
	}

	if info, ok := debug.ReadBuildInfo(); ok && info.Path != "" {
		return filepath.Base(info.Path)
	}

	return cleanBaseName(os.Args[0])
}

func executablePath() string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	return exe
}

func cleanBaseName(path string) string {
	return strings.TrimSuffix(filepath.Base(path), ".exe")
}

func isEphemeralGoBinary(name, path string) bool {
	if strings.HasPrefix(name, "___go_build_") {
		return true
	}
	return name == "main" && strings.Contains(path, "go-build")
}

func init() {
	name := commandName()
	rootCmd.Use = name
	rootCmd.Long = fmt.Sprintf(`%s is a Go implementation of mcporter that discovers MCP servers
configured in your editors (Cursor, Claude, VS Code, etc.) and provides
unified list and call interfaces.`, name)
	rootCmd.PersistentFlags().StringVar(&cfgFile, "config", "", "override config file path")
	rootCmd.PersistentFlags().StringVar(&rootDir, "root", "", "override root directory")
	rootCmd.PersistentFlags().BoolVar(&jsonOutput, "json", false, "output stable JSON to stdout")
}
