package main

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"strings"
	"testing"

	"github.com/go-mysql-org/go-mysql/replication"
	"github.com/stretchr/testify/require"
)

// ---------------------------------------------------------------- fake events

// buildEvent builds a minimal but structurally valid binlog event with a
// trailing CRC32 checksum.
func buildEvent(t replication.EventType, flags uint16, payload []byte, checksum bool) []byte {
	size := eventHeaderSize + len(payload)
	if checksum {
		size += binlogChecksumLen
	}
	ev := make([]byte, size)
	binary.LittleEndian.PutUint32(ev[0:4], 1700000000) // timestamp
	ev[4] = byte(t)
	binary.LittleEndian.PutUint32(ev[5:9], 12345) // server id
	binary.LittleEndian.PutUint32(ev[9:13], uint32(size))
	binary.LittleEndian.PutUint32(ev[13:17], uint32(size)) // log pos
	binary.LittleEndian.PutUint16(ev[17:19], flags)
	copy(ev[eventHeaderSize:], payload)
	if checksum {
		fixChecksum(ev)
	}
	return ev
}

func buildTableMap(tableID uint64, checksum bool) []byte {
	return buildTableMapTyped(tableID, checksum)
}

func buildTableMapTyped(tableID uint64, checksum bool) []byte {
	payload := make([]byte, 14)
	putTableID(payload, tableID)
	binary.LittleEndian.PutUint16(payload[6:8], 0)
	copy(payload[8:], []byte("tm-metadata!"))
	return buildEvent(replication.TABLE_MAP_EVENT, 0, payload, checksum)
}

func buildRows(tableID uint64, stmtEnd bool, bodyLen int, fill byte, checksum bool) []byte {
	return buildRowsTyped(replication.UPDATE_ROWS_EVENTv2, tableID, stmtEnd, bodyLen, fill, checksum)
}

func buildRowsTyped(t replication.EventType, tableID uint64, stmtEnd bool,
	bodyLen int, fill byte, checksum bool,
) []byte {
	payload := make([]byte, 8+bodyLen)
	putTableID(payload, tableID)
	var f uint16
	if stmtEnd {
		f = replication.RowsEventStmtEndFlag
	}
	binary.LittleEndian.PutUint16(payload[6:8], f)
	for i := 8; i < len(payload); i++ {
		payload[i] = fill
	}
	return buildEvent(t, 0, payload, checksum)
}

func putTableID(b []byte, id uint64) {
	b[0] = byte(id)
	b[1] = byte(id >> 8)
	b[2] = byte(id >> 16)
	b[3] = byte(id >> 24)
	b[4] = byte(id >> 32)
	b[5] = byte(id >> 40)
}

// encodeBinlogStmt renders events the way mysqlbinlog does: one base64 chunk
// per event, wrapped at 76 chars, inside a single BINLOG '...' literal.
func encodeBinlogStmt(events [][]byte) string {
	var sb strings.Builder
	sb.WriteString("BINLOG '\n")
	for _, ev := range events {
		enc := base64.StdEncoding.EncodeToString(ev)
		for len(enc) > 76 {
			sb.WriteString(enc[:76])
			sb.WriteByte('\n')
			enc = enc[76:]
		}
		sb.WriteString(enc)
		sb.WriteByte('\n')
	}
	sb.WriteString("'/*!*/;\n")
	return sb.String()
}

// ------------------------------------------------------------------- decoding

// parseBinlogStmts extracts every BINLOG '...' statement of a mysqlbinlog text
// stream and returns the raw events of each one.
func parseBinlogStmts(t *testing.T, text string) [][][]byte {
	t.Helper()
	var out [][][]byte
	lines := strings.Split(text, "\n")
	for i := 0; i < len(lines); i++ {
		if strings.TrimRight(lines[i], "\r \t") != "BINLOG '" {
			continue
		}
		var dec chunkDecoder
		i++
		for ; i < len(lines); i++ {
			l := strings.TrimRight(lines[i], "\r \t")
			if strings.HasPrefix(l, "'") {
				break
			}
			require.NoError(t, dec.WriteLine([]byte(l)))
		}
		require.NoError(t, dec.Finish())

		buf := dec.Bytes()
		var events [][]byte
		for len(buf) >= eventHeaderSize {
			size := int(binary.LittleEndian.Uint32(buf[9:13]))
			require.LessOrEqual(t, size, len(buf), "truncated event")
			ev := make([]byte, size)
			copy(ev, buf[:size])
			events = append(events, ev)
			buf = buf[size:]
		}
		require.Empty(t, buf, "dangling bytes")
		out = append(out, events)
	}
	return out
}

func runSplitter(t *testing.T, input string, maxSize int64) (string, Stats) {
	t.Helper()
	var out, logs bytes.Buffer
	s := NewSplitter(strings.NewReader(input), &out, &logs, Options{RowEventMaxSize: maxSize})
	require.NoError(t, s.Run())
	return out.String(), s.Stats()
}

func runChunkCommit(t *testing.T, input string, maxSize int64) (string, Stats) {
	t.Helper()
	var out, logs bytes.Buffer
	s := NewSplitter(strings.NewReader(input), &out, &logs,
		Options{RowEventMaxSize: maxSize, ChunkCommit: true})
	require.NoError(t, s.Run())
	return out.String(), s.Stats()
}

// sqlSkeleton keeps only the statement-level keywords of the output, so the
// transaction structure can be asserted without the base64 noise.
func sqlSkeleton(out string) []string {
	var got []string
	for _, l := range strings.Split(out, "\n") {
		l = strings.TrimRight(l, "\r \t")
		switch {
		case l == "BINLOG '":
			got = append(got, "BINLOG")
		case l == "BEGIN"+defaultDelimiter, l == "BEGIN":
			got = append(got, "BEGIN")
		case strings.HasPrefix(l, "COMMIT"):
			got = append(got, "COMMIT")
		case strings.HasPrefix(l, chunkCommitHeader):
			got = append(got, "FK0")
		case strings.HasPrefix(l, chunkCommitFooter):
			got = append(got, "FKRESTORE")
		}
	}
	return got
}

// ---------------------------------------------------------------------- tests

