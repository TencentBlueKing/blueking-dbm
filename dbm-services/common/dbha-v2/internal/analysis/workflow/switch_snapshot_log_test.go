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

package workflow

import (
	"encoding/json"
	"strings"
	"testing"

	"dbm-services/common/dbha-v2/internal/analysis/switcher"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/snapshotlogger"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchcore"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
)

type captureSnapshotLogger struct {
	record *snapshotlogger.SwitchingSnapshotData
}

func (c *captureSnapshotLogger) Open() error { return nil }
func (c *captureSnapshotLogger) Close()      {}
func (c *captureSnapshotLogger) PreSwitchLog(*snapshotlogger.SwitchingSnapshotData) error {
	return nil
}
func (c *captureSnapshotLogger) PostSwitchLog(record *snapshotlogger.SwitchingSnapshotData) error {
	c.record = record
	return nil
}

func TestBoundSwitchDetailForDb(t *testing.T) {
	small := json.RawMessage(`{"count":1}`)
	if got := boundSwitchDetailForDb(small); string(got) != string(small) {
		t.Fatalf("expected a small switch detail to be kept as is, got %s", got)
	}

	exact := json.RawMessage(`{"x":"` + strings.Repeat("a", switchDetailDbMaxSize-8) + `"}`)
	if len(exact) != switchDetailDbMaxSize {
		t.Fatalf("unexpected exact switch detail size: %d", len(exact))
	}
	if got := boundSwitchDetailForDb(exact); string(got) != string(exact) {
		t.Fatal("expected a switch detail at the limit to be kept as is")
	}

	large := json.RawMessage(`{"x":"` + strings.Repeat("a", switchDetailDbMaxSize) + `"}`)
	got := boundSwitchDetailForDb(large)
	var marker struct {
		Truncated bool   `json:"truncated"`
		Size      int    `json:"size"`
		Limit     int    `json:"limit"`
		Exceeded  int    `json:"exceeded"`
		Hint      string `json:"hint"`
	}
	if err := json.Unmarshal(got, &marker); err != nil {
		t.Fatalf("expected the marker to be valid json: %v", err)
	}
	if !marker.Truncated || marker.Size != len(large) || marker.Limit != switchDetailDbMaxSize ||
		marker.Exceeded != 8 || marker.Hint == "" {
		t.Fatalf("unexpected truncated marker: %+v", marker)
	}
}

func TestReportAfterSwitchingSnapshot_SwitchDetailDbBound(t *testing.T) {
	extra := json.RawMessage(`{"data":"` + strings.Repeat("x", 100<<10) + `"}`)
	rsp := &switcher.Response{}
	for i := 0; i < 25; i++ {
		rsp.AddSwitchDetail(&switchcore.SwitchRecord{
			Steps: []switchcore.SwitchStepRecord{{Name: "host_do_switch", Extra: extra}},
		})
	}

	data := &snapshotlogger.SwitchingSnapshotData{
		DbSwitchingSnapshotLog: &hamodel.DbSwitchingSnapshotLog{SwitchID: "test-switch"},
	}
	captured := &captureSnapshotLogger{}
	report := &SwitchingSnapshotReport{
		SnapshotData:    data,
		SnapshotLoggers: []snapshotlogger.SnapshotLogger{captured},
	}
	report.ReportAfterSwitchingSnapshot(rsp)

	if len(data.SwitchDetailJSON) <= switchDetailDbMaxSize {
		t.Fatalf("expected the file switch detail to stay full, got %d bytes", len(data.SwitchDetailJSON))
	}
	if captured.record == nil || string(captured.record.SwitchDetailJSON) != string(data.SwitchDetailJSON) {
		t.Fatal("expected the snapshot logger to receive the full switch detail")
	}

	var marker struct {
		Truncated bool `json:"truncated"`
		Exceeded  int  `json:"exceeded"`
	}
	dbDetail := data.DbSwitchingSnapshotLog.SwitchDetail.Data
	if err := json.Unmarshal(dbDetail, &marker); err != nil {
		t.Fatalf("expected the db switch detail to be valid json: %v", err)
	}
	if !marker.Truncated || marker.Exceeded != len(data.SwitchDetailJSON)-switchDetailDbMaxSize {
		t.Fatalf("unexpected db switch detail marker: %+v", marker)
	}
}
