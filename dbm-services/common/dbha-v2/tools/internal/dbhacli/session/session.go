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

// Package session holds the configuration and lazily created backends shared by the
// commands of one dbha-cli process, including every line of an interactive shell.
package session

import (
	"context"
	"sync"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/config"
	"dbm-services/common/dbha-v2/tools/internal/dbhacli/storage"
)

// StoreOpener opens the storage backend.
type StoreOpener func(ctx context.Context, cfg config.StorageConfig) (*storage.Store, error)

// LastPage remembers the most recent paginated command so the shell can fetch its next page.
type LastPage struct {
	Args       []string
	NextCursor string
	HasMore    bool
}

// Session is safe for concurrent use: an interrupted shell command may still be
// running in the background when the next line starts.
type Session struct {
	cfg       *config.Config
	openStore StoreOpener

	mu       sync.Mutex
	admin    *adminclient.Client
	store    *storage.Store
	lastPage *LastPage
}

// New creates a session for cfg.
func New(cfg *config.Config) *Session {
	return &Session{cfg: cfg, openStore: storage.Open}
}

// SetStoreOpener replaces the storage opener; used by tests.
func (s *Session) SetStoreOpener(o StoreOpener) {
	s.openStore = o
}

// Config returns the session configuration.
func (s *Session) Config() *config.Config {
	return s.cfg
}

// Admin returns the Admin client, creating it on first use.
func (s *Session) Admin() (*adminclient.Client, error) {
	if err := s.cfg.ValidateAdmin(); err != nil {
		return nil, err
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	if s.admin == nil {
		s.admin = adminclient.New(s.cfg.Admin.Endpoint, s.cfg.Admin.Timeout)
	}

	return s.admin, nil
}

// Store returns the storage backend, connecting on first use.
func (s *Session) Store(ctx context.Context) (*storage.Store, error) {
	if err := s.cfg.ValidateStorage(); err != nil {
		return nil, err
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	if s.store == nil {
		st, err := s.openStore(ctx, s.cfg.Storage)
		if err != nil {
			return nil, err
		}
		s.store = st
	}

	return s.store, nil
}

// SetLastPage records the latest paginated command.
func (s *Session) SetLastPage(p LastPage) {
	s.mu.Lock()
	defer s.mu.Unlock()

	s.lastPage = &p
}

// GetLastPage returns the latest paginated command, or nil.
func (s *Session) GetLastPage() *LastPage {
	s.mu.Lock()
	defer s.mu.Unlock()

	if s.lastPage == nil {
		return nil
	}

	p := *s.lastPage

	return &p
}

// Close releases the storage connection.
func (s *Session) Close() {
	s.mu.Lock()
	defer s.mu.Unlock()

	if s.store != nil {
		s.store.Close()
		s.store = nil
	}
}
