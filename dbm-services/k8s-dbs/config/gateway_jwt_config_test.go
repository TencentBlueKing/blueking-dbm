package config_test

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/rsa"
	"crypto/x509"
	"encoding/base64"
	"encoding/pem"
	"log/slog"
	"os"
	"strings"
	"testing"

	"k8s-dbs/config"
	"k8s-dbs/logger"

	"github.com/stretchr/testify/require"
)

func requireJWTErrorSource(t *testing.T, err error, function string) {
	t.Helper()
	source := logger.ErrorSource(err)
	require.Equal(t, "error_source", source.Key)
	fields := make(map[string]slog.Value)
	for _, field := range source.Value.Group() {
		fields[field.Key] = field.Value
	}
	require.Equal(t, "k8s-dbs/config."+function, fields["function"].String())
	require.True(t, strings.HasSuffix(fields["file"].String(), "/config/gateway_jwt_config.go"))
	require.Positive(t, fields["line"].Int64())
}

func TestGatewayJWTConfig(t *testing.T) {
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	require.NoError(t, err)
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	require.NoError(t, err)
	publicPEM := pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})
	encoded := base64.StdEncoding.EncodeToString(publicPEM)
	t.Setenv("K8S_DBS_APIGW_JWT_PUB_KEY_B64", encoded)
	cfg, err := config.LoadGatewayJWTConfig()
	require.NoError(t, err)
	parsed, err := cfg.ParsePublicKey()
	require.NoError(t, err)
	require.True(t, key.PublicKey.Equal(parsed))

	t.Run("missing environment", func(t *testing.T) {
		t.Setenv("K8S_DBS_APIGW_JWT_PUB_KEY_B64", "")
		require.NoError(t, os.Unsetenv("K8S_DBS_APIGW_JWT_PUB_KEY_B64"))
		_, err := config.LoadGatewayJWTConfig()
		require.EqualError(t, err, "K8S_DBS_APIGW_JWT_PUB_KEY_B64 is required")
		requireJWTErrorSource(t, err, "LoadGatewayJWTConfig")
	})

	ec, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	require.NoError(t, err)
	ecDER, err := x509.MarshalPKIXPublicKey(&ec.PublicKey)
	require.NoError(t, err)
	weak, err := rsa.GenerateKey(rand.Reader, 1024)
	require.NoError(t, err)
	encodeKey := func(blockType string, der []byte) string {
		return base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: blockType, Bytes: der}))
	}
	cases := map[string]struct{ value, message string }{
		"empty":          {"", "gateway JWT public key is required"},
		"whitespace":     {" \n", "gateway JWT public key is required"},
		"invalid base64": {"not-base64!", "gateway JWT public key must be standard Base64"},
		"not PEM":        {base64.StdEncoding.EncodeToString([]byte("not a key")), "gateway JWT public key must be PEM"},
		"invalid DER":    {encodeKey("PUBLIC KEY", []byte("invalid")), "invalid gateway JWT public key"},
		"invalid PKCS1":  {encodeKey("RSA PUBLIC KEY", []byte("invalid")), "invalid gateway JWT RSA public key"},
		"multiple keys":  {base64.StdEncoding.EncodeToString(append(append([]byte{}, publicPEM...), publicPEM...)), "gateway JWT public key must contain exactly one PEM block"},
		"non RSA":        {encodeKey("PUBLIC KEY", ecDER), "gateway JWT public key must be RSA with at least 2048 bits"},
		"private key":    {encodeKey("RSA PRIVATE KEY", x509.MarshalPKCS1PrivateKey(key)), "gateway JWT public key must be an RSA public key"},
		"weak RSA":       {encodeKey("RSA PUBLIC KEY", x509.MarshalPKCS1PublicKey(&weak.PublicKey)), "gateway JWT public key must be RSA with at least 2048 bits"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := (config.GatewayJWTConfig{PublicKeyB64: tc.value}).ParsePublicKey()
			require.EqualError(t, err, tc.message)
			requireJWTErrorSource(t, err, "GatewayJWTConfig.ParsePublicKey")
		})
	}
	pkcs1 := encodeKey("RSA PUBLIC KEY", x509.MarshalPKCS1PublicKey(&key.PublicKey))
	parsed, err = (config.GatewayJWTConfig{PublicKeyB64: pkcs1}).ParsePublicKey()
	require.NoError(t, err)
	require.True(t, key.PublicKey.Equal(parsed))
}
