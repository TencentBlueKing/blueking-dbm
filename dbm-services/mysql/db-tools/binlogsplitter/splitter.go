package main

import (
	"bufio"
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"io"
	"regexp"
	"strings"

	"github.com/go-mysql-org/go-mysql/replication"
	"github.com/pkg/errors"
)

const (
	defaultDelimiter = "/*!*/;"
	binlogStmtStart  = "BINLOG '"

	// chunkCommitHeader is emitted once, *before* the DELIMITER line, when
	// --chunk-commit is on. Each chunk becomes its own transaction, so the
	// intermediate states of the original statement become visible/committed
	// and may violate foreign keys; FK checks therefore have to be off.
	//
	// It must go out while `;` is still the terminator: after
	// `DELIMITER /*!*/;` a trailing `;` no longer ends a statement, so the
	// line would be glued to everything up to the next `/*!*/;` and break
	// the replay. That is exactly why mysqlbinlog prints its own prologue
	// (`/*!50700 SET @@SESSION.RBR_EXEC_MODE=IDEMPOTENT*/;` and friends)
	// before the DELIMITER line.
	//
	// The version-comment form means older servers simply ignore it;
	// 40014 = MySQL 4.0.14+, the same gate mysqldump uses, and the
	// @OLD_FOREIGN_KEY_CHECKS save/restore pair is copied from mysqldump so
	// that the session is left as it was found.
	chunkCommitHeader = "/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0*/"
	// chunkCommitFooter restores it at the end of the stream, next to
	// mysqlbinlog's own epilogue.
	chunkCommitFooter = "/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS*/"

	// fastPathMaxBuffer caps the raw text buffered by the fast path.
	//
	// The fast path trades memory for CPU: it holds the statement's SQL text
	// so it can be written back without a base64 round trip. That only pays
	// off for statements that are small to begin with. Beyond this cap the
	// statement is either going to be split anyway, or large enough that the
	// decode cost is amortised, so it falls back to streaming decode and the
	// buffer never grows past ~32MB regardless of --row-event-max-size.
	fastPathMaxBuffer = 32 << 20
)

// fkCheckOnRe matches the `foreign_key_checks=1` that mysqlbinlog prints from
// each Query_log_event's status vars, e.g.
//
//	SET @@session.foreign_key_checks=1, @@session.sql_auto_is_null=0, ...
//
// It is printed *after* the DELIMITER line and whenever the value changes, so
// it would silently undo chunkCommitHeader. Under --chunk-commit it is
// rewritten to 0 instead.
var fkCheckOnRe = regexp.MustCompile(`(?i)(@@(?:session\.)?foreign_key_checks\s*=\s*)1`)

// gtidNextRe matches `SET @@SESSION.GTID_NEXT= 'uuid:n'/*!*/;`.
var gtidNextRe = regexp.MustCompile(`(?i)^SET\s+@@SESSION\.GTID_NEXT\s*=\s*'([^']*)'`)

// Options controls the splitter behaviour.
type Options struct {
	// RowEventMaxSize is the max accumulated size (in raw/decoded binlog
	// bytes) of the rows events packed into a single `BINLOG '...'`
	// statement. The emitted SQL text is about 1.35x bigger because of
	// base64 encoding, so keep it well below max_allowed_packet.
	RowEventMaxSize int64
	// Base64LineLen is the base64 wrap width, mysqlbinlog uses 76.
	Base64LineLen int
	// ChunkCommit wraps every emitted `BINLOG '...'` in its own
	// BEGIN/COMMIT, turning one huge transaction into many small ones.
	// This trades atomicity for bounded undo/lock/binlog-cache usage, and
	// forces FOREIGN_KEY_CHECKS=0 because the intermediate states get
	// committed.
	ChunkCommit bool
	// NoFastPath forces every statement through the decoding path, even
	// when it is small enough to be passed through verbatim. Only useful
	// for debugging or to force a full re-encode.
	NoFastPath bool
	// Verbose logs every split decision to stderr.
	Verbose bool
	// Progress appends the stats summary as SQL comments at the very end
	// of the output stream (nothing is printed separately).
	Progress bool
}

