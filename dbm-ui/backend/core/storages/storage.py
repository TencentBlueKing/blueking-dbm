# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import curlify
import requests
from bkstorages.backends import bkrepo
from bkstorages.backends.bkrepo import TIMEOUT_THRESHOLD, BKGenericRepoClient, urljoin
from django.conf import settings
from django.core.files.storage import FileSystemStorage, Storage, get_storage_class
from django.utils.deconstruct import deconstructible
from django.utils.functional import cached_property

from backend.utils.basic import filter_values
from backend.utils.files import md5sum

from . import constants
from .base import BaseStorage
from .file_source import BkJobFileSourceManager

logger = logging.getLogger(__name__)


class MyBKGenericRepoClient(BKGenericRepoClient):
    def list_dir(self, key_prefix: str) -> Tuple[List, List]:
        """
        Lists the contents of the specified path, returning a 2-tuple of lists;
        the first item being directories, the second item being files.
        """
        cur_page = 0
        directories, files = [], []
        while True:
            cur_page += 1
            ds, fs, next_page = self.__list_dir(key_prefix, cur_page=cur_page)
            directories.extend(ds)
            files.extend(fs)
            if not next_page:
                break
        return directories, files

    def __list_dir(self, key_prefix: str, cur_page: int = 1) -> Tuple[List, List, bool]:
        """
        返回更多文件信息
        """
        directories, files = [], []
        client = self.get_client()
        url = urljoin(self.endpoint_url, f"/repository/api/node/page/{self.project}/{self.bucket}/{key_prefix}")
        # NOTE: 按分页查询 bkrepo 的文件数, 1000 是一个经验值, 设置仅可能大的数值是避免发送太多次请求到 bk-repo
        params = {"pageSize": 1000, "PageNumber": cur_page, "includeFolder": True}
        resp = client.get(url, params=params, timeout=TIMEOUT_THRESHOLD)
        data = self._validate_resp(resp)
        total_pages = data["totalPages"]
        for record in data["records"]:
            if record["folder"]:
                directories.append(record)
            else:
                # 返回全部文件信息
                files.append(record)
        return directories, files, (cur_page < total_pages)

    def build_download_url(self, key: str, force_download: bool = False) -> str:
        """构造下载url
        :param str key: 文件完整路径
        :param bool force_download: 如果为true，响应体会添加Content-Disposition，强制浏览器进行下载；不加此参数，浏览器将根据情况展示文件预览
        """
        key = key.lstrip("/")
        download = "true" if force_download else "false"
        url = urljoin(self.endpoint_url, f"/generic/{self.project}/{self.bucket}/{key}/?download={download}")
        return url

    def batch_download(self, paths: List[str]) -> requests.Response:
        """
        返回更多文件信息
        """
        client = self.get_client()
        url = urljoin(self.endpoint_url, f"/generic/batch/{self.project}/{self.bucket}")

        resp = client.get(url, stream=True, json={"paths": paths}, timeout=TIMEOUT_THRESHOLD)
        if not resp.ok:
            logger.error("Request success, but the server rejects the download request.")

        logger.info("Calling BkRepo: %s", curlify.to_curl(resp.request))
        return resp

    def temporary_download(self, path: str, token: str, force_download: bool = True) -> requests.Response:
        """
        凭临时 token 下载单个文件
        不能携带平台账号凭据，否则制品库会以平台身份放行，token 与路径的绑定、时效、次数校验全部失效
        :param path: 文件完整路径
        :param token: create_bkrepo_access_token 签发的临时 token
        :param force_download: 是否强制下载
        """
        key = path.lstrip("/")
        url = urljoin(self.endpoint_url, f"/generic/temporary/download/{self.project}/{self.bucket}/{key}")
        params = {"token": token, "download": "true" if force_download else "false"}
        resp = requests.get(url, params=params, stream=True, timeout=TIMEOUT_THRESHOLD)
        if not resp.ok:
            logger.error("Temporary download rejected by bkrepo, status: %s, path: %s", resp.status_code, path)
        return resp

    def temporary_upload(self, path: str, token: str, content) -> requests.Response:
        """
        凭临时 token 上传单个文件，已存在则覆盖
        与 temporary_download 相同，不能携带平台账号凭据
        :param path: 文件完整路径
        :param token: create_bkrepo_access_token 签发的临时 token
        :param content: 文件内容，bytes 或带 read 方法的流
        """
        key = path.lstrip("/")
        url = urljoin(self.endpoint_url, f"/generic/temporary/upload/{self.project}/{self.bucket}/{key}")
        headers = {"X-BKREPO-OVERWRITE": "true"}
        resp = requests.put(url, params={"token": token}, data=content, headers=headers, timeout=TIMEOUT_THRESHOLD)
        if not resp.ok:
            logger.error("Temporary upload rejected by bkrepo, status: %s, path: %s", resp.status_code, path)
        return resp

    def move_file(self, src_full_path: str, dest_full_path: str, overwrite: bool = False) -> dict:
        """
        在同一制品库仓库内移动文件/目录（制品库原生接口，不产生数据传输）
        :param src_full_path: 源文件完整路径
        :param dest_full_path: 目标文件完整路径
        :param overwrite: 目标已存在时是否覆盖
        """
        client = self.get_client()
        url = urljoin(self.endpoint_url, "/repository/api/node/move")
        data = {
            "srcProjectId": self.project,
            "srcRepoName": self.bucket,
            "srcFullPath": src_full_path,
            "destProjectId": self.project,
            "destRepoName": self.bucket,
            "destFullPath": dest_full_path,
            "overwrite": overwrite,
        }
        resp = client.post(url, json=data, timeout=TIMEOUT_THRESHOLD)
        if not resp.ok:
            logger.error(
                "Move file failed with http status %s, src: %s, dest: %s",
                resp.status_code,
                src_full_path,
                dest_full_path,
            )

        return self._validate_resp(resp)

    def create_bkrepo_access_token(self, paths: List[str], expire_time: int, permits: int) -> dict:
        """
        返回制品库临时凭证
        """
        client = self.get_client()
        url = urljoin(self.endpoint_url, "/generic/temporary/token/create")
        data = {
            "projectId": self.project,
            "repoName": self.bucket,
            "fullPathSet": paths,
            "expireSeconds": expire_time,
            "permits": permits,
            "type": "ALL",
        }
        resp = client.post(url, json=data, timeout=TIMEOUT_THRESHOLD)
        if not resp.ok:
            logger.error("Request success, but the server rejects receive token. ")

        return self._validate_resp(resp)