func TestChunkDecoderMultipleChunks(t *testing.T) {
	// base64 of three payloads with different padding, concatenated.
	a := []byte{1}
	b := []byte{2, 3}
	c := []byte{4, 5, 6}
	joined := base64.StdEncoding.EncodeToString(a) +
		base64.StdEncoding.EncodeToString(b) +
		base64.StdEncoding.EncodeToString(c)

	var d chunkDecoder
	require.NoError(t, d.WriteLine([]byte(joined)))
	require.NoError(t, d.Finish())
	require.Equal(t, []byte{1, 2, 3, 4, 5, 6}, d.Bytes())

	// same thing fed char by char across "lines"
	var d2 chunkDecoder
	for _, ch := range joined {
		require.NoError(t, d2.WriteLine([]byte{byte(ch)}))
	}
	require.NoError(t, d2.Finish())
	require.Equal(t, []byte{1, 2, 3, 4, 5, 6}, d2.Bytes())
}

// flagsOf reads the rows-event flags assuming a 6-byte table_id, which is
// what every MySQL from 5.1.4 on writes.
func flagsOf(ev []byte) uint16 { return rowsEventFlagsAt(ev, eventHeaderSize+6) }

// fmt80 mimics what parseFormatDescription derives from a MySQL 8.0
// FORMAT_DESCRIPTION_EVENT with binlog_checksum=CRC32.
func fmt80() *binlogFormat {
	f, err := parseFormatDescription(buildFDE("8.0.46-log", 1, postHeaderLens80()))
	if err != nil {
		panic(err)
	}
	return f
}

// postHeaderLens80 is the real Event_type_header_lengths array of MySQL 8.0:
// index = eventType-1, TABLE_MAP(19)=8, ROWS v1(23..25)=8, ROWS v2(30..32)=10.
func postHeaderLens80() []byte {
	return []byte{
		0x38, 0xd, 0x0, 0x8, 0x0, 0x12, 0x0, 0x4, 0x4, 0x4, 0x4, 0x12, 0x0, 0x0,
		0x5c, 0x0, 0x4, 0x1a, 0x8, 0x0, 0x0, 0x0, 0x8, 0x8, 0x8, 0x2, 0x0, 0x0,
		0x0, 0xa, 0xa, 0xa, 0x19, 0x19, 0x0, 0x12, 0x34, 0x0, 0xa, 0x28, 0x0,
	}
}

// postHeaderLens55 is the MySQL 5.5 array: no v2 rows events at all, and the
// v1 rows events / TABLE_MAP use 8 (i.e. a 6-byte table_id).
func postHeaderLens55() []byte {
	return postHeaderLens80()[:27]
}

// buildFDE builds a FORMAT_DESCRIPTION_EVENT.
// checksumAlg < 0 omits the alg byte + CRC32 trailer entirely, which is what
// MySQL < 5.6.1 writes; 0 means NONE, 1 means CRC32.
func buildFDE(serverVersion string, checksumAlg int, postHeaderLens []byte) []byte {
	body := make([]byte, 2+fdeServerVersionLen+4+1+len(postHeaderLens))
	binary.LittleEndian.PutUint16(body[0:], 4) // binlog version
	copy(body[2:2+fdeServerVersionLen], serverVersion)
	binary.LittleEndian.PutUint32(body[2+fdeServerVersionLen:], 1700000000)
	body[2+fdeServerVersionLen+4] = eventHeaderSize
	copy(body[2+fdeServerVersionLen+5:], postHeaderLens)

	if checksumAlg >= 0 {
		body = append(body, byte(checksumAlg))
		return buildEvent(replication.FORMAT_DESCRIPTION_EVENT, 0, body, true)
	}
	return buildEvent(replication.FORMAT_DESCRIPTION_EVENT, 0, body, false)
}

func TestMarkStmtEndRecomputesChecksum(t *testing.T) {
	f := fmt80()
	ev := buildRows(42, false, 100, 0xAB, true)
	require.True(t, hasValidChecksum(ev))
	require.NoError(t, markStmtEnd(ev, f))
	require.Equal(t, uint16(replication.RowsEventStmtEndFlag), flagsOf(ev)&replication.RowsEventStmtEndFlag)
	require.True(t, hasValidChecksum(ev), "checksum must be recomputed after flags change")
	require.NoError(t, markStmtEnd(ev, f), "already set, must be a no-op")
	require.True(t, hasValidChecksum(ev))
}

// With binlog_checksum=NONE (or MySQL 5.5, which has no checksum at all) the
// trailing bytes are payload and must never be overwritten.
func TestMarkStmtEndWithoutChecksum(t *testing.T) {
	for _, tc := range []struct {
		name string
		fde  []byte
	}{
		{"mysql-5.5-no-checksum-support", buildFDE("5.5.62-log", -1, postHeaderLens55())},
		{"mysql-8.0-checksum-none", buildFDE("8.0.46-log", 0, postHeaderLens80())},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, err := parseFormatDescription(tc.fde)
			require.NoError(t, err)
			require.False(t, f.checksummed())

			ev := buildRows(42, false, 100, 0xCD, false)
			tail := append([]byte(nil), ev[len(ev)-4:]...)
			require.NoError(t, markStmtEnd(ev, f))
			require.Equal(t, uint16(replication.RowsEventStmtEndFlag),
				flagsOf(ev)&replication.RowsEventStmtEndFlag)
			require.Equal(t, tail, ev[len(ev)-4:], "payload tail must stay untouched")
		})
	}
}

func TestParseFormatDescription(t *testing.T) {
	cases := []struct {
		version     string
		alg         int
		lens        []byte
		checksummed bool
	}{
		{"5.5.62-log", -1, postHeaderLens55(), false},
		{"5.6.24-tmysql-2.2.4-log", 1, postHeaderLens80(), true},
		{"5.7.44-log", 1, postHeaderLens80(), true},
		{"8.0.46", 1, postHeaderLens80(), true},
		{"8.0.46", 0, postHeaderLens80(), false},
		{"10.11.6-MariaDB-log", 1, postHeaderLens80(), true},
	}
	for _, c := range cases {
		f, err := parseFormatDescription(buildFDE(c.version, c.alg, c.lens))
		require.NoError(t, err, c.version)
		require.Equal(t, c.version, f.serverVersion)
		require.EqualValues(t, 4, f.binlogVersion)
		require.Equal(t, c.checksummed, f.checksummed(), c.version)
		// every supported version uses a 6-byte table_id
		require.Equal(t, 6, f.tableIDSize(replication.UPDATE_ROWS_EVENTv2), c.version)
		require.Equal(t, eventHeaderSize+6,
			f.rowsFlagsOffset(replication.UPDATE_ROWS_EVENTv2), c.version)
	}
}

