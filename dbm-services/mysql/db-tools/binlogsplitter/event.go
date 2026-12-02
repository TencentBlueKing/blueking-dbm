package main

import (
	"encoding/binary"
	"hash/crc32"

	"github.com/go-mysql-org/go-mysql/replication"
	"github.com/pkg/errors"
)

const (
	// eventHeaderSize is the common header length of binlog v4 events
	// (MySQL 5.0+). Older formats (v1/v3) are rejected.
	eventHeaderSize = 19
	// binlogChecksumLen is the length of the trailing CRC32 checksum.
	binlogChecksumLen = 4
	// EventTypeOffset is where the event type byte sits in the common header.
	EventTypeOffset = 4

	// Absolute offsets inside a FORMAT_DESCRIPTION_EVENT (common header
	// included). Only used to build FDEs in tests; decoding goes through
	// replication.FormatDescriptionEvent.
	fdeBinlogVersionOffset = eventHeaderSize     // 2 bytes
	fdeServerVersionOffset = eventHeaderSize + 2 // 50 bytes, NUL padded
	fdeServerVersionLen    = 50
	fdeHeaderLengthOffset  = eventHeaderSize + 56 // 1 byte
)

// binlogFormat holds the bits of the FORMAT_DESCRIPTION_EVENT that matter for
// rewriting rows events. It is what makes the tool version-aware instead of
// guessing: the FDE tells us whether events carry a CRC32 trailer (MySQL
// 5.6.1+ only) and how wide the rows-event table_id field is.
type binlogFormat struct {
	known          bool
	serverVersion  string
	binlogVersion  uint16
	checksum       replication.BinlogChecksum
	postHeaderLens []byte // index = eventType - 1
}

// checksummed reports whether the source writes a CRC32 trailer.
// BINLOG_CHECKSUM_ALG_UNDEF means "undetermined" and is handled by the caller
// via per-event probing.
func (f *binlogFormat) checksummed() bool {
	return f != nil && f.checksum == replication.BINLOG_CHECKSUM_ALG_CRC32
}

// parseFormatDescription decodes the FDE that mysqlbinlog always emits as the
// first `BINLOG '...'` statement of its output.
//
// The decoding itself is delegated to replication.FormatDescriptionEvent so
// that the server-version / checksum-support rules (which differ between
// MySQL 5.6.1+ and MariaDB 5.3+) live in exactly one place.
func parseFormatDescription(ev []byte) (*binlogFormat, error) {
	// replication.FormatDescriptionEvent.Decode indexes into the body without
	// bounds checks and panics on a short buffer, so guard the minimum size
	// here: version(2) + server_version(50) + create_ts(4) + header_len(1).
	const minBody = 2 + fdeServerVersionLen + 4 + 1
	if len(ev) < eventHeaderSize+minBody {
		return nil, errors.Errorf("FORMAT_DESCRIPTION_EVENT too short: %d bytes, need at least %d",
			len(ev), eventHeaderSize+minBody)
	}
	fde := &replication.FormatDescriptionEvent{}
	// Decode takes the event body, the 19-byte common header excluded.
	// It also rejects a common header length other than 19.
	if err := fde.Decode(ev[eventHeaderSize:]); err != nil {
		return nil, errors.WithStack(err)
	}
	if fde.Version != 4 {
		return nil, errors.Errorf("unsupported binlog version %d (only v4, i.e. MySQL 5.0+, is supported)",
			fde.Version)
	}
	return &binlogFormat{
		known:          true,
		serverVersion:  fde.ServerVersion,
		binlogVersion:  fde.Version,
		checksum:       fde.ChecksumAlgorithm,
		postHeaderLens: fde.EventTypeHeaderLengths,
	}, nil
}

// tableIDSize returns the width of the rows/table_map post-header table_id.
// A post_header_len of 6 means a pre-5.1.4 intermediate tree that used a
// 4-byte id; everything from MySQL 5.1.4 on uses 6 bytes.
// Mirrors BinlogParser.newRowsEvent in the replication package.
func (f *binlogFormat) tableIDSize(t replication.EventType) int {
	if f != nil && f.known && int(t) >= 1 && int(t) <= len(f.postHeaderLens) {
		if f.postHeaderLens[int(t)-1] == 6 {
			return 4
		}
	}
	return 6
}

