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

// Package handler implements the dbha-cli commands on top of the session backends.
package handler

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"text/tabwriter"
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/page"
)

const (
	// OutputTable renders results as an aligned table.
	OutputTable = "table"
	// OutputJSON renders results as indented JSON.
	OutputJSON = "json"

	// TimeFormat matches the time format used by the Admin V1 APIs.
	TimeFormat = "2006-01-02T15:04:05-07:00"

	tableCellMaxRunes = 80

	shanghaiLocationName   = "Asia/Shanghai"
	shanghaiFallbackZone   = "CST"
	shanghaiFallbackOffset = 8 * 60 * 60
)

var displayLocation = loadDisplayLocation()

// Fetch loads one page starting at cursor.
type Fetch[T any] func(ctx context.Context, cursor string, limit int) (page.Result[T], error)

// PageOptions are the pagination flags of a paginated command.
type PageOptions struct {
	Output string
	Limit  int
	Cursor string
	All    bool
}

// PageMeta describes where a paginated command stopped.
type PageMeta struct {
	Paged      bool
	NextCursor string
	HasMore    bool
}

// Table describes how items of type T are rendered as table rows.
type Table[T any] struct {
	Header []string
	Row    func(T) []string
}

// ValidateOutput checks the --output value.
func ValidateOutput(output string) error {
	switch output {
	case OutputTable, OutputJSON:
		return nil
	default:
		return fmt.Errorf("output must be '%s' or '%s', got: %s", OutputTable, OutputJSON, output)
	}
}

// WriteTable writes items as an aligned table, optionally with the header.
func WriteTable[T any](w io.Writer, t Table[T], items []T, header bool) error {
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	if header {
		if _, err := fmt.Fprintln(tw, strings.Join(t.Header, "\t")); err != nil {
			return writeErr(err)
		}
	}

	for _, item := range items {
		if _, err := fmt.Fprintln(tw, strings.Join(t.Row(item), "\t")); err != nil {
			return writeErr(err)
		}
	}

	if err := tw.Flush(); err != nil {
		return writeErr(err)
	}

	return nil
}

// WriteJSON writes v as indented JSON.
func WriteJSON(w io.Writer, v any) error {
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return fmt.Errorf("format output failed, errmsg: %s", err)
	}

	if _, err := fmt.Fprintln(w, string(data)); err != nil {
		return writeErr(err)
	}

	return nil
}

// RunPaged fetches and renders one page, or every page when opts.All is set.
func RunPaged[T any](ctx context.Context, out, errOut io.Writer, opts PageOptions, t Table[T],
	fetch Fetch[T]) (PageMeta, error) {
	meta := PageMeta{Paged: true}

	if err := page.ValidateLimit(opts.Limit); err != nil {
		return meta, err
	}

	if !opts.All {
		res, err := fetch(ctx, opts.Cursor, opts.Limit)
		if err != nil {
			return meta, err
		}

		meta.NextCursor, meta.HasMore = res.NextCursor, res.HasMore

		return meta, writePage(out, opts.Output, t, res)
	}

	return runAll(ctx, out, errOut, opts, t, fetch)
}

// FormatTime formats t in the display time zone; the zero time renders empty.
func FormatTime(t time.Time) string {
	if t.IsZero() {
		return ""
	}

	return t.In(displayLocation).Format(TimeFormat)
}

// FormatUnix formats unix seconds in the display time zone; 0 renders empty.
func FormatUnix(sec uint64) string {
	if sec == 0 {
		return ""
	}

	return FormatTime(time.Unix(int64(sec), 0))
}

// Cell flattens newlines and truncates long text for table output.
func Cell(s string) string {
	s = strings.Join(strings.Fields(s), " ")

	r := []rune(s)
	if len(r) <= tableCellMaxRunes {
		return s
	}

	return string(r[:tableCellMaxRunes-3]) + "..."
}

func loadDisplayLocation() *time.Location {
	loc, err := time.LoadLocation(shanghaiLocationName)
	if err != nil {
		return time.FixedZone(shanghaiFallbackZone, shanghaiFallbackOffset)
	}

	return loc
}

func writePage[T any](out io.Writer, output string, t Table[T], res page.Result[T]) error {
	if res.Items == nil {
		res.Items = []T{}
	}

	if output == OutputJSON {
		return WriteJSON(out, res)
	}

	if err := WriteTable(out, t, res.Items, true); err != nil {
		return err
	}

	if res.HasMore {
		if _, err := fmt.Fprintf(out, "\nmore results, next: --cursor %s\n", res.NextCursor); err != nil {
			return writeErr(err)
		}
	}

	return nil
}

func runAll[T any](ctx context.Context, out, errOut io.Writer, opts PageOptions, t Table[T],
	fetch Fetch[T]) (PageMeta, error) {
	meta := PageMeta{Paged: true}
	cursor := opts.Cursor
	emitted := 0

	for {
		if err := ctx.Err(); err != nil {
			return meta, err
		}

		limit := min(opts.Limit, page.AllMaxRows-emitted)

		res, err := fetch(ctx, cursor, limit)
		if err != nil {
			return meta, err
		}

		if err := writeStreamPage(out, opts.Output, t, res.Items, emitted == 0); err != nil {
			return meta, err
		}

		emitted += len(res.Items)
		meta.NextCursor, meta.HasMore = res.NextCursor, res.HasMore

		if !res.HasMore {
			return meta, nil
		}

		if emitted >= page.AllMaxRows {
			if _, err := fmt.Fprintf(errOut, "reached --all limit, rows: %d, next: --cursor %s\n",
				emitted, res.NextCursor); err != nil {
				return meta, writeErr(err)
			}

			return meta, nil
		}

		cursor = res.NextCursor
	}
}

func writeStreamPage[T any](out io.Writer, output string, t Table[T], items []T, header bool) error {
	if output != OutputJSON {
		return WriteTable(out, t, items, header)
	}

	enc := json.NewEncoder(out)
	for _, item := range items {
		if err := enc.Encode(item); err != nil {
			return writeErr(err)
		}
	}

	return nil
}

func writeErr(err error) error {
	return fmt.Errorf("write output failed, errmsg: %s", err)
}