// A post_header_len of 6 means a 4-byte table_id (pre-5.1.4 trees), which
// shifts the flags field. Verify the offset follows the FDE, not a constant.
func TestFormatDescriptionShortTableID(t *testing.T) {
	lens := postHeaderLens80()
	lens[int(replication.UPDATE_ROWS_EVENTv2)-1] = 6
	f, err := parseFormatDescription(buildFDE("5.1.3-beta", -1, lens))
	require.NoError(t, err)

	require.Equal(t, 4, f.tableIDSize(replication.UPDATE_ROWS_EVENTv2))
	require.Equal(t, eventHeaderSize+4, f.rowsFlagsOffset(replication.UPDATE_ROWS_EVENTv2))
	// unaffected types keep 6
	require.Equal(t, 6, f.tableIDSize(replication.WRITE_ROWS_EVENTv2))

	// flags must be written at offset 23, leaving offset 25 alone
	ev := buildEvent(replication.UPDATE_ROWS_EVENTv2, 0, make([]byte, 40), false)
	require.NoError(t, markStmtEnd(ev, f))
	require.Equal(t, uint16(replication.RowsEventStmtEndFlag), rowsEventFlagsAt(ev, eventHeaderSize+4))
	require.Zero(t, rowsEventFlagsAt(ev, eventHeaderSize+6))
}

func TestParseFormatDescriptionRejects(t *testing.T) {
	// binlog v3 (MySQL 4.x) is not supported
	bad := buildFDE("4.1.25-log", -1, postHeaderLens55())
	binary.LittleEndian.PutUint16(bad[fdeBinlogVersionOffset:], 3)
	_, err := parseFormatDescription(bad)
	require.Error(t, err)
	require.Contains(t, err.Error(), "binlog version 3")

	// a non-19 byte common header is not supported either
	bad2 := buildFDE("5.7.44-log", 1, postHeaderLens80())
	bad2[fdeHeaderLengthOffset] = 13
	_, err = parseFormatDescription(bad2)
	require.Error(t, err)
	require.Contains(t, err.Error(), "event header length 13")

	// short buffers must be rejected, not panic: FormatDescriptionEvent.Decode
	// indexes the body without bounds checks.
	for _, n := range []int{0, 1, eventHeaderSize, eventHeaderSize + 10, eventHeaderSize + 56} {
		require.NotPanics(t, func() {
			_, err := parseFormatDescription(make([]byte, n))
			require.Error(t, err, "len=%d", n)
		}, "len=%d", n)
	}
}

func TestPassThroughSmallStatement(t *testing.T) {
	events := [][]byte{
		buildTableMap(45105, true),
		buildRows(45105, false, 500, 0x11, true),
		buildRows(45105, true, 500, 0x22, true),
	}
	input := "DELIMITER /*!*/;\n# at 220\nBEGIN\n/*!*/;\n" + encodeBinlogStmt(events) + "COMMIT/*!*/;\n"

	out, stats := runSplitter(t, input, 64<<20)
	require.EqualValues(t, 1, stats.Statements)
	require.EqualValues(t, 0, stats.StatementsSplit)
	require.EqualValues(t, 1, stats.Fragments)

	require.Contains(t, out, "BEGIN\n/*!*/;\n")
	require.Contains(t, out, "COMMIT/*!*/;\n")
	require.Contains(t, out, "# at 220\n")

	stmts := parseBinlogStmts(t, out)
	require.Len(t, stmts, 1)
	require.Equal(t, events, stmts[0])
}

func TestSplitLargeStatement(t *testing.T) {
	const (
		nRows   = 50
		rowSize = 1000
	)
	tm := buildTableMap(45105, true)
	events := [][]byte{tm}
	for i := 0; i < nRows; i++ {
		events = append(events, buildRows(45105, i == nRows-1, rowSize, byte(i), true))
	}
	input := "DELIMITER /*!*/;\nBEGIN\n/*!*/;\n" + encodeBinlogStmt(events) + "COMMIT/*!*/;\n"

	// ~1027 bytes per rows event => about 5 rows events per fragment
	out, stats := runSplitter(t, input, 5000)
	require.EqualValues(t, 1, stats.Statements)
	require.EqualValues(t, 1, stats.StatementsSplit)
	require.Greater(t, stats.Fragments, int64(1))

	stmts := parseBinlogStmts(t, out)
	require.EqualValues(t, len(stmts), stats.Fragments)

	var gotRows [][]byte
	for i, evs := range stmts {
		require.NotEmpty(t, evs)
		// every fragment must start with the table map
		require.Equal(t, tm, evs[0], "fragment %d must re-send the Table_map event", i)

		rows := evs[1:]
		require.NotEmpty(t, rows, "fragment %d has no rows event", i)
		for j, ev := range rows {
			require.Equal(t, replication.UPDATE_ROWS_EVENTv2, eventType(ev))
			require.True(t, hasValidChecksum(ev), "fragment %d event %d checksum", i, j)
			isLast := j == len(rows)-1
			hasEnd := flagsOf(ev)&replication.RowsEventStmtEndFlag != 0
			require.Equal(t, isLast, hasEnd,
				"fragment %d event %d: STMT_END_F must be set only on the last rows event", i, j)
			// the fragment must not exceed the configured size by more than one event
			require.LessOrEqual(t, len(rows)*len(ev), 5000+len(ev))
		}
		gotRows = append(gotRows, rows...)
	}

	// all rows events survived, in order, with identical payload
	require.Len(t, gotRows, nRows)
	for i, ev := range gotRows {
		want := events[i+1]
		require.Equal(t, want[eventHeaderSize+8:len(want)-binlogChecksumLen],
			ev[eventHeaderSize+8:len(ev)-binlogChecksumLen], "row payload %d", i)
	}
}

