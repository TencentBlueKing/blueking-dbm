package atommongodb

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"errors"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/common"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/mongodb/db-tools/dbactuator/pkg/util"
)

func createTestTarGz(t *testing.T, tarPath string, files map[string]string) string {
	t.Helper()
	f, err := os.Create(tarPath)
	if err != nil {
		t.Fatalf("create %s: %v", tarPath, err)
	}
	gw := gzip.NewWriter(f)
	tw := tar.NewWriter(gw)
	for name, content := range files {
		hdr := &tar.Header{
			Name: name,
			Mode: 0755,
			Size: int64(len(content)),
		}
		if err := tw.WriteHeader(hdr); err != nil {
			t.Fatalf("write tar header %s: %v", name, err)
		}
		if _, err := tw.Write([]byte(content)); err != nil {
			t.Fatalf("write tar body %s: %v", name, err)
		}
	}
	if err := tw.Close(); err != nil {
		t.Fatalf("close tar writer: %v", err)
	}
	if err := gw.Close(); err != nil {
		t.Fatalf("close gzip writer: %v", err)
	}
	if err := f.Close(); err != nil {
		t.Fatalf("close tar file: %v", err)
	}
	md5sum, err := util.GetFileMd5(tarPath)
	if err != nil {
		t.Fatalf("get md5 of %s: %v", tarPath, err)
	}
	return md5sum
}

func pickUnusedMongoPort(t *testing.T) int {
	t.Helper()
	for port := MongoDBPortMax; port >= MongoDBPortMin; port-- {
		ln, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
		if err == nil {
			_ = ln.Close()
			return port
		}
	}
	t.Fatalf("no free port found in [%d, %d]", MongoDBPortMin, MongoDBPortMax)
	return 0
}

func newTestMongoDBInstall(
	t *testing.T,
	tmpDir string,
	dbToolsPkg *common.MediaPkg,
	logBuf *bytes.Buffer,
) *MongoDBInstall {
	t.Helper()
	if logBuf == nil {
		logBuf = &bytes.Buffer{}
	}
	rt := &jobruntime.JobGenericRuntime{
		Logger: logger.New(logBuf, false, logger.InfoLevel),
	}
	m := &MongoDBInstall{
		runtime:             rt,
		DbToolsDir:          filepath.Join(tmpDir, "dbtools"),
		DbToolsMgDir:        filepath.Join(tmpDir, "dbtools", "mg"),
		DbToolsCacheDir:     filepath.Join(tmpDir, "dbbak"),
		DbToolsLockFilePath: filepath.Join(tmpDir, "dbtools", dbToolsLockFileName),
		ConfParams: &MongoDBConfParams{
			DbToolsPkg: dbToolsPkg,
		},
	}
	if dbToolsPkg != nil {
		m.DbToolsPackagePath = filepath.Join(
			tmpDir, "install", filepath.Base(dbToolsPkg.Pkg),
		)
	}
	return m
}

func TestMongoDBInstallDbTools_NilSkipped(t *testing.T) {
	tmpDir := t.TempDir()
	m := newTestMongoDBInstall(t, tmpDir, nil, nil)
	if err := m.installDbTools(); err != nil {
		t.Fatalf("installDbTools with nil DbToolsPkg should succeed, got: %v", err)
	}
	if util.FileExists(m.DbToolsMgDir) {
		t.Fatalf("expected %s not to be created when DbToolsPkg is nil", m.DbToolsMgDir)
	}
}

