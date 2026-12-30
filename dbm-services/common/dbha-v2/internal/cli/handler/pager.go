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

package handler

import (
	"context"
	"errors"
	"fmt"
	"io"
	"sync"

	"dbm-services/common/dbha-v2/internal/cli/page"
	"dbm-services/common/dbha-v2/internal/cli/pager"
)

// Pager supplies command-specific terminal and safe shell rendering without importing Cobra.
type Pager struct {
	Terminal      pager.Terminal
	ResumeCommand func(cursor string) string
}

type loader func(context.Context, string) (*dataPage, error)

type response struct {
	page *dataPage
	err  error
}

type browser struct {
	*Pager
	*history
	out      io.Writer
	load     loader
	current  target
	data     *dataPage
	view     pager.View
	retry    target
	pending  target
	result   <-chan response
	workers  sync.WaitGroup
	tooSmall bool
}

func (p *Pager) browse(ctx context.Context, out io.Writer, start string, first *dataPage, view pager.View,
	load loader) (PageMeta, error) {
	b := &browser{
		Pager: p, history: newHistory(start), out: out, load: load,
		current: target{1, start}, data: first, view: view,
	}
	if !b.valid(b.current, first) {
		return first.PageMeta, fmt.Errorf("pagination cursor made no progress")
	}
	ctx, cancel := context.WithCancel(ctx)
	defer b.workers.Wait()
	defer cancel()
	keys, err := p.Terminal.Enter(ctx)
	if err != nil {
		if ctx.Err() != nil {
			return first.PageMeta, ctx.Err()
		}
		res := page.Result[[]string]{Items: first.rows, HasMore: first.HasMore, NextCursor: first.NextCursor}
		return first.PageMeta, writePage(out, OutputTable, first.table(), res)
	}
	var (
		restoreErr  error
		restoreOnce sync.Once
	)
	restoreTerminal := func() error {
		restoreOnce.Do(func() {
			restoreErr = p.Terminal.Restore()
		})
		return restoreErr
	}
	defer func() {
		if rec := recover(); rec != nil {
			_ = restoreTerminal()
			panic(rec)
		}
	}()
	b.remember(b.current, first)
	err = b.loop(ctx, keys)
	cancel()
	if restoreTerminal() != nil || err != nil {
		return b.data.PageMeta, errors.Join(err, restoreErr)
	}
	if b.tooSmall {
		if _, err := fmt.Fprintln(b.out, "terminal too small, viewer closed"); err != nil {
			return b.data.PageMeta, writeErr(err)
		}
	}
	return b.data.PageMeta, b.echo()
}

func (b *browser) echo() error {
	if _, err := io.WriteString(b.out, b.view.Render(false, "")); err != nil {
		return writeErr(err)
	}
	cursor := b.current.cursor
	if b.view.Bottom() {
		if !b.data.HasMore {
			return nil
		}
		cursor = b.data.NextCursor
	}
	if b.ResumeCommand != nil {
		if _, err := fmt.Fprintln(b.out, b.ResumeCommand(cursor)); err != nil {
			return writeErr(err)
		}
	}
	return nil
}

func (b *browser) draw(frame string) error {
	if _, err := io.WriteString(b.out, frame); err != nil {
		return writeErr(err)
	}
	return nil
}

var errTooSmall = errors.New("terminal no longer fits the table")

func (b *browser) loop(ctx context.Context, keys <-chan pager.Key) error {
	if err := b.draw(b.view.Render(true, "")); err != nil {
		return err
	}
	for {
		var err error
		select {
		case <-ctx.Done():
			return ctx.Err()
		case res := <-b.result:
			if ctx.Err() != nil {
				return ctx.Err()
			}
			b.result = nil
			err = b.display(b.pending, res)
		case key, ok := <-keys:
			if ctx.Err() != nil {
				return ctx.Err()
			}
			if !ok || key == pager.Quit {
				return nil
			}
			err = b.handle(ctx, key)
		}
		if errors.Is(err, errTooSmall) {
			b.tooSmall = true
			return nil
		}
		if err != nil {
			return err
		}
	}
}

func (b *browser) handle(ctx context.Context, key pager.Key) error {
	switch key {
	case pager.InputError:
		return fmt.Errorf("terminal input failed")
	case pager.Resize:
		return b.display(b.current, response{page: b.data})
	}
	if b.result != nil {
		return nil
	}
	n := b.current.number
	switch key {
	case pager.PageUp, pager.PageDown, pager.Enter:
		if key != pager.Enter || !b.view.Bottom() {
			v := b.view.Scroll(key == pager.PageUp)
			if err := b.draw(v.Render(true, "")); err != nil {
				return err
			}
			b.view, b.data.anchor = v, v.Anchor()
			return nil
		}
		fallthrough
	case pager.Next:
		if !b.data.HasMore {
			return b.draw(b.view.Footer(""))
		}
		return b.navigate(ctx, target{n + 1, b.data.NextCursor})
	case pager.Prev:
		if n == 1 {
			return nil
		}
		start, ok := b.starts[n-1]
		if !ok {
			return b.draw(b.view.Footer("Earlier pages released | Home first | q quit"))
		}
		return b.navigate(ctx, target{n - 1, start})
	case pager.Home:
		b.retry = target{}
		if n == 1 {
			b.data.anchor = pager.Position{}
			return b.display(b.current, response{page: b.data})
		}
		if first := b.cache[1]; first != nil {
			first.anchor = pager.Position{}
		}
		return b.navigate(ctx, target{1, b.initial})
	case pager.Retry:
		if b.retry.number != 0 {
			return b.navigate(ctx, b.retry)
		}
	}
	return nil
}

func (b *browser) navigate(ctx context.Context, t target) error {
	b.retry = target{}
	if hit := b.cache[t.number]; hit != nil {
		return b.display(t, response{page: hit})
	}
	if err := b.draw(b.view.Footer("Loading... | q quit")); err != nil {
		return err
	}
	// A fresh channel identifies each request. Only this loop can install one or consume its result.
	ch := make(chan response)
	b.pending, b.result = t, ch
	b.workers.Go(func() {
		child, cancel := context.WithCancel(ctx)
		defer cancel()
		p, err := b.load(child, t.cursor)
		select {
		case ch <- response{p, err}:
		case <-child.Done():
		}
	})
	return nil
}

func (b *browser) display(t target, res response) error {
	if res.err != nil || !b.valid(t, res.page) {
		b.retry = t
		return b.draw(b.view.Footer("Page unavailable | r retry | q quit"))
	}
	w, h, err := b.Terminal.Size()
	if err != nil {
		return errTooSmall
	}
	v := res.page.layout(t.number, w, h)
	if !v.Valid() {
		return errTooSmall
	}
	message := ""
	if b.result != nil {
		message = "Loading... | q quit"
	}
	if err := b.draw(v.Render(true, message)); err != nil {
		return err
	}
	b.current, b.data, b.view = t, res.page, v
	b.data.anchor = v.Anchor()
	b.remember(t, res.page)
	return nil
}