func TestSplitMultipleTableMaps(t *testing.T) {
	tm1 := buildTableMap(100, true)
	tm2 := buildTableMap(200, true)
	events := [][]byte{tm1}
	for i := 0; i < 10; i++ {
		events = append(events, buildRows(100, false, 1000, byte(i), true))
	}
	events = append(events, tm2)
	for i := 0; i < 10; i++ {
		events = append(events, buildRows(200, i == 9, 1000, byte(100+i), true))
	}
	input := encodeBinlogStmt(events)

	out, stats := runSplitter(t, input, 4000)
	require.Greater(t, stats.Fragments, int64(2))

	stmts := parseBinlogStmts(t, out)
	seenTM2 := false
	for i, evs := range stmts {
		require.Equal(t, tm1, evs[0], "fragment %d", i)
		if eventType(evs[1]) == replication.TABLE_MAP_EVENT {
			require.Equal(t, tm2, evs[1])
			seenTM2 = true
		} else if seenTM2 {
			t.Fatalf("fragment %d lost the second Table_map event", i)
		}
	}
	require.True(t, seenTM2)
}

func TestSingleRowsEventBiggerThanLimit(t *testing.T) {
	tm := buildTableMap(7, true)
	events := [][]byte{
		tm,
		buildRows(7, false, 100000, 0x01, true),
		buildRows(7, true, 100000, 0x02, true),
	}
	out, stats := runSplitter(t, encodeBinlogStmt(events), 4096)
	require.EqualValues(t, 2, stats.Fragments)

	stmts := parseBinlogStmts(t, out)
	require.Len(t, stmts, 2)
	for _, evs := range stmts {
		require.Len(t, evs, 2)
		require.Equal(t, tm, evs[0])
		require.NotZero(t, flagsOf(evs[1])&replication.RowsEventStmtEndFlag)
		require.True(t, hasValidChecksum(evs[1]))
	}
}

func TestNonRowsEventsKept(t *testing.T) {
	rowsQuery := buildEvent(replication.ROWS_QUERY_EVENT, 0, []byte("\x10UPDATE t SET a=1"), true)
	tm := buildTableMap(9, true)
	events := [][]byte{rowsQuery, tm}
	for i := 0; i < 6; i++ {
		events = append(events, buildRows(9, i == 5, 1000, byte(i), true))
	}
	out, stats := runSplitter(t, encodeBinlogStmt(events), 3000)
	require.Greater(t, stats.Fragments, int64(1))

	stmts := parseBinlogStmts(t, out)
	// Rows_query must appear exactly once, the table map in every fragment
	nQuery := 0
	for i, evs := range stmts {
		tmIdx, firstRows := -1, -1
		for j, ev := range evs {
			switch {
			case eventType(ev) == replication.ROWS_QUERY_EVENT:
				nQuery++
				require.Equal(t, rowsQuery, ev)
			case eventType(ev) == replication.TABLE_MAP_EVENT:
				require.Equal(t, tm, ev)
				tmIdx = j
			case isRowsEvent(eventType(ev)) && firstRows < 0:
				firstRows = j
			}
		}
		require.GreaterOrEqual(t, tmIdx, 0, "fragment %d lost the Table_map event", i)
		require.Less(t, tmIdx, firstRows, "fragment %d: Table_map must precede the rows events", i)
	}
	require.Equal(t, 1, nQuery)
}

func TestFormatDescriptionStatementUntouched(t *testing.T) {
	fde := buildFDE("8.0.46-log", 1, postHeaderLens80())
	input := encodeBinlogStmt([][]byte{fde})
	out, stats := runSplitter(t, input, 64<<20)
	require.EqualValues(t, 1, stats.Fragments)
	stmts := parseBinlogStmts(t, out)
	require.Len(t, stmts, 1)
	require.Equal(t, [][]byte{fde}, stmts[0], "the FDE must be passed through byte for byte")
}

// ---------------------------------------------------------- fast path tests

func runWith(t *testing.T, input string, opt Options) (string, Stats) {
	t.Helper()
	var out, logs bytes.Buffer
	s := NewSplitter(strings.NewReader(input), &out, &logs, opt)
	require.NoError(t, s.Run())
	return out.String(), s.Stats()
}

// smallStream builds a dump whose statements all stay below the threshold.
func smallStream(t *testing.T, nStmt, nRows int) string {
	t.Helper()
	var sb strings.Builder
	sb.WriteString(mysqlbinlogHeader)
	sb.WriteString(encodeBinlogStmt([][]byte{buildFDE("8.0.46-log", 1, postHeaderLens80())}))
	for s := 0; s < nStmt; s++ {
		events := [][]byte{buildTableMap(uint64(45105+s), true)}
		for i := 0; i < nRows; i++ {
			events = append(events,
				buildRows(uint64(45105+s), i == nRows-1, 200, byte(i), true))
		}
		sb.WriteString("BEGIN\n/*!*/;\n")
		sb.WriteString(encodeBinlogStmt(events))
		sb.WriteString("COMMIT/*!*/;\n")
	}
	return sb.String()
}

// When nothing needs splitting the output must be byte-for-byte identical to
// the input, and must match what the decoding path would have produced.
func TestFastPathIsByteIdenticalAndMatchesSlowPath(t *testing.T) {
	input := smallStream(t, 5, 4)

	fast, fastStats := runWith(t, input, Options{RowEventMaxSize: 16 << 20})
	slow, slowStats := runWith(t, input, Options{RowEventMaxSize: 16 << 20, NoFastPath: true})

	require.Equal(t, input, fast, "fast path must reproduce the input verbatim")
	require.Equal(t, slow, fast, "fast and slow paths must agree")

	// 5 data statements took the fast path; the FDE one did not
	require.EqualValues(t, 5, fastStats.FastPathStatements)
	require.EqualValues(t, 0, fastStats.StatementsSplit)
	require.EqualValues(t, 0, fastStats.FastPathAborted)
	require.EqualValues(t, 0, slowStats.FastPathStatements)
	require.Equal(t, fastStats.Fragments, slowStats.Fragments)
}

