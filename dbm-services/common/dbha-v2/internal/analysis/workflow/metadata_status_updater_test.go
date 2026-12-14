/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package workflow

import (
	"fmt"
	"os"
	"strconv"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/switchcore"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"gorm.io/gorm"
)

const (
	fixtureIP      = "127.0.0.1"
	fixtureCluster = "cache-status-sync-fixture"
)

// newCacheStatusTestDB connects to MySQL exactly as the analysis service does,
// with the storage endpoint/user/password taken from DB_TEST_* env vars.
func newCacheStatusTestDB(t *testing.T) (*gorm.DB, *dbMetadataStatusUpdater) {
	t.Helper()
	if os.Getenv("DB_TEST_SKIP_MYSQL") != "" {
		t.Skip("DB_TEST_SKIP_MYSQL is set")
	}

	ip := os.Getenv("DB_TEST_IP")
	if ip == "" {
		ip = "127.0.0.1"
	}
	port := 3306
	if value := os.Getenv("DB_TEST_PORT"); value != "" {
		parsed, err := strconv.Atoi(value)
		if err != nil {
			t.Fatalf("invalid DB_TEST_PORT, errmsg: %s", err)
		}
		port = parsed
	}
	user := os.Getenv("DB_TEST_USER")
	if user == "" {
		user = "test_user"
	}
	passwd := os.Getenv("DB_TEST_PASSWD")
	if passwd == "" {
		passwd = "test_password"
	}

	// Fill the same config the production service uses, then connect the same way.
	config.Cfg.Storage.Endpoint = fmt.Sprintf("tcp://%s:%d", ip, port)
	config.Cfg.Storage.User = user
	config.Cfg.Storage.Password = passwd

	epoint, err := hanet.Parse(config.Cfg.Storage.Endpoint, "tcp")
	if err != nil {
		t.Fatalf("invalid storage endpoint, errmsg: %s", err)
	}
	db, err := hamysql.NewGormDB(
		hamysql.OptionProto(epoint.Proto),
		hamysql.OptionIP(epoint.Host),
		hamysql.OptionPort(epoint.Port),
		hamysql.OptionDBName(hamodel.DatabaseName),
		hamysql.OptionUser(config.Cfg.Storage.User),
		hamysql.OptionPassword(config.Cfg.Storage.Password),
		hamysql.OptionLogger(nil),
	)
	if err != nil {
		t.Fatalf("connect storage failed, errmsg: %s", err)
	}
	return db.DB(), newDBMetadataStatusUpdater(db, "test-analysis")
}

// registerCacheStatusCleanup removes fixtures by cloud id when DB_TEST_CLEANUP is set.
func registerCacheStatusCleanup(t *testing.T, gdb *gorm.DB, cloudIDs ...int) {
	t.Helper()
	if os.Getenv("DB_TEST_CLEANUP") == "" {
		return
	}
	t.Cleanup(func() {
		for _, cloudID := range cloudIDs {
			gdb.Where(fmt.Sprintf("%s = ?", hamodel.DbmMetadataFieldBkCloudID), cloudID).
				Delete(&hamodel.DbmMetadata{})
		}
	})
}

// insertCacheStatusFixture replaces any previous row at (cloudID, ip, port) with a running one.
func insertCacheStatusFixture(t *testing.T, gdb *gorm.DB, cloudID, port int, old time.Time) {
	t.Helper()
	key := fmt.Sprintf("%s = ? AND %s = ? AND %s = ?",
		hamodel.DbmMetadataFieldBkCloudID, hamodel.DbmMetadataFieldListenIP, hamodel.DbmMetadataFieldListenPort)
	gdb.Where(key, cloudID, fixtureIP, port).Delete(&hamodel.DbmMetadata{})
	record := &hamodel.DbmMetadata{
		BkCloudID: cloudID,
		IP:        fixtureIP,
		Port:      port,
		Cluster:   fixtureCluster,
		Status:    string(dbm.Running),
		UpdatedAt: old,
	}
	if err := gdb.Omit(hamodel.DbmMetadataFieldDeletedAt).Create(record).Error; err != nil {
		t.Fatalf("insert fixture failed, errmsg: %s", err)
	}
}

func oldFixtureTime() time.Time {
	return time.Now().Local().Add(-time.Hour).Truncate(time.Second)
}