// Stats collects what happened.
type Stats struct {
	Statements      int64 // BINLOG '...' statements read from input
	StatementsSplit int64 // of which had to be split
	Fragments       int64 // BINLOG '...' statements written out
	Events          int64 // events that went through the decoding path
	RawBytes        int64 // raw bytes that went through the decoding path
	MaxStmtRawBytes int64
	ChunkCommits    int64 // BEGIN/COMMIT pairs injected by --chunk-commit
	FKRewrites      int64 // foreign_key_checks=1 -> 0 rewrites

	// FastPathStatements counts statements copied through verbatim, without
	// a base64 round trip. Their events are not counted in Events/RawBytes
	// because they are never decoded.
	FastPathStatements int64
	// FastPathAborted counts statements that started on the fast path but
	// grew past the threshold and had to be decoded after all.
	FastPathAborted int64
	// FastPathTextBytes is the SQL text passed through verbatim.
	FastPathTextBytes int64
}

type prefixItem struct {
	data    []byte
	repeat  bool // table maps must be re-sent at the head of every fragment
	emitted bool
}

type batchItem struct {
	data []byte
	rows bool
}

// Splitter rewrites a mysqlbinlog text stream, splitting over-sized
// `BINLOG '...'` statements into several smaller ones.
//
// Everything that is not a `BINLOG '...'` statement (comments, SET, BEGIN,
// COMMIT, DELIMITER, ...) is passed through byte for byte, so the transaction
// boundaries of the original stream are preserved.
type Splitter struct {
	opt   Options
	in    *lineReader
	out   *bufio.Writer
	b64   *base64Writer
	logw  io.Writer
	delim string
	stats Stats

	dec chunkDecoder

	format     *binlogFormat // from the FORMAT_DESCRIPTION_EVENT
	warnedNoFD bool
	warnedPyld bool
	headerDone bool   // chunkCommitHeader already emitted
	footerDone bool   // chunkCommitFooter already emitted
	gtidNext   string // last explicit SET @@SESSION.GTID_NEXT value

	// current statement (group) state
	prefix       []prefixItem
	batch        []batchItem
	batchSize    int64
	fragments    int
	stmtRawSize  int64
	stmtRowsEvts int64
	rewriteBuf   []byte

	// fast path state: raw text buffered while the statement may still turn
	// out to be small enough to pass through without decoding
	fastPath     bool
	pendingText  []byte
	pendingChars int64
}

// NewSplitter builds a Splitter. logw receives warnings/stats (usually stderr).
func NewSplitter(r io.Reader, w io.Writer, logw io.Writer, opt Options) *Splitter {
	if opt.RowEventMaxSize <= 0 {
		opt.RowEventMaxSize = 64 << 20
	}
	if opt.Base64LineLen <= 0 {
		opt.Base64LineLen = 76
	}
	out := bufio.NewWriterSize(w, 1<<20)
	return &Splitter{
		opt:   opt,
		in:    newLineReader(r),
		out:   out,
		b64:   newBase64Writer(out, opt.Base64LineLen),
		logw:  logw,
		delim: defaultDelimiter,
	}
}

func (s *Splitter) Stats() Stats { return s.stats }

// Run processes the whole stream.
func (s *Splitter) Run() error {
	for {
		line, err := s.in.ReadLine()
		if len(line) > 0 {
			trimmed := trimRight(line)
			if isBinlogStmtStart(trimmed) {
				if err != nil && !errors.Is(err, io.EOF) {
					return err
				}
				if gErr := s.readStatement(); gErr != nil {
					return gErr
				}
				if err == nil {
					continue
				}
			} else {
				if d, ok := parseDelimiter(trimmed); ok {
					// The header has to be terminated by the delimiter
					// that is still in effect, i.e. the plain `;` of the
					// client, so emit it before the DELIMITER line.
					if hErr := s.writeChunkCommitHeader(";"); hErr != nil {
						return hErr
					}
					s.delim = d
				}
				s.noteGtidNext(trimmed)
				if _, wErr := s.out.Write(s.rewriteLine(line)); wErr != nil {
					return errors.WithStack(wErr)
				}
			}
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				break
			}
			return errors.WithStack(err)
		}
	}
	if err := s.writeChunkCommitFooter(); err != nil {
		return err
	}
	if s.opt.Progress {
		if _, err := s.out.WriteString(s.statsComment()); err != nil {
			return errors.WithStack(err)
		}
	}
	if err := s.out.Flush(); err != nil {
		return errors.WithStack(err)
	}
	return nil
}

