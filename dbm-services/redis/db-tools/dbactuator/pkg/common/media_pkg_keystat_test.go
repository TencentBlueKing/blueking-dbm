package common

import (
	"os"
	"path/filepath"
	"testing"
)

func TestCheckKeystatBins(t *testing.T) {
	dir := t.TempDir()
	// CheckKeystatBins 依赖固定目录，这里只验证缺失文件时报错
	err := CheckKeystatBins("definitely-missing-bin")
	if err == nil {
		t.Fatal("expected missing bin error")
	}
	_ = dir
	_ = os.ErrNotExist
	_ = filepath.Join
}

func TestRedisKeystatMediaPkgEmptySkip(t *testing.T) {
	pkg := &RedisKeystatMediaPkg{}
	if err := pkg.UnTar(); err != nil {
		t.Fatal(err)
	}
}
