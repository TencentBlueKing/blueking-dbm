package main

import (
	"dbm-services/common/dbm-mcp-cli/cmd"
	"dbm-services/common/dbm-mcp-cli/internal/logger"
)

func main() {
	logger.Init()
	defer logger.Close()
	cmd.Execute()
}
