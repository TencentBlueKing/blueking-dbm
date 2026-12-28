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
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"gorm.io/gorm"
)

const (
	unknownVersion = "(unknown)"

	versionExpr = "COALESCE(NULLIF(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(probe, '$.version')), ''), 'null'), '" +
		unknownVersion + "')"
	instanceKeyExpr  = "bk_cloud_id, db_ip, db_port"
	listCloudIDsExpr = "GROUP_CONCAT(DISTINCT bk_cloud_id ORDER BY bk_cloud_id SEPARATOR ',')"
	listProbeIPsExpr = "COALESCE(SUBSTRING_INDEX(GROUP_CONCAT(" +
		"NULLIF(NULLIF(CAST(ips AS CHAR), ''), 'null') ORDER BY report_timestamp DESC SEPARATOR '|'), '|', 1), '')"
	listDbTypesExpr = "COALESCE(GROUP_CONCAT(DISTINCT NULLIF(db_type_name, '') " +
		"ORDER BY db_type_name SEPARATOR ','), '')"
	listUptimeExpr = "COALESCE(SUBSTRING_INDEX(GROUP_CONCAT(" +
		"NULLIF(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(probe, '$.uptime')), ''), 'null') " +
		"ORDER BY report_timestamp DESC SEPARATOR '|'), '|', 1), '')"
)

// SwitchLogFilter selects switching log lines. Empty strings, zero ids and a nil cloud omit that predicate.
// SwitchID, when set, selects the lines of one switch. Start is inclusive and End is exclusive.
type SwitchLogFilter struct {
	IP          string
	Port        int
	BkBizID     int
	BkCloudID   *int
	SwitchID    string
	ClusterName string
	ClusterID   int
	Level       string
	ActionScope string
	Start       *time.Time
	End         *time.Time
	Like        string
}

// SwitchLogRow is one row of t_db_switching_log.
type SwitchLogRow = hamodel.DbSwitchingLog

// StatusFilter selects status rows. A nil BkCloudID, empty IP or zero port omits that predicate.
type StatusFilter struct {
	BkCloudID   *int
	IP          string
	Port        int
	HarvestType string
	Start       *time.Time
	End         *time.Time
	Like        string
	Raw         bool
}

// StatusListKey is the keyset position of a status list page. A nil key means the first page.
type StatusListKey struct {
	UpdatedAt   time.Time
	MachineID   string
	BkCloudID   int
	IP          string
	Port        int
	HarvestType string
}

// StatusListRow is one status list line without the large JSON columns.
type StatusListRow struct {
	MachineID       string    `gorm:"column:machine_id"       json:"-"`
	BkCloudID       int       `gorm:"column:bk_cloud_id"      json:"bk_cloud_id"`
	DbIp            string    `gorm:"column:db_ip"            json:"db_ip"`
	DbPort          int       `gorm:"column:db_port"          json:"db_port"`
	HarvestType     string    `gorm:"column:harvest_type"     json:"harvest_type"`
	DbTypeName      string    `gorm:"column:db_type_name"     json:"db_type_name"`
	InstanceRole    string    `gorm:"column:instance_role"    json:"instance_role"`
	ReportTimestamp uint64    `gorm:"column:report_timestamp" json:"report_timestamp"`
	UpdatedAt       time.Time `gorm:"column:updated_at"       json:"updated_at"`
}

// StatusRow is one row of t_dbha_status without deleted_at, which may be NULL.
type StatusRow struct {
	MachineID       string                             `gorm:"column:machine_id"       json:"-"`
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
	IP           string
	Start        *time.Time
	End          *time.Time
	Like         string
	Now          time.Time
}

// ProbeVersionStat is one probe version with its probe and instance counts.
type ProbeVersionStat struct {
	Version    string `gorm:"column:version"     json:"version"`
	Machines   int64  `gorm:"column:machines"    json:"machines"`
	Instances  int64  `gorm:"column:instances"   json:"instances"`
	LastReport uint64 `gorm:"column:last_report" json:"last_report"`
}

