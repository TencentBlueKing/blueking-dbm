package util_test

import (
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"dbm-services/mysql/db-simulation/pkg/util"
)

func TestValidateSQLFileName(t *testing.T) {
	valid := []string{
		"schema.sql",
		"dump.json",
		"verify.json",
		"db_v1.2-prod.sql",
		"中文表结构.sql",
	}
	for _, name := range valid {
		assert.NoError(t, util.ValidateSQLFileName(name), "expected valid filename: %s", name)
	}

	invalid := []string{
		"",
		".",
		"..",
		"dir/schema.sql",
		`dir\schema.sql`,
		"schema.sql?download=false",
		"schema.sql#frag",
		"schema%2f.sql",
		"schema\x00.sql",
		"schema\n.sql",
		string([]byte{0xff, 0xfe}),
	}
	for _, name := range invalid {
		assert.Error(t, util.ValidateSQLFileName(name), "expected invalid filename: %q", name)
	}
}

func TestValidateBkRepoPath(t *testing.T) {
	valid := []string{
		"mysql/sqlfile/20261208",
		"/mysql/sqlfile/20261208",
		"mysql/sqlfile/20261208/",
		"bkdbm/v1.5.0-release_1",
	}
	for _, p := range valid {
		assert.NoError(t, util.ValidateBkRepoPath(p), "expected valid repo path: %s", p)
	}

	invalid := []string{
		"",
		"/",
		"///",
		"..",
		".",
		"mysql/../secret",
		"mysql/./sqlfile",
		`mysql\sqlfile`,
		"mysql/sqlfile?overwrite=false",
		"mysql/sqlfile#fragment",
		"mysql/%2e%2e/secret",
		"mysql/sqlfile\n",
		string([]byte{0xff, 0xfe}),
	}
	for _, p := range invalid {
		assert.Error(t, util.ValidateBkRepoPath(p), "expected invalid repo path: %q", p)
	}
}

func TestSQLFilePath(t *testing.T) {
	dir := t.TempDir()
	got, err := util.SQLFilePath(dir, "schema.sql")
	require.NoError(t, err)
	assert.Equal(t, filepath.Join(dir, "schema.sql"), got)

	_, err = util.SQLFilePath("", "schema.sql")
	assert.Error(t, err)

	_, err = util.SQLFilePath(dir, "../schema.sql")
	assert.Error(t, err)

	_, err = util.SQLFilePath(dir, "schema.sql?x=1")
	assert.Error(t, err)
}
