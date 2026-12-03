package myredis

import (
	"context"
	"crypto/md5"
	"encoding/json"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"dbm-services/redis/db-tools/dbactuator/mylog"
	"dbm-services/redis/db-tools/dbactuator/pkg/util"
	"dbm-services/redis/db-tools/dbmon/pkg/consts"
)

// TwemproxyBackendItem twemproxy backend 项
type TwemproxyBackendItem struct {
	Addr     string `json:"addr"`
	App      string `json:"app"`
	SegStart int    `json:"segStart"`
	SegEnd   int    `json:"segEnd"`
	Weight   int    `json:"weight"`
}

// String 用于打印
func (backend *TwemproxyBackendItem) String() string {
	return fmt.Sprintf("%s %s %d-%d %d",
		backend.Addr, backend.App, backend.SegStart, backend.SegEnd, backend.Weight)
}

// StringWithoutApp 不带app信息
func (backend *TwemproxyBackendItem) StringWithoutApp() string {
	return fmt.Sprintf("%s %d-%d %d",
		backend.Addr, backend.SegStart, backend.SegEnd, backend.Weight)
}

// StringWithoutWeight 不带weight信息
func (backend *TwemproxyBackendItem) StringWithoutWeight() string {
	return fmt.Sprintf("%s %s %d-%d",
		backend.Addr, backend.App, backend.SegStart, backend.SegEnd)
}

// DecodeTwemproxyBackends 解析twmproxy backends,如:
// a.a.a.a:30006 myapp 0-2624 1
// a.a.a.a:30007 myapp 2625-5249 1
// b.b.b.b:30010 myapp 5250-7874 1
// c.c.c.c:30000 myapp 7875-10499 1
func DecodeTwemproxyBackends(backendsStr string) (
	backendList []TwemproxyBackendItem,
	backendAddrMap map[string]TwemproxyBackendItem,
	err error,
) {
	backendAddrMap = make(map[string]TwemproxyBackendItem)
	backendsStr = strings.TrimSpace(backendsStr)
	lines := strings.Split(backendsStr, "\n")
	for _, line01 := range lines {
		line01 = strings.TrimSpace(line01)
		list01 := strings.Fields(line01)
		if len(list01) != 4 {
			err = fmt.Errorf("twemproxy backend:%s format not correct", line01)
			mylog.Logger.Error(err.Error())
			return
		}
		backendItem := TwemproxyBackendItem{}
		backendItem.Addr = list01[0]
		backendItem.App = list01[1]
		segs := strings.Split(list01[2], "-")
		backendItem.SegStart, err = strconv.Atoi(segs[0])
		if err != nil {
			err = fmt.Errorf("twemproxy backend:%s not corret,segStart strconv.Atoi fail,err:%s", line01, err)
			mylog.Logger.Error(err.Error())
			return
		}
		backendItem.SegEnd, err = strconv.Atoi(segs[1])
		if err != nil {
			err = fmt.Errorf("twemproxy backend:%s not corret,segEnd strconv.Atoi fail,err:%s", line01, err)
			mylog.Logger.Error(err.Error())
			return
		}
		backendItem.Weight, _ = strconv.Atoi(list01[3])
		backendList = append(backendList, backendItem)
		backendAddrMap[backendItem.Addr] = backendItem
	}
	return
}

// GetTwemproxyBackendsRaw 获取twemproxy backends原始内容
func GetTwemproxyBackendsRaw(ip string, port int) (ret string, err error) {
	addr := fmt.Sprintf("%s:%d", ip, port+1000)
	cmd := "get nosqlproxy servers"
	ret, err = util.NetCatTcpClient(addr, cmd)
	if err != nil {
		err = fmt.Errorf("NetCatTcpClient fail,err:%v,addr:%s,command:%s", err, addr, cmd)
		mylog.Logger.Error(err.Error())
		return "", err
	}
	return
}

// GetTwemproxyBackendsDecoded 获取twemproxy backends解析后的内容
func GetTwemproxyBackendsDecoded(ip string, port int) (
	backendList []TwemproxyBackendItem,
	backendAddrMap map[string]TwemproxyBackendItem,
	err error,
) {
	backendsRaw, err := GetTwemproxyBackendsRaw(ip, port)
	if err != nil {
		return nil, nil, err
	}
	return DecodeTwemproxyBackends(backendsRaw)
}

// PredixyInfoServer predixy执行info server结果
type PredixyInfoServer struct {
	Server        string `json:"Server"`
	Slots         string `json:"Slots,omitempty"`
	Role          string `json:"Role"`
	Group         string `json:"Group"`
	DC            string `json:"DC"`
	CurrentIsFail int    `json:"CurrentIsFail"`
	Connections   int    `json:"Connections"`
	Connect       int    `json:"Connect"`
	Requests      uint64 `json:"Requests"`
	Responses     uint64 `json:"Responses"`
	SendBytes     uint64 `json:"SendBytes"`
	RecvBytes     uint64 `json:"RecvBytes"`
}