// A statement that outgrows the threshold must fall back to the decoding path
// and be split exactly as if the fast path never existed.
func TestFastPathFallsBackAndSplits(t *testing.T) {
	fde := buildFDE("8.0.46-log", 1, postHeaderLens80())
	tm := buildTableMap(45105, true)
	events := [][]byte{tm}
	for i := 0; i < 30; i++ {
		events = append(events, buildRows(45105, i == 29, 1000, byte(i), true))
	}
	input := mysqlbinlogHeader +
		encodeBinlogStmt([][]byte{fde}) +
		"BEGIN\n/*!*/;\n" + encodeBinlogStmt(events) + "COMMIT/*!*/;\n"

	fast, fastStats := runWith(t, input, Options{RowEventMaxSize: 5000})
	slow, slowStats := runWith(t, input, Options{RowEventMaxSize: 5000, NoFastPath: true})

	require.Equal(t, slow, fast, "fallback must produce exactly the slow-path output")
	require.EqualValues(t, 1, fastStats.StatementsSplit)
	require.EqualValues(t, 1, fastStats.FastPathAborted)
	require.Equal(t, slowStats.Fragments, fastStats.Fragments)
	require.Equal(t, slowStats.Events, fastStats.Events, "aborted statement must still be counted")

	// and the result is still correct
	for i, evs := range parseBinlogStmts(t, fast)[1:] {
		require.Equal(t, tm, evs[0], "fragment %d", i)
		rows := evs[1:]
		for j, ev := range rows {
			require.True(t, hasValidChecksum(ev))
			require.Equal(t, j == len(rows)-1,
				flagsOf(ev)&replication.RowsEventStmtEndFlag != 0, "fragment %d event %d", i, j)
		}
	}
}

// The fast path must stay off until the FDE has been decoded, otherwise the
// splitter would not know the checksum algorithm or the flags offset.
func TestFastPathWaitsForFormatDescription(t *testing.T) {
	fde := buildFDE("8.0.46-log", 1, postHeaderLens80())
	tm := buildTableMap(45105, true)
	rows := buildRows(45105, true, 200, 0x1, true)

	// no FDE at all: everything must go through the decoding path
	noFDE := mysqlbinlogHeader + encodeBinlogStmt([][]byte{tm, rows})
	_, stats := runWith(t, noFDE, Options{RowEventMaxSize: 16 << 20})
	require.EqualValues(t, 0, stats.FastPathStatements)

	// with an FDE first, the following statement may use the fast path
	withFDE := mysqlbinlogHeader +
		encodeBinlogStmt([][]byte{fde}) + encodeBinlogStmt([][]byte{tm, rows})
	_, stats = runWith(t, withFDE, Options{RowEventMaxSize: 16 << 20})
	require.EqualValues(t, 1, stats.FastPathStatements)

	// a second FDE (concatenated dumps) must not be swallowed by the fast
	// path: it has to be decoded so the format can be refreshed
	twoFDE := withFDE + encodeBinlogStmt([][]byte{fde})
	_, stats = runWith(t, twoFDE, Options{RowEventMaxSize: 16 << 20})
	require.EqualValues(t, 1, stats.FastPathStatements, "the trailing FDE must be decoded")
}

// --chunk-commit has to know whether a statement carries row changes, which
// the fast path cannot tell without decoding.
func TestFastPathDisabledUnderChunkCommit(t *testing.T) {
	input := smallStream(t, 3, 4)
	_, stats := runWith(t, input, Options{RowEventMaxSize: 16 << 20, ChunkCommit: true})
	require.EqualValues(t, 0, stats.FastPathStatements)
	require.EqualValues(t, 3, stats.ChunkCommits)
}

// The buffer the fast path holds must not scale with --row-event-max-size.
func TestFastPathBudgetIsCapped(t *testing.T) {
	s := NewSplitter(strings.NewReader(""), io.Discard, io.Discard,
		Options{RowEventMaxSize: 16 << 20})
	require.Less(t, s.fastPathBudget(), fastPathMaxBuffer,
		"16m must fit under the cap, leaving the fast path usable")

	big := NewSplitter(strings.NewReader(""), io.Discard, io.Discard,
		Options{RowEventMaxSize: 4 << 30})
	require.Equal(t, fastPathMaxBuffer, big.fastPathBudget(),
		"a huge threshold must not translate into a huge buffer")
}

func TestPeekEventType(t *testing.T) {
	for _, want := range []replication.EventType{
		replication.FORMAT_DESCRIPTION_EVENT,
		replication.TABLE_MAP_EVENT,
		replication.UPDATE_ROWS_EVENTv2,
	} {
		ev := buildEvent(want, 0, make([]byte, 64), true)
		b64 := base64.StdEncoding.EncodeToString(ev)
		got, ok := peekEventType([]byte(b64))
		require.True(t, ok)
		require.Equal(t, want, got)
	}
	// too short to tell
	_, ok := peekEventType([]byte("AAA"))
	require.False(t, ok)
}

// A metadata-only statement (such as the leading FDE) must not be wrapped in
// BEGIN/COMMIT: that would open an empty transaction and implicitly commit the
// surrounding one.
func TestChunkCommitSkipsMetadataOnlyStatement(t *testing.T) {
	fde := buildFDE("8.0.46-log", 1, postHeaderLens80())
	out, stats := runChunkCommit(t, encodeBinlogStmt([][]byte{fde}), 64<<20)
	require.EqualValues(t, 1, stats.Fragments)
	require.EqualValues(t, 0, stats.ChunkCommits)
	// the session-level FK header is still emitted, but no transaction is opened
	require.Equal(t, []string{"FK0", "BINLOG", "FKRESTORE"}, sqlSkeleton(out))
}