func TestMongoDBInstallDbTools_ExtractIdempotentAndUpdate(t *testing.T) {
	tmpDir := t.TempDir()
	installDir := filepath.Join(tmpDir, "install")
	cacheDir := filepath.Join(tmpDir, "dbbak")
	for _, d := range []string{installDir, cacheDir} {
		if err := os.MkdirAll(d, 0755); err != nil {
			t.Fatalf("mkdir %s: %v", d, err)
		}
	}

	tarPath := filepath.Join(installDir, "mongotools.tar.gz")
	md5V1 := createTestTarGz(t, tarPath, map[string]string{
		"mongotools/mongodump.100": "#!/bin/sh\necho v1\n",
	})

	logBuf := &bytes.Buffer{}
	m := newTestMongoDBInstall(t, tmpDir, &common.MediaPkg{
		Pkg:    "mongodb/dbtools/mongotools.tar.gz",
		PkgMd5: md5V1,
	}, logBuf)

	// 1. 首次解压并缓存，且首次不存在 dbtools 目录时不应打印误导性的 delete badlink 日志
	if err := m.installDbTools(); err != nil {
		t.Fatalf("first installDbTools failed: %v", err)
	}
	if strings.Contains(logBuf.String(), "delete badlink") {
		t.Fatalf("unexpected delete badlink log on fresh dir: %s", logBuf.String())
	}
	extracted := filepath.Join(m.DbToolsMgDir, "mongotools", "mongodump.100")
	got, err := os.ReadFile(extracted)
	if err != nil {
		t.Fatalf("read extracted file: %v", err)
	}
	if string(got) != "#!/bin/sh\necho v1\n" {
		t.Fatalf("unexpected extracted content: %q", string(got))
	}
	cached := filepath.Join(m.DbToolsCacheDir, "mongotools.tar.gz")
	if !fileMd5Eq(cached, tarPath) {
		t.Fatalf("expected cached file %s to match %s", cached, tarPath)
	}

	// 2. 幂等跳过：修改已解压文件内容，同 MD5 且 mg/mongotools 存在时不应覆盖
	if err := os.WriteFile(extracted, []byte("sentinel"), 0755); err != nil {
		t.Fatalf("write sentinel: %v", err)
	}
	if err := m.installDbTools(); err != nil {
		t.Fatalf("second (idempotent) installDbTools failed: %v", err)
	}
	got, _ = os.ReadFile(extracted)
	if string(got) != "sentinel" {
		t.Fatalf("expected idempotent skip to keep sentinel, got: %q", string(got))
	}

	// 3. mg/mongotools 被删但 mg 下仍有无关文件 (如 mongo-toolkit-go_Linux) 时，应重新解压
	if err := os.RemoveAll(filepath.Join(m.DbToolsMgDir, "mongotools")); err != nil {
		t.Fatalf("remove mongotools dir: %v", err)
	}
	toolkitStub := filepath.Join(m.DbToolsMgDir, "mongo-toolkit-go_Linux")
	if err := os.WriteFile(toolkitStub, []byte("toolkit"), 0755); err != nil {
		t.Fatalf("write toolkit stub: %v", err)
	}
	if err := m.installDbTools(); err != nil {
		t.Fatalf("re-extract when mongotools dir missing failed: %v", err)
	}
	got, err = os.ReadFile(extracted)
	if err != nil || string(got) != "#!/bin/sh\necho v1\n" {
		t.Fatalf("expected re-extracted v1 content, got=%q err=%v", string(got), err)
	}

	// 4. 包 MD5 变更时覆盖解压并更新缓存
	md5V2 := createTestTarGz(t, tarPath, map[string]string{
		"mongotools/mongodump.100": "#!/bin/sh\necho v2\n",
	})
	m.ConfParams.DbToolsPkg.PkgMd5 = md5V2
	if err := m.installDbTools(); err != nil {
		t.Fatalf("update installDbTools failed: %v", err)
	}
	got, err = os.ReadFile(extracted)
	if err != nil || string(got) != "#!/bin/sh\necho v2\n" {
		t.Fatalf("expected updated v2 content, got=%q err=%v", string(got), err)
	}
	if !fileMd5Eq(cached, tarPath) {
		t.Fatalf("expected cached file %s to be updated to v2", cached)
	}
}

