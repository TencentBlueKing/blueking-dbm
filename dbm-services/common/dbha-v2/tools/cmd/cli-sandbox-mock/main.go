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

// Package main is a sandbox mock of Admin HTTP APIs and HA storage MySQL for dbha-cli tests.
package main

import (
	"flag"
	"log"
	"os"
	"os/signal"
	"syscall"
)

func main() {
	cfg := parseFlags()
	if err := run(cfg); err != nil {
		log.Printf("cli sandbox mock stopped, errmsg: %s", err)
		os.Exit(1)
	}
}

func parseFlags() mockConfig {
	cfg := mockConfig{}
	flag.StringVar(&cfg.adminHTTPAddr, "admin-http-addr", defaultAdminHTTPAddr,
		"Admin HTTP and control listen address")
	flag.StringVar(&cfg.mysqlAddr, "mysql-addr", defaultMySQLAddr, "MySQL protocol listen address")
	flag.StringVar(&cfg.mysqlUser, "mysql-user", defaultMySQLUser, "MySQL user accepted by the mock")
	flag.StringVar(&cfg.mysqlPassword, "mysql-password", defaultMySQLPassword,
		"MySQL password (accepted when auth is disabled; never logged)")
	flag.Parse()
	return cfg
}

func run(cfg mockConfig) error {
	srv, err := newSandbox(cfg)
	if err != nil {
		return err
	}
	defer srv.Close()

	if err := srv.Start(); err != nil {
		return err
	}

	log.Printf("cli sandbox mock ready, admin_http: %s, mysql: %s", cfg.adminHTTPAddr, cfg.mysqlAddr)

	sigC := make(chan os.Signal, 1)
	signal.Notify(sigC, syscall.SIGINT, syscall.SIGTERM)
	<-sigC
	log.Printf("cli sandbox mock shutting down")
	return nil
}

type mockConfig struct {
	adminHTTPAddr string
	mysqlAddr     string
	mysqlUser     string
	mysqlPassword string
}