// ProbeMachine is one probe (machine) with its environment summary and reported version.
type ProbeMachine struct {
	MachineID  string `gorm:"column:machine_id"   json:"-"`
	BkCloudIDs string `gorm:"column:bk_cloud_ids" json:"bk_cloud_id"`
	ProbeIPs   string `gorm:"column:probe_ips"    json:"probe_ips"`
	Version    string `gorm:"column:version"      json:"version"`
	DbTypes    string `gorm:"column:db_types"     json:"db_types"`
	IPs        string `gorm:"column:ips"          json:"ips"`
	Instances  int64  `gorm:"column:instances"    json:"instances"`
	Uptime     string `gorm:"column:uptime"       json:"uptime,omitempty"`
	LastReport uint64 `gorm:"column:last_report"  json:"last_report"`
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
	Start        *time.Time
	End          *time.Time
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

// SwitchLogsQuery builds the keyset query. IP, port, business and cloud predicates are optional.
// With an IP and port it can use idx_ip_port; otherwise it walks the primary key from newest to oldest.
func SwitchLogsQuery(tx *gorm.DB, f SwitchLogFilter, beforeID int64, limit int) *gorm.DB {
	q := tx.Model(&hamodel.DbSwitchingLog{})
	start := normalizeFilterTime(f.Start)
	end := normalizeFilterTime(f.End)

	if f.SwitchID != "" {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldSwitchID), f.SwitchID)
	}

	if f.IP != "" {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldDbIP), f.IP)
	}

	if f.Port > 0 {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldDbPort), f.Port)
	}

	if f.BkBizID != 0 {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldBkBizID), f.BkBizID)
	}

	if f.BkCloudID != nil {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldBkCloudID), *f.BkCloudID)
	}

	if f.ClusterName != "" {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldClusterName), f.ClusterName)
	}

	if f.ClusterID > 0 {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldClusterID), f.ClusterID)
	}

	if f.Level != "" {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldLevel), f.Level)
	}

	if f.ActionScope != "" {
		q = q.Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingLogFieldActionScope), f.ActionScope)
	}

	if start != nil {
		q = q.Where(fmt.Sprintf("%s >= ?", hamodel.DbSwitchingLogFieldCreatedTime), *start)
	}

	if end != nil {
		q = q.Where(fmt.Sprintf("%s < ?", hamodel.DbSwitchingLogFieldCreatedTime), *end)
	}

	q = applyLike(q, f.Like, switchLogLikeExprs...)

	if beforeID > 0 {
		q = q.Where(fmt.Sprintf("%s < ?", hamodel.DbSwitchingLogFieldID), beforeID)
	}

	return q.Order(hamodel.DbSwitchingLogFieldID + " DESC").Limit(limit + 1)
}

// SwitchLogsForSnapshot resolves a snapshot id to switch_id and lists that switch's log lines.
// An unknown snapshot returns no rows. Both statements share one read-only transaction.
func (s *Store) SwitchLogsForSnapshot(ctx context.Context, snapshotID int, f SwitchLogFilter, beforeID int64,
	limit int) ([]SwitchLogRow, error) {
	var rows []SwitchLogRow
	err := s.query(ctx, func(tx *gorm.DB) error {
		var snap hamodel.DbSwitchingSnapshotLog
		findErr := tx.Model(&hamodel.DbSwitchingSnapshotLog{}).
			Select(hamodel.DbSwitchingSnapshotLogFieldSwitchID).
			Where(fmt.Sprintf("%s = ?", hamodel.DbSwitchingSnapshotLogFieldID), snapshotID).
			Take(&snap).Error
		if findErr != nil {
			if errors.Is(findErr, gorm.ErrRecordNotFound) {
				return nil
			}
			return findErr
		}

		if snap.SwitchID == "" {
			return nil
		}

		f.SwitchID = snap.SwitchID

		return SwitchLogsQuery(tx, f, beforeID, limit).Find(&rows).Error
	})

	return rows, err
}

// InstanceStatus returns the newest row of each cloud and harvest type for one address.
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
		Where("db_ip = ? AND db_port = ? AND deleted_at IS NULL", f.IP, f.Port)
	q = applyStatusInstanceFilters(q, f)

	return q.Order("updated_at DESC, machine_id DESC")
}