func TestMongoDBInstallDbTools_CacheDirMissingNotCreated(t *testing.T) {
	tmpDir := t.TempDir()
	installDir := filepath.Join(tmpDir, "install")
	if err := os.MkdirAll(installDir, 0755); err != nil {
		t.Fatalf("mkdir install: %v", err)
	}

	tarPath := filepath.Join(installDir, "mongotools.tar.gz")
	md5sum := createTestTarGz(t, tarPath, map[string]string{
		"mongotools/mongodump.100": "bin",
	})

	m := newTestMongoDBInstall(t, tmpDir, &common.MediaPkg{
		Pkg:    "mongotools.tar.gz",
		PkgMd5: md5sum,
	}, nil)

	if err := m.installDbTools(); err != nil {
		t.Fatalf("installDbTools should succeed when cache dir does not exist: %v", err)
	}
	if util.FileExists(m.DbToolsCacheDir) {
		t.Fatalf("cache dir %s must NOT be created", m.DbToolsCacheDir)
	}
	if !util.FileExists(filepath.Join(m.DbToolsMgDir, "mongotools", "mongodump.100")) {
		t.Fatalf("expected mongotools to be extracted even without cache dir")
	}
}

func TestMongoDBInstallDbTools_ChownScopeAndFailureNoCache(t *testing.T) {
	tmpDir := t.TempDir()
	installDir := filepath.Join(tmpDir, "install")
	cacheDir := filepath.Join(tmpDir, "dbbak")
	for _, d := range []string{installDir, cacheDir} {
		if err := os.MkdirAll(d, 0755); err != nil {
			t.Fatalf("mkdir %s: %v", d, err)
		}
	}

	tarPath := filepath.Join(installDir, "mongotools.tar.gz")
	md5sum := createTestTarGz(t, tarPath, map[string]string{
		"mongotools/mongodump.100": "bin",
	})

	m := newTestMongoDBInstall(t, tmpDir, &common.MediaPkg{
		Pkg:    "mongotools.tar.gz",
		PkgMd5: md5sum,
	}, nil)
	m.OsUser = "mysql"
	m.OsGroup = "mysql"

	// 1. 模拟 mgDir chown 失败：不得写入缓存，重试可自愈
	failMgChown := true
	var calls [][]string
	m.chownRunner = func(args ...string) error {
		calls = append(calls, append([]string(nil), args...))
		if failMgChown && len(args) == 3 && args[0] == "-R" && args[2] == m.DbToolsMgDir {
			return errors.New("simulated chown failure")
		}
		return nil
	}

	if err := m.installDbTools(); err == nil {
		t.Fatalf("expected installDbTools to fail when mgDir chown fails")
	}
	cached := filepath.Join(cacheDir, "mongotools.tar.gz")
	if util.FileExists(cached) {
		t.Fatalf("cache file %s must NOT be written before chown succeeds", cached)
	}

	// 2. 重试恢复：验证 chown 参数（非递归 -h 作用于 DbToolsDir，仅对 DbToolsMgDir 做 -R）
	failMgChown = false
	calls = nil
	if err := m.installDbTools(); err != nil {
		t.Fatalf("retry installDbTools failed: %v", err)
	}
	wantCalls := [][]string{
		{"mysql:mysql", m.DbToolsLockFilePath},
		{"-h", "mysql:mysql", m.DbToolsDir},
		{"-R", "mysql:mysql", m.DbToolsMgDir},
		{"mysql:mysql", cached},
	}
	if !reflect.DeepEqual(calls, wantCalls) {
		t.Fatalf("chown calls mismatch:\n got: %#v\nwant: %#v", calls, wantCalls)
	}
	if !fileMd5Eq(cached, tarPath) {
		t.Fatalf("expected cache file %s to be written after chown succeeds", cached)
	}

	// 3. 幂等跳过分支也应校验/对齐属主
	calls = nil
	if err := m.installDbTools(); err != nil {
		t.Fatalf("idempotent skip installDbTools failed: %v", err)
	}
	if !reflect.DeepEqual(calls, wantCalls) {
		t.Fatalf("skip branch chown calls mismatch:\n got: %#v\nwant: %#v", calls, wantCalls)
	}
}

