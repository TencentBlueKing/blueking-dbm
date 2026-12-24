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

// Package config loads and persists the dbha-cli configuration from file, environment and flags.
package config

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"gopkg.in/yaml.v3"
)

const (
	// ConfigRelPath is the config path relative to an installation root.
	ConfigRelPath = "etc/cli.yaml"
	// DefaultConfigFile is the default configuration file path.
	DefaultConfigFile = "./" + ConfigRelPath

	// DefaultAdminTimeout is the default Admin HTTP timeout.
	DefaultAdminTimeout = 30 * time.Second
	// DefaultStorageTimeout is the default storage connect and query timeout.
	DefaultStorageTimeout = 10 * time.Second
	// DefaultStorageTimezone is the default location used to parse storage DATETIME fields.
	DefaultStorageTimezone = "Local"

	// EnvAdminEndpoint overrides admin.endpoint.
	EnvAdminEndpoint = "DBHACLI_ADMIN_ENDPOINT"
	// EnvAdminTimeout overrides admin.timeout.
	EnvAdminTimeout = "DBHACLI_ADMIN_TIMEOUT"
	// EnvStorageEndpoint overrides storage.endpoint.
	EnvStorageEndpoint = "DBHACLI_STORAGE_ENDPOINT"
	// EnvStorageUser overrides storage.user.
	EnvStorageUser = "DBHACLI_STORAGE_USER"
	// EnvStoragePassword overrides storage.password.
	EnvStoragePassword = "DBHACLI_STORAGE_PASSWORD"
	// EnvStorageTimeout overrides storage.timeout.
	EnvStorageTimeout = "DBHACLI_STORAGE_TIMEOUT"
	// EnvTimezone sets the time zone when config and flags do not set it.
	EnvTimezone = "DBHACLI_TIMEZONE"

	privateFileMode os.FileMode = 0o077
	savedFileMode   os.FileMode = 0o600
	tempFilePattern             = ".dbhacli-*.yaml"
)

// Overrides holds command line values; empty fields leave the loaded value untouched.
type Overrides struct {
	AdminEndpoint   string
	AdminTimeout    string
	StorageEndpoint string
	StorageUser     string
	StoragePassword string
	StorageTimeout  string
	Timezone        string
}

// AdminConfig is the Admin Web HTTP API configuration.
type AdminConfig struct {
	Endpoint string        `yaml:"endpoint,omitempty"`
	Timeout  time.Duration `yaml:"timeout,omitempty"`
}

// IsZero reports whether AdminConfig has no fields set for YAML omitempty.
func (c AdminConfig) IsZero() bool {
	return c.Endpoint == "" && c.Timeout == 0
}

// StorageConfig is the HA storage MySQL configuration.
type StorageConfig struct {
	Endpoint string        `yaml:"endpoint,omitempty"`
	User     string        `yaml:"user,omitempty"`
	Password string        `yaml:"password,omitempty"`
	Timeout  time.Duration `yaml:"timeout,omitempty"`
	Timezone string        `yaml:"-"`
}

// IsZero reports whether StorageConfig has no fields set for YAML omitempty.
func (c StorageConfig) IsZero() bool {
	return c.Endpoint == "" && c.User == "" && c.Password == "" && c.Timeout == 0
}

// Config is the dbha-cli configuration.
type Config struct {
	Admin    AdminConfig   `yaml:"admin,omitempty"`
	Storage  StorageConfig `yaml:"storage,omitempty"`
	Timezone string        `yaml:"timezone,omitempty"`
}

// TimeLocation returns the configured display location, or the host local location when timezone is unset.
func (c *Config) TimeLocation() (*time.Location, error) {
	if c == nil || c.Timezone == "" {
		return time.Local, nil
	}
	loc, err := time.LoadLocation(c.Timezone)
	if err != nil {
		return nil, fmt.Errorf("invalid timezone: %s", c.Timezone)
	}

	return loc, nil
}

// ValidateAdmin checks the fields required by Admin API commands.
func (c *Config) ValidateAdmin() error {
	if c.Admin.Endpoint == "" {
		return fmt.Errorf("admin.endpoint is required, set it in config, %s or --admin-endpoint", EnvAdminEndpoint)
	}

	return nil
}

// ValidateStorage checks the fields required by storage commands.
func (c *Config) ValidateStorage() error {
	if c.Storage.Endpoint == "" {
		return fmt.Errorf("storage.endpoint is required, set it in config, %s or --storage-endpoint",
			EnvStorageEndpoint)
	}

	if c.Storage.User == "" {
		return fmt.Errorf("storage.user is required, set it in config, %s or --storage-user", EnvStorageUser)
	}

	return nil
}

// Load reads path when it exists, then applies environment variables, overrides and default timeouts.
// Warnings are non-fatal findings such as a group or world readable config file.
func Load(path string, overrides Overrides) (cfg *Config, warnings []string, err error) {
	fileCfg, warnings, err := LoadFile(path)
	if err != nil {
		return nil, nil, err
	}

	resolved, err := Resolve(fileCfg, overrides)
	if err != nil {
		return nil, nil, err
	}

	return resolved, warnings, nil
}

