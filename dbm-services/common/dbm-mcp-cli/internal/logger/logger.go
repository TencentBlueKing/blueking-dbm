package logger

import (
	"fmt"
	"log/slog"
	"os"
	"sync"
)

const envKey = "MCPORTER_LOG"

var (
	slogger *slog.Logger
	logFile *os.File
	once    sync.Once
	enabled bool
)

// Init initializes the global logger from the MCPORTER_LOG environment variable.
// Returns true if logging is enabled.
func Init() bool {
	path := os.Getenv(envKey)
	if path == "" {
		return false
	}

	once.Do(func() {
		f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0644)
		if err != nil {
			fmt.Fprintf(os.Stderr, "warning: cannot open log file %q: %v\n", path, err)
			return
		}
		logFile = f
		slogger = slog.New(slog.NewJSONHandler(f, &slog.HandlerOptions{
			Level: slog.LevelInfo,
		}))
		enabled = true
	})

	return enabled
}

// Enabled returns true if the logger is active.
func Enabled() bool {
	return enabled
}

// Log writes a structured log entry using slog.
// Fields: command, server, tool, args, duration, error, exit_status.
func Log(command, server, tool string, args map[string]interface{}, duration string, exitStatus string, errMsg string) {
	if slogger == nil {
		return
	}

	attrs := []slog.Attr{
		slog.String("command", command),
		slog.String("exit_status", exitStatus),
	}
	if server != "" {
		attrs = append(attrs, slog.String("server", server))
	}
	if tool != "" {
		attrs = append(attrs, slog.String("tool", tool))
	}
	if len(args) > 0 {
		attrs = append(attrs, slog.Any("args", args))
	}
	if duration != "" {
		attrs = append(attrs, slog.String("duration", duration))
	}
	if errMsg != "" {
		attrs = append(attrs, slog.String("error", errMsg))
	}

	// Convert []slog.Attr to []any for LogAttrs
	slogger.LogAttrs(nil, slog.LevelInfo, "mcporter", attrs...)
}

// Close closes the log file.
func Close() {
	if logFile == nil {
		return
	}
	logFile.Close()
	logFile = nil
	slogger = nil
	enabled = false
}