@deconstructible
class CustomBKRepoStorage(BaseStorage, bkrepo.BKRepoStorage):
    storage_type: str = constants.StorageType.BLUEKING_ARTIFACTORY.value
    location: str = getattr(settings, "BKREPO_LOCATION", "")
    file_overwrite: Optional[bool] = None

    endpoint_url: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    project_id: Optional[str] = None
    bucket: Optional[str] = None

    def __init__(
        self,
        root_path=None,
        username=None,
        password=None,
        project_id=None,
        bucket=None,
        endpoint_url=None,
        file_overwrite=settings.FILE_OVERWRITE,
    ):
        # 类成员变量应该和构造函数解耦，通过 params or default 的形式给构造参数赋值，防止该类被继承扩展时需要覆盖全部的成员默认值
        root_path = root_path or self.location
        self.username = username or settings.BKREPO_USERNAME
        self.password = password or settings.BKREPO_PASSWORD
        self.project_id = project_id or settings.BKREPO_PROJECT
        self.bucket = bucket or settings.BKREPO_BUCKET
        self.endpoint_url = endpoint_url or settings.BKREPO_ENDPOINT_URL

        self.file_overwrite = file_overwrite

        # 根据 MRO 顺序，super() 仅调用 BaseStorage.__init__()，通过显式调用 BKRepoStorage 的初始化函数
        # 获得自定义 BaseStorage 类的重写特性，同时向 BKRepoStorage 注入成员变量
        bkrepo.BKRepoStorage.__init__(
            self,
            root_path=root_path,
            username=self.username,
            password=self.password,
            project_id=self.project_id,
            bucket=self.bucket,
            endpoint_url=self.endpoint_url,
            file_overwrite=self.file_overwrite,
        )

        self.client = MyBKGenericRepoClient(
            bucket=self.bucket,
            project=self.project_id,
            username=self.username,
            password=self.password,
            endpoint_url=self.endpoint_url,
        )

    def path(self, name):
        raise NotImplementedError()

    def batch_download(self, paths: List[str]) -> requests.Response:
        return self.client.batch_download(paths)

    def download_url(self, name, force_download):
        if self.client.is_public:
            return self.client.build_download_url(self._full_path(name), force_download)
        return self.client.generate_presigned_url(self._full_path(name), expires_in=0)

    def get_file_md5(self, file_name: str) -> str:
        if not self.exists(name=file_name):
            raise FileExistsError(f"{self.project_id}/{self.bucket}/{file_name} not exist.")

        file_md5 = self._get_md5_by_listing(file_name)
        if not file_md5:
            # 取不到时显式报错：上层若降级为「无指纹」，校验会静默跳过，必须留下明确线索
            raise ValueError(f"{self.project_id}/{self.bucket}/{file_name} metadata has no valid md5")

        return file_md5

    def _get_md5_by_listing(self, file_name: str) -> Optional[str]:
        """
        按目录列举文件节点，取同名文件的 MD5

        制品库 SDK 未提供查询单个文件摘要的接口，这里复用目录列举的结果，
        与介质同步逻辑（dbm_init/medium/handlers.py）取 md5 的口径保持一致。
        """
        dir_name, base_name = os.path.split(file_name)
        parent_dir = f"/{dir_name.strip('/')}/" if dir_name else "/"

        try:
            _, file_nodes = self.listdir(parent_dir)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning("list dir [%s] for md5 failed: %s", parent_dir, e)
            return None

        for file_node in file_nodes:
            if file_node.get("name") == base_name:
                return self._extract_md5(file_node)

        return None

    @staticmethod
    def _extract_md5(metadata) -> Optional[str]:
        """
        从制品库返回的文件元数据中提取标准 MD5

        制品库不同接口的口径不一致：文件详情接口把摘要放在 md5 字段里，部分响应头则是
        X-Checksum-Md5；分片上传时 ETag 会带 "-N" 后缀，不是标准 MD5，必须排除。
        """
        if metadata is None:
            return None

        if hasattr(metadata, "headers"):
            metadata = metadata.headers

        if not isinstance(metadata, dict):
            try:
                metadata = dict(metadata)
            except (TypeError, ValueError):
                return None

        normalized = {str(key).lower(): value for key, value in metadata.items()}
        for key in ("md5", "x-checksum-md5", "content-md5"):
            value = normalized.get(key)
            if value and re.fullmatch(r"[0-9a-fA-F]{32}", str(value)):
                return str(value).lower()

        return None

    def _handle_file_source_list(
        self, file_source_list: List[Dict[str, Any]], extra_transfer_file_params: Dict[str, Any]
    ) -> List[Dict[str, Any]]:

        # 获取或创建文件源
        file_source_obj = BkJobFileSourceManager.get_or_create_file_source(
            bk_biz_id=extra_transfer_file_params["bk_biz_id"],
            storage_type=self.storage_type,
            credential_type=constants.FileCredentialType.USERNAME_PASSWORD.value,
            credential_auth_info={"credential_username": self.username, "credential_password": self.password},
            access_params={"base_url": self.endpoint_url},
        )

        file_source_with_source_info_list = []
        for file_source in file_source_list:
            # 作业平台要求制品库分发的路径带上 project/bucket 前缀
            file_list = [
                os.path.join(self.project_id, self.bucket) + file_path
                for file_path in file_source.get("file_list", [])
            ]

            file_source_with_source_info_list.append(
                {
                    "file_list": file_list,
                    "file_source_id": file_source_obj.file_source_id,
                    "file_type": constants.StorageType.get_member_value__job_file_type_map()[self.storage_type],
                }
            )

        return file_source_with_source_info_list


