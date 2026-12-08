/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

// Package bkrepo TODO
package bkrepo

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"

	util "dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
)

/*
	API: GET /generic/{project}/{repo}/{path}?download=true
	API 名称: download
	功能说明：

	中文：下载通用制品文件
	English：download generic file
	请求体 此接口请求体为空
*/

// BkRepoClient TODO
type BkRepoClient struct {
	Client          *http.Client
	BkRepoProject   string
	BkRepoPubBucket string
	BkRepoEndpoint  string
	BkRepoUser      string
	BkRepoPwd       string
}

// BkRepoRespone TODO
type BkRepoRespone struct {
	Code      int             `json:"code"`
	Message   string          `json:"message"`
	Data      json.RawMessage `json:"data"`
	RequestId string          `json:"request_id"`
}

func (b *BkRepoClient) httpClient() *http.Client {
	if b != nil && b.Client != nil {
		return b.Client
	}
	return http.DefaultClient
}

func (b *BkRepoClient) buildGenericURL(repopath, filename string) (string, error) {
	uri, err := url.JoinPath(b.BkRepoEndpoint, "generic", b.BkRepoProject, b.BkRepoPubBucket, repopath, filename)
	if err != nil {
		return "", err
	}
	logger.Info("uri:%s", uri)
	return uri, nil
}

// Upload 上传文件到制品库
func (b *BkRepoClient) Upload(filepath, filname, repopath string) (*BkRepoRespone, error) {
	return b.UploadWithContext(context.Background(), filepath, filname, repopath)
}

// UploadWithContext 带 context 且复用 b.Client 上传文件到制品库
func (b *BkRepoClient) UploadWithContext(ctx context.Context, filepath, filename, repopath string) (*BkRepoRespone, error) {
	targetURL, err := b.buildGenericURL(repopath, filename)
	if err != nil {
		return nil, err
	}
	return uploadDirectToBkRepo(ctx, b.httpClient(), filepath, targetURL, b.BkRepoUser, b.BkRepoPwd)
}

// Download 从制品库下载文件
//
//	@receiver b
func (b *BkRepoClient) Download(sqlpath, filename, downloaddir string) (err error) {
	return b.DownloadWithContext(context.Background(), sqlpath, filename, downloaddir)
}

// DownloadWithContext 带 context 且复用 b.Client 从制品库下载文件
func (b *BkRepoClient) DownloadWithContext(ctx context.Context, sqlpath, filename, downloaddir string) (err error) {
	if ctx == nil {
		ctx = context.Background()
	}
	baseURI, err := b.buildGenericURL(sqlpath, filename)
	if err != nil {
		return err
	}
	parsedURI, err := url.Parse(baseURI)
	if err != nil {
		return err
	}
	q := parsedURI.Query()
	q.Set("download", "true")
	parsedURI.RawQuery = q.Encode()
	uri := parsedURI.String()
	logger.Info("The download url is %s", uri)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, uri, nil)
	if err != nil {
		return err
	}
	if strings.Contains(filename, "..") {
		return fmt.Errorf("%s there is a risk of path crossing", filename)
	}
	fileAbPath, err := filepath.Abs(path.Join(downloaddir, filename))
	if err != nil {
		return err
	}
	f, err := os.Create(fileAbPath)
	if err != nil {
		return err
	}
	// 原代码未关闭文件句柄，存在句柄泄漏；这里统一在函数退出时关闭
	defer func() { _ = f.Close() }()
	req.SetBasicAuth(b.BkRepoUser, b.BkRepoPwd)
	resp, err := b.httpClient().Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		bs, err := io.ReadAll(resp.Body)
		if err != nil {
			return err
		}
		return fmt.Errorf("respone code is %d,respone body is :%s", resp.StatusCode, string(bs))
	}
	size, err := io.Copy(f, resp.Body)
	if err != nil {
		logger.Error("io.Copy resp.Body to file %s failed: %s", fileAbPath, err.Error())
		return err
	}
	// 确保数据落盘，避免后续计算 md5 时读到未刷盘的内容
	if err = f.Sync(); err != nil {
		logger.Error("sync file %s failed: %s", fileAbPath, err.Error())
		return err
	}
	logger.GetLogger().Info(fmt.Sprintf("Downloaded a file %s with size %d", filename, size))

	// 落盘后再从磁盘读取实际大小，与 io.Copy 返回值对比，定位是否存在写入不完整/被截断
	onDiskSize := util.GetFileSize(fileAbPath)
	logger.Info("download detail: fileAbPath=%s, downloaddir=%s, io.Copy size=%d, on-disk size=%d",
		fileAbPath, downloaddir, size, onDiskSize)

	fileNodeInfo, err := b.QueryFileNodeInfoWithContext(ctx, sqlpath, filename)
	if err != nil {
		return err
	}
	logger.Info("node detail %+v", fileNodeInfo)
	if size != int64(fileNodeInfo.Size) {
		bs, _ := os.ReadFile(fileAbPath)
		logger.Error("size mismatch, downloaded content:\n%s", string(bs))
		return fmt.Errorf("body:%s,current file:%s source file size is inconsistent,current file is:%d,bkrepo file is：%d",
			string(bs), filename, size,
			fileNodeInfo.Size)
	}

	currentFileMd5, err := util.GetFileMd5(fileAbPath)
	if err != nil {
		return err
	}
	logger.Info("md5 check: filename=%s, on-disk size=%d, current md5=%s, bkrepo md5=%s",
		filename, util.GetFileSize(fileAbPath), currentFileMd5, fileNodeInfo.Md5)
	if currentFileMd5 != fileNodeInfo.Md5 {
		// 输出下载到本地的文件实际内容，便于排查为什么 md5 不一致（如内容为空、被覆盖、写入了错误响应体等）
		bs, readErr := os.ReadFile(fileAbPath)
		if readErr != nil {
			logger.Error("read downloaded file %s for debug failed: %s", fileAbPath, readErr.Error())
		} else {
			logger.Error("md5 mismatch, fileAbPath=%s, downloaded file content (size=%d):\n%s",
				fileAbPath, len(bs), string(bs))
		}
		return fmt.Errorf("current file:%s  source file md5 is inconsistent,current file is:%s,bkrepo file is:%s", filename,
			currentFileMd5,
			fileNodeInfo.Md5)
	}
	return nil
}

