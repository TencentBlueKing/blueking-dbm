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

package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gorm.io/gorm"
)

const (
	unknownVersion = "(unknown)"

	versionExpr = "COALESCE(NULLIF(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(probe, '$.version')), ''), 'null'), '" +
		unknownVersion + "')"
	instanceKeyExpr = "bk_cloud_id, db_ip, db_port"
)

// SwitchLogFilter selects switching log lines of one instance.
type SwitchLogFilter struct {
	IP        string
	Port      int
	BkBizID   int
	BkCloudID *int
}

// SwitchLogRow is one row of t_db_switching_log.
type SwitchLogRow = hamodel.DbSwitchingLog

// StatusFilter selects the status rows of one instance.
type StatusFilter struct {
	BkCloudID   int
	IP          string
	Port        int
	HarvestType string
	Raw         bool
}

// StatusRow is one row of t_dbha_status without deleted_at, which may be NULL.
type StatusRow struct {
	MachineID       string                             `gorm:"column:machine_id"       json:"machine_id"`
	BkCloudID       int                                `gorm:"column:bk_cloud_id"      json:"bk_cloud_id"`
	DbIp            string                             `gorm:"column:db_ip"            json:"db_ip"`
	DbPort          int                                `gorm:"column:db_port"          json:"db_port"`
	HarvestType     string                             `gorm:"column:harvest_type"     json:"harvest_type"`
	AgentID         string                             `gorm:"column:agent_id"         json:"agent_id"`
	DbTypeName      string                             `gorm:"column:db_type_name"     json:"db_type_name"`
	AccessLayer     string                             `gorm:"column:access_layer"     json:"access_layer"`
	ClusterType     string                             `gorm:"column:cluster_type"     json:"cluster_type"`
	MachineType     string                             `gorm:"column:machine_type"     json:"machine_type"`
	InstanceRole    string                             `gorm:"column:instance_role"    json:"instance_role"`
	ReportTimestamp uint64                             `gorm:"column:report_timestamp" json:"report_timestamp"`
	Probe           hamodel.JSON[*haprobe.ProbeMetric] `gorm:"column:probe"            json:"-"`
	Events          hamodel.JSON[[]*haprobe.DbEvent]   `gorm:"column:event"            json:"-"`
	Host            hamodel.JSON[json.RawMessage]      `gorm:"column:host"             json:"-"`
	Value           hamodel.JSON[json.RawMessage]      `gorm:"column:data"             json:"-"`
	UpdatedAt       time.Time                          `gorm:"column:updated_at"       json:"updated_at"`
}

// ProbeVersionFilter selects the status rows used for the probe version inventory.
type ProbeVersionFilter struct {
	BkCloudID    *int
	ActiveWithin time.Duration
	Version      string
	Now          time.Time
}

// ProbeVersionStat is one probe version with its probe and instance counts.
type ProbeVersionStat struct {
	Version    string `gorm:"column:version"     json:"version"`
	Machines   int64  `gorm:"column:machines"    json:"machines"`
	Instances  int64  `gorm:"column:instances"   json:"instances"`
	LastReport uint64 `gorm:"column:last_report" json:"last_report"`
}

// ProbeMachine is one probe (machine) with the version it reports.
type ProbeMachine struct {
	MachineID  string `gorm:"column:machine_id"  json:"machine_id"`
	Version    string `gorm:"column:version"     json:"version"`
	IPs        string `gorm:"column:ips"         json:"ips"`
	Instances  int64  `gorm:"column:instances"   json:"instances"`
	LastReport uint64 `gorm:"column:last_report" json:"last_report"`
}

// ReportStat counts reporting instances of one db type.
type ReportStat struct {
	DbTypeName string `gorm:"column:db_type_name" json:"db_type_name"`
	Total      int64  `gorm:"column:total"        json:"total"`
	Active     int64  `gorm:"column:active"       json:"active"`
}

// SwitchStat counts switch records of one status.
type SwitchStat struct {
	Status string `gorm:"column:status" json:"status"`
	Count  int64  `gorm:"column:cnt"    json:"count"`
}

// SummaryStats is the storage part of the summary command.
type SummaryStats struct {
	Reports  []ReportStat `json:"reports"`
	Switches []SwitchStat `json:"switches"`
}