func TestMongoDBInstallDbTools_BrokenSymlink(t *testing.T) {
	tmpDir := t.TempDir()
	installDir := filepath.Join(tmpDir, "install")
	if err := os.MkdirAll(installDir, 0755); err != nil {
		t.Fatalf("mkdir install: %v", err)
	}
	tarPath := filepath.Join(installDir, "mongotools.tar.gz")
	md5sum := createTestTarGz(t, tarPath, map[string]string{
		"mongotools/mongodump.100": "bin",
	})

	logBuf := &bytes.Buffer{}
	m := newTestMongoDBInstall(t, tmpDir, &common.MediaPkg{
		Pkg:    "mongotools.tar.gz",
		PkgMd5: md5sum,
	}, logBuf)

	// 在 DbToolsDir 制造坏软链
	if err := os.Symlink(filepath.Join(tmpDir, "non-existent-target"), m.DbToolsDir); err != nil {
		t.Fatalf("create broken symlink: %v", err)
	}

	if err := m.installDbTools(); err != nil {
		t.Fatalf("installDbTools with broken symlink failed: %v", err)
	}
	if !strings.Contains(logBuf.String(), "delete badlink") {
		t.Fatalf("expected delete badlink log for broken symlink, got: %s", logBuf.String())
	}
	if !util.FileExists(filepath.Join(m.DbToolsMgDir, "mongotools", "mongodump.100")) {
		t.Fatalf("expected mongotools to be extracted after removing broken symlink")
	}
}

func TestMongoDBInstallDbTools_Concurrent(t *testing.T) {
	tmpDir := t.TempDir()
	installDir := filepath.Join(tmpDir, "install")
	cacheDir := filepath.Join(tmpDir, "dbbak")
	for _, d := range []string{installDir, cacheDir} {
		if err := os.MkdirAll(d, 0755); err != nil {
			t.Fatalf("mkdir %s: %v", d, err)
		}
	}
	tarPath := filepath.Join(installDir, "mongotools.tar.gz")
	md5sum := createTestTarGz(t, tarPath, map[string]string{
		"mongotools/mongodump.100": "concurrent-ok",
	})

	const workers = 4
	var wg sync.WaitGroup
	errs := make(chan error, workers)
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			m := newTestMongoDBInstall(t, tmpDir, &common.MediaPkg{
				Pkg:    "mongotools.tar.gz",
				PkgMd5: md5sum,
			}, nil)
			errs <- m.installDbTools()
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatalf("concurrent installDbTools failed: %v", err)
		}
	}
	got, err := os.ReadFile(filepath.Join(tmpDir, "dbtools", "mg", "mongotools", "mongodump.100"))
	if err != nil || string(got) != "concurrent-ok" {
		t.Fatalf("unexpected extracted content after concurrent install: got=%q err=%v", string(got), err)
	}
}