// ParsePredixyInfoServers 解析 predixy 'info servers' 原始输出.
// 大小写不敏感解析 Slots/Slot 字段, 并兼容末尾无空行的输出.
func ParsePredixyInfoServers(raw string) []*PredixyInfoServer {
	rets := make([]*PredixyInfoServer, 0)
	item := &PredixyInfoServer{}
	flush := func() {
		if item.Server == "" {
			return
		}
		rets = append(rets, item)
		item = &PredixyInfoServer{}
	}
	for _, infoItem := range strings.Split(raw, "\n") {
		infoItem = strings.TrimSpace(infoItem)
		if len(infoItem) == 0 {
			flush()
			continue
		}
		if strings.HasPrefix(infoItem, "#") {
			continue
		}
		list01 := strings.SplitN(infoItem, ":", 2)
		if len(list01) < 2 {
			continue
		}
		key := strings.ToLower(strings.TrimSpace(list01[0]))
		val := strings.TrimSpace(list01[1])
		switch key {
		case "server":
			item.Server = val
		case "slots", "slot":
			item.Slots = val
		case "role":
			item.Role = val
		case "group":
			item.Group = val
		case "dc":
			item.DC = val
		case "currentisfail":
			item.CurrentIsFail, _ = strconv.Atoi(val)
		case "connections":
			item.Connections, _ = strconv.Atoi(val)
		case "connect":
			item.Connect, _ = strconv.Atoi(val)
		case "requests":
			item.Requests, _ = strconv.ParseUint(val, 10, 64)
		case "responses":
			item.Responses, _ = strconv.ParseUint(val, 10, 64)
		case "sendbytes":
			item.SendBytes, _ = strconv.ParseUint(val, 10, 64)
		case "recvbytes":
			item.RecvBytes, _ = strconv.ParseUint(val, 10, 64)
		}
	}
	flush()
	return rets
}

// PredixyServersMD5 计算 predixy 内存后端列表(slots|server)的稳定 MD5 摘要,
// 与 dbha-v2 的 PredixyServerList.MD5String 口径保持一致, 不受顺序和 CurrentIsFail 影响.
func PredixyServersMD5(servers []*PredixyInfoServer) string {
	pairs := make([]string, 0, len(servers))
	for _, item := range servers {
		if item == nil {
			continue
		}
		pairs = append(pairs, fmt.Sprintf("%s|%s", item.Slots, item.Server))
	}
	sort.Slice(pairs, func(i, j int) bool {
		return pairs[i] > pairs[j]
	})
	out, _ := json.Marshal(pairs)
	return fmt.Sprintf("%x", md5.Sum(out))
}

// GetPredixyInfoServersRaw 获取predixy info server原始内容 s
func GetPredixyInfoServersRaw(ip string, port int, password string) (svrsinfo string, err error) {
	predixyAddr := fmt.Sprintf("%s:%d", ip, port)
	cli01, err := NewRedisClient(predixyAddr, password, 0,
		consts.TendisTypeRedisInstance, 5*time.Second)
	if err != nil {
		return
	}
	defer cli01.Close()

	svrsinfo, err = cli01.InstanceClient.Info(context.TODO(), "servers").Result()
	if err != nil {
		err = fmt.Errorf("PredixyInfoServers execute cmd:'info servers' fail,err:%v", err)
		mylog.Logger.Error(err.Error())
		return
	}
	return
}

// GetPredixyInfoServersDecoded 获取predixy info server结果(已解析)
func GetPredixyInfoServersDecoded(ip string, port int, password string) (rets []*PredixyInfoServer, err error) {
	svrsinfo, err := GetPredixyInfoServersRaw(ip, port, password)
	if err != nil {
		return
	}
	return ParsePredixyInfoServers(svrsinfo), nil
}

// GetTwemproxyRunTimeVersion 获取twemproxy运行时版本
func GetTwemproxyRunTimeVersion(ip string, port int) (version string, err error) {
	addr := fmt.Sprintf("%s:%d", ip, port+1000)
	cmd := "stats"
	retData, err := util.NetCatTcpClient(addr, cmd)
	if err != nil {
		err = fmt.Errorf("NetCatTcpClient fail,err:%v,addr:%s,command:%s", err, addr, cmd)
		mylog.Logger.Error(err.Error())
		return "", err
	}
	map01 := make(map[string]interface{})
	err = json.Unmarshal([]byte(retData), &map01)
	if err != nil {
		err = fmt.Errorf("json.Unmarshal fail,err:%v,retData:%s", err, retData)
		mylog.Logger.Error(err.Error())
		return "", err
	}
	version, _ = map01["version"].(string)
	return
}

// GetPredixyRunTimeVersion 获取predixy运行时版本
func GetPredixyRunTimeVersion(ip string, port int, password string) (version string, err error) {
	predixyAddr := fmt.Sprintf("%s:%d", ip, port)
	cli01, err := NewRedisClient(predixyAddr, password, 0,
		consts.TendisTypeRedisInstance, 5*time.Second)
	if err != nil {
		return
	}
	defer cli01.Close()

	// 执行info Proxy并解析结果
	infoRet, err := cli01.Info("Proxy")
	if err != nil {
		return
	}
	return infoRet["Version"], nil
}