// FileNodeInfo TODO
type FileNodeInfo struct {
	Name     string            `json:"name"`
	Sha256   string            `json:"sha256"`
	Md5      string            `json:"md5"`
	Size     int               `json:"size"`
	Metadata map[string]string `json:"metadata"`
}

// QueryFileNodeInfo TODO
// QueryMetaData 查询文件元数据信息
//
//	@receiver b
func (b *BkRepoClient) QueryFileNodeInfo(filepath, filename string) (realData FileNodeInfo, err error) {
	return b.QueryFileNodeInfoWithContext(context.Background(), filepath, filename)
}

// QueryFileNodeInfoWithContext 带 context 且复用 b.Client 查询文件元数据信息
func (b *BkRepoClient) QueryFileNodeInfoWithContext(ctx context.Context, filepath, filename string) (realData FileNodeInfo, err error) {
	if ctx == nil {
		ctx = context.Background()
	}
	var baseResp BkRepoRespone
	uri, err := url.JoinPath(b.BkRepoEndpoint, "repository/api/node/detail/", b.BkRepoProject, b.BkRepoPubBucket, filepath,
		filename)
	if err != nil {
		logger.Error("url join path failed %s", err.Error())
		return
	}
	logger.Info("query node detail url %s", uri)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, uri, nil)
	if err != nil {
		return FileNodeInfo{}, err
	}
	req.SetBasicAuth(b.BkRepoUser, b.BkRepoPwd)
	resp, err := b.httpClient().Do(req)
	if err != nil {
		return FileNodeInfo{}, err
	}
	defer resp.Body.Close()
	if err = json.NewDecoder(resp.Body).Decode(&baseResp); err != nil {
		return FileNodeInfo{}, err
	}
	if baseResp.Code != 0 {
		return FileNodeInfo{}, fmt.Errorf("bkrepo Return Code: %d,Messgae:%s", baseResp.Code, baseResp.Message)
	}
	if err = json.Unmarshal([]byte(baseResp.Data), &realData); err != nil {
		return FileNodeInfo{}, err
	}
	return
}

// UploadRespData upload respone data
type UploadRespData struct {
	Sha256           string `json:"sha256"`
	Md5              string `json:"md5"`
	Size             int64  `json:"size"`
	FullPath         string `json:"fullPath"`
	CreateBy         string `json:"createBy"`
	CreateDate       string `json:"createdDate"`
	LastModifiedBy   string `json:"lastModifiedBy"`
	LastModifiedDate string `json:"lastModifiedDate"`
	Folder           bool   `json:"folder"` // 是否为文件夹
	Path             string `json:"path"`
	Name             string `json:"name"`
	ProjectId        string `json:"projectId"`
	RepoName         string `json:"repoName"`
}