// TestUpdateInstStatus verifies a single-instance update only touches the target row.
func TestUpdateInstStatus(t *testing.T) {
	gdb, updater := newCacheStatusTestDB(t)
	registerCacheStatusCleanup(t, gdb, 0)

	const portTarget, portOther = 43301, 43302
	old := oldFixtureTime()
	insertCacheStatusFixture(t, gdb, 0, portTarget, old)
	insertCacheStatusFixture(t, gdb, 0, portOther, old)

	if err := updater.UpdateInstStatus(0, fixtureIP, portTarget, dbm.Unavailable); err != nil {
		t.Fatalf("update single inst failed, errmsg: %s", err)
	}
	assertCacheStatus(t, gdb, 0, fixtureIP, portTarget, dbm.Unavailable, old)
	assertCacheStatusUnchanged(t, gdb, 0, fixtureIP, portOther, dbm.Running, old)

	// Other columns stay intact.
	var got hamodel.DbmMetadata
	if err := gdb.Where(fmt.Sprintf("%s = ? AND %s = ? AND %s = ?",
		hamodel.DbmMetadataFieldBkCloudID, hamodel.DbmMetadataFieldListenIP, hamodel.DbmMetadataFieldListenPort),
		0, fixtureIP, portTarget).First(&got).Error; err != nil {
		t.Fatalf("read back fixture failed, errmsg: %s", err)
	}
	if got.Cluster != fixtureCluster {
		t.Fatalf("unexpected cluster after update: %s", got.Cluster)
	}
}

// TestUpdateBatchInstsStatus verifies a batch update matches each instance by its own cloud id.
func TestUpdateBatchInstsStatus(t *testing.T) {
	gdb, updater := newCacheStatusTestDB(t)
	registerCacheStatusCleanup(t, gdb, 0, 1)

	const port = 43303
	old := oldFixtureTime()
	insertCacheStatusFixture(t, gdb, 0, port, old)
	insertCacheStatusFixture(t, gdb, 1, port, old)

	insts := []switchcore.CacheInst{
		{BkCloudID: 0, IP: fixtureIP, Port: port},
		{BkCloudID: 1, IP: fixtureIP, Port: port},
	}
	if err := updater.UpdateBatchInstsStatus(insts, dbm.Unavailable); err != nil {
		t.Fatalf("update insts failed, errmsg: %s", err)
	}
	assertCacheStatus(t, gdb, 0, fixtureIP, port, dbm.Unavailable, old)
	assertCacheStatus(t, gdb, 1, fixtureIP, port, dbm.Unavailable, old)
}

// TestUpdateMachineStatus verifies a whole-machine update touches every instance on the IP.
func TestUpdateMachineStatus(t *testing.T) {
	gdb, updater := newCacheStatusTestDB(t)
	registerCacheStatusCleanup(t, gdb, 2)

	const portA, portB = 43304, 43305
	old := oldFixtureTime()
	insertCacheStatusFixture(t, gdb, 2, portA, old)
	insertCacheStatusFixture(t, gdb, 2, portB, old)

	if err := updater.UpdateMachineStatus(2, fixtureIP, dbm.Unavailable); err != nil {
		t.Fatalf("update by ip failed, errmsg: %s", err)
	}
	assertCacheStatus(t, gdb, 2, fixtureIP, portA, dbm.Unavailable, old)
	assertCacheStatus(t, gdb, 2, fixtureIP, portB, dbm.Unavailable, old)
}

func assertCacheStatus(t *testing.T, gdb *gorm.DB, bkCloudID int, ip string, port int,
	want dbm.DbmMetadataStatus, oldUpdatedAt time.Time) {
	t.Helper()
	var got hamodel.DbmMetadata
	if err := gdb.Where(fmt.Sprintf("%s = ? AND %s = ? AND %s = ?",
		hamodel.DbmMetadataFieldBkCloudID, hamodel.DbmMetadataFieldListenIP, hamodel.DbmMetadataFieldListenPort),
		bkCloudID, ip, port).First(&got).Error; err != nil {
		t.Fatalf("read cache row failed, errmsg: %s", err)
	}
	if got.Status != string(want) {
		t.Fatalf("unexpected status, want: %s, got: %s", want, got.Status)
	}
	if !got.UpdatedAt.After(oldUpdatedAt) {
		t.Fatalf("updated_at not refreshed, old: %s, got: %s", oldUpdatedAt, got.UpdatedAt)
	}
}

// assertCacheStatusUnchanged checks a row that must NOT be touched by an update:
// its status stays as expected and its updated_at remains the old value.
func assertCacheStatusUnchanged(t *testing.T, gdb *gorm.DB, bkCloudID int, ip string, port int,
	want dbm.DbmMetadataStatus, oldUpdatedAt time.Time) {
	t.Helper()
	var got hamodel.DbmMetadata
	if err := gdb.Where(fmt.Sprintf("%s = ? AND %s = ? AND %s = ?",
		hamodel.DbmMetadataFieldBkCloudID, hamodel.DbmMetadataFieldListenIP, hamodel.DbmMetadataFieldListenPort),
		bkCloudID, ip, port).First(&got).Error; err != nil {
		t.Fatalf("read cache row failed, errmsg: %s", err)
	}
	if got.Status != string(want) {
		t.Fatalf("unexpected status, want: %s, got: %s", want, got.Status)
	}
	if !got.UpdatedAt.Equal(oldUpdatedAt) {
		t.Fatalf("updated_at changed on an untouched row, old: %s, got: %s", oldUpdatedAt, got.UpdatedAt)
	}
}