// The source server version drives both the checksum handling and the flags
// offset, so a full stream must round-trip for every supported version.
func TestSplitAcrossServerVersions(t *testing.T) {
	cases := []struct {
		name        string
		fde         []byte
		checksummed bool
		rowsType    replication.EventType
	}{
		{"5.5-no-checksum", buildFDE("5.5.62-log", -1, postHeaderLens55()), false, replication.UPDATE_ROWS_EVENTv1},
		{"5.6-crc32", buildFDE("5.6.51-log", 1, postHeaderLens80()), true, replication.UPDATE_ROWS_EVENTv2},
		{"5.7-crc32", buildFDE("5.7.44-log", 1, postHeaderLens80()), true, replication.UPDATE_ROWS_EVENTv2},
		{"8.0-crc32", buildFDE("8.0.46-log", 1, postHeaderLens80()), true, replication.UPDATE_ROWS_EVENTv2},
		{"8.0-checksum-none", buildFDE("8.0.46-log", 0, postHeaderLens80()), false, replication.UPDATE_ROWS_EVENTv2},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			tm := buildTableMapTyped(45105, c.checksummed)
			events := [][]byte{tm}
			for i := 0; i < 20; i++ {
				events = append(events,
					buildRowsTyped(c.rowsType, 45105, i == 19, 1000, byte(i), c.checksummed))
			}
			// mysqlbinlog emits the FDE as its own BINLOG statement, before
			// the one carrying the table map and the rows events.
			input := mysqlbinlogHeader +
				encodeBinlogStmt([][]byte{c.fde}) +
				encodeBinlogStmt(events) + "COMMIT/*!*/;\n"

			out, stats := runSplitter(t, input, 5000)
			require.Greater(t, stats.Fragments, int64(1))

			stmts := parseBinlogStmts(t, out)
			// stmt 0 is the FDE-only statement, the rest carry the rows
			require.Equal(t, [][]byte{c.fde}, stmts[0])

			var gotRows [][]byte
			for i, evs := range stmts[1:] {
				require.Equal(t, tm, evs[0], "fragment %d must re-send the Table_map", i)
				rows := evs[1:]
				require.NotEmpty(t, rows)
				for j, ev := range rows {
					require.Equal(t, c.rowsType, eventType(ev))
					isLast := j == len(rows)-1
					require.Equal(t, isLast,
						flagsOf(ev)&replication.RowsEventStmtEndFlag != 0,
						"fragment %d event %d STMT_END_F", i, j)
					// a checksummed source keeps a valid CRC32; an
					// unchecksummed one must keep its payload tail intact
					if c.checksummed {
						require.True(t, hasValidChecksum(ev), "fragment %d event %d CRC32", i, j)
					}
				}
				gotRows = append(gotRows, rows...)
			}
			require.Len(t, gotRows, 20)

			// payload (everything after table_id+flags) must be identical
			for i, ev := range gotRows {
				want := events[i+1]
				require.Equal(t, len(want), len(ev), "event %d size", i)
				tailCut := 0
				if c.checksummed {
					tailCut = binlogChecksumLen
				}
				require.Equal(t,
					want[eventHeaderSize+8:len(want)-tailCut],
					ev[eventHeaderSize+8:len(ev)-tailCut], "row payload %d", i)
			}
		})
	}
}

func TestTruncatedStatement(t *testing.T) {
	input := "BINLOG '\nAAAA\n"
	var out, logs bytes.Buffer
	s := NewSplitter(strings.NewReader(input), &out, &logs, Options{RowEventMaxSize: 4096})
	require.Error(t, s.Run())
}

// ------------------------------------------------------ --chunk-commit tests

// mysqlbinlogHeader reproduces the preamble mysqlbinlog prints, including the
// inline `foreign_key_checks=1` that comes *after* the DELIMITER line.
const mysqlbinlogHeader = `/*!50530 SET @@SESSION.PSEUDO_SLAVE_MODE=1*/;
DELIMITER /*!*/;
# at 141
SET TIMESTAMP=1795384984/*!*/;
SET @@session.foreign_key_checks=1, @@session.sql_auto_is_null=0, @@session.unique_checks=1, @@session.autocommit=1/*!*/;
BEGIN
/*!*/;
`

func bigStatement(t *testing.T, nRows int) ([][]byte, string) {
	t.Helper()
	tm := buildTableMap(45105, true)
	events := [][]byte{tm}
	for i := 0; i < nRows; i++ {
		events = append(events, buildRows(45105, i == nRows-1, 1000, byte(i), true))
	}
	return events, mysqlbinlogHeader + encodeBinlogStmt(events) + "COMMIT/*!*/;\n"
}

func TestStatsAppendedAsTrailingComment(t *testing.T) {
	_, input := bigStatement(t, 20)

	var out, logs bytes.Buffer
	s := NewSplitter(strings.NewReader(input), &out, &logs,
		Options{RowEventMaxSize: 5000, Progress: true})
	require.NoError(t, s.Run())
	stats := s.Stats()

	require.NotContains(t, logs.String(), "read 1 BINLOG statements",
		"the summary must not be printed separately")

	text := out.String()
	require.True(t, strings.HasSuffix(text, s.statsComment()),
		"the summary must be the last thing in the output")
	for _, l := range strings.Split(strings.TrimRight(s.statsComment(), "\n"), "\n") {
		require.True(t, strings.HasPrefix(l, "-- "), "stats line must be a SQL comment: %q", l)
	}
	require.Contains(t, text,
		fmt.Sprintf("-- binlogsplitter: read %d BINLOG statements", stats.Statements))
	require.Contains(t, text, fmt.Sprintf("into %d statements, %d events", stats.Fragments, stats.Events))
	require.Contains(t, text, "largest input BINLOG statement was "+humanSize(stats.MaxStmtRawBytes))

	// the comment must not disturb the replayable SQL
	require.Len(t, parseBinlogStmts(t, text), int(stats.Fragments))
}

func TestChunkCommitWrapsEveryFragment(t *testing.T) {
	_, input := bigStatement(t, 20)

	out, stats := runChunkCommit(t, input, 5000)
	require.Greater(t, stats.Fragments, int64(1))
	require.Equal(t, stats.Fragments, stats.ChunkCommits,
		"every emitted BINLOG must get its own BEGIN/COMMIT")

	// FK0 first, then the original BEGIN, then BEGIN/BINLOG/COMMIT per chunk,
	// then the original COMMIT and the FK restore.
	want := []string{"FK0", "BEGIN"}
	for i := int64(0); i < stats.Fragments; i++ {
		want = append(want, "BEGIN", "BINLOG", "COMMIT")
	}
	want = append(want, "COMMIT", "FKRESTORE")
	require.Equal(t, want, sqlSkeleton(out))
}