// FileServerInfo 文件服务器
type FileServerInfo struct {
	URL      string `json:"url"`      // 制品库地址
	Bucket   string `json:"bucket"`   // 目标bucket
	Password string `json:"password"` // 制品库 password
	Username string `json:"username"` // 制品库 username
	Project  string `json:"project"`  // 制品库 project
}

func newfileUploadRequest(uri string, params map[string]string, paramName, path string) (*http.Request, error) {
	file, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer file.Close()

	body := &bytes.Buffer{}
	writer := multipart.NewWriter(body)
	part, err := writer.CreateFormFile(paramName, filepath.Base(path))
	if err != nil {
		return nil, err
	}
	_, err = io.Copy(part, file)
	if err != nil {
		return nil, err
	}
	for key, val := range params {
		_ = writer.WriteField(key, val)
	}
	err = writer.Close()
	if err != nil {
		return nil, err
	}

	req, err := http.NewRequest(http.MethodPut, uri, body)
	req.Header.Set("Content-Type", writer.FormDataContentType())
	return req, err
}

// UploadDirectToBkRepo TODO
func UploadDirectToBkRepo(filepath string, targetURL string, username string, password string) (*BkRepoRespone, error) {
	return uploadDirectToBkRepo(context.Background(), http.DefaultClient, filepath, targetURL, username, password)
}

func uploadDirectToBkRepo(
	ctx context.Context,
	client *http.Client,
	filepath string,
	targetURL string,
	username string,
	password string,
) (*BkRepoRespone, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	if client == nil {
		client = http.DefaultClient
	}
	logger.Info("start upload files from  %s to %s", filepath, targetURL)
	bodyBuf := bytes.NewBufferString("")
	bodyWriter := multipart.NewWriter(bodyBuf)
	// Prevent path traversal attacks
	if strings.Contains(filepath, "..") {
		return nil, fmt.Errorf("invalid filepath: path traversal detected")
	}
	fh, err := os.Open(filepath)
	if err != nil {
		logger.Info("error opening file")
		return nil, err
	}
	defer func() { _ = fh.Close() }()
	boundary := bodyWriter.Boundary()
	closeBuf := bytes.NewBufferString("")

	requestReader := io.MultiReader(bodyBuf, fh, closeBuf)
	fi, err := fh.Stat()
	if err != nil {
		fmt.Printf("Error Stating file: %s", filepath)
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPut, targetURL, requestReader)
	if err != nil {
		return nil, err
	}
	req.SetBasicAuth(username, password)
	// Set headers for multipart, and Content Length
	req.Header.Set("Content-Type", "multipart/form-data; boundary="+boundary)
	// 文件是否可以被覆盖，默认false
	req.Header.Set("X-BKREPO-OVERWRITE", "True")
	// 文件默认保留半年
	req.Header.Set("X-BKREPO-EXPIRES", "183")
	req.ContentLength = fi.Size() + int64(bodyBuf.Len()) + int64(closeBuf.Len())
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		b, err := io.ReadAll(resp.Body)
		if err != nil {
			return nil, err
		}
		return nil, fmt.Errorf("返回码非200 http code: %d,body:%s\n", resp.StatusCode, string(b))
	}
	var baseResp BkRepoRespone
	if err = json.NewDecoder(resp.Body).Decode(&baseResp); err != nil {
		return nil, err
	}
	return &baseResp, err
}

// UploadFile 上传文件到蓝盾制品库
// filepath:  本地需要上传文件的路径
// targetURL: 仓库文件完整路径
func UploadFile(filepath, targetURL, username, password string, BkCloudId int, DBCloudToken string) (*BkRepoRespone,
	error) {
	logger.Info("start upload files from  %s to %s", filepath, targetURL)
	if BkCloudId == 0 {
		return UploadDirectToBkRepo(filepath, targetURL, username, password)
	}
	req, err := newfileUploadRequest(
		targetURL, map[string]string{
			"bk_cloud_id":    strconv.Itoa(BkCloudId),
			"db_cloud_token": DBCloudToken,
		}, "file", filepath,
	)
	if err != nil {
		logger.Error("new request failed %s", err.Error())
		return nil, err
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	body := &bytes.Buffer{}
	_, err = body.ReadFrom(resp.Body)
	if err != nil {
		logger.Error("read from body failed %s", err.Error())
		return nil, err
	}
	logger.Info("respone body:%s", body.String())
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("返回码非200 %d,Message:%s", resp.StatusCode, body.String())
	}
	var baseResp BkRepoRespone
	if err = json.NewDecoder(body).Decode(&baseResp); err != nil {
		return nil, err
	}
	return &baseResp, err
}