// LoadFile reads only the YAML file at path without applying environment variables, flags or defaults.
// When path is empty or does not exist, it returns a zero-value Config with no error.
func LoadFile(path string) (cfg *Config, warnings []string, err error) {
	cfg = &Config{}
	if path == "" {
		return cfg, nil, nil
	}

	info, statErr := os.Stat(path)
	if errors.Is(statErr, os.ErrNotExist) {
		return cfg, nil, nil
	}

	if statErr != nil {
		return nil, nil, fmt.Errorf("stat config file failed, errmsg: %s", statErr)
	}

	data, readErr := os.ReadFile(path)
	if readErr != nil {
		return nil, nil, fmt.Errorf("read config file failed, errmsg: %s", readErr)
	}

	if err := yaml.Unmarshal(data, cfg); err != nil {
		return nil, nil, fmt.Errorf("parse config file failed, errmsg: %s", err)
	}

	if info.Mode().Perm()&privateFileMode != 0 {
		warnings = append(warnings, fmt.Sprintf(
			"config file is accessible by group or others, path: %s, mode: %04o, recommended: 0600",
			path, info.Mode().Perm()))
	}

	return cfg, warnings, nil
}

// Resolve copies base and applies environment variables, command-line overrides and default timeouts.
// base may be nil, which is treated as an empty Config.
func Resolve(base *Config, overrides Overrides) (*Config, error) {
	out := Config{}
	if base != nil {
		out = *base
	}

	applyTimezoneEnv(&out)

	if err := applyEnv(&out); err != nil {
		return nil, err
	}

	if err := apply(&out, overrides); err != nil {
		return nil, err
	}

	if out.Admin.Timeout <= 0 {
		out.Admin.Timeout = DefaultAdminTimeout
	}

	if out.Storage.Timeout <= 0 {
		out.Storage.Timeout = DefaultStorageTimeout
	}

	explicitTimezone := out.Timezone != ""
	loc, err := out.TimeLocation()
	if err != nil {
		return nil, err
	}
	if explicitTimezone {
		out.Timezone = loc.String()
		out.Storage.Timezone = out.Timezone
	} else {
		out.Storage.Timezone = DefaultStorageTimezone
	}

	return &out, nil
}

// SaveAtomic serializes cfg as YAML and atomically replaces path with 0600 permissions.
// The parent directory of path must already exist; SaveAtomic never creates directories.
func SaveAtomic(path string, cfg *Config) error {
	if path == "" {
		return fmt.Errorf("config file path is empty, cannot write discovered config")
	}

	dir := filepath.Dir(path)
	info, err := os.Stat(dir)
	if err != nil || !info.IsDir() {
		return fmt.Errorf("config directory does not exist, dir: %s; "+
			"please pass -c with an existing directory or complete the config file", dir)
	}

	if cfg == nil {
		cfg = &Config{}
	}

	data, err := yaml.Marshal(cfg)
	if err != nil {
		return fmt.Errorf("encode config file failed, path: %s", path)
	}

	if err := writeTempAndRename(dir, path, data); err != nil {
		return fmt.Errorf("write config file failed, path: %s, errmsg: %s", path, err)
	}

	return nil
}

func writeTempAndRename(dir, target string, data []byte) error {
	tmp, err := os.CreateTemp(dir, tempFilePattern)
	if err != nil {
		return err
	}

	tmpName := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpName)
		}
	}()

	if err := tmp.Chmod(savedFileMode); err != nil {
		_ = tmp.Close()
		return err
	}

	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return err
	}

	if err := tmp.Close(); err != nil {
		return err
	}

	if err := os.Rename(tmpName, target); err != nil {
		return err
	}

	cleanup = false

	return nil
}

func applyEnv(cfg *Config) error {
	return apply(cfg, Overrides{
		AdminEndpoint:   os.Getenv(EnvAdminEndpoint),
		AdminTimeout:    os.Getenv(EnvAdminTimeout),
		StorageEndpoint: os.Getenv(EnvStorageEndpoint),
		StorageUser:     os.Getenv(EnvStorageUser),
		StoragePassword: os.Getenv(EnvStoragePassword),
		StorageTimeout:  os.Getenv(EnvStorageTimeout),
	})
}

func applyTimezoneEnv(cfg *Config) {
	if cfg.Timezone != "" {
		return
	}
	if timezone := os.Getenv(EnvTimezone); timezone != "" {
		cfg.Timezone = timezone
	}
}

func apply(cfg *Config, o Overrides) error {
	if o.AdminEndpoint != "" {
		cfg.Admin.Endpoint = o.AdminEndpoint
	}

	if o.StorageEndpoint != "" {
		cfg.Storage.Endpoint = o.StorageEndpoint
	}

	if o.StorageUser != "" {
		cfg.Storage.User = o.StorageUser
	}

	if o.StoragePassword != "" {
		cfg.Storage.Password = o.StoragePassword
	}

	if o.AdminTimeout != "" {
		d, err := time.ParseDuration(o.AdminTimeout)
		if err != nil {
			return fmt.Errorf("invalid admin timeout: %s", o.AdminTimeout)
		}
		cfg.Admin.Timeout = d
	}

	if o.StorageTimeout != "" {
		d, err := time.ParseDuration(o.StorageTimeout)
		if err != nil {
			return fmt.Errorf("invalid storage timeout: %s", o.StorageTimeout)
		}
		cfg.Storage.Timeout = d
	}
	if o.Timezone != "" {
		cfg.Timezone = o.Timezone
	}

	return nil
}
