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

package haapi

// QueryPage limits the number of snapshots before expansion into instance rows.
type QueryPage struct {
	Limit  int `json:"limit"`
	Offset int `json:"offset"`
}

// QueryArgs selects snapshots or log lines for a single instance.
type QueryArgs struct {
	App                string `json:"app"`
	SwID               int    `json:"sw_id"`
	IP                 string `json:"ip"`
	Port               int    `json:"port"`
	SwitchStartTime    string `json:"switch_start_time"`
	SwitchFinishedTime string `json:"switch_finished_time"`
}

// SwitchLogRequest is the request body for switchqueue and switchlogs.
type SwitchLogRequest struct {
	// query args from request.body
	QueryArgs QueryArgs `json:"query_args"`
	// query limit
	PageArgs QueryPage `json:"page_args"`
}

// SwitchQueueItem represents a single instance. UID is the snapshot ID.
type SwitchQueueItem struct {
	UID                uint   `json:"uid"`
	IP                 string `json:"ip"`
	Port               int    `json:"port"`
	ConfirmCheckTime   string `json:"confirm_check_time"`
	DbRole             string `json:"db_role"`
	Status             string `json:"status"`
	SlaveIP            string `json:"slave_ip"`
	SlavePort          int    `json:"slave_port"`
	ConfirmResult      string `json:"confirm_result"`
	SwitchResult       string `json:"switch_result"`
	Remark             string `json:"remark"`
	App                string `json:"app"`
	DbType             string `json:"db_type"`
	IdcID              int    `json:"idc_id"`
	CloudID            int    `json:"cloud_id"`
	Cluster            string `json:"cluster"`
	SwitchStartTime    string `json:"switch_start_time"`
	SwitchFinishedTime string `json:"switch_finished_time"`
	SwitchVersion      string `json:"switch_version"`
}

// SwitchLogItem is a log line. UID is the log ID and SwID is the snapshot ID.
type SwitchLogItem struct {
	UID      uint   `json:"uid"`
	SwID     int    `json:"sw_id"`
	App      string `json:"app"`
	IP       string `json:"ip"`
	Result   string `json:"result"`
	Datetime string `json:"datetime"`
	Comment  string `json:"comment"`
	Port     int    `json:"port"`
}
