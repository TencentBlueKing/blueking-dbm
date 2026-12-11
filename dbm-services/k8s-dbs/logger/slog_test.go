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
	"fmt"
	"log/slog"
	"strings"
	"testing"

	conconst "k8s-dbs/common/constant"

	"github.com/pkg/errors"
	"github.com/stretchr/testify/require"
)

func captureQueryError() error {
	return errors.New("query failed")
}

func TestErrorSource(t *testing.T) {
	err := errors.Wrap(captureQueryError(), "list configurations")
	attr := ErrorSource(fmt.Errorf("start informers: %w", err))
	require.Equal(t, "error_source", attr.Key)

	values := make(map[string]slog.Value)
	for _, field := range attr.Value.Group() {
		values[field.Key] = field.Value
	}
	require.Equal(t, "k8s-dbs/logger.captureQueryError", values["function"].String())
	require.True(t, strings.HasSuffix(values["file"].String(), "/logger/slog_test.go"))
	require.Positive(t, values["line"].Int64())
}

func TestErrorSourceWithoutStack(t *testing.T) {
	for _, err := range []error{nil, fmt.Errorf("untraced error")} {
		require.True(t, ErrorSource(err).Equal(slog.Attr{}))
	}
}

func TestGetSlogLevel(t *testing.T) {
	t.Setenv(conconst.EnvLogLevel, "")
	require.Equal(t, slog.LevelInfo, getSlogLevel())

	cases := map[string]slog.Level{
		"debug":   slog.LevelDebug,
		"info":    slog.LevelInfo,
		"warn":    slog.LevelWarn,
		"error":   slog.LevelError,
		"unknown": slog.LevelInfo,
	}
	for level, want := range cases {
		t.Run(level, func(t *testing.T) {
			t.Setenv(conconst.EnvLogLevel, level)
			require.Equal(t, want, getSlogLevel())
		})
	}
}
