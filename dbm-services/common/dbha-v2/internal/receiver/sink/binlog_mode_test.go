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
	"reflect"
	"testing"
)

func TestNormalizeBinlogMode(t *testing.T) {
	t.Parallel()

	cases := []struct {
		name    string
		in      string
		want    string
		wantErr bool
	}{
		{name: "empty", in: "", want: binlogModeServer},
		{name: "blank", in: "  ", want: binlogModeServer},
		{name: "statement", in: "statement", want: binlogModeStatement},
		{name: "STATEMENT", in: "STATEMENT", want: binlogModeStatement},
		{name: "padded off", in: " off ", want: binlogModeOff},
		{name: "server", in: "server", want: binlogModeServer},
		{name: "invalid", in: "row", wantErr: true},
	}
	for _, tc := range cases {
		tc := tc
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			got, err := normalizeBinlogMode(tc.in)
			if tc.wantErr {
				if err == nil || !IsSinkConfigError(err) {
					t.Fatalf("expected ErrSinkConfig, got: %v", err)
				}
				return
			}
			if err != nil {
				t.Fatalf("unexpected error: %s", err)
			}
			if got != tc.want {
				t.Fatalf("got %q, want %q", got, tc.want)
			}
		})
	}
}

func TestBinlogSessionVariables(t *testing.T) {
	t.Parallel()

	cases := []struct {
		mode string
		want map[string]string
	}{
		{mode: binlogModeStatement, want: map[string]string{"binlog_format": "'STATEMENT'"}},
		{mode: binlogModeOff, want: map[string]string{"sql_log_bin": "OFF"}},
		{mode: binlogModeServer, want: nil},
	}
	for _, tc := range cases {
		tc := tc
		t.Run(tc.mode, func(t *testing.T) {
			t.Parallel()
			got := binlogSessionVariables(tc.mode)
			if !reflect.DeepEqual(got, tc.want) {
				t.Fatalf("got %#v, want %#v", got, tc.want)
			}
		})
	}
}