// SummaryFilter controls the time windows of the summary command.
type SummaryFilter struct {
	ActiveWithin time.Duration
	SwitchWithin time.Duration
	Now          time.Time
}

// SwitchLogs returns up to limit+1 log lines with id below beforeID (0 means newest first).
func (s *Store) SwitchLogs(ctx context.Context, f SwitchLogFilter, beforeID int64, limit int) ([]SwitchLogRow, error) {
	var rows []SwitchLogRow
	err := s.query(ctx, func(tx *gorm.DB) error {
		return SwitchLogsQuery(tx, f, beforeID, limit).Find(&rows).Error
	})

	return rows, err
}

// SwitchLogsQuery builds the keyset query served by idx_ip_port(db_ip, db_port).
func SwitchLogsQuery(tx *gorm.DB, f SwitchLogFilter, beforeID int64, limit int) *gorm.DB {
	q := tx.Model(&hamodel.DbSwitchingLog{}).
		Where(fmt.Sprintf("%s = ? AND %s = ?", hamodel.DbSwitchingLogFieldDbIP, hamodel.DbSwitchingLogFieldDbPort),
			f.IP, f.Port)

	if f.BkBizID != 0 {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldBkBizID), f.BkBizID)
	}

	if f.BkCloudID != nil {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldBkCloudID), *f.BkCloudID)
	}

	if beforeID > 0 {
		q = q.Where(fmt.Sprintf("%s < ?", hamodel.DbSwitchingLogFieldID), beforeID)
	}

	return q.Order(hamodel.DbSwitchingLogFieldID + " DESC").Limit(limit + 1)
}

// InstanceStatus returns the newest row of each harvest_type for one instance.
func (s *Store) InstanceStatus(ctx context.Context, f StatusFilter) ([]StatusRow, error) {
	var rows []StatusRow
	err := s.query(ctx, func(tx *gorm.DB) error {
		return InstanceStatusQuery(tx, f).Find(&rows).Error
	})
	if err != nil {
		return nil, err
	}

	return latestPerHarvestType(rows), nil
}

// InstanceStatusQuery builds the status query ordered by updated_at descending.
func InstanceStatusQuery(tx *gorm.DB, f StatusFilter) *gorm.DB {
	columns := []string{
		"machine_id", "bk_cloud_id", "db_ip", "db_port", "harvest_type", "agent_id", "db_type_name",
		"access_layer", "cluster_type", "machine_type", "instance_role", "report_timestamp", "probe", "event",
		"updated_at",
	}
	if f.Raw {
		columns = append(columns, "host", "data")
	}

	q := tx.Table(hamodel.DbhaDataStatusTableName).Select(columns).
		Where("bk_cloud_id = ? AND db_ip = ? AND db_port = ? AND deleted_at IS NULL", f.BkCloudID, f.IP, f.Port)

	if f.HarvestType != "" {
		q = q.Where("harvest_type = ?", f.HarvestType)
	}

	return q.Order("updated_at DESC")
}

func latestPerHarvestType(rows []StatusRow) []StatusRow {
	seen := make(map[string]struct{}, len(rows))
	out := make([]StatusRow, 0, len(rows))

	for _, r := range rows {
		if _, ok := seen[r.HarvestType]; ok {
			continue
		}
		seen[r.HarvestType] = struct{}{}
		out = append(out, r)
	}

	return out
}

// ProbeVersions aggregates reporting probes by version.
func (s *Store) ProbeVersions(ctx context.Context, f ProbeVersionFilter) ([]ProbeVersionStat, error) {
	var rows []ProbeVersionStat
	err := s.query(ctx, func(tx *gorm.DB) error {
		return ProbeVersionsQuery(tx, f).Find(&rows).Error
	})

	return rows, err
}

// ProbeVersionsQuery builds the per-version aggregate query.
func ProbeVersionsQuery(tx *gorm.DB, f ProbeVersionFilter) *gorm.DB {
	q := probeBase(tx, f).Select(
		versionExpr + " AS version, COUNT(DISTINCT machine_id) AS machines, " +
			"COUNT(DISTINCT " + instanceKeyExpr + ") AS instances, MAX(report_timestamp) AS last_report")

	if f.Version != "" {
		q = q.Where(versionExpr+" = ?", f.Version)
	}

	return q.Group("version").Order("version")
}

