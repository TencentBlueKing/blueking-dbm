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

package config_test

import (
	"os"
	"path/filepath"
	"testing"

	"dbm-services/common/dbha-v2/internal/receiver/config"

	"github.com/spf13/viper"
)

func TestSinkConfigParsesBinlogMode(t *testing.T) {
	t.Parallel()

	cases := []struct {
		name  string
		value string
	}{
		{name: "unquoted", value: "off"},
		{name: "quoted", value: `"off"`},
	}
	for _, tc := range cases {
		tc := tc
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			dir := t.TempDir()
			path := filepath.Join(dir, "receiver.yaml")
			content := []byte("" +
				"name: receiver\n" +
				"service:\n" +
				"  sink:\n" +
				"    - name: mysql\n" +
				"      enable: true\n" +
				"      binlogMode: " + tc.value + "\n")
			if err := os.WriteFile(path, content, 0o644); err != nil {
				t.Fatalf("write config: %s", err)
			}

			v := viper.New()
			v.SetConfigFile(path)
			if err := v.ReadInConfig(); err != nil {
				t.Fatalf("read config: %s", err)
			}
			var cfg config.Configuration
			if err := v.Unmarshal(&cfg); err != nil {
				t.Fatalf("unmarshal: %s", err)
			}
			if len(cfg.Service.Sinks) != 1 {
				t.Fatalf("expected 1 sink, got %d", len(cfg.Service.Sinks))
			}
			if cfg.Service.Sinks[0].BinlogMode != "off" {
				t.Fatalf("binlogMode: got %q", cfg.Service.Sinks[0].BinlogMode)
			}
		})
	}
}

func TestSinkConfigParsesOmitDataDbTypes(t *testing.T) {
	t.Parallel()

	cases := []struct {
		name    string
		yaml    string
		wantNil bool
		want    []string
	}{
		{name: "missing", yaml: "", wantNil: true},
		{name: "empty", yaml: "      omitDataDbTypes: []\n", want: []string{}},
		{name: "mysql", yaml: "      omitDataDbTypes: [mysql]\n", want: []string{"mysql"}},
	}
	for _, tc := range cases {
		tc := tc
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			dir := t.TempDir()
			path := filepath.Join(dir, "receiver.yaml")
			content := []byte("" +
				"name: receiver\n" +
				"service:\n" +
				"  sink:\n" +
				"    - name: mysql\n" +
				"      enable: true\n" +
				tc.yaml)
			if err := os.WriteFile(path, content, 0o644); err != nil {
				t.Fatalf("write config: %s", err)
			}

			v := viper.New()
			v.SetConfigFile(path)
			if err := v.ReadInConfig(); err != nil {
				t.Fatalf("read config: %s", err)
			}
			var cfg config.Configuration
			if err := v.Unmarshal(&cfg); err != nil {
				t.Fatalf("unmarshal: %s", err)
			}
			if len(cfg.Service.Sinks) != 1 {
				t.Fatalf("expected 1 sink, got %d", len(cfg.Service.Sinks))
			}
			got := cfg.Service.Sinks[0].OmitDataDbTypes
			if tc.wantNil {
				if got != nil {
					t.Fatalf("omitDataDbTypes: got %#v, want nil", *got)
				}
				return
			}
			if got == nil {
				t.Fatal("omitDataDbTypes is nil, want a slice")
			}
			if len(*got) != len(tc.want) {
				t.Fatalf("omitDataDbTypes: got %#v, want %#v", *got, tc.want)
			}
			for i := range tc.want {
				if (*got)[i] != tc.want[i] {
					t.Fatalf("omitDataDbTypes: got %#v, want %#v", *got, tc.want)
				}
			}
		})
	}
}
