package middleware

import (
	"bytes"
	"crypto/rsa"
	"encoding/json"
	"errors"
	"math"
	"net/http"
	"strings"
	"time"

	"k8s-dbs/common/api"
	"k8s-dbs/config"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"
)

const (
	gatewayJWTHeader   = "X-Bkapi-JWT"
	gatewayIdentityKey = "k8s-dbs.gateway.identity"
	maxGatewayJWTSize  = 16 * 1024
	gatewayJWTLeeway   = 60 * time.Second
)

var errGatewayClaims = errors.New("invalid gateway identity claims")

// GatewayIdentity 仅包含验签后已认证的应用标识，不包含用户声明或令牌。
type GatewayIdentity struct {
	AppCode string
}

// GetGatewayIdentity 获取已通过网关应用认证的身份。
func GetGatewayIdentity(c *gin.Context) (GatewayIdentity, bool) {
	value, exists := c.Get(gatewayIdentityKey)
	identity, ok := value.(GatewayIdentity)
	return identity, exists && ok && strings.TrimSpace(identity.AppCode) != ""
}

type gatewayClaims struct {
	jwt.MapClaims
}

func (c *gatewayClaims) UnmarshalJSON(data []byte) error {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	return decoder.Decode(&c.MapClaims)
}

// Validate 补充标准校验器的必填、类型和网关认证状态检查。
func (c gatewayClaims) Validate() error {
	for _, name := range []string{"exp", "nbf", "iat"} {
		value, exists := c.MapClaims[name]
		if !exists && name != "exp" {
			continue
		}
		number, ok := value.(json.Number)
		if !ok {
			return errGatewayClaims
		}
		seconds, err := number.Float64()
		if err != nil || math.IsInf(seconds, 0) || math.IsNaN(seconds) || seconds < 0 || seconds >= math.MaxInt64 {
			return errGatewayClaims
		}
	}
	if issuer, exists := c.MapClaims["iss"]; exists {
		if _, ok := issuer.(string); !ok {
			return errGatewayClaims
		}
	}
	if _, exists := c.MapClaims["aud"]; exists {
		return errGatewayClaims
	}
	_, err := c.identity()
	return err
}

func (c gatewayClaims) identity() (GatewayIdentity, error) {
	app, appOK := c.MapClaims["app"].(map[string]interface{})
	appCode, codeOK := app["app_code"].(string)
	appVerified, flagOK := app["verified"].(bool)
	if !appOK || !codeOK || !flagOK || !appVerified || strings.TrimSpace(appCode) == "" {
		return GatewayIdentity{}, errGatewayClaims
	}
	return GatewayIdentity{AppCode: appCode}, nil
}

// GatewayJWTVerifier 在启动时初始化，请求之间共享不可变公钥与解析器。
type GatewayJWTVerifier struct {
	publicKey *rsa.PublicKey
	parser    *jwt.Parser
}

// NewGatewayJWTVerifier 构造使用单公钥和固定 RS512 算法的网关验证器。
func NewGatewayJWTVerifier(cfg config.GatewayJWTConfig) (*GatewayJWTVerifier, error) {
	return newGatewayJWTVerifier(cfg, time.Now)
}

func newGatewayJWTVerifier(cfg config.GatewayJWTConfig, now func() time.Time) (*GatewayJWTVerifier, error) {
	key, err := cfg.ParsePublicKey()
	if err != nil {
		return nil, err
	}
	return &GatewayJWTVerifier{
		publicKey: key,
		parser: jwt.NewParser(jwt.WithValidMethods([]string{jwt.SigningMethodRS512.Alg()}),
			jwt.WithJSONNumber(), jwt.WithExpirationRequired(), jwt.WithLeeway(gatewayJWTLeeway),
			jwt.WithTimeFunc(now), jwt.WithStrictDecoding()),
	}, nil
}

// Middleware 在读取业务正文之前执行；失败时不进入下游处理。
func (v *GatewayJWTVerifier) Middleware() gin.HandlerFunc {
	return func(c *gin.Context) {
		if isGatewayPublicRequest(c) {
			c.Next()
			return
		}
		values := c.Request.Header.Values(gatewayJWTHeader)
		if v == nil || v.parser == nil || v.publicKey == nil || len(values) != 1 ||
			len(values[0]) == 0 || len(values[0]) > maxGatewayJWTSize || strings.TrimSpace(values[0]) != values[0] {
			api.AuthenticationRequiredResponse(c)
			return
		}
		claims := &gatewayClaims{MapClaims: make(jwt.MapClaims)}
		token, err := v.parser.ParseWithClaims(values[0], claims, func(token *jwt.Token) (interface{}, error) {
			if token.Method != jwt.SigningMethodRS512 {
				return nil, errGatewayClaims
			}
			return v.publicKey, nil
		})
		if err != nil || token == nil || !token.Valid {
			api.AuthenticationRequiredResponse(c)
			return
		}
		identity, err := claims.identity()
		if err != nil {
			api.AuthenticationRequiredResponse(c)
			return
		}
		c.Set(gatewayIdentityKey, identity)
		c.Next()
	}
}

func isGatewayPublicRequest(c *gin.Context) bool {
	if c.Request.Method != http.MethodGet || c.FullPath() != c.Request.URL.Path {
		return false
	}
	switch c.FullPath() {
	case "/v4/dbs/common/health", "/v4/dbs/metrics", "/metrics":
		return true
	default:
		return false
	}
}
