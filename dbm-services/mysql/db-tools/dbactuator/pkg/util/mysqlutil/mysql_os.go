package mysqlutil

import (
	"fmt"
	"math/rand"
	"net"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/osutil"

	"github.com/pkg/errors"
	"github.com/shirou/gopsutil/v3/mem"
)

// GetInstMemByIP 返回的内存单位是 MB
func GetInstMemByIP(instCount uint64) (uint64, error) {
	vMem, err := mem.VirtualMemory()
	if err != nil {
		return 0, err
	}
	kilo := uint64(1024)
	totalMemInMi := vMem.Total / kilo / kilo

	var availMem int64
	switch {
	case totalMemInMi <= 2*kilo:
		if int64(float64(totalMemInMi)*0.3) < 256 {
			availMem = int64(float64(totalMemInMi) * 0.3)
		} else {
			availMem = 256
		}
	case totalMemInMi <= 4*kilo:
		if int64(float64(totalMemInMi)*0.5) < (1024 + 512) {
			availMem = int64(float64(totalMemInMi) * 0.5)
		} else {
			availMem = 1024 + 512
		}
	case totalMemInMi <= 18*kilo:
		availMem = int64(float64(totalMemInMi-1*kilo) * 0.6)
	default:
		availMem = int64(float64(totalMemInMi) * 0.7)
	}
	mysqlTotalMem := float64(availMem) * ratio(instCount)
	return uint64(mysqlTotalMem) / instCount, nil
}

func ratio(instNum uint64) float64 {
	switch {
	case instNum <= 8:
		return 1
	case instNum <= 16:
		return 0.8
	case instNum <= 32:
		return 0.7
	default:
		return 1
	}
}

// IsSudo TODO
func IsSudo() bool {
	result, err := osutil.ExecShellCommand(false, "/usr/bin/id |grep 30019")
	if err != nil {
		logger.Warn("/usr/bin/id |grep 30019 error: %s", err.Error())
		return false
	}
	if strings.Contains(string(result), "30019") {
		return true
	}
	return false
}

// getMajorVerNum TODO
// GetIntMajorVersion
// 获取主版本 int 类型
// 用于版本比较
func getMajorVerNum(versionNu uint64) uint64 {
	return versionNu / 1000000
}

// VersionCompare TODO
// InsVersionCompare
// 切换主从版本比较
// 现在的版本前置检查条件：不论是mysql 还是 tmysql ，大版本一样都可以进行主从切换
// (mysql:5.5 5.6 5.7  tmysql: 2.2 )
func VersionCompare(masterVer, slaveVer string) (err error) {
	if strings.TrimSpace(masterVer) == "" || strings.TrimSpace(slaveVer) == "" {
		return errors.New("Compare Version Is Empty String!!!")
	}
	masterMajVer := getMajorVerNum(cmutil.MySQLVersionParse(masterVer))
	slaveMajVer := getMajorVerNum(cmutil.MySQLVersionParse(slaveVer))
	if masterMajVer > slaveMajVer {
		err = fmt.Errorf("master version(%s) must less than or equal to slave version(%s)", masterVer, slaveVer)
		return err
	}
	return nil
}

// GetMajorVersion 获取mysql的大版本号 From MySQL Version Parse 返回的大版本号码
//
//	@receiver versionNu
//	@return MajorVersion
func GetMajorVersion(versionNu uint64) (majorVersion string) {
	first := versionNu / 1000000
	second := (versionNu % 1000000) / 1000
	return fmt.Sprintf("%d.%d", first, second)
}

const (
	// serverIDPortBits 分给端口的位数。1024 个连续端口在同一台机器上互不相同。
	serverIDPortBits = 10
	serverIDPortSpan = 1 << serverIDPortBits
	// serverIDIPMask 剩余 22 位留给 IPv4 摘要。
	serverIDIPMask = (1 << (32 - serverIDPortBits)) - 1
	// mysqlServerIDMax MySQL server_id 是无符号 32 位。
	mysqlServerIDMax uint64 = 1<<32 - 1
)

// CheckMysqlServerIDCapacity 单机实例数超过 server_id 能区分的端口槽时返回错误。
func CheckMysqlServerIDCapacity(instanceCount int) error {
	if instanceCount > serverIDPortSpan {
		return fmt.Errorf("单机部署实例数不能超过%d，当前为%d", serverIDPortSpan, instanceCount)
	}
	return nil
}

// CheckMysqlServerIDPorts 校验单机端口列表是否超出容量或存在 port%1024 同槽冲突。
// 返回 nil 表示所有端口均在 [0, 65535] 内、数量不超过 1024 且不会生成相同的端口槽。
func CheckMysqlServerIDPorts(ports []int) error {
	if err := CheckMysqlServerIDCapacity(len(ports)); err != nil {
		return err
	}
	seen := make(map[int]int, len(ports))
	for _, port := range ports {
		if port < 0 || port > 65535 {
			return fmt.Errorf("invalid port: %d", port)
		}
		slot := port % serverIDPortSpan
		if prev, ok := seen[slot]; ok {
			return fmt.Errorf("端口%d与%d的server_id端口槽冲突(slot=%d)", port, prev, slot)
		}
		seen[slot] = port
	}
	return nil
}

// mixIPv4ServerID 把 IPv4 四段混成 22 位摘要。同一地址每次结果相同。
func mixIPv4ServerID(ip net.IP) uint32 {
	x := uint32(ip[0])<<24 | uint32(ip[1])<<16 | uint32(ip[2])<<8 | uint32(ip[3])
	x ^= x >> 16
	x *= 0x7feb352d
	x ^= x >> 15
	x *= 0x846ca68b
	x ^= x >> 16
	return x & serverIDIPMask
}

// GenMysqlServerId 生成 my.cnf 里面的 server_id。
// 高 22 位是 IPv4 摘要，低 10 位是 port%1024。结果落在 1 到 4294967295。
func GenMysqlServerId(ip string, port int) (uint64, error) {
	parsed := net.ParseIP(ip)
	if parsed == nil || parsed.To4() == nil {
		return 0, fmt.Errorf("invalid ipv4: %s", ip)
	}
	if port < 0 || port > 65535 {
		return 0, fmt.Errorf("invalid port: %d", port)
	}
	ipPart := mixIPv4ServerID(parsed.To4())
	portPart := uint32(port % serverIDPortSpan)
	serverID := (uint64(ipPart) << serverIDPortBits) | uint64(portPart)
	if serverID == 0 {
		serverID = serverIDPortSpan
	}
	if serverID > mysqlServerIDMax {
		return 0, fmt.Errorf("server_id %d exceeds uint32", serverID)
	}
	logger.Info("serverID:%d ip:%s port:%d", serverID, ip, port)
	return serverID, nil
}

// GenMysqlServerIdByRandom 根据随机数+时间戳，生产 server_id
// 比如毫秒时间戳 1727423 789001
// 生产3位数的随机数 + 时间戳后6位
// mysql的server-id是4字节整数，范围从0-4294967295
func GenMysqlServerIdByRandom() uint64 {
	rand.Seed(time.Now().UnixNano())
	//partOne := rand.Intn(900) + 100
	partOne := rand.Intn(3000) + 1000

	ts := time.Now().UnixMilli()
	partTwo := ts % 1000000
	//s := strconv.FormatInt(ts, 10)
	//partTwo := s[len(s)-6:]

	serverId := fmt.Sprintf("%d%d", partOne, partTwo)
	logger.Info("serverID:%s", serverId)

	id, _ := strconv.ParseUint(serverId, 10, 64)
	return id
}
