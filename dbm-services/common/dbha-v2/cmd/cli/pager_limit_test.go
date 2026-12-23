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

package main

import (
	"errors"
	"testing"

	"dbm-services/common/dbha-v2/internal/cli/handler"
)

func TestDynamicPageLimit(t *testing.T) {
	t.Parallel()

	cases := []struct {
		name   string
		height int
		want   int
	}{
		{name: "non-positive height falls back to minimum", height: 0, want: dynamicLimitMinRows},
		{name: "small terminal is clamped to minimum", height: 24, want: dynamicLimitMinRows},
		{name: "common terminal keeps visible rows", height: 48, want: 38},
		{name: "large terminal is clamped to maximum", height: 220, want: dynamicLimitMaxRows},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			if got := dynamicPageLimit(tc.height); got != tc.want {
				t.Fatalf("dynamicPageLimit(%d) = %d, want %d", tc.height, got, tc.want)
			}
		})
	}
}

func TestResolveAdaptivePageLimit(t *testing.T) {
	t.Parallel()

	cases := []struct {
		name     string
		opts     handler.PageOptions
		limitSet bool
		height   int
		sizeErr  error
		want     int
	}{
		{
			name:     "keeps explicit limit",
			opts:     handler.PageOptions{Output: handler.OutputTable, Limit: 77},
			limitSet: true,
			height:   60,
			want:     77,
		},
		{
			name:   "adapts in interactive table mode",
			opts:   handler.PageOptions{Output: handler.OutputTable, Limit: 10},
			height: 50,
			want:   40,
		},
		{
			name:   "keeps default when no pager",
			opts:   handler.PageOptions{Output: handler.OutputTable, Limit: 10, NoPager: true},
			height: 60,
			want:   10,
		},
		{
			name:   "keeps default when all mode",
			opts:   handler.PageOptions{Output: handler.OutputTable, Limit: 10, All: true},
			height: 60,
			want:   10,
		},
		{
			name:   "keeps default in json output",
			opts:   handler.PageOptions{Output: handler.OutputJSON, Limit: 10},
			height: 60,
			want:   10,
		},
		{
			name:    "keeps default on terminal size error",
			opts:    handler.PageOptions{Output: handler.OutputTable, Limit: 10},
			height:  60,
			sizeErr: errors.New("tty size unavailable"),
			want:    10,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			got := resolveAdaptivePageLimit(tc.opts, tc.limitSet, tc.height, tc.sizeErr)
			if got != tc.want {
				t.Fatalf("resolveAdaptivePageLimit() = %d, want %d", got, tc.want)
			}
		})
	}
}
