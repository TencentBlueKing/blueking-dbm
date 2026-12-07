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
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

// defaultOmitDataDbTypes is used when OmitDataDbTypes is nil.
// omitDataAllowedDbTypes is the only set of values the config may name.
// A map cannot be a constant, so both are package variables.
var (
	defaultOmitDataDbTypes = map[haprobe.DbType]struct{}{
		haprobe.DbTypeMySql: {},
	}
	omitDataAllowedDbTypes = map[haprobe.DbType]struct{}{
		haprobe.DbTypeMySql: {},
	}
)

// newStatusRow builds one status row and clears data for configured db types.
// Clearing sets Value to the zero value, so Valid is false and the column is NULL.
func (s *mysql) newStatusRow(hd *haprobe.HarvestData) *hamodel.DbhaDataStatus {
	data := hamodel.NewDbhaData(hd)
	if _, ok := s.omitData[data.DbTypeName]; ok {
		data.Value = hamodel.JSON[json.RawMessage]{}
	}
	return data
}

// parseOmitDataDbTypes validates omitDataDbTypes.
// A nil pointer means the default set (mysql). An empty slice stores every type.
// Any value outside omitDataAllowedDbTypes returns ErrSinkConfig.
func parseOmitDataDbTypes(raw *[]string) (map[haprobe.DbType]struct{}, error) {
	if raw == nil {
		return copyDbTypeSet(defaultOmitDataDbTypes), nil
	}
	out := make(map[haprobe.DbType]struct{}, len(*raw))
	for _, item := range *raw {
		name := strings.ToLower(strings.TrimSpace(item))
		if name == "" {
			return nil, fmt.Errorf("%w: omitDataDbTypes contains an empty value", ErrSinkConfig)
		}
		dbType := haprobe.DbType(name)
		if _, ok := omitDataAllowedDbTypes[dbType]; !ok {
			return nil, fmt.Errorf("%w: omitDataDbTypes value %q is not allowed", ErrSinkConfig, item)
		}
		out[dbType] = struct{}{}
	}
	return out, nil
}

func copyDbTypeSet(src map[haprobe.DbType]struct{}) map[haprobe.DbType]struct{} {
	dst := make(map[haprobe.DbType]struct{}, len(src))
	for dbType := range src {
		dst[dbType] = struct{}{}
	}
	return dst
}

func formatOmitDataTypes(types map[haprobe.DbType]struct{}) string {
	names := make([]string, 0, len(types))
	for dbType := range types {
		names = append(names, string(dbType))
	}
	sort.Strings(names)
	return strings.Join(names, ", ")
}
