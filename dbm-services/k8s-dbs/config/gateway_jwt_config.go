package config

import (
	"crypto/rsa"
	"crypto/x509"
	"encoding/base64"
	"encoding/pem"
	"strings"

	"github.com/caarlos0/env/v6"
	"github.com/pkg/errors"
)

// GatewayJWTConfig 网关 JWT 验签配置，仅信任部署提供的单个公钥。
type GatewayJWTConfig struct {
	PublicKeyB64 string `env:"K8S_DBS_APIGW_JWT_PUB_KEY_B64,required"`
}

// LoadGatewayJWTConfig 从环境变量加载配置，不在错误中包含配置值。
func LoadGatewayJWTConfig() (GatewayJWTConfig, error) {
	var cfg GatewayJWTConfig
	if err := env.Parse(&cfg); err != nil {
		return cfg, errors.New("K8S_DBS_APIGW_JWT_PUB_KEY_B64 is required")
	}
	return cfg, nil
}

// ParsePublicKey 解析唯一的 RSA 公钥，在服务启动时调用。
func (c GatewayJWTConfig) ParsePublicKey() (*rsa.PublicKey, error) {
	encoded := strings.TrimSpace(c.PublicKeyB64)
	if encoded == "" {
		return nil, errors.New("gateway JWT public key is required")
	}
	data, err := base64.StdEncoding.Strict().DecodeString(encoded)
	if err != nil {
		return nil, errors.New("gateway JWT public key must be standard Base64")
	}
	data = []byte(strings.TrimSpace(string(data)))
	if !strings.HasPrefix(string(data), "-----BEGIN ") {
		return nil, errors.New("gateway JWT public key must be PEM")
	}
	block, rest := pem.Decode(data)
	if block == nil || len(strings.TrimSpace(string(rest))) != 0 || len(block.Headers) != 0 {
		return nil, errors.New("gateway JWT public key must contain exactly one PEM block")
	}
	var key *rsa.PublicKey
	switch block.Type {
	case "PUBLIC KEY":
		parsed, parseErr := x509.ParsePKIXPublicKey(block.Bytes)
		if parseErr != nil {
			return nil, errors.New("invalid gateway JWT public key")
		}
		key, _ = parsed.(*rsa.PublicKey)
	case "RSA PUBLIC KEY":
		key, err = x509.ParsePKCS1PublicKey(block.Bytes)
		if err != nil {
			return nil, errors.New("invalid gateway JWT RSA public key")
		}
	default:
		return nil, errors.New("gateway JWT public key must be an RSA public key")
	}
	if key == nil || key.N == nil || key.N.BitLen() < 2048 || key.E < 3 || key.E%2 == 0 {
		return nil, errors.New("gateway JWT public key must be RSA with at least 2048 bits")
	}
	return key, nil
}