// ProbeMachines returns up to limit+1 probes with machine_id above afterMachineID.
func (s *Store) ProbeMachines(ctx context.Context, f ProbeVersionFilter, afterMachineID string,
	limit int) ([]ProbeMachine, error) {
	var rows []ProbeMachine
	err := s.query(ctx, func(tx *gorm.DB) error {
		return ProbeMachinesQuery(tx, f, afterMachineID, limit).Find(&rows).Error
	})

	return rows, err
}

// ProbeMachinesQuery builds the keyset query grouped by machine_id.
func ProbeMachinesQuery(tx *gorm.DB, f ProbeVersionFilter, afterMachineID string, limit int) *gorm.DB {
	q := probeBase(tx, f).Select(
		"machine_id, MAX(" + versionExpr + ") AS version, " +
			"GROUP_CONCAT(DISTINCT db_ip ORDER BY db_ip SEPARATOR ',') AS ips, " +
			"COUNT(DISTINCT " + instanceKeyExpr + ") AS instances, MAX(report_timestamp) AS last_report")

	if afterMachineID != "" {
		q = q.Where("machine_id > ?", afterMachineID)
	}

	q = q.Group("machine_id")
	if f.Version != "" {
		q = q.Having("version = ?", f.Version)
	}

	return q.Order("machine_id").Limit(limit + 1)
}

func probeBase(tx *gorm.DB, f ProbeVersionFilter) *gorm.DB {
	q := tx.Table(hamodel.DbhaDataStatusTableName).Where("probe IS NOT NULL AND deleted_at IS NULL")

	if f.BkCloudID != nil {
		q = q.Where("bk_cloud_id = ?", *f.BkCloudID)
	}

	if f.ActiveWithin > 0 {
		q = q.Where("updated_at >= ?", f.Now.Add(-f.ActiveWithin))
	}

	return q
}

// Summary aggregates reporting instances by db type and recent switches by status.
func (s *Store) Summary(ctx context.Context, f SummaryFilter) (*SummaryStats, error) {
	out := &SummaryStats{}
	err := s.query(ctx, func(tx *gorm.DB) error {
		if err := ReportStatsQuery(tx, f).Find(&out.Reports).Error; err != nil {
			return err
		}

		return SwitchStatsQuery(tx, f).Find(&out.Switches).Error
	})
	if err != nil {
		return nil, err
	}

	return out, nil
}

// ReportStatsQuery counts total and recently active reporting instances per db type.
func ReportStatsQuery(tx *gorm.DB, f SummaryFilter) *gorm.DB {
	return tx.Table(hamodel.DbhaDataStatusTableName).
		Select("db_type_name, COUNT(DISTINCT "+instanceKeyExpr+") AS total, "+
			"COUNT(DISTINCT CASE WHEN updated_at >= ? THEN CONCAT_WS(':', "+instanceKeyExpr+") END) AS active",
			f.Now.Add(-f.ActiveWithin)).
		Where("deleted_at IS NULL").
		Group("db_type_name").Order("db_type_name")
}

// SwitchStatsQuery counts switch records per status, excluding notify records like the switch queue API.
func SwitchStatsQuery(tx *gorm.DB, f SummaryFilter) *gorm.DB {
	action := hamodel.DbSwitchingSnapshotLogFieldAction

	return tx.Table(hamodel.DbSwitchingSnapshotLogTableName).
		Select(hamodel.DbSwitchingSnapshotLogFieldStatus+" AS status, COUNT(*) AS cnt").
		Where(hamodel.DbSwitchingSnapshotLogFieldStartTime+" >= ?", f.Now.Add(-f.SwitchWithin)).
		Where(fmt.Sprintf("(%s IS NULL OR %s != ?)", action, action), hamodel.SnapshotActionTypeNotify.String()).
		Group(hamodel.DbSwitchingSnapshotLogFieldStatus).Order(hamodel.DbSwitchingSnapshotLogFieldStatus)
}
