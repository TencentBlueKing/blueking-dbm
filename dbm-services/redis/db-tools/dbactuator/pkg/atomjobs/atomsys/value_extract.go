package atomsys

import (
	"encoding/json"
	"fmt"
	"io/ioutil"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/mycmd"
	"dbm-services/redis/db-tools/dbactuator/pkg/common"
	"dbm-services/redis/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/redis/db-tools/dbactuator/pkg/redisinfo"
	"dbm-services/redis/db-tools/dbactuator/pkg/util"

	"github.com/go-playground/validator/v10"
)

// ValueExtractIns 待 dump 的 slave 实例
type ValueExtractIns struct {
	Addr string `json:"addr" validate:"required"`
}

// ValueExtractParams value_extract 参数
type ValueExtractParams struct {
	RedisPassword string                      `json:"redis_password" validate:"required"`
	InsList       []ValueExtractIns           `json:"ins_list" validate:"required"`
	ClusterId     int64                       `json:"cluster_id" validate:"required"`
	Domain        string                      `json:"domain" validate:"required"`
	Path          string                      `json:"path" validate:"required"`
	WhiteRegex    string                      `json:"white_regex"`
	BlackRegex    string                      `json:"black_regex"`
	Keys          []string                    `json:"keys"`
	BkCloudId     int                         `json:"bk_cloud_id"`
	ExecIp        string                      `json:"exec_ip" validate:"required"`
	CheckInterval int                         `json:"check_interval"`
	FileServer    util.FileServerInfo         `json:"fileserver" validate:"required"`
	KeystatPkg    common.RedisKeystatMediaPkg `json:"keystat_pkg"`
}

// ValueExtract 从 slave dump RDB 并提取 Value
type ValueExtract struct {
	runtime *jobruntime.JobGenericRuntime
	params  *ValueExtractParams
}

// NewValueExtract new
func NewValueExtract() jobruntime.JobRunner {
	return &ValueExtract{}
}

func (job *ValueExtract) Init(m *jobruntime.JobGenericRuntime) error {
	job.runtime = m
	job.params = &ValueExtractParams{}
	if err := json.Unmarshal([]byte(job.runtime.PayloadDecoded), job.params); err != nil {
		job.runtime.Logger.Error("json.Unmarshal failed,err:%+v", err)
		return err
	}
	validate := validator.New()
	if err := validate.Struct(job.params); err != nil {
		job.runtime.Logger.Error("ValueExtract Init params validate failed,err:%v,params:%+v", err, job.params)
		return err
	}
	if job.params.CheckInterval <= 0 {
		job.params.CheckInterval = 10
	}
	return nil
}

func (job *ValueExtract) Name() string { return "value_extract" }
func (job *ValueExtract) Retry() uint  { return 2 }
func (job *ValueExtract) Rollback() error {
	return nil
}

func (job *ValueExtract) Run() (err error) {
	if err = job.params.KeystatPkg.UnTar(); err != nil {
		job.runtime.Logger.Error("unpack redis-keystat pkg failed, err:%s", err)
		return err
	}
	if err = common.CheckKeystatBins("rdb", "redis-cli"); err != nil {
		job.runtime.Logger.Error("check keystat bins failed, err:%s", err)
		return err
	}

	workDir := filepath.Join(common.KeystatBinDir(), job.runtime.UID, job.runtime.NodeID)
	if err = util.MkDirsIfNotExists([]string{workDir}); err != nil {
		return err
	}
	defer os.RemoveAll(workDir)

	seen := map[string]struct{}{}
	for _, ins := range job.params.InsList {
		keys, extractErr := job.extractOne(workDir, ins)
		if extractErr != nil {
			return extractErr
		}
		for _, key := range keys {
			seen[key] = struct{}{}
		}
	}
	return job.uploadKeyCount(workDir, len(seen))
}

