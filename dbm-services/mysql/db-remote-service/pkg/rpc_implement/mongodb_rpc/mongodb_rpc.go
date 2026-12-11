package mongodb_rpc

import (
	"dbm-services/mysql/db-remote-service/pkg/mylogger"
	"dbm-services/mysql/db-remote-service/pkg/rpc_implement/mongodb_rpc/session"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/pkg/errors"
)

var (
	logger   *slog.Logger
	pool     *session.Pool // Not instantiated
	poolOnce sync.Once
)

func getPool() (*slog.Logger, *session.Pool) {
	// Create a new pool if it does not exist
	poolOnce.Do(func() {
		mylogger.InitMongoLoggerOnce()
		logger = mylogger.GetMongoLogger()
		pool = session.NewPool(logger.With("service", "mongo_rpc"))
		go pool.CheckTimeout(3600)
	})
	return logger, pool
}

// QueryParams redis请求参数
type QueryParams struct {
	ClusterId      int      `json:"cluster_id"`        // 集群id
	ClusterType    string   `json:"cluster_type"`      // 集群类型
	ClusterDomain  string   `json:"cluster_domain"`    // 集群名称
	Addresses      []string `json:"addresses"`         // ip:port列表
	SetName        string   `json:"set_name"`          // 如果是集群，指定为空
	OaUser         string   `json:"oa_user"`           // OA用户名
	AdminUsername  string   `json:"admin_username"`    // 管理员用户名
	AdminPassword  string   `json:"admin_password"`    // 管理员密码
	UserName       string   `json:"username"`          // 用户名
	Password       string   `json:"password"`          // 密码  MongodbRepo().getPassword()
	Token          string   `json:"session"`           // session token, 一个随机字符串
	Command        string   `json:"command"`           // 命令. 例如: "db.stats()". 必须是一个完整的命令
	Timeout        int      `json:"timeout"`           // 超时时间，单位秒，预留参数，现在默认1分钟
	Version        string   `json:"version"`           // 版本号，如果 4.4 以上，会使用新的mongoshell
	ReadPreference string   `json:"read_preference"`   // 优先连接的host，primary,secondary,nearest
	OneOff         int      `json:"one_off,omitempty"` // 是否只执行一次，如果为1，则不使用session
}

// StringWithoutPasswd 打印参数，不打印密码
func (param *QueryParams) StringWithoutPasswd() string {
	return fmt.Sprintf("{domain:%s,Addresses:%+v,token:%s,command:%s,user:%s password:len-%d}",
		param.ClusterDomain, param.Addresses, param.Token, param.Command, param.UserName, len(param.Password))
}

// GetUniqSessionToken 打印参数，不打印密码
func (param *QueryParams) GetUniqSessionToken() string {
	return fmt.Sprintf("%s_%s_%s", param.ClusterDomain, param.OaUser, param.Token)
}

// MongoRPCEmbed redis 实现
type MongoRPCEmbed struct {
}

// NewMongoRPCEmbed new mongo rpc embed instance
func NewMongoRPCEmbed() *MongoRPCEmbed {
	return &MongoRPCEmbed{}
}

func parseQueryParams(c *gin.Context) (*QueryParams, error) {
	param := &QueryParams{}
	if err := c.BindJSON(param); err != nil {
		return nil, fmt.Errorf("bad param, bind json failed")
	}
	if len(param.Addresses) == 0 {
		return nil, fmt.Errorf("bad param, empty Addresses")
	}
	if len(param.Addresses[0]) == 0 {
		return nil, fmt.Errorf("bad param, empty Addresses")
	}
	if len(param.Token) == 0 {
		return nil, fmt.Errorf("bad param, empty token")
	}
	if len(param.UserName) == 0 {
		return nil, fmt.Errorf("bad param, empty UserName")
	}
	if len(param.Password) == 0 {
		return nil, fmt.Errorf("bad param, empty Password")
	}
	if len(param.AdminUsername) == 0 {
		return nil, fmt.Errorf("bad param, empty AdminUsername")
	}
	if len(param.AdminPassword) == 0 {
		return nil, fmt.Errorf("bad param, empty AdminPassword")
	}
	if param.OneOff != 1 && param.OneOff != 0 {
		return nil, fmt.Errorf("bad param, invalid OneOff")
	}
	return param, nil
}

const maxRespSize = 32 * 1024 * 1024 // 32M
const maxTimeout = 115               // 115s

// DoCommand do command for mongo
func (r *MongoRPCEmbed) DoCommand(c *gin.Context) {
	// Get the session pool && logger
	_, myPool := getPool()
	requestId := c.GetHeader("X-Request-ID")
	logger.Info("NewRequest",
		slog.String("ClientIP", c.ClientIP()),
		slog.String("UserAgent", c.Request.UserAgent()),
		slog.String("RequestURI", c.Request.RequestURI),
		slog.String("requestId", requestId))

	param, err := parseQueryParams(c)
	if err != nil {
		NewRespHandle(c, nil, logger).SendError(err.Error(), 0)
		return
	}

	session := myPool.Add(param.GetUniqSessionToken())

	// Create a new response handler. with the request context and parameters
	resp := NewRespHandle(c, param, logger)

	// 同一个session只能同时运行一个命令，否则会出现输出混乱
	if !session.RunningLock.TryLock() {
		resp.SendError(fmt.Sprintf("session %s is busy", param.Token), session.RequestCount())
		return
	}
	// 刷新最后运行时间。 用于超时检查
	session.LastRunTime = time.Now()
	defer session.RunningLock.Unlock()

	if !session.IsStopped() && len(param.Command) == 0 {
		resp.SendError("bad param, empty command", session.RequestCount())
		return
	}

	// Start the session if it is not running
	err = session.Run(NewMongoShellFromParm(param))
	if err != nil {
		resp.SendError(err.Error(), session.RequestCount())
		return
	}
	var v []byte

	// Send the command to the session
	_, err = session.SendMsg([]byte(param.Command))
	logger.Info("SendMsg",
		slog.String("msg", param.Command),
		slog.String("token", param.Token),
		slog.String("requestId", requestId),
		slog.Bool("success", err == nil))

	// Check if the command was sent successfully
	if err != nil {
		if !errors.Is(err, CheckInputError) || param.OneOff == 1 {
			session.Stop()
		}
		resp.SendError(err.Error(), session.RequestCount())
		return
	}
	timeout := getTimeout(param.Timeout, maxTimeout)
	v, err = session.ReceiveMsg(timeout)
	logger.Info("ReceiveMsg", slog.String("resp", shortMsg(string(v), 512)),
		slog.Any("err", err), slog.String("requestId", requestId))

	if err != nil {
		session.Stop()
		if len(v) > 0 {
			resp.SendError(fmt.Sprintf("%s\n%s", string(v), err.Error()), session.RequestCount())
		} else {
			resp.SendError(err.Error(), session.RequestCount())
		}
		return
	} else {
		resp.SendResp(string(v), 0, "", session.RequestCount())
		if param.OneOff == 1 {
			session.Stop()
		}
	}

}

// getTimeout 获取超时时间
// 如果timeout为0，则返回maxTimeout
// 如果timeout大于maxTimeout，则返回maxTimeout
// 如果timeout小于0，则返回maxTimeout
func getTimeout(timeout int, maxTimeout int) int64 {
	if timeout == 0 {
		return int64(maxTimeout)
	}
	if timeout > maxTimeout {
		return int64(maxTimeout)
	}
	if timeout < 0 {
		return int64(maxTimeout)
	}
	return int64(timeout)
}
