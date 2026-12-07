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
	"testing"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

func TestExtractDbStatusDataSkipsInvalidValue(t *testing.T) {
	t.Parallel()

	row := &hamodel.DbhaDataStatus{
		DbTypeName: haprobe.DbTypeMySql,
		BkCloudID:  1,
		DbIp:       "127.0.0.1",
		DbPort:     3306,
		Events: hamodel.JSON[[]*haprobe.DbEvent]{
			Data:  []*haprobe.DbEvent{{Name: haprobe.DbEventNameDetectFailure}},
			Valid: true,
		},
		Host: hamodel.JSON[*haprobe.HostMetric]{
			Data:  &haprobe.HostMetric{},
			Valid: true,
		},
	}

	got := (&MetadataReader{}).ExtractDbStatusData([]*hamodel.DbhaDataStatus{row})
	if len(got.DbStatusVals) != 0 {
		t.Fatalf("status values: got %d, want 0", len(got.DbStatusVals))
	}
	if len(got.DbEvents) != 1 {
		t.Fatalf("events: got %d, want 1", len(got.DbEvents))
	}
	if len(got.DbHosts) != 1 {
		t.Fatalf("hosts: got %d, want 1", len(got.DbHosts))
	}
}