@deconstructible
class AdminFileSystemStorage(BaseStorage, FileSystemStorage):
    storage_type = constants.StorageType.FILE_SYSTEM.value
    safe_class = FileSystemStorage
    OS_OPEN_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)

    def __init__(
        self,
        location=None,
        base_url=None,
        file_permissions_mode=None,
        directory_permissions_mode=None,
        file_overwrite=None,
    ):
        FileSystemStorage.__init__(
            self,
            location=location,
            base_url=base_url,
            file_permissions_mode=file_permissions_mode,
            directory_permissions_mode=directory_permissions_mode,
        )

        if file_overwrite is not None and isinstance(file_overwrite, bool):
            self.file_overwrite = file_overwrite

        # 如果文件允许覆盖，去掉 O_CREAT 配置，存在文件打开时不报错
        if self.file_overwrite:
            self.OS_OPEN_FLAGS = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)

    # 重写 path，将 safe_join 替换为 os.path.join，从而满足往「项目根路径」外读写的需求
    # safe_join 仅允许项目根目录以内的读写，具体参考 -> django.utils._os safe_join
    # 本项目的读写控制不存在用户行为，保留safe_mode成员变量，便于切换
    def path(self, name):
        return os.path.join(self.location, name)

    def get_file_md5(self, file_name: str) -> str:
        if not os.path.isfile(file_name):
            raise FileExistsError(f"{file_name} not exist.")
        file_md5 = md5sum(file_name)
        return file_md5

    @cached_property
    def location(self):
        """路径指向 / ，重写前路径指向「项目根目录」"""
        return self.base_location

    def _save(self, name, content):
        # 如果允许覆盖，保存前删除文件
        if self.file_overwrite:
            self.delete(name)
        return super()._save(name, content)

    def _handle_file_source_list(
        self, file_source_list: List[Dict[str, Any]], extra_transfer_file_params: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """
        预处理源文件列表，添加文件源等信息
        :param file_source_list: 源文件
        :param extra_transfer_file_params: transfer_files 的其他参数
        :return: 源文件对象列表
        """

        account = {
            "alias": extra_transfer_file_params.get("account_alias"),
            "id": extra_transfer_file_params.get("account_id"),
        }

        file_source_with_source_info_list = []
        for file_source in file_source_list:
            file_source_with_source_info_list.append(
                {
                    "file_list": file_source.get("file_list", []),
                    "server": {
                        # 添加 NFS 服务器信息
                        "ip_list": [{"bk_cloud_id": settings.DEFAULT_CLOUD_ID, "ip": settings.BKAPP_NFS_IP}]
                    },
                    "account": filter_values(account),
                    "file_type": constants.StorageType.get_member_value__job_file_type_map()[self.storage_type],
                }
            )

        return file_source_with_source_info_list


# 缓存最基础的Storage
_STORAGE_OBJ_CACHE: [str, Storage] = {}


def cache_storage_obj(get_storage_func: Callable[[str, Dict], Storage]):
    """用于Storage 缓存读写的装饰器"""

    def inner(storage_type: Optional[str] = None, *args, **construct_params) -> Storage:
        # 仅默认参数情况下返回缓存
        if not (construct_params or args) and storage_type in _STORAGE_OBJ_CACHE:
            return _STORAGE_OBJ_CACHE[storage_type]

        storage_obj = get_storage_func(storage_type, *args, **construct_params)

        # 仅默认参数情况下写入缓存
        if not (construct_params or args):
            _STORAGE_OBJ_CACHE[storage_type] = storage_obj

        return storage_obj

    return inner


@cache_storage_obj
def get_storage(storage_type: Optional[str] = None, safe: bool = False, **construct_params) -> BaseStorage:
    """
    获取 Storage
    :param storage_type: 文件存储类型，参考 constants.StorageType
    :param safe: 是否启用安全访问，当前项目不存在用户直接指定上传路径的情况，该字段使用默认值即可
    :param construct_params: storage class 构造参数，用于修改storage某些默认行为（写入仓库、base url等）
    :return: Storage实例
    """
    storage_type = storage_type or settings.STORAGE_TYPE
    storage_import_path = settings.STORAGE_TYPE_IMPORT_PATH_MAP.get(storage_type)
    if storage_import_path is None:
        raise ValueError(f"please provide valid storage_type {settings.STORAGE_TYPE_IMPORT_PATH_MAP.values()}")
    storage_class = get_storage_class(import_path=storage_import_path)

    if safe:
        if not hasattr(storage_class, "safe_class"):
            raise ValueError(f"please add safe_class to {storage_class.__name__}")
        return storage_class.safe_class(**construct_params)
    return storage_class(**construct_params)


def get_storage_file_md5(storage: BaseStorage, name: str) -> str:
    """
    获取存储内文件的 MD5 摘要，用于校验文件内容是否被篡改

    两种存储实现的入参口径不一致：
      - 制品库：读对象元数据（X-Checksum-Md5），入参为存储内相对路径
      - 本地文件系统：读取磁盘文件即时计算，入参为磁盘绝对路径
    这里统一按「存储内相对路径」透出，调用方无需感知差异。

    :param storage: storage 实例
    :param name: 存储内的相对路径，如 mysql/sqlfile/1/xxx.sql
    :return: 小写 MD5 字符串，取不到时返回空串
    """
    if storage.storage_type == constants.StorageType.BLUEKING_ARTIFACTORY.value:
        return (storage.get_file_md5(name) or "").lower()

    return (storage.get_file_md5(storage.path(name)) or "").lower()
