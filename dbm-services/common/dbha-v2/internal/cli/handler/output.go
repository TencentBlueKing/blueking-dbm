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
	"unicode"
	"unicode/utf8"

	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/pkg/haapi"
)

const (
	// OutputTable renders results as an aligned table.
	OutputTable = "table"
	// OutputJSON renders results as indented JSON.
	OutputJSON = "json"

	// TimeFormat matches the time format used by the Admin V1 APIs.
	TimeFormat = haapi.TimeFormat

	tableCellMaxRunes = 80
	maxLikeRunes      = 256
)

var (
	displayLocation = time.Local
	filterLocation  = time.Local
)

// ConfigureTimeLocation sets the runtime location used for displaying and comparing times.
func ConfigureTimeLocation(loc *time.Location) {
	if loc == nil {
		loc = time.Local
	}
	displayLocation = loc
	filterLocation = loc
}

func currentTimeInLocation() time.Time {
	return time.Now().In(filterLocation)
}

// Fetch receives a page limit, or the remaining row budget for expanded --all results.
type Fetch[T any] func(ctx context.Context, cursor string, limit int) (page.Result[T], error)

// PageOptions are the pagination flags of a paginated command.
type PageOptions struct {
	Output  string
	Limit   int
	Cursor  string
	All     bool
	NoPager bool
	Pager   *Pager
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
	// Expanded pages count source records separately from output rows, even for JSON.
	expanded bool
}

// ValidateOutput checks the --output value.
func ValidateOutput(output string) error {
	switch output {
	case OutputTable, OutputJSON:
		return nil
	default:
		return fmt.Errorf("output must be '%s' or '%s', got: %s", OutputTable, OutputJSON, sanitizeText(output))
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
		row := t.Row(item)
		cells := make([]string, len(row))
		for i, cell := range row {
			cells[i] = sanitizeText(cell)
		}

		if _, err := fmt.Fprintln(tw, strings.Join(cells, "\t")); err != nil {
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

// RunPaged renders a single page, an interactive session, or the full --all stream.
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
		if opts.Output == OutputTable && !opts.NoPager && opts.Pager != nil && opts.Pager.Terminal != nil {
			if width, height, err := opts.Pager.Terminal.Size(); err == nil {
				first := logicalPage(t, res)
				view := first.layout(1, width, height)
				if view.Valid() && (res.HasMore || !view.Bottom()) {
					load := func(ctx context.Context, cursor string) (*dataPage, error) {
						result, err := fetch(ctx, cursor, opts.Limit)
						if err != nil {
							return nil, err
						}
						return logicalPage(t, result), nil
					}
					return opts.Pager.browse(ctx, out, opts.Cursor, first, view, load)
				}
			}
		}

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

// Cell strips terminal control characters, flattens newlines and truncates long text for table output.
func Cell(s string) string {
	s = strings.Join(strings.Fields(sanitizeText(s)), " ")

	r := []rune(s)
	if len(r) <= tableCellMaxRunes {
		return s
	}

	return string(r[:tableCellMaxRunes-3]) + "..."
}

// sanitizeText converts control whitespace to spaces and drops all other control characters.
func sanitizeText(s string) string {
	var b strings.Builder
	b.Grow(len(s))

	for _, r := range s {
		if unicode.IsControl(r) {
			if unicode.IsSpace(r) {
				b.WriteByte(' ')
			}
			continue
		}

		b.WriteRune(r)
	}

	return b.String()
}

func validateLike(v string) error {
	if v == "" {
		return nil
	}

	if !utf8.ValidString(v) {
		return fmt.Errorf("--like must be valid UTF-8")
	}

	if utf8.RuneCountInString(v) > maxLikeRunes {
		return fmt.Errorf("--like must not exceed %d characters", maxLikeRunes)
	}

	for _, r := range v {
		if unicode.IsControl(r) {
			return fmt.Errorf("--like must not contain control characters")
		}
	}

	return nil
}

func containsFold(s, needleLower string) bool {
	return strings.Contains(strings.ToLower(s), needleLower)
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
	headerWritten := false
	table := opts.Output != OutputJSON

	for {
		if err := ctx.Err(); err != nil {
			return meta, err
		}

		budget := page.AllMaxRows - emitted
		if budget < 1 {
			break
		}
		limit := min(opts.Limit, budget)
		if t.expanded {
			limit = budget
		}

		res, err := fetch(ctx, cursor, limit)
		if err != nil {
			return meta, err
		}
		if len(res.Items) > limit {
			return meta, fmt.Errorf("page returned %d rows, remaining limit: %d", len(res.Items), limit)
		}
		if res.HasMore && (res.NextCursor == "" || res.NextCursor == cursor) {
			return meta, fmt.Errorf("pagination cursor made no progress")
		}
		if err := ctx.Err(); err != nil {
			return meta, err
		}

		if len(res.Items) > 0 {
			if err := writeStreamPage(out, opts.Output, t, res.Items, table && !headerWritten); err != nil {
				return meta, err
			}
			headerWritten = true
		}

		emitted += len(res.Items)
		meta.NextCursor, meta.HasMore = res.NextCursor, res.HasMore

		if !res.HasMore {
			break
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

	if table && !headerWritten {
		if err := writeStreamPage(out, opts.Output, t, nil, true); err != nil {
			return meta, err
		}
	}

	return meta, nil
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