// rowsFlagsOffset returns the offset of the 2-byte flags field of a rows
// event: common_header(19) + table_id(4 or 6).
func (f *binlogFormat) rowsFlagsOffset(t replication.EventType) int {
	return eventHeaderSize + f.tableIDSize(t)
}

// hasChecksum reports whether events carry a trailing CRC32.
//
// CRC32 / OFF come straight from the FDE. UNDEF means the source is older
// than the checksum feature, or that replication's splitServerVersion could
// not read the patch level (it yields 0 for a bare "5.6.1" with no suffix);
// in that case fall back to verifying this very event's trailer.
//
// Getting it wrong is fail-loud rather than silent corruption: a rows event
// whose CRC32 is not recomputed is rejected by the target server.
func (f *binlogFormat) hasChecksum(ev []byte) bool {
	if f != nil && f.known {
		switch f.checksum {
		case replication.BINLOG_CHECKSUM_ALG_CRC32:
			return true
		case replication.BINLOG_CHECKSUM_ALG_OFF:
			return false
		}
	}
	return hasValidChecksum(ev)
}

func eventType(ev []byte) replication.EventType {
	return replication.EventType(ev[4])
}

func eventSize(ev []byte) uint32 {
	return binary.LittleEndian.Uint32(ev[9:13])
}

// isRowsEvent reports whether the event is a Rows_log_event, i.e. its
// post-header starts with `table_id + flags`.
// PRE_GA (v0) rows events are intentionally excluded: they were only written
// by MySQL 5.1.0-5.1.15 development trees and use a different layout.
func isRowsEvent(t replication.EventType) bool {
	switch t {
	case replication.WRITE_ROWS_EVENTv1, replication.UPDATE_ROWS_EVENTv1, replication.DELETE_ROWS_EVENTv1,
		replication.WRITE_ROWS_EVENTv2, replication.UPDATE_ROWS_EVENTv2, replication.DELETE_ROWS_EVENTv2,
		replication.PARTIAL_UPDATE_ROWS_EVENT:
		return true
	default:
		return false
	}
}

// hasValidChecksum reports whether the event carries a valid trailing CRC32.
func hasValidChecksum(ev []byte) bool {
	if len(ev) < eventHeaderSize+binlogChecksumLen {
		return false
	}
	body := ev[:len(ev)-binlogChecksumLen]
	want := binary.LittleEndian.Uint32(ev[len(ev)-binlogChecksumLen:])
	return crc32.ChecksumIEEE(body) == want
}

func fixChecksum(ev []byte) {
	binary.LittleEndian.PutUint32(ev[len(ev)-binlogChecksumLen:],
		crc32.ChecksumIEEE(ev[:len(ev)-binlogChecksumLen]))
}

func rowsEventFlagsAt(ev []byte, off int) uint16 {
	return binary.LittleEndian.Uint16(ev[off:])
}

// markStmtEnd forces STMT_END_F on a rows event so that the server runs
// Rows_log_event::do_apply_event -> rli->cleanup_context(), releasing the
// table map of the current statement. Without it, splitting one big
// `BINLOG '...'` into several statements would leave dangling table pointers
// in rli->m_table_map, because mysql_client_binlog_statement() always calls
// slave_close_thread_tables() when a BINLOG statement ends.
//
// The trailing CRC32 is recomputed when the source events are checksummed.
func markStmtEnd(ev []byte, f *binlogFormat) error {
	off := f.rowsFlagsOffset(eventType(ev))
	checksummed := f.hasChecksum(ev)
	minLen := off + 2
	if checksummed {
		minLen += binlogChecksumLen
	}
	if len(ev) < minLen {
		return errors.Errorf("rows event too short to carry flags: %d bytes, need %d", len(ev), minLen)
	}
	flags := rowsEventFlagsAt(ev, off)
	if flags&replication.RowsEventStmtEndFlag != 0 {
		return nil
	}
	binary.LittleEndian.PutUint16(ev[off:], flags|replication.RowsEventStmtEndFlag)
	if checksummed {
		fixChecksum(ev)
	}
	return nil
}
