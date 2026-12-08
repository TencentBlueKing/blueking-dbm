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

package receiver

import (
	"net"
	"sync/atomic"
	"testing"

	"dbm-services/common/dbha-v2/internal/receiver/config"
	"dbm-services/common/dbha-v2/internal/receiver/sink"
)

type closeTrackSinker struct {
	closed atomic.Bool
}

func (c *closeTrackSinker) Save(*sink.Message) error { return nil }

func (c *closeTrackSinker) Close() { c.closed.Store(true) }

func TestCreateSinkersConfigErrorFails(t *testing.T) {
	prev := config.Cfg.Service.Sinks
	t.Cleanup(func() { config.Cfg.Service.Sinks = prev })

	config.Cfg.Service.Sinks = []config.SinkConfig{{
		Name:       "mysql",
		Enable:     true,
		BinlogMode: "row",
		Endpoint:   "127.0.0.1:1",
	}}

	svc := &Service{}
	err := svc.createSinkers()
	if err == nil || !sink.IsSinkConfigError(err) {
		t.Fatalf("expected sink config error, got: %v", err)
	}
	if len(svc.sinkers) != 0 {
		t.Fatalf("expected no sinkers, got %d", len(svc.sinkers))
	}
}

func TestCreateSinkersConfigErrorClosesExisting(t *testing.T) {
	prev := config.Cfg.Service.Sinks
	t.Cleanup(func() { config.Cfg.Service.Sinks = prev })

	config.Cfg.Service.Sinks = []config.SinkConfig{{
		Name:       "mysql",
		Enable:     true,
		BinlogMode: "row",
		Endpoint:   "127.0.0.1:1",
	}}

	existing := &closeTrackSinker{}
	svc := &Service{sinkers: []sink.Sinker{existing}}
	err := svc.createSinkers()
	if err == nil || !sink.IsSinkConfigError(err) {
		t.Fatalf("expected sink config error, got: %v", err)
	}
	if !existing.closed.Load() {
		t.Fatal("existing sinker was not closed")
	}
	if svc.sinkers != nil {
		t.Fatalf("expected sinkers cleared, got %d", len(svc.sinkers))
	}
}

func TestCreateSinkersPlainErrorSkips(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %s", err)
	}
	addr := ln.Addr().String()
	_ = ln.Close()

	prev := config.Cfg.Service.Sinks
	t.Cleanup(func() { config.Cfg.Service.Sinks = prev })

	config.Cfg.Service.Sinks = []config.SinkConfig{{
		Name:       "mysql",
		Enable:     true,
		BinlogMode: "server",
		Endpoint:   addr,
		User:       "u",
		Password:   "p",
	}}

	svc := &Service{}
	err = svc.createSinkers()
	if err != nil {
		t.Fatalf("plain connect error must be skipped, got: %v", err)
	}
	if len(svc.sinkers) != 0 {
		t.Fatalf("expected no sinkers after skipped failure, got %d", len(svc.sinkers))
	}
}
