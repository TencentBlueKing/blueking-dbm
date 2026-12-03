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

package main

import (
	"encoding/json"
	"io"
	"log"
	"net/http"
	"strings"
	"time"
)

const (
	pathHealth            = "/health"
	pathControlReset      = "/control/reset"
	pathControlAdminMode  = "/control/admin/mode"
	pathControlMySQLStop  = "/control/mysql/stop"
	pathControlMySQLStart = "/control/mysql/start"
)

type sandbox struct {
	cfg   mockConfig
	admin *adminState
	mysql *mysqlSandbox
	http  *http.Server
	fx    *fixtureBundle
}

func newSandbox(cfg mockConfig) (*sandbox, error) {
	fx := newFixtures(time.Now())
	mysql, err := newMySQLSandbox(cfg.mysqlAddr, fx)
	if err != nil {
		return nil, err
	}
	s := &sandbox{
		cfg:   cfg,
		admin: newAdminState(fx),
		mysql: mysql,
		fx:    fx,
	}

	mux := http.NewServeMux()
	mux.HandleFunc(pathHealth, s.handleHealth)
	mux.HandleFunc(pathControlReset, s.handleReset)
	mux.HandleFunc(pathControlAdminMode, s.handleAdminMode)
	mux.HandleFunc(pathControlMySQLStop, s.handleMySQLStop)
	mux.HandleFunc(pathControlMySQLStart, s.handleMySQLStart)
	mux.HandleFunc("/", s.admin.serveHTTP)

	s.http = &http.Server{Addr: cfg.adminHTTPAddr, Handler: mux}
	return s, nil
}

// Start starts the MySQL mock and the Admin HTTP server in the background.
func (s *sandbox) Start() error {
	if err := s.mysql.start(); err != nil {
		return err
	}
	go func() {
		if err := s.http.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Printf("admin http stopped, errmsg: %s", err)
		}
	}()
	return nil
}

// Close stops the MySQL mock and the Admin HTTP server.
func (s *sandbox) Close() {
	_ = s.mysql.stop()
	_ = s.http.Close()
}

func (s *sandbox) handleHealth(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"status":     "ok",
		"admin":      s.cfg.adminHTTPAddr,
		"mysql":      s.cfg.mysqlAddr,
		"mysql_user": s.cfg.mysqlUser,
	})
}

func (s *sandbox) handleReset(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	fx := newFixtures(time.Now())
	s.fx = fx
	s.admin.reset(fx)
	if err := s.mysql.reset(fx); err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	w.WriteHeader(http.StatusOK)
	_, _ = io.WriteString(w, `{"status":"reset"}`)
}

func (s *sandbox) handleAdminMode(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	body, _ := io.ReadAll(io.LimitReader(r.Body, 64))
	mode := strings.TrimSpace(string(body))
	if mode == "" {
		mode = r.URL.Query().Get("mode")
	}
	switch mode {
	case adminModeOK, adminModeHTTP500, adminModeBizCodeFail:
		s.admin.setMode(mode)
		w.WriteHeader(http.StatusOK)
		_, _ = io.WriteString(w, `{"status":"ok","mode":"`+mode+`"}`)
	default:
		http.Error(w, "unknown mode", http.StatusBadRequest)
	}
}

func (s *sandbox) handleMySQLStop(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if err := s.mysql.stop(); err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	w.WriteHeader(http.StatusOK)
	_, _ = io.WriteString(w, `{"status":"stopped"}`)
}

func (s *sandbox) handleMySQLStart(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if err := s.mysql.start(); err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	w.WriteHeader(http.StatusOK)
	_, _ = io.WriteString(w, `{"status":"started"}`)
}