// StatusList returns up to limit+1 recent status rows, newest updated_at first.
func (s *Store) StatusList(ctx context.Context, f StatusFilter, key *StatusListKey,
	limit int) ([]StatusListRow, error) {
	var rows []StatusListRow
	err := s.query(ctx, func(tx *gorm.DB) error {
		return StatusListQuery(tx, f, key, limit).Find(&rows).Error
	})

	return rows, err
}

// StatusListQuery lists status rows by idx_updated_at without the large JSON columns.
func StatusListQuery(tx *gorm.DB, f StatusFilter, key *StatusListKey, limit int) *gorm.DB {
	q := tx.Table(hamodel.DbhaDataStatusTableName).
		Select("machine_id", "bk_cloud_id", "db_ip", "db_port", "harvest_type", "db_type_name",
			"instance_role", "report_timestamp", "updated_at").
		Where("deleted_at IS NULL")
	q = applyStatusFilters(q, f)

	if key != nil {
		q = q.Where("(updated_at, machine_id, bk_cloud_id, db_ip, db_port, harvest_type) < (?, ?, ?, ?, ?, ?)",
			key.UpdatedAt, key.MachineID, key.BkCloudID, key.IP, key.Port, key.HarvestType)
	}

	return q.Order("updated_at DESC, machine_id DESC, bk_cloud_id DESC, db_ip DESC, db_port DESC, harvest_type DESC").
		Limit(limit + 1)
}

func applyStatusFilters(q *gorm.DB, f StatusFilter) *gorm.DB {
	if f.IP != "" {
		q = q.Where("db_ip = ?", f.IP)
	}

	if f.Port > 0 {
		q = q.Where("db_port = ?", f.Port)
	}

	return applyStatusListFilters(q, f)
}

func applyStatusListFilters(q *gorm.DB, f StatusFilter) *gorm.DB {
	return applyLike(applyStatusSharedFilters(q, f), f.Like, statusListLikeExprs...)
}

func applyStatusInstanceFilters(q *gorm.DB, f StatusFilter) *gorm.DB {
	q = applyStatusSharedFilters(q, f)
	exprs := statusInstanceLikeExprs
	if f.Raw {
		exprs = make([]string, 0, len(statusInstanceLikeExprs)+len(statusRawLikeExprs))
		exprs = append(exprs, statusInstanceLikeExprs...)
		exprs = append(exprs, statusRawLikeExprs...)
	}

	return applyLike(q, f.Like, exprs...)
}

func applyStatusSharedFilters(q *gorm.DB, f StatusFilter) *gorm.DB {
	start := normalizeFilterTime(f.Start)
	end := normalizeFilterTime(f.End)

	if f.BkCloudID != nil {
		q = q.Where("bk_cloud_id = ?", *f.BkCloudID)
	}

	if f.HarvestType != "" {
		q = q.Where("harvest_type = ?", f.HarvestType)
	}

	if start != nil {
		q = q.Where("report_timestamp >= ?", start.Unix())
	}

	if end != nil {
		q = q.Where("report_timestamp < ?", end.Unix())
	}

	return q
}

// SnapshotListFilter narrows the default switch snapshot list. Nil times omit that predicate.
type SnapshotListFilter struct {
	Start *time.Time
	End   *time.Time
}

type snapshotInstances = hamodel.JSON[[]*hamodel.SwitchingSnapshotInstance]

// SnapshotRow is one switch snapshot without the large strategy JSON columns.
type SnapshotRow struct {
	ID           uint                                 `gorm:"column:id"            json:"id"`
	BkBizID      int                                  `gorm:"column:bk_biz_id"     json:"bk_biz_id"`
	BkCloudID    int                                  `gorm:"column:bk_cloud_id"   json:"bk_cloud_id"`
	Instances    snapshotInstances                    `gorm:"column:instances"     json:"instances"`
	Reason       string                               `gorm:"column:reason"        json:"reason"`
	Result       string                               `gorm:"column:result"        json:"result"`
	Status       hamodel.DbSwitchingSnapshotLogStatus `gorm:"column:status"        json:"status"`
	StartTime    *time.Time                           `gorm:"column:start_time"    json:"start_time"`
	FinishedTime *time.Time                           `gorm:"column:finished_time" json:"finished_time"`
}