func (job *ValueExtract) extractOne(workDir string, ins ValueExtractIns) ([]string, error) {
	if err := job.ensureSlave(ins.Addr); err != nil {
		return nil, err
	}
	if err := job.checkRedisLoad(ins.Addr); err != nil {
		return nil, err
	}

	ip, port, err := splitAddr(ins.Addr)
	if err != nil {
		return nil, err
	}
	rdbPath := filepath.Join(workDir, fmt.Sprintf("%s.%d.rdb", ip, port))
	outPath := filepath.Join(workDir, fmt.Sprintf("%s.%d.values.json", ip, port))

	cmd := mycmd.New(RedisCli, "-h", ip, "-p", strconv.Itoa(port), "-a", mycmd.Password(job.params.RedisPassword),
		"--rdb", rdbPath)
	result, err := cmd.Run(1 * time.Hour)
	if err != nil {
		job.runtime.Logger.Error("dump rdb failed, addr:%s, err:%s, out:%s, stderr:%s",
			ins.Addr, err, result.GetStdout(), result.GetStderr())
		return nil, err
	}

	regex, err := BuildRdbRegex(job.params.WhiteRegex, job.params.Keys)
	if err != nil {
		return nil, err
	}
	args := []string{"-c", "json", "-o", outPath, "-no-expired"}
	if regex != "" {
		args = append(args, "-regex", regex)
	}
	args = append(args, rdbPath)
	callArgs := make([]any, 0, len(args)+1)
	callArgs = append(callArgs, RdbTool)
	for _, arg := range args {
		callArgs = append(callArgs, arg)
	}
	rdbCmd := mycmd.New(callArgs...)
	rdbResult, err := rdbCmd.Run(1 * time.Hour)
	if err != nil {
		job.runtime.Logger.Error("rdb parse failed, err:%s, out:%s, stderr:%s",
			err, rdbResult.GetStdout(), rdbResult.GetStderr())
		return nil, err
	}

	raw, err := os.ReadFile(outPath)
	if err != nil {
		return nil, err
	}
	filtered, err := FilterValueJSON(raw, job.params.WhiteRegex, job.params.Keys, job.params.BlackRegex)
	if err != nil {
		return nil, err
	}
	if err = os.WriteFile(outPath, filtered, 0644); err != nil {
		return nil, err
	}
	keys, err := CollectValueJSONKeys(filtered)
	if err != nil {
		return nil, err
	}

	filename := filepath.Base(outPath)
	if err = job.uploadResultFile(outPath, filename); err != nil {
		return nil, err
	}
	return keys, nil
}

const keyCountFileName = "key_count.json"

func (job *ValueExtract) uploadKeyCount(workDir string, keyCount int) error {
	payload, err := json.Marshal(map[string]int{"key_count": keyCount})
	if err != nil {
		return err
	}
	localPath := filepath.Join(workDir, keyCountFileName)
	if err = os.WriteFile(localPath, payload, 0644); err != nil {
		return err
	}
	job.runtime.Logger.Info("value extract key_count=%d", keyCount)
	return job.uploadResultFile(localPath, keyCountFileName)
}

func (job *ValueExtract) uploadResultFile(localPath, filename string) error {
	targetURL := fmt.Sprintf("%s/generic/%s/%s%s/%s",
		job.params.FileServer.URL, job.params.FileServer.Project, job.params.FileServer.Bucket,
		job.params.Path, filename)
	resp, err := util.UploadFile(localPath, targetURL, job.params.FileServer.Username, job.params.FileServer.Password)
	if err != nil {
		return fmt.Errorf("upload %s to %s failed: %v", localPath, targetURL, err)
	}
	defer resp.Body.Close()
	body, _ := ioutil.ReadAll(resp.Body)
	job.runtime.Logger.Info("upload response %s", string(body))
	return nil
}

func (job *ValueExtract) ensureSlave(addr string) error {
	info, err := job.redisInfo(addr)
	if err != nil {
		return err
	}
	role := strings.ToLower(info.Replication.Role)
	if role != "slave" {
		return fmt.Errorf("instance %s role is %s, value extract only dumps slave", addr, info.Replication.Role)
	}
	return nil
}