func TestMongoDBInstallCheckParams_DbToolsValidation(t *testing.T) {
	tmpDir := t.TempDir()
	installDir := filepath.Join(tmpDir, "install")
	if err := os.MkdirAll(installDir, 0755); err != nil {
		t.Fatalf("mkdir install: %v", err)
	}

	mongoTar := filepath.Join(installDir, "mongodb-7.0.28.tgz")
	mongoMd5 := createTestTarGz(t, mongoTar, map[string]string{"bin/mongod": "fake"})
	toolsTar := filepath.Join(installDir, "mongotools.tar.gz")
	toolsMd5 := createTestTarGz(t, toolsTar, map[string]string{"mongotools/mongodump.100": "fake"})
	freePort := pickUnusedMongoPort(t)

	makeInstall := func(dbToolsPkg *common.MediaPkg, dbToolsPath string) *MongoDBInstall {
		rt := &jobruntime.JobGenericRuntime{
			Logger: logger.New(&bytes.Buffer{}, false, logger.InfoLevel),
		}
		m := &MongoDBInstall{
			runtime:            rt,
			InstallPackagePath: mongoTar,
			DbToolsPackagePath: dbToolsPath,
			DbpathDir:          filepath.Join(tmpDir, "dbpath-not-exist"),
			ConfParams: &MongoDBConfParams{
				MediaPkg: common.MediaPkg{
					Pkg:    "mongodb-7.0.28.tgz",
					PkgMd5: mongoMd5,
				},
				DbToolsPkg:   dbToolsPkg,
				IP:           "127.0.0.1",
				Port:         freePort,
				DbVersion:    "7.0.28",
				InstanceType: "mongod",
				SetId:        "rs1",
				KeyFile:      "test-key",
				Auth:         true,
			},
		}
		m.ConfParams.DbConfig.OplogSizeMB = 1024
		return m
	}

	// nil dbtools_pkg: 向后兼容，校验通过
	if _, err := makeInstall(nil, "").checkParams(); err != nil {
		t.Fatalf("expected nil dbtools_pkg to pass checkParams, got: %v", err)
	}

	// 非法 md5 格式（必须被 validator 拦下，而非走到后续文件 md5 比对）
	invalidMd5Pkg := &common.MediaPkg{Pkg: "mongotools.tar.gz", PkgMd5: "not-a-md5"}
	_, err := makeInstall(invalidMd5Pkg, toolsTar).checkParams()
	if err == nil || !strings.Contains(err.Error(), "validate parameters of mongodb config file fail") {
		t.Fatalf("expected validator error for invalid md5 format, got: %v", err)
	}

	// 文件不存在
	validPkg := &common.MediaPkg{Pkg: "mongotools.tar.gz", PkgMd5: toolsMd5}
	missingPath := filepath.Join(installDir, "missing.tar.gz")
	_, err = makeInstall(validPkg, missingPath).checkParams()
	if err == nil || !strings.Contains(err.Error(), "is not existed") {
		t.Fatalf("expected missing dbtools file error, got: %v", err)
	}

	// md5 不匹配
	wrongMd5Pkg := &common.MediaPkg{Pkg: "mongotools.tar.gz", PkgMd5: mongoMd5}
	_, err = makeInstall(wrongMd5Pkg, toolsTar).checkParams()
	if err == nil || !strings.Contains(err.Error(), "md5 is incorrect") {
		t.Fatalf("expected dbtools md5 mismatch error, got: %v", err)
	}

	// 正常传入 dbtools_pkg
	if _, err := makeInstall(validPkg, toolsTar).checkParams(); err != nil {
		t.Fatalf("expected valid dbtools_pkg to pass checkParams, got: %v", err)
	}
}

func TestAcquireFileLockWithRuntime_RetriesOnPermissionThenSucceeds(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root bypasses 0444 permission checks")
	}
	tmpDir := t.TempDir()
	lockPath := filepath.Join(tmpDir, dbToolsLockFileName)
	if err := os.WriteFile(lockPath, nil, 0444); err != nil {
		t.Fatalf("create readonly lock file: %v", err)
	}

	// 模拟短暂的权限窗口：150ms 后恢复为 0644
	go func() {
		time.Sleep(150 * time.Millisecond)
		_ = os.Chmod(lockPath, 0644)
	}()

	rt := &jobruntime.JobGenericRuntime{
		Logger: logger.New(&bytes.Buffer{}, false, logger.InfoLevel),
	}
	release, err := acquireFileLockWithRuntime(rt, lockPath)
	if err != nil {
		t.Fatalf("expected acquireFileLockWithRuntime to retry and succeed, got: %v", err)
	}
	release()
}

func TestAcquireFileLockWithTimeouts_PermissionFailsFast(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root bypasses 0444 permission checks")
	}
	tmpDir := t.TempDir()
	lockPath := filepath.Join(tmpDir, dbToolsLockFileName)
	if err := os.WriteFile(lockPath, nil, 0444); err != nil {
		t.Fatalf("create readonly lock file: %v", err)
	}
	rt := &jobruntime.JobGenericRuntime{
		Logger: logger.New(&bytes.Buffer{}, false, logger.InfoLevel),
	}
	_, err := acquireFileLockWithTimeouts(rt, lockPath, 30*time.Second, 200*time.Millisecond)
	if err == nil || !errors.Is(err, os.ErrPermission) {
		t.Fatalf("expected os.ErrPermission on readonly lock file, got: %v", err)
	}
}
