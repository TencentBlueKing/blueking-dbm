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

package discover

import (
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"strconv"
	"strings"

	"dbm-services/common/dbha-v2/internal/cli/config"
	"dbm-services/common/dbha-v2/pkg/hanet"

	"gopkg.in/yaml.v3"
)

const (
	templateMarker = "{{"
	schemeHTTP     = "http"
	schemeHTTPS    = "https"
	prefixTCP      = "tcp://"
	prefixHTTP     = "http://"
	loopbackIPv4   = "127.0.0.1"
	loopbackIPv6   = "::1"
	wildcardIPv4   = "0.0.0.0"
	wildcardIPv6   = "::"
	minPort        = 1
	maxPort        = 65535

	fieldAdminEndpoint   = "admin.endpoint"
	fieldStorageEndpoint = "storage.endpoint"
	fieldStorageUser     = "storage.user"
	fieldStoragePassword = "storage.password"
)

// Discovered holds the normalized fields extracted from a rendered etc/admin.yaml.
type Discovered struct {
	AdminEndpoint   string
	StorageEndpoint string
	StorageUser     string
	StoragePassword string
}

type rawAdminConfig struct {
	Web     rawWebConfig     `yaml:"web"`
	Storage rawStorageConfig `yaml:"storage"`
}

type rawWebConfig struct {
	ListenAddress string `yaml:"listenAddress"`
}

type rawStorageConfig struct {
	Endpoint string `yaml:"endpoint"`
	User     string `yaml:"user"`
	Password string `yaml:"password"`
}

// LoadAdminConfig reads and parses a rendered admin.yaml without leaking file contents on error.
// Unrendered template placeholders containing "{{" and malformed addresses are treated as empty.
func LoadAdminConfig(path string) (Discovered, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return Discovered{}, fmt.Errorf("read admin config failed, path: %s, errmsg: %s", path, err)
	}

	var raw rawAdminConfig
	if err := yaml.Unmarshal(data, &raw); err != nil {
		return Discovered{}, fmt.Errorf("parse admin config failed, path: %s, errmsg: %s", path, sanitizeYAMLError(err))
	}

	var out Discovered

	listen := rejectTemplate(strings.TrimSpace(raw.Web.ListenAddress))
	if addr, ok := NormalizeAdminListenAddress(listen); ok {
		out.AdminEndpoint = addr
	}

	storageEndpoint := rejectTemplate(strings.TrimSpace(raw.Storage.Endpoint))
	if storageEndpoint != "" {
		if _, err := hanet.NewEndpoint(storageEndpoint); err == nil {
			out.StorageEndpoint = storageEndpoint
		}
	}

	out.StorageUser = rejectTemplate(strings.TrimSpace(raw.Storage.User))
	// Keep leading and trailing spaces in passwords intact; only reject template placeholders.
	out.StoragePassword = rejectTemplate(raw.Storage.Password)

	return out, nil
}

// NormalizeAdminListenAddress converts a local web.listenAddress into an HTTP(S) client endpoint.
// Empty hosts and 0.0.0.0 become 127.0.0.1; "::" becomes "::1"; tcp:// becomes http://.
func NormalizeAdminListenAddress(raw string) (string, bool) {
	s := strings.TrimSpace(raw)
	if s == "" || strings.Contains(s, templateMarker) {
		return "", false
	}

	scheme := schemeHTTP
	hostPort := s

	if strings.Contains(s, "://") {
		if strings.HasPrefix(strings.ToLower(s), prefixTCP) {
			s = prefixHTTP + s[len(prefixTCP):]
		}

		u, err := url.Parse(s)
		if err != nil || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
			return "", false
		}

		if u.Path != "" && u.Path != "/" {
			return "", false
		}

		scheme = strings.ToLower(u.Scheme)
		if scheme != schemeHTTP && scheme != schemeHTTPS {
			return "", false
		}

		hostPort = u.Host
	}

	host, portStr, err := net.SplitHostPort(hostPort)
	if err != nil {
		return "", false
	}

	port, err := strconv.Atoi(portStr)
	if err != nil || port < minPort || port > maxPort {
		return "", false
	}

	switch host {
	case "", wildcardIPv4:
		host = loopbackIPv4
	case wildcardIPv6:
		host = loopbackIPv6
	}

	return scheme + "://" + net.JoinHostPort(host, strconv.Itoa(port)), true
}

func rejectTemplate(v string) string {
	if strings.Contains(v, templateMarker) {
		return ""
	}

	return v
}

func sanitizeYAMLError(err error) string {
	var te *yaml.TypeError
	if errors.As(err, &te) {
		return "invalid yaml field type"
	}

	return err.Error()
}

// buildPatch computes the updated fileCfg and preview lines without overwriting existing values
// or persisting environment/flag secrets.
func buildPatch(req Requirement, fileCfg, effectiveCfg *config.Config,
	d Discovered) (*config.Config, []string) {
	next := *fileCfg
	var preview []string

	if fileCfg.Admin.Endpoint == "" && effectiveCfg.Admin.Endpoint == "" && d.AdminEndpoint != "" {
		next.Admin.Endpoint = d.AdminEndpoint
		preview = append(preview, fmt.Sprintf("  %s: %s", fieldAdminEndpoint, d.AdminEndpoint))
	}

	storageNext, storagePreview := buildStoragePatch(req, fileCfg, effectiveCfg, d)
	next.Storage = storageNext
	preview = append(preview, storagePreview...)

	return &next, preview
}

func buildStoragePatch(req Requirement, fileCfg, effectiveCfg *config.Config,
	d Discovered) (config.StorageConfig, []string) {
	trial := fileCfg.Storage
	var preview []string

	if fileCfg.Storage.Endpoint == "" && effectiveCfg.Storage.Endpoint == "" && d.StorageEndpoint != "" {
		trial.Endpoint = d.StorageEndpoint
		preview = append(preview, fmt.Sprintf("  %s: %s", fieldStorageEndpoint, d.StorageEndpoint))
	}

	wroteUser := false
	if fileCfg.Storage.User == "" && effectiveCfg.Storage.User == "" && d.StorageUser != "" {
		trial.User = d.StorageUser
		wroteUser = true
		preview = append(preview, fmt.Sprintf("  %s: %s", fieldStorageUser, d.StorageUser))
	}

	effectiveUserAfter := effectiveCfg.Storage.User
	if effectiveUserAfter == "" && wroteUser {
		effectiveUserAfter = trial.User
	}

	if fileCfg.Storage.Password == "" && effectiveCfg.Storage.Password == "" && d.StoragePassword != "" &&
		d.StorageUser != "" && trial.User == d.StorageUser && effectiveUserAfter == d.StorageUser {
		trial.Password = d.StoragePassword
		preview = append(preview, fmt.Sprintf("  %s: configured", fieldStoragePassword))
	}

	// When storage is not required by the current command, only persist it if the written fileCfg
	// ends up with a complete storage block (both endpoint and user).
	if req == NeedAdmin && len(preview) > 0 && (trial.Endpoint == "" || trial.User == "") {
		return fileCfg.Storage, nil
	}

	return trial, preview
}