func (job *ValueExtract) checkRedisLoad(addr string) error {
	info1, err := job.redisInfo(addr)
	if err != nil {
		return err
	}
	time.Sleep(time.Duration(job.params.CheckInterval) * time.Second)
	info2, err := job.redisInfo(addr)
	if err != nil {
		return err
	}
	if info2.Memory.Maxmemory == 0 {
		return fmt.Errorf("node %s redis memory maxmemory is 0", addr)
	}
	usedRatio := float64(info2.Memory.UsedMemory) / float64(info2.Memory.Maxmemory)
	if usedRatio > 0.95 {
		return fmt.Errorf("node %s redis memory used ratio %0.2f%% gt 95.00%%", addr, usedRatio*100)
	}
	_ = info1
	return nil
}

func (job *ValueExtract) redisInfo(addr string) (*redisinfo.Info, error) {
	outs, err := redisinfo.ExecRedisCommandConcurrency([]redisinfo.RedisCommandIn{{
		Host: addr,
		Pass: job.params.RedisPassword,
		Cmd:  []string{"info"},
	}}, 1)
	if err != nil {
		return nil, err
	}
	if len(outs) == 0 || outs[0].Err != nil {
		if len(outs) > 0 {
			return nil, outs[0].Err
		}
		return nil, fmt.Errorf("info %s empty", addr)
	}
	info, err := redisinfo.Parse(outs[0].Out.(string))
	if err != nil {
		return nil, err
	}
	return &info, nil
}

func splitAddr(addr string) (string, int, error) {
	parts := strings.Split(addr, ":")
	if len(parts) != 2 {
		return "", 0, fmt.Errorf("invalid addr %s", addr)
	}
	port, err := strconv.Atoi(parts[1])
	return parts[0], port, err
}

// BuildRdbRegex 组装 rdb -regex。仅精确 keys 时转义后拼成 ^(k1|k2)$；同时有 white_regex 时原样传 white_regex。
func BuildRdbRegex(whiteRegex string, keys []string) (string, error) {
	whiteRegex = strings.TrimSpace(whiteRegex)
	if whiteRegex != "" {
		if _, err := regexp.Compile(whiteRegex); err != nil {
			return "", fmt.Errorf("invalid white_regex: %v", err)
		}
		return whiteRegex, nil
	}
	cleaned := make([]string, 0, len(keys))
	for _, key := range keys {
		key = strings.TrimSpace(key)
		if key == "" {
			continue
		}
		cleaned = append(cleaned, regexp.QuoteMeta(key))
	}
	if len(cleaned) == 0 {
		return "", nil
	}
	return "^(?:" + strings.Join(cleaned, "|") + ")$", nil
}

// FilterValueJSON 对 rdb 输出做精确 keys 二次过滤和 black_regex 剔除
func FilterValueJSON(raw []byte, whiteRegex string, keys []string, blackRegex string) ([]byte, error) {
	var items []map[string]interface{}
	if err := json.Unmarshal(raw, &items); err != nil {
		return nil, fmt.Errorf("parse rdb json failed: %v", err)
	}

	needKeyFilter := len(keys) > 0
	keySet := map[string]struct{}{}
	if needKeyFilter {
		for _, key := range keys {
			key = strings.TrimSpace(key)
			if key != "" {
				keySet[key] = struct{}{}
			}
		}
		if len(keySet) == 0 {
			needKeyFilter = false
		}
	}

	var blackRe *regexp.Regexp
	if strings.TrimSpace(blackRegex) != "" {
		re, err := regexp.Compile(blackRegex)
		if err != nil {
			return nil, fmt.Errorf("invalid black_regex: %v", err)
		}
		blackRe = re
	}

	out := make([]map[string]interface{}, 0, len(items))
	for _, item := range items {
		key, _ := item["key"].(string)
		if needKeyFilter {
			if _, ok := keySet[key]; !ok {
				continue
			}
		}
		if blackRe != nil && blackRe.MatchString(key) {
			continue
		}
		out = append(out, item)
	}
	return json.Marshal(out)
}

// CollectValueJSONKeys 返回过滤后结果中的 Key 列表，供统计实际提取数量。
func CollectValueJSONKeys(raw []byte) ([]string, error) {
	var items []map[string]interface{}
	if err := json.Unmarshal(raw, &items); err != nil {
		return nil, fmt.Errorf("parse filtered value json failed: %v", err)
	}
	keys := make([]string, 0, len(items))
	for _, item := range items {
		key, _ := item["key"].(string)
		keys = append(keys, key)
	}
	return keys, nil
}
