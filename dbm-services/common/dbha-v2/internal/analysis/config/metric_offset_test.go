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

package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"github.com/spf13/viper"
)

func loadWithMetricOffset(t *testing.T, block string) DbMetricOffsets {
	t.Helper()

	saved := Cfg
	t.Cleanup(func() {
		Cfg = saved
		viper.Reset()
	})

	const scanInterval = "  scanInterval: 3s\n"
	content := strings.Replace(minimalAnalysisYAML, scanInterval, scanInterval+block, 1)
	path := filepath.Join(t.TempDir(), "analysis.yaml")
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write temp analysis.yaml failed, errmsg: %s", err)
	}

	if err := Load(path); err != nil {
		t.Fatalf("Load failed, errmsg: %s", err)
	}

	return Cfg.Workflow.ReadDbMetricOffsetDuration
}

func TestLoad_ReadDbMetricOffsetPerDbType(t *testing.T) {
	got := loadWithMetricOffset(t, "  readDbMetricOffsetDuration:\n    common: -30s\n    redis: -15s\n")
	want := DbMetricOffsets{Common: -30 * time.Second, Redis: -15 * time.Second}
	if got != want {
		t.Fatalf("got: %+v, want: %+v", got, want)
	}
}

func TestLoad_ReadDbMetricOffsetDefaults(t *testing.T) {
	got := loadWithMetricOffset(t, "")
	if got != DefaultDbMetricOffsets() {
		t.Fatalf("omitted block must keep defaults, got: %+v", got)
	}
}

func TestLoad_ReadDbMetricOffsetOnlyCommon(t *testing.T) {
	got := loadWithMetricOffset(t, "  readDbMetricOffsetDuration:\n    common: -30s\n")
	want := DbMetricOffsets{Common: -30 * time.Second, Redis: DefaultReadDbMetricOffsetRedis}
	if got != want {
		t.Fatalf("got: %+v, want: %+v", got, want)
	}
}

func TestLoad_ReadDbMetricOffsetNonNegativeFallsBack(t *testing.T) {
	got := loadWithMetricOffset(t, "  readDbMetricOffsetDuration:\n    common: 30s\n    redis: 0s\n")
	if got != DefaultDbMetricOffsets() {
		t.Fatalf("non-negative windows must fall back to defaults, got: %+v", got)
	}
}

func TestDbMetricOffsetsFor(t *testing.T) {
	o := DbMetricOffsets{Common: -30 * time.Second, Redis: -15 * time.Second}

	if got := o.For(haprobe.DbTypeRedis); got != -15*time.Second {
		t.Fatalf("redis window, got: %s", got)
	}
	for _, dt := range []haprobe.DbType{haprobe.DbTypeMySql, haprobe.DbTypeMongo, haprobe.DbTypeUnknown} {
		if got := o.For(dt); got != -30*time.Second {
			t.Fatalf("db type %s must use the common window, got: %s", dt, got)
		}
	}
	if got := o.Widest(); got != -30*time.Second {
		t.Fatalf("widest window, got: %s", got)
	}

	o.Redis = -2 * time.Minute
	if got := o.Widest(); got != -2*time.Minute {
		t.Fatalf("widest window must follow the longer redis window, got: %s", got)
	}
}