// statsComment renders the summary as `-- ` comment lines, so that it can be
// appended to the end of the rewritten stream instead of being printed on its
// own. They are plain SQL comments, harmless for the replaying client.
func (s *Splitter) statsComment() string {
	var b strings.Builder
	fmt.Fprintf(&b, "-- binlogsplitter: read %d BINLOG statements (%s), split %d of them into %d statements, %d events\n",
		s.stats.Statements, humanSize(s.stats.RawBytes),
		s.stats.StatementsSplit, s.stats.Fragments, s.stats.Events)
	fmt.Fprintf(&b, "-- binlogsplitter: largest input BINLOG statement was %s (raw)\n",
		humanSize(s.stats.MaxStmtRawBytes))
	if s.stats.FastPathStatements > 0 {
		fmt.Fprintf(&b, "-- binlogsplitter: %d statements (%s of SQL text) were already small enough "+
			"and were copied through verbatim, without a base64 round trip\n",
			s.stats.FastPathStatements, humanSize(s.stats.FastPathTextBytes))
	}
	if s.opt.ChunkCommit {
		fmt.Fprintf(&b, "-- binlogsplitter: --chunk-commit wrapped %d statements in their own BEGIN/COMMIT "+
			"(FOREIGN_KEY_CHECKS=0, %d inline SET rewritten); the original transactions are NOT atomic any more\n",
			s.stats.ChunkCommits, s.stats.FKRewrites)
	}
	return b.String()
}

// readStatement consumes the body of one `BINLOG '...'` statement.
//
// It starts optimistically: as long as the statement can still turn out to be
// small enough, the raw text is merely buffered, not decoded. If it ends below
// the threshold it is written back verbatim (fast path, no base64 round trip);
// otherwise the buffer is replayed into the decoding path and the statement is
// split as usual. Memory stays bounded by RowEventMaxSize either way.
func (s *Splitter) readStatement() error {
	s.resetStatement()
	s.stats.Statements++
	// Fallback for inputs that carry no DELIMITER line: there the BINLOG
	// literal is already terminated by s.delim, so the client must be using
	// it as its delimiter too.
	if err := s.writeChunkCommitHeader(s.delim); err != nil {
		return err
	}
	s.fastPath = s.fastPathUsable()

	for {
		line, err := s.in.ReadLine()
		if len(line) > 0 {
			body := trimRight(line)
			if len(body) > 0 && body[0] == '\'' {
				// end of the literal: `'` + delimiter
				if s.fastPath {
					return s.finishFastStatement(line)
				}
				delim := strings.TrimSpace(string(body[1:]))
				if delim == "" {
					delim = s.delim
				}
				return s.finishStatement(delim)
			}
			if s.fastPath {
				if fErr := s.feedFast(line, body); fErr != nil {
					return fErr
				}
			} else if fErr := s.feed(body); fErr != nil {
				return fErr
			}
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				return errors.New("unexpected EOF inside a BINLOG '...' statement")
			}
			return errors.WithStack(err)
		}
	}
}

func (s *Splitter) feed(b64Line []byte) error {
	if err := s.dec.WriteLine(b64Line); err != nil {
		return err
	}
	return s.frameEvents()
}

// frameEvents cuts the decoded byte stream into whole binlog events.
func (s *Splitter) frameEvents() error {
	buf := s.dec.Bytes()
	off := 0
	for len(buf)-off >= eventHeaderSize {
		size := int(binary.LittleEndian.Uint32(buf[off+9 : off+13]))
		if size < eventHeaderSize {
			return errors.Errorf("corrupted event: event_size=%d < %d", size, eventHeaderSize)
		}
		if len(buf)-off < size {
			break
		}
		if err := s.addEvent(buf[off : off+size]); err != nil {
			return err
		}
		off += size
	}
	s.dec.Consume(off)
	return nil
}