// Snapshots returns up to limit+1 switch snapshots older than beforeID, excluding notify.
func (s *Store) Snapshots(ctx context.Context, f SnapshotListFilter, beforeID int64, limit int) ([]SnapshotRow, error) {
	var rows []SnapshotRow
	err := s.query(ctx, func(tx *gorm.DB) error {
		return SnapshotsQuery(tx, f, beforeID, limit).Find(&rows).Error
	})

	return rows, err
}

// SnapshotsQuery lists switch snapshots by descending id. strategies and origin_instances are not selected.
func SnapshotsQuery(tx *gorm.DB, f SnapshotListFilter, beforeID int64, limit int) *gorm.DB {
	action := hamodel.DbSwitchingSnapshotLogFieldAction
	start := normalizeFilterTime(f.Start)
	end := normalizeFilterTime(f.End)
	q := tx.Table(hamodel.DbSwitchingSnapshotLogTableName).
		Select("id", "bk_biz_id", "bk_cloud_id", "instances", "status", "result", "reason", "start_time",
			"finished_time").
		Where(fmt.Sprintf("(%s IS NULL OR %s != ?)", action, action), hamodel.SnapshotActionTypeNotify.String())

	if start != nil {
		q = q.Where(hamodel.DbSwitchingSnapshotLogFieldStartTime+" > ?", *start)
	}

	if end != nil {
		q = q.Where(hamodel.DbSwitchingSnapshotLogFieldFinishedTime+" < ?", *end)
	}

	if beforeID > 0 {
		q = q.Where(hamodel.DbSwitchingSnapshotLogFieldID+" < ?", beforeID)
	}

	return q.Order(hamodel.DbSwitchingSnapshotLogFieldID + " DESC").Limit(limit + 1)
}

func latestPerHarvestType(rows []StatusRow) []StatusRow {
	sorted := append([]StatusRow(nil), rows...)
	sort.SliceStable(sorted, func(i, j int) bool {
		if sorted[i].UpdatedAt.Equal(sorted[j].UpdatedAt) {
			return sorted[i].MachineID > sorted[j].MachineID
		}

		return sorted[i].UpdatedAt.After(sorted[j].UpdatedAt)
	})

	seen := make(map[string]struct{}, len(sorted))
	out := make([]StatusRow, 0, len(sorted))
	for _, r := range sorted {
		key := fmt.Sprintf("%d\x00%s", r.BkCloudID, r.HarvestType)
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}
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

	q = q.Group("version").Order("version")

	return applyLikeHaving(q, aggregateHavingLike, f.Like, aggregateLikeExprs...)
}

// ProbeMachines returns up to limit+1 probes with machine_id above afterMachineID.
func (s *Store) ProbeMachines(ctx context.Context, f ProbeVersionFilter, afterMachineID string,
	limit int) ([]ProbeMachine, error) {
	var rows []ProbeMachine
	err := s.query(ctx, func(tx *gorm.DB) error {
		return ProbeMachinesQuery(tx, f, afterMachineID, limit).Find(&rows).Error
	})
	for i := range rows {
		rows[i].ProbeIPs = formatProbeIPs(rows[i].ProbeIPs)
	}

	return rows, err
}

// ProbeMachinesQuery builds the keyset query grouped by machine_id.
func ProbeMachinesQuery(tx *gorm.DB, f ProbeVersionFilter, afterMachineID string, limit int) *gorm.DB {
	q := probeBase(tx, f).Select(
		"machine_id, " + listCloudIDsExpr + " AS bk_cloud_ids, " +
			listProbeIPsExpr + " AS probe_ips, MAX(" + versionExpr + ") AS version, " +
			listDbTypesExpr + " AS db_types, " +
			"GROUP_CONCAT(DISTINCT db_ip ORDER BY db_ip SEPARATOR ',') AS ips, " +
			"COUNT(DISTINCT " + instanceKeyExpr + ") AS instances, " +
			listUptimeExpr + " AS uptime, MAX(report_timestamp) AS last_report")

	if afterMachineID != "" {
		q = q.Where("machine_id > ?", afterMachineID)
	}

	q = q.Group("machine_id")
	if f.Version != "" {
		q = q.Having("version = ?", f.Version)
	}

	return applyLikeHaving(q, listHavingLike, f.Like, listLikeExprs...).Order("machine_id").Limit(limit + 1)
}