func TestChunkCommitForcesForeignKeyChecksOff(t *testing.T) {
	_, input := bigStatement(t, 6)
	out, stats := runChunkCommit(t, input, 3000)

	// the version-gated header is emitted exactly once, and *before* the
	// DELIMITER line: afterwards a trailing `;` no longer ends a statement
	require.Equal(t, 1, strings.Count(out, chunkCommitHeader+";"))
	lines := strings.Split(out, "\n")
	delimAt := -1
	for i, l := range lines {
		if strings.HasPrefix(l, "DELIMITER ") {
			delimAt = i
			break
		}
	}
	require.Greater(t, delimAt, 0, "the input carries a DELIMITER line")
	require.Equal(t, chunkCommitHeader+";", lines[delimAt-1],
		"header must directly precede the DELIMITER line")

	// ... and the original value is restored at the very end, terminated by
	// whatever delimiter is in effect there
	require.Equal(t, 1, strings.Count(out, chunkCommitFooter))
	require.Equal(t, "FKRESTORE", last(sqlSkeleton(out)))

	// the inline SET printed by mysqlbinlog must be rewritten, otherwise it
	// would switch FK checks back on
	require.EqualValues(t, 1, stats.FKRewrites)
	require.Contains(t, out, "SET @@session.foreign_key_checks=0, @@session.sql_auto_is_null=0")
	require.NotContains(t, out, "foreign_key_checks=1")
	// unrelated session vars on the same line must survive untouched
	require.Contains(t, out, "@@session.unique_checks=1, @@session.autocommit=1/*!*/;")
}

func last(s []string) string { return s[len(s)-1] }

// The FK save/restore pair must be terminated by the delimiter that is in
// effect at that point, or the replaying client would never see the end of
// the statement.
func TestChunkCommitHeaderUsesTheDelimiterInEffect(t *testing.T) {
	_, input := bigStatement(t, 4)

	// mysqlbinlog's own epilogue restores `;` before the end of the stream
	out, _ := runChunkCommit(t, input+"DELIMITER ;\n# End of log file\n", 3000)
	require.Contains(t, out, chunkCommitHeader+";\n")
	require.Contains(t, out, chunkCommitFooter+";\n")

	// a truncated stream that never restores `;` keeps /*!*/; in effect
	out, _ = runChunkCommit(t, input, 3000)
	require.Contains(t, out, chunkCommitHeader+";\n", "the header precedes DELIMITER /*!*/;")
	require.Contains(t, out, chunkCommitFooter+defaultDelimiter+"\n")
}

func TestChunkCommitDisabledByDefault(t *testing.T) {
	_, input := bigStatement(t, 6)
	out, stats := runSplitter(t, input, 3000)

	require.EqualValues(t, 0, stats.ChunkCommits)
	require.EqualValues(t, 0, stats.FKRewrites)
	require.NotContains(t, out, "FOREIGN_KEY_CHECKS=0")
	require.Contains(t, out, "SET @@session.foreign_key_checks=1")

	// exactly the original BEGIN ... COMMIT, with N BINLOG statements inside
	skel := sqlSkeleton(out)
	require.Equal(t, "BEGIN", skel[0])
	require.Equal(t, "COMMIT", skel[len(skel)-1])
	require.Equal(t, int(stats.Fragments), strings.Count(strings.Join(skel, ","), "BINLOG"))
}

// Events must stay intact under --chunk-commit: the injected BEGIN/COMMIT
// lines must not disturb framing, STMT_END_F or the CRC32.
func TestChunkCommitKeepsEventsIntact(t *testing.T) {
	events, input := bigStatement(t, 20)
	tm := events[0]

	out, stats := runChunkCommit(t, input, 5000)
	stmts := parseBinlogStmts(t, out)
	require.EqualValues(t, len(stmts), stats.Fragments)

	var gotRows [][]byte
	for i, evs := range stmts {
		require.Equal(t, tm, evs[0], "fragment %d must re-send the Table_map", i)
		rows := evs[1:]
		require.NotEmpty(t, rows)
		for j, ev := range rows {
			require.True(t, hasValidChecksum(ev), "fragment %d event %d CRC32", i, j)
			require.Equal(t, j == len(rows)-1,
				flagsOf(ev)&replication.RowsEventStmtEndFlag != 0,
				"fragment %d event %d STMT_END_F", i, j)
		}
		gotRows = append(gotRows, rows...)
	}
	require.Len(t, gotRows, 20)
	for i, ev := range gotRows {
		want := events[i+1]
		require.Equal(t, want[eventHeaderSize+8:len(want)-binlogChecksumLen],
			ev[eventHeaderSize+8:len(ev)-binlogChecksumLen], "row payload %d", i)
	}
}

func TestChunkCommitRejectsExplicitGtid(t *testing.T) {
	_, body := bigStatement(t, 6)
	input := strings.Replace(body, "BEGIN\n/*!*/;\n",
		"SET @@SESSION.GTID_NEXT= '3eeb9ee0-1111-2222-3333-444455556666:42'/*!*/;\nBEGIN\n/*!*/;\n", 1)

	var out, logs bytes.Buffer
	s := NewSplitter(strings.NewReader(input), &out, &logs,
		Options{RowEventMaxSize: 3000, ChunkCommit: true})
	err := s.Run()
	require.Error(t, err, "one GTID cannot back several transactions")
	require.Contains(t, err.Error(), "GTID_NEXT")
	require.Contains(t, err.Error(), "--skip-gtids")

	// without --chunk-commit the same input is fine
	_, stats := runSplitter(t, input, 3000)
	require.Greater(t, stats.Fragments, int64(1))
}

func TestChunkCommitAllowsAutomaticGtid(t *testing.T) {
	for _, g := range []string{"AUTOMATIC", "ANONYMOUS"} {
		_, body := bigStatement(t, 6)
		input := strings.Replace(body, "BEGIN\n/*!*/;\n",
			"SET @@SESSION.GTID_NEXT= '"+g+"'/*!*/;\nBEGIN\n/*!*/;\n", 1)
		_, stats := runChunkCommit(t, input, 3000)
		require.Greater(t, stats.ChunkCommits, int64(1), g)
	}
}

func TestIsExplicitGtid(t *testing.T) {
	for _, v := range []string{"", "AUTOMATIC", "automatic", " ANONYMOUS ", "anonymous"} {
		require.False(t, isExplicitGtid(v), v)
	}
	for _, v := range []string{"3eeb9ee0-1111-2222-3333-444455556666:42", "uuid:1-5"} {
		require.True(t, isExplicitGtid(v), v)
	}
}