func (s *Splitter) addEvent(ev []byte) error {
	data := make([]byte, len(ev))
	copy(data, ev)

	s.stats.Events++
	s.stats.RawBytes += int64(len(data))
	s.stmtRawSize += int64(len(data))

	typ := eventType(data)
	switch {
	case typ == replication.FORMAT_DESCRIPTION_EVENT:
		// Always the first BINLOG '...' statement of a mysqlbinlog dump.
		// It tells us the server version, whether events are checksummed and
		// the per-type post-header lengths, so no guessing is needed.
		f, err := parseFormatDescription(data)
		if err != nil {
			return err
		}
		s.format = f
		if s.opt.Verbose {
			s.logf("binlogsplitter: source server %s, binlog v%d, binlog_checksum=%s\n",
				f.serverVersion, f.binlogVersion, f.checksum)
		}
		s.prefix = append(s.prefix, prefixItem{data: data})
		return nil
	case typ == replication.TRANSACTION_PAYLOAD_EVENT:
		// MySQL 8.0.20+ binlog_transaction_compression. mysqlbinlog normally
		// decompresses it and prints the inner events, so seeing the wrapper
		// here means the payload was passed through verbatim and its inner
		// rows events cannot be re-batched.
		if !s.warnedPyld {
			s.warnedPyld = true
			s.logf("binlogsplitter: WARNING Transaction_payload_log_event (compressed binlog) passed " +
				"through verbatim; its inner rows events cannot be split. If it is too large, re-dump " +
				"with a mysqlbinlog that decompresses it, or set binlog_transaction_compression=OFF " +
				"on the source\n")
		}
		s.prefix = append(s.prefix, prefixItem{data: data})
		return nil
	case typ == replication.TABLE_MAP_EVENT:
		// Re-sent at the head of every fragment: each BINLOG statement ends
		// with slave_close_thread_tables(), so the table map must be
		// re-established for the following fragment.
		s.prefix = append(s.prefix, prefixItem{data: data, repeat: true})
		return nil
	case isRowsEvent(typ):
		if s.format == nil && !s.warnedNoFD {
			s.warnedNoFD = true
			s.logf("binlogsplitter: WARNING no FORMAT_DESCRIPTION_EVENT seen before the first rows " +
				"event; falling back to a 6-byte table_id and per-event CRC32 detection. " +
				"Feed a complete mysqlbinlog dump to avoid this\n")
		}
		s.stmtRowsEvts++
		s.batch = append(s.batch, batchItem{data: data, rows: true})
		s.batchSize += int64(len(data))
		if s.batchSize >= s.opt.RowEventMaxSize {
			return s.emitFragment(false)
		}
		return nil
	default:
		// Rows_query / Annotate / anything else: keep it in place, emit once.
		if len(s.batch) == 0 {
			s.prefix = append(s.prefix, prefixItem{data: data})
		} else {
			s.batch = append(s.batch, batchItem{data: data})
			s.batchSize += int64(len(data))
		}
		return nil
	}
}

func (s *Splitter) finishStatement(delim string) error {
	if err := s.dec.Finish(); err != nil {
		return err
	}
	if err := s.frameEvents(); err != nil {
		return err
	}
	if rest := len(s.dec.Bytes()); rest > 0 {
		return errors.Errorf("truncated trailing event in BINLOG statement: %d dangling bytes", rest)
	}

	if s.stmtRawSize > s.stats.MaxStmtRawBytes {
		s.stats.MaxStmtRawBytes = s.stmtRawSize
	}
	if err := s.emitFinalFragment(delim); err != nil {
		return err
	}
	if s.fragments > 1 {
		s.stats.StatementsSplit++
		if s.opt.Verbose {
			s.logf("binlogsplitter: split one %s BINLOG statement (%d rows events) into %d statements\n",
				humanSize(s.stmtRawSize), s.stmtRowsEvts, s.fragments)
		}
	}
	s.resetStatement()
	return s.out.Flush()
}

func (s *Splitter) emitFinalFragment(delim string) error {
	if s.fragments > 0 && !s.hasPending() {
		return nil
	}
	saved := s.delim
	s.delim = delim
	defer func() { s.delim = saved }()
	return s.emitFragment(true)
}

func (s *Splitter) hasPending() bool {
	if len(s.batch) > 0 {
		return true
	}
	for i := range s.prefix {
		if !s.prefix[i].emitted {
			return true
		}
	}
	return false
}

// batchHasRows reports whether the pending batch carries actual row changes.
func (s *Splitter) batchHasRows() bool {
	for i := range s.batch {
		if s.batch[i].rows {
			return true
		}
	}
	return false
}

