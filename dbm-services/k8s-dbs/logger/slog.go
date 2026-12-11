/*
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.

Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.

Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.

You may obtain a copy of the License at
https://opensource.org/licenses/MIT

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package logger

import (
	"errors"
	"log/slog"
	"os"
	"runtime"

	conconst "k8s-dbs/common/constant"
	commutil "k8s-dbs/common/util"

	pkgerrors "github.com/pkg/errors"
)

// InitSlog configures the process logger used before the HTTP middleware is initialized.
func InitSlog() {
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{
		AddSource: true,
		Level:     getSlogLevel(),
	})))
}

// getSlogLevel maps LOG_LEVEL to slog.Level so startup logs follow the same env as zap.
func getSlogLevel() slog.Level {
	switch commutil.GetEnv(conconst.EnvLogLevel, conconst.DefaultLogLevel) {
	case "debug":
		return slog.LevelDebug
	case "warn":
		return slog.LevelWarn
	case "error":
		return slog.LevelError
	default:
		return slog.LevelInfo
	}
}

// ErrorSource returns the original capture site, even when upper layers wrap the error again.
func ErrorSource(err error) slog.Attr {
	var traced interface {
		error
		StackTrace() pkgerrors.StackTrace
	}
	var stack pkgerrors.StackTrace
	for errors.As(err, &traced) {
		if frames := traced.StackTrace(); len(frames) != 0 {
			stack = frames
		}
		err = errors.Unwrap(traced)
	}
	if len(stack) == 0 {
		return slog.Attr{}
	}

	pc := uintptr(stack[0]) - 1
	function := runtime.FuncForPC(pc)
	if function == nil {
		return slog.Attr{}
	}
	file, line := function.FileLine(pc)
	return slog.Group("error_source",
		slog.String("function", function.Name()),
		slog.String("file", file),
		slog.Int("line", line),
	)
}
