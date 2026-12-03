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

// Package config loads the dbha-cli configuration from file, environment and flags.
package config

import (
	"errors"
	"fmt"
	"os"
	"time"

	"gopkg.in/yaml.v3"
)

const (
	// DefaultConfigFile is the default configuration file path.
	DefaultConfigFile = "./etc/dbhacli.yaml"

	// DefaultAdminTimeout is the default Admin HTTP timeout.
	DefaultAdminTimeout = 30 * time.Second
	// DefaultStorageTimeout is the default storage connect and query timeout.
	DefaultStorageTimeout = 10 * time.Second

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

	privateFileMode os.FileMode = 0o077
)

// AdminConfig is the Admin Web HTTP API configuration.
type AdminConfig struct {
	Endpoint string        `yaml:"endpoint"`
	Timeout  time.Duration `yaml:"timeout"`
}

// StorageConfig is the HA storage MySQL configuration.
type StorageConfig struct {
	Endpoint string        `yaml:"endpoint"`
	User     string        `yaml:"user"`
	Password string        `yaml:"password"`
	Timeout  time.Duration `yaml:"timeout"`
}

// Overrides holds command line values; empty fields leave the loaded value untouched.
type Overrides struct {
	AdminEndpoint   string
	AdminTimeout    string
	StorageEndpoint string
	StorageUser     string
	StoragePassword string
	StorageTimeout  string
}

// Config is the dbha-cli configuration.
type Config struct {
	Admin   AdminConfig   `yaml:"admin"`
	Storage StorageConfig `yaml:"storage"`
}

// Load reads path when it exists, then applies environment variables and overrides.
// Warnings are non-fatal findings such as a group or world readable config file.
func Load(path string, overrides Overrides) (cfg *Config, warnings []string, err error) {
	cfg = &Config{}

	if path != "" {
		info, statErr := os.Stat(path)
		if statErr == nil {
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
		} else if !errors.Is(statErr, os.ErrNotExist) {
			return nil, nil, fmt.Errorf("stat config file failed, errmsg: %s", statErr)
		}
	}

	if err := applyEnv(cfg); err != nil {
		return nil, nil, err
	}

	if err := apply(cfg, overrides); err != nil {
		return nil, nil, err
	}

	if cfg.Admin.Timeout <= 0 {
		cfg.Admin.Timeout = DefaultAdminTimeout
	}

	if cfg.Storage.Timeout <= 0 {
		cfg.Storage.Timeout = DefaultStorageTimeout
	}

	return cfg, warnings, nil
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

	return nil
}