func (s *Splitter) emitFragment(final bool) error {
	if !final {
		// Only cut right after a rows event, so that STMT_END_F can be set on
		// the very last event of the fragment.
		if n := len(s.batch); n == 0 || !s.batch[n-1].rows {
			return nil
		}
	}
	if err := s.markLastRowsEvent(final); err != nil {
		return err
	}

	// Only data-carrying fragments get their own transaction. A fragment made
	// of pure metadata (the leading FORMAT_DESCRIPTION_EVENT statement, for
	// instance) must not be wrapped: that would open and commit an empty
	// transaction and, worse, implicitly commit the surrounding one.
	wrap := s.opt.ChunkCommit && s.batchHasRows()
	if wrap {
		// An explicit GTID can only be consumed by exactly one transaction;
		// committing several chunks under the same GTID_NEXT fails with
		// ER_GTID_NEXT_TYPE_UNDEFINED_GTID (1837).
		if isExplicitGtid(s.gtidNext) {
			return errors.Errorf("--chunk-commit cannot be used with an explicit GTID_NEXT (%q): "+
				"one GTID maps to exactly one transaction. "+
				"Re-run mysqlbinlog with --skip-gtids, or drop --chunk-commit", s.gtidNext)
		}
		if _, err := s.out.WriteString("BEGIN" + s.delim + "\n"); err != nil {
			return errors.WithStack(err)
		}
	}

	if _, err := s.out.WriteString(binlogStmtStart); err != nil {
		return errors.WithStack(err)
	}
	if _, err := s.out.Write(newLine); err != nil {
		return errors.WithStack(err)
	}
	for i := range s.prefix {
		p := &s.prefix[i]
		if !p.repeat && p.emitted {
			continue
		}
		if err := s.b64.WriteEvent(p.data); err != nil {
			return err
		}
		p.emitted = true
	}
	for _, it := range s.batch {
		if err := s.b64.WriteEvent(it.data); err != nil {
			return err
		}
	}
	if _, err := s.out.WriteString("'" + s.delim + "\n"); err != nil {
		return errors.WithStack(err)
	}
	if wrap {
		if _, err := s.out.WriteString("COMMIT" + s.delim + "\n"); err != nil {
			return errors.WithStack(err)
		}
		s.stats.ChunkCommits++
	}

	s.batch = s.batch[:0]
	s.batchSize = 0
	s.fragments++
	s.stats.Fragments++
	return nil
}

// markLastRowsEvent forces STMT_END_F on the last rows event of the fragment.
func (s *Splitter) markLastRowsEvent(final bool) error {
	for i := len(s.batch) - 1; i >= 0; i-- {
		if !s.batch[i].rows {
			continue
		}
		return markStmtEnd(s.batch[i].data, s.format)
	}
	if final && s.fragments > 0 {
		s.logf("binlogsplitter: WARNING trailing BINLOG fragment without any rows event, " +
			"the target server may keep the table map open\n")
	}
	return nil
}

func (s *Splitter) resetStatement() {
	s.prefix = s.prefix[:0]
	s.batch = s.batch[:0]
	s.batchSize = 0
	s.fragments = 0
	s.stmtRawSize = 0
	s.stmtRowsEvts = 0
	s.pendingText = s.pendingText[:0]
	s.pendingChars = 0
	s.dec.Reset()
}

func (s *Splitter) logf(format string, args ...any) {
	if s.logw == nil {
		return
	}
	_, _ = fmt.Fprintf(s.logw, format, args...)
}

// ---------------------------------------------------------------- fast path

// fastPathUsable reports whether the next statement may be streamed through
// without decoding.
//
// It is disabled when the splitter still has to learn something from the
// events (the FORMAT_DESCRIPTION_EVENT) or has to emit something around them
// (--chunk-commit needs to know whether the statement carries row changes).
func (s *Splitter) fastPathUsable() bool {
	return !s.opt.NoFastPath && s.format != nil && !s.opt.ChunkCommit
}