func TestParseSize(t *testing.T) {
	cases := map[string]int64{
		"8192": 8192, "16k": 16 << 10, "100m": 100 << 20,
		"1g": 1 << 30, "2GB": 2 << 30, "1.5m": 1572864,
	}
	for in, want := range cases {
		got, err := parseSize(in)
		require.NoError(t, err, in)
		require.Equal(t, want, got, in)
	}
	for _, bad := range []string{"", "abc", "-1m", "0"} {
		_, err := parseSize(bad)
		require.Error(t, err, bad)
	}
}

// TestRealBinlogFile is an end-to-end check against a real mysqlbinlog dump.
// Set BINLOGSPLITTER_TEST_DUMP=/path/to/mysqlbinlog-output.sql to enable it:
//
//	mysqlbinlog mysql-bin.000123 > /tmp/dump.sql
//	BINLOGSPLITTER_TEST_DUMP=/tmp/dump.sql go test -run TestRealBinlogFile -v .
//
// NOTE: the input must be a *pristine* mysqlbinlog dump, since the test uses
// the input's own event stream as the reference. Feeding it an already split
// file fails on the (expected) duplicated Table_map events.
func TestRealBinlogFile(t *testing.T) {
	path := os.Getenv("BINLOGSPLITTER_TEST_DUMP")
	if path == "" {
		t.Skip("set BINLOGSPLITTER_TEST_DUMP to a mysqlbinlog text dump to run this test")
	}
	for _, chunkCommit := range []bool{false, true} {
		name := "plain"
		if chunkCommit {
			name = "chunk-commit"
		}
		t.Run(name, func(t *testing.T) {
			realBinlogFileCheck(t, path, chunkCommit)
		})
	}
}

func realBinlogFileCheck(t *testing.T, path string, chunkCommit bool) {
	t.Helper()
	fh, err := os.Open(path)
	require.NoError(t, err)
	defer fh.Close()

	var out bytes.Buffer
	s := NewSplitter(fh, &out, io.Discard, Options{
		RowEventMaxSize: 16 << 20,
		ChunkCommit:     chunkCommit,
	})
	require.NoError(t, s.Run())
	stats := s.Stats()
	t.Logf("stats: %+v", stats)

	// the FDE must have been picked up, so no guessing was involved
	format := s.format
	require.NotNil(t, format, "no FORMAT_DESCRIPTION_EVENT parsed")
	require.True(t, format.known)
	t.Logf("source server %q, checksummed=%v", format.serverVersion, format.checksummed())

	text := out.String()
	if chunkCommit {
		// every data-carrying BINLOG is wrapped (metadata-only ones are not),
		// FK checks are forced off
		require.Greater(t, stats.ChunkCommits, int64(0))
		require.LessOrEqual(t, stats.ChunkCommits, stats.Fragments)
		require.Equal(t, 1, strings.Count(text, chunkCommitHeader))
		require.NotContains(t, text, "foreign_key_checks=1")

		// BEGIN/COMMIT stay balanced: injected pairs + the original ones
		nBegin := 0
		for _, l := range strings.Split(text, "\n") {
			l = strings.TrimRight(l, "\r \t")
			if l == "BEGIN" || strings.HasPrefix(l, "BEGIN"+defaultDelimiter) {
				nBegin++
			}
		}
		nCommit := strings.Count(text, "\nCOMMIT")
		require.Equal(t, nBegin, nCommit, "unbalanced BEGIN/COMMIT")
		require.GreaterOrEqual(t, int64(nBegin), stats.ChunkCommits)
	} else {
		require.EqualValues(t, 0, stats.ChunkCommits)
	}

	// 1) per statement: STMT_END_F exactly on the last rows event, valid CRC32
	//    and every fragment carries the table map(s) it needs.
	outStmts := parseBinlogStmts(t, text)
	var gotEvents [][]byte
	seenTableMap := map[string]bool{}
	for i, evs := range outStmts {
		lastRows := -1
		for j, ev := range evs {
			if isRowsEvent(eventType(ev)) {
				lastRows = j
			}
		}
		firstRows := -1
		for j, ev := range evs {
			require.True(t, hasValidChecksum(ev), "stmt %d event %d: bad CRC32", i, j)
			typ := eventType(ev)
			if isRowsEvent(typ) {
				if firstRows < 0 {
					firstRows = j
				}
				require.Equal(t, j == lastRows,
					flagsOf(ev)&replication.RowsEventStmtEndFlag != 0,
					"stmt %d event %d: unexpected STMT_END_F", i, j)
				gotEvents = append(gotEvents, ev)
				continue
			}
			if typ == replication.TABLE_MAP_EVENT {
				require.True(t, firstRows < 0, "stmt %d: Table_map after a rows event", i)
				if !seenTableMap[string(ev)] {
					seenTableMap[string(ev)] = true
					gotEvents = append(gotEvents, ev)
				}
				continue
			}
			gotEvents = append(gotEvents, ev)
		}
	}

	// 2) the event stream must be identical to the input, ignoring the
	//    re-sent table maps and the injected STMT_END_F (+ its new CRC32).
	fh2, err := os.Open(path)
	require.NoError(t, err)
	defer fh2.Close()
	raw, err := io.ReadAll(fh2)
	require.NoError(t, err)

	var wantEvents [][]byte
	for _, evs := range parseBinlogStmts(t, string(raw)) {
		wantEvents = append(wantEvents, evs...)
	}
	require.Equal(t, len(wantEvents), len(gotEvents), "event count mismatch")
	for i := range wantEvents {
		w, g := wantEvents[i], gotEvents[i]
		require.Equal(t, len(w), len(g), "event %d size", i)
		if isRowsEvent(eventType(w)) {
			// normalise: clear STMT_END_F on both sides, and drop the CRC32
			// trailer if this source actually has one
			w = append([]byte(nil), w...)
			g = append([]byte(nil), g...)
			off := format.rowsFlagsOffset(eventType(w))
			for _, e := range [][]byte{w, g} {
				binary.LittleEndian.PutUint16(e[off:],
					rowsEventFlagsAt(e, off)&^uint16(replication.RowsEventStmtEndFlag))
			}
			if format.checksummed() {
				w = w[:len(w)-binlogChecksumLen]
				g = g[:len(g)-binlogChecksumLen]
			}
		}
		require.True(t, bytes.Equal(w, g), "event %d payload mismatch", i)
	}
}
