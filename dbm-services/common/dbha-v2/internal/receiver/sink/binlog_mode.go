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

package sink

import (
	"fmt"
	"strings"
)

const (
	binlogModeStatement = "statement"
	binlogModeOff       = "off"
	binlogModeServer    = "server"
)

// normalizeBinlogMode trims spaces and lowercases mode.
// An empty value means statement. Unknown values return ErrSinkConfig.
func normalizeBinlogMode(mode string) (string, error) {
	normalized := strings.ToLower(strings.TrimSpace(mode))
	if normalized == "" {
		return binlogModeStatement, nil
	}
	switch normalized {
	case binlogModeStatement, binlogModeOff, binlogModeServer:
		return normalized, nil
	default:
		return "", fmt.Errorf(
			"%w: invalid binlogMode %q, allowed: %s, %s, %s",
			ErrSinkConfig, mode, binlogModeStatement, binlogModeOff, binlogModeServer,
		)
	}
}

// binlogSessionVariables maps a normalized binlog mode to DSN session variables.
// server returns nil so no session variables are set.
func binlogSessionVariables(mode string) map[string]string {
	switch mode {
	case binlogModeStatement:
		return map[string]string{"binlog_format": "'STATEMENT'"}
	case binlogModeOff:
		return map[string]string{"sql_log_bin": "OFF"}
	default:
		return nil
	}
}

// wrapSinkConfigError returns err wrapped with ErrSinkConfig when err is not nil.
func wrapSinkConfigError(err error) error {
	if err == nil {
		return nil
	}
	if IsSinkConfigError(err) {
		return err
	}
	return fmt.Errorf("%w: %w", ErrSinkConfig, err)
}