// feedFast buffers one raw base64 line and keeps an upper bound of its
// decoded size. Decoding 4 base64 chars yields at most 3 bytes, so
// chars/4*3 <= threshold proves the statement does not need splitting
// without decoding a single byte.
func (s *Splitter) feedFast(line, body []byte) error {
	// The first line is enough to tell what the leading event is; events that
	// need interpreting must go through the decoding path.
	if len(s.pendingText) == 0 {
		if t, ok := peekEventType(body); ok && !s.fastPathEventOK(t) {
			return s.leaveFastPath(body)
		}
	}
	if len(s.pendingText)+len(line) > s.fastPathBudget() {
		return s.leaveFastPath(body)
	}
	s.pendingChars += int64(countBase64Chars(body))
	if s.pendingChars/4*3 > s.opt.RowEventMaxSize {
		return s.leaveFastPath(body)
	}
	s.pendingText = append(s.pendingText, line...)
	return nil
}

// fastPathBudget is how much SQL text may be buffered before giving up on the
// fast path: the text form of one full-size statement, capped so that a large
// --row-event-max-size cannot blow up memory.
func (s *Splitter) fastPathBudget() int {
	// base64 inflates by 4/3 plus one newline per 76 chars
	budget := s.opt.RowEventMaxSize/3*4 + s.opt.RowEventMaxSize/57 + 1024
	if budget > fastPathMaxBuffer {
		return fastPathMaxBuffer
	}
	return int(budget)
}

// fastPathEventOK reports whether a statement starting with this event type
// can be passed through untouched.
func (s *Splitter) fastPathEventOK(t replication.EventType) bool {
	switch t {
	case replication.FORMAT_DESCRIPTION_EVENT, replication.TRANSACTION_PAYLOAD_EVENT:
		return false
	default:
		return true
	}
}

// leaveFastPath replays everything buffered so far into the decoding path and
// then feeds the line that triggered the switch.
func (s *Splitter) leaveFastPath(body []byte) error {
	s.fastPath = false
	s.stats.FastPathAborted++

	text := s.pendingText
	for len(text) > 0 {
		var l []byte
		if i := bytes.IndexByte(text, '\n'); i >= 0 {
			l, text = text[:i], text[i+1:]
		} else {
			l, text = text, nil
		}
		if err := s.feed(trimRight(l)); err != nil {
			return err
		}
	}
	s.pendingText = s.pendingText[:0]
	s.pendingChars = 0
	return s.feed(body)
}

// finishFastStatement writes the statement back exactly as it was read.
// This is byte-for-byte identical to the input, because mysqlbinlog and
// base64Writer encode each event as its own 76-column base64 chunk.
func (s *Splitter) finishFastStatement(closingLine []byte) error {
	if _, err := s.out.WriteString(binlogStmtStart); err != nil {
		return errors.WithStack(err)
	}
	if _, err := s.out.Write(newLine); err != nil {
		return errors.WithStack(err)
	}
	if _, err := s.out.Write(s.pendingText); err != nil {
		return errors.WithStack(err)
	}
	if _, err := s.out.Write(closingLine); err != nil {
		return errors.WithStack(err)
	}

	s.stats.FastPathStatements++
	s.stats.FastPathTextBytes += int64(len(s.pendingText))
	s.stats.Fragments++
	s.resetStatement()
	return s.out.Flush()
}

// peekEventType decodes just the first 8 base64 chars (6 bytes) of a chunk to
// read the event type at offset 4 of the common header.
func peekEventType(b64 []byte) (replication.EventType, bool) {
	var head [8]byte
	n := 0
	for _, c := range b64 {
		switch c {
		case '\r', '\n', ' ', '\t':
			continue
		}
		head[n] = c
		n++
		if n == len(head) {
			break
		}
	}
	if n < len(head) {
		return 0, false
	}
	var dst [6]byte
	if _, err := base64.StdEncoding.Decode(dst[:], head[:]); err != nil {
		return 0, false
	}
	return replication.EventType(dst[EventTypeOffset]), true
}

func countBase64Chars(b []byte) int {
	n := 0
	for _, c := range b {
		switch c {
		case '\r', '\n', ' ', '\t':
		default:
			n++
		}
	}
	return n
}

// ------------------------------------------------------- chunk-commit helpers

// writeChunkCommitHeader emits chunkCommitHeader once, terminated by term
// (the delimiter in effect at that point).
func (s *Splitter) writeChunkCommitHeader(term string) error {
	if s.headerDone || !s.opt.ChunkCommit {
		return nil
	}
	s.headerDone = true
	_, err := s.out.WriteString(chunkCommitHeader + term + "\n")
	return errors.WithStack(err)
}