func formatProbeIPs(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" || trimmed == "null" {
		return ""
	}

	var list []string
	if err := json.Unmarshal([]byte(trimmed), &list); err != nil {
		return trimmed
	}

	seen := make(map[string]struct{}, len(list))
	ips := make([]string, 0, len(list))
	for _, item := range list {
		ip := strings.TrimSpace(item)
		if ip == "" {
			continue
		}
		if _, ok := seen[ip]; ok {
			continue
		}
		seen[ip] = struct{}{}
		ips = append(ips, ip)
	}
	sort.Strings(ips)

	return strings.Join(ips, ",")
}

func probeBase(tx *gorm.DB, f ProbeVersionFilter) *gorm.DB {
	start := normalizeFilterTime(f.Start)
	end := normalizeFilterTime(f.End)
	now := f.Now
	q := tx.Table(hamodel.DbhaDataStatusTableName).Where("probe IS NOT NULL AND deleted_at IS NULL")

	if f.BkCloudID != nil {
		q = q.Where("bk_cloud_id = ?", *f.BkCloudID)
	}

	if f.IP != "" {
		q = q.Where("db_ip = ?", f.IP)
	}

	if start != nil || end != nil {
		if start != nil {
			q = q.Where("report_timestamp >= ?", start.Unix())
		}

		if end != nil {
			q = q.Where("report_timestamp < ?", end.Unix())
		}
	} else if f.ActiveWithin > 0 {
		q = q.Where("report_timestamp >= ?", now.Add(-f.ActiveWithin).Unix())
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
	cond, args := reportActiveWindow(f)

	return tx.Table(hamodel.DbhaDataStatusTableName).
		Select("db_type_name, COUNT(DISTINCT "+instanceKeyExpr+") AS total, "+
			"COUNT(DISTINCT CASE WHEN "+cond+" THEN CONCAT_WS(':', "+instanceKeyExpr+") END) AS active",
			args...).
		Where("deleted_at IS NULL").
		Group("db_type_name").Order("db_type_name")
}

func reportActiveWindow(f SummaryFilter) (string, []any) {
	start := normalizeFilterTime(f.Start)
	end := normalizeFilterTime(f.End)
	if start == nil && end == nil {
		if f.ActiveWithin <= 0 {
			return "1 = 1", nil
		}
		return "report_timestamp >= ?", []any{f.Now.Add(-f.ActiveWithin).Unix()}
	}

	var parts []string
	var args []any

	if start != nil {
		parts = append(parts, "report_timestamp >= ?")
		args = append(args, start.Unix())
	}

	if end != nil {
		parts = append(parts, "report_timestamp < ?")
		args = append(args, end.Unix())
	}

	return strings.Join(parts, " AND "), args
}

// SwitchStatsQuery counts switch records per status, excluding notify records like the switch queue API.
func SwitchStatsQuery(tx *gorm.DB, f SummaryFilter) *gorm.DB {
	action := hamodel.DbSwitchingSnapshotLogFieldAction
	start := normalizeFilterTime(f.Start)
	end := normalizeFilterTime(f.End)
	q := tx.Table(hamodel.DbSwitchingSnapshotLogTableName).
		Select(hamodel.DbSwitchingSnapshotLogFieldStatus + " AS status, COUNT(*) AS cnt")

	if start != nil || end != nil {
		if start != nil {
			q = q.Where(hamodel.DbSwitchingSnapshotLogFieldStartTime+" >= ?", *start)
		}

		if end != nil {
			q = q.Where(hamodel.DbSwitchingSnapshotLogFieldStartTime+" < ?", *end)
		}
	} else {
		q = q.Where(hamodel.DbSwitchingSnapshotLogFieldStartTime+" >= ?", f.Now.Add(-f.SwitchWithin))
	}

	return q.Where(fmt.Sprintf("(%s IS NULL OR %s != ?)", action, action), hamodel.SnapshotActionTypeNotify.String()).
		Group(hamodel.DbSwitchingSnapshotLogFieldStatus).Order(hamodel.DbSwitchingSnapshotLogFieldStatus)
}

func normalizeFilterTime(v *time.Time) *time.Time {
	if v == nil {
		return nil
	}
	normalized := *v

	return &normalized
}
