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

package harvest

import (
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/probe/config"
)

func TestRedisCollectInterval(t *testing.T) {
	tests := []struct {
		name string
		cfg  *config.RawHarvesterConfig
		want time.Duration
	}{
		{
			name: "nil config falls back to default",
			cfg:  nil,
			want: defaultCollectInterval,
		},
		{
			name: "negative interval falls back to default",
			cfg:  &config.RawHarvesterConfig{Interval: -5 * time.Second},
			want: defaultCollectInterval,
		},
		{
			name: "zero interval falls back to default",
			cfg:  &config.RawHarvesterConfig{Interval: 0},
			want: defaultCollectInterval,
		},
		{
			name: "sub-second interval clamped to minimum",
			cfg:  &config.RawHarvesterConfig{Interval: 500 * time.Millisecond},
			want: minCollectInterval,
		},
		{
			name: "minimum interval preserved",
			cfg:  &config.RawHarvesterConfig{Interval: time.Second},
			want: time.Second,
		},
		{
			name: "sandbox 3s interval preserved",
			cfg:  &config.RawHarvesterConfig{Interval: 3 * time.Second},
			want: 3 * time.Second,
		},
		{
			name: "default 20s interval preserved",
			cfg:  &config.RawHarvesterConfig{Interval: 20 * time.Second},
			want: 20 * time.Second,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			r := &Redis{cfg: tt.cfg}
			if got := r.collectInterval(); got != tt.want {
				t.Fatalf("collectInterval() = %s, want %s", got, tt.want)
			}
		})
	}
}