// writeChunkCommitFooter restores FOREIGN_KEY_CHECKS at the end of the
// stream. s.delim is whatever the last DELIMITER line left in effect, so for
// a normal mysqlbinlog dump (which ends with `DELIMITER ;`) this is `;`.
func (s *Splitter) writeChunkCommitFooter() error {
	if !s.headerDone || s.footerDone {
		return nil
	}
	s.footerDone = true
	_, err := s.out.WriteString(chunkCommitFooter + s.delim + "\n")
	return errors.WithStack(err)
}

// rewriteLine turns `foreign_key_checks=1` into `=0` on pass-through lines
// when --chunk-commit is on. mysqlbinlog prints that SET after the DELIMITER
// line (and again whenever the value changes), so without this rewrite it
// would silently re-enable FK checks and defeat chunkCommitHeader.
//
// The returned slice is only valid until the next call.
func (s *Splitter) rewriteLine(line []byte) []byte {
	if !s.opt.ChunkCommit || !bytes.Contains(line, fkCheckNeedle) {
		return line
	}
	out := fkCheckOnRe.ReplaceAll(line, []byte("${1}0"))
	if len(out) == len(line) && bytes.Equal(out, line) {
		return line
	}
	s.stats.FKRewrites++
	s.rewriteBuf = append(s.rewriteBuf[:0], out...)
	return s.rewriteBuf
}

// noteGtidNext remembers the last explicit SET @@SESSION.GTID_NEXT value.
func (s *Splitter) noteGtidNext(trimmed []byte) {
	if !s.opt.ChunkCommit || !bytes.Contains(trimmed, gtidNextNeedle) {
		return
	}
	if m := gtidNextRe.FindSubmatch(trimmed); m != nil {
		s.gtidNext = string(m[1])
	}
}

// isExplicitGtid reports whether v names one concrete GTID, as opposed to
// AUTOMATIC / ANONYMOUS (which can back any number of transactions).
func isExplicitGtid(v string) bool {
	switch strings.ToUpper(strings.TrimSpace(v)) {
	case "", "AUTOMATIC", "ANONYMOUS":
		return false
	default:
		return true
	}
}

var (
	fkCheckNeedle  = []byte("oreign_key_checks")
	gtidNextNeedle = []byte("TID_NEXT")
)

// ---------------------------------------------------------------- line reader

type lineReader struct {
	r   *bufio.Reader
	buf []byte
}

func newLineReader(r io.Reader) *lineReader {
	return &lineReader{r: bufio.NewReaderSize(r, 1<<20)}
}

// ReadLine returns one line including its trailing '\n' when present.
// The returned slice is only valid until the next ReadLine call.
func (l *lineReader) ReadLine() ([]byte, error) {
	l.buf = l.buf[:0]
	for {
		chunk, err := l.r.ReadSlice('\n')
		if errors.Is(err, bufio.ErrBufferFull) {
			l.buf = append(l.buf, chunk...)
			continue
		}
		if len(l.buf) == 0 {
			return chunk, err
		}
		l.buf = append(l.buf, chunk...)
		return l.buf, err
	}
}

// ------------------------------------------------------------------- helpers

func trimRight(line []byte) []byte {
	return bytes.TrimRight(line, "\r\n \t")
}

func isBinlogStmtStart(trimmed []byte) bool {
	return bytes.Equal(trimmed, []byte(binlogStmtStart))
}

func parseDelimiter(trimmed []byte) (string, bool) {
	const kw = "DELIMITER "
	if len(trimmed) <= len(kw) || !strings.EqualFold(string(trimmed[:len(kw)]), kw) {
		return "", false
	}
	d := strings.TrimSpace(string(trimmed[len(kw):]))
	if d == "" {
		return "", false
	}
	return d, true
}

func humanSize(n int64) string {
	const unit = 1024
	if n < unit {
		return fmt.Sprintf("%dB", n)
	}
	v := float64(n)
	units := []string{"KB", "MB", "GB", "TB"}
	for _, u := range units {
		v /= unit
		if v < unit {
			return fmt.Sprintf("%.2f%s", v, u)
		}
	}
	return fmt.Sprintf("%.2fPB", v/unit)
}
