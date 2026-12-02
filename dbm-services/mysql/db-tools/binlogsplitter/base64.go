package main

import (
	"bytes"
	"encoding/base64"
	"io"

	"github.com/pkg/errors"
)

var b64Rev [256]int8

func init() {
	for i := range b64Rev {
		b64Rev[i] = -1
	}
	const tbl = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
	for i := 0; i < len(tbl); i++ {
		b64Rev[tbl[i]] = int8(i)
	}
}

// chunkDecoder is a streaming base64 decoder that tolerates *multiple*
// concatenated base64 chunks, each one possibly '='-padded.
//
// This is required because mysqlbinlog encodes every binlog event separately
// (Log_event::print_base64 -> base64_encode per event) and simply concatenates
// the results inside one `BINLOG '...'` literal. The server side decodes it
// with MY_BASE64_DECODE_ALLOW_MULTIPLE_CHUNKS; encoding/base64 in Go does not
// support that, hence this decoder.
type chunkDecoder struct {
	buf  []byte
	quad [4]byte
	n    int
}

// Bytes returns the decoded bytes accumulated so far.
func (d *chunkDecoder) Bytes() []byte { return d.buf }

// Consume drops the first n decoded bytes, keeping the remainder (and the
// underlying capacity) for the next round.
func (d *chunkDecoder) Consume(n int) {
	if n <= 0 {
		return
	}
	rest := copy(d.buf, d.buf[n:])
	d.buf = d.buf[:rest]
}

// Reset drops every buffered byte and the partial quad.
func (d *chunkDecoder) Reset() {
	d.buf = d.buf[:0]
	d.n = 0
}

// WriteLine decodes one base64 line (EOL already stripped is fine, embedded
// whitespace is skipped).
func (d *chunkDecoder) WriteLine(line []byte) error {
	// Fast path: mysqlbinlog wraps base64 at 76 chars (a multiple of 4), so
	// all but the last line of every chunk can go through encoding/base64.
	if d.n == 0 && len(line) > 0 && len(line)%4 == 0 && bytes.IndexByte(line, '=') < 0 {
		start := len(d.buf)
		need := len(line) / 4 * 3
		d.grow(need)
		d.buf = d.buf[:start+need]
		n, err := base64.StdEncoding.Decode(d.buf[start:], line)
		if err != nil {
			d.buf = d.buf[:start]
			return errors.WithStack(err)
		}
		d.buf = d.buf[:start+n]
		return nil
	}

	for _, c := range line {
		switch c {
		case '\r', '\n', ' ', '\t':
			continue
		case '=':
		default:
			if b64Rev[c] < 0 {
				return errors.Errorf("invalid base64 character %q", string(rune(c)))
			}
		}
		d.quad[d.n] = c
		d.n++
		if d.n == 4 {
			if err := d.flushQuad(); err != nil {
				return err
			}
		}
	}
	return nil
}

// Finish flushes a trailing partial quad, if any.
func (d *chunkDecoder) Finish() error {
	if d.n == 0 {
		return nil
	}
	return d.flushQuad()
}

func (d *chunkDecoder) flushQuad() error {
	q := d.quad
	n := d.n
	d.n = 0

	k := n
	for k > 0 && q[k-1] == '=' {
		k--
	}
	if k < 2 {
		return errors.Errorf("invalid base64 padding (%d significant chars)", k)
	}
	var v uint32
	for i := 0; i < k; i++ {
		x := b64Rev[q[i]]
		if x < 0 {
			return errors.Errorf("invalid base64 character %q", string(rune(q[i])))
		}
		v |= uint32(x) << uint(18-6*i)
	}
	switch k {
	case 2:
		d.buf = append(d.buf, byte(v>>16))
	case 3:
		d.buf = append(d.buf, byte(v>>16), byte(v>>8))
	default:
		d.buf = append(d.buf, byte(v>>16), byte(v>>8), byte(v))
	}
	return nil
}

func (d *chunkDecoder) grow(need int) {
	if cap(d.buf)-len(d.buf) >= need {
		return
	}
	nb := make([]byte, len(d.buf), 2*(len(d.buf)+need)+4096)
	copy(nb, d.buf)
	d.buf = nb
}

// base64Writer encodes single events as independent base64 chunks, wrapped at
// lineLen chars, exactly like mysqlbinlog does.
type base64Writer struct {
	w       io.Writer
	lineLen int
	buf     []byte
}

func newBase64Writer(w io.Writer, lineLen int) *base64Writer {
	if lineLen <= 0 {
		lineLen = 76
	}
	return &base64Writer{w: w, lineLen: lineLen}
}

func (b *base64Writer) WriteEvent(ev []byte) error {
	need := base64.StdEncoding.EncodedLen(len(ev))
	if cap(b.buf) < need {
		b.buf = make([]byte, need)
	}
	enc := b.buf[:need]
	base64.StdEncoding.Encode(enc, ev)

	for len(enc) > b.lineLen {
		if _, err := b.w.Write(enc[:b.lineLen]); err != nil {
			return errors.WithStack(err)
		}
		if _, err := b.w.Write(newLine); err != nil {
			return errors.WithStack(err)
		}
		enc = enc[b.lineLen:]
	}
	if _, err := b.w.Write(enc); err != nil {
		return errors.WithStack(err)
	}
	_, err := b.w.Write(newLine)
	return errors.WithStack(err)
}

var newLine = []byte{'\n'}
