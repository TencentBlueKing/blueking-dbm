package config

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/rsa"
	"crypto/x509"
	"encoding/base64"
	"encoding/pem"
	"os"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestGatewayJWTConfig(t *testing.T) {
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	require.NoError(t, err)
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	require.NoError(t, err)
	publicPEM := pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})
	encoded := base64.StdEncoding.EncodeToString(publicPEM)
	t.Setenv("K8S_DBS_APIGW_JWT_PUB_KEY_B64", encoded)
	cfg, err := LoadGatewayJWTConfig()
	require.NoError(t, err)
	parsed, err := cfg.ParsePublicKey()
	require.NoError(t, err)
	require.True(t, key.PublicKey.Equal(parsed))

	t.Run("missing environment", func(t *testing.T) {
		t.Setenv("K8S_DBS_APIGW_JWT_PUB_KEY_B64", "")
		require.NoError(t, os.Unsetenv("K8S_DBS_APIGW_JWT_PUB_KEY_B64"))
		_, err := LoadGatewayJWTConfig()
		require.Error(t, err)
	})

	ec, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	require.NoError(t, err)
	ecDER, err := x509.MarshalPKIXPublicKey(&ec.PublicKey)
	require.NoError(t, err)
	weak, err := rsa.GenerateKey(rand.Reader, 1024)
	require.NoError(t, err)
	cases := map[string]string{
		"empty": "", "whitespace": " \n", "invalid base64": "not-base64!",
		"not PEM":       base64.StdEncoding.EncodeToString([]byte("not a key")),
		"invalid DER":   base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: []byte("invalid")})),
		"multiple keys": base64.StdEncoding.EncodeToString(append(append([]byte{}, publicPEM...), publicPEM...)),
		"non RSA":       base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: ecDER})),
		"private key":   base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "RSA PRIVATE KEY", Bytes: x509.MarshalPKCS1PrivateKey(key)})),
		"weak RSA":      base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "RSA PUBLIC KEY", Bytes: x509.MarshalPKCS1PublicKey(&weak.PublicKey)})),
	}
	for name, value := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := (GatewayJWTConfig{PublicKeyB64: value}).ParsePublicKey()
			require.Error(t, err)
			if value != "" && len(value) > 10 {
				require.NotContains(t, err.Error(), value)
			}
		})
	}
	pkcs1 := base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "RSA PUBLIC KEY", Bytes: x509.MarshalPKCS1PublicKey(&key.PublicKey)}))
	parsed, err = (GatewayJWTConfig{PublicKeyB64: pkcs1}).ParsePublicKey()
	require.NoError(t, err)
	require.True(t, key.PublicKey.Equal(parsed))
}
