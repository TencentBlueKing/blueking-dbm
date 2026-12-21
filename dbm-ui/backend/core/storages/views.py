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
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from backend.bk_web import viewsets
from backend.bk_web.swagger import common_swagger_auto_schema
from backend.core.storages.exceptions import TemporaryUploadError
from backend.core.storages.handlers import StorageHandler
from backend.core.storages.serializers import (
    BatchDownloadFileSerializer,
    BatchFetchFileContentSerializer,
    BatchTokenFileSerializerResponseSerializer,
    CreateTokenSerializer,
    CreateTokenSerializerResponseSerializer,
    DirDownloadSerializer,
    FileSerializer,
    TemporaryDownloadSerializer,
    TemporaryUploadSerializer,
)
from backend.iam_app.handlers.drf_perm.storage import StoragePermission
from backend.utils.http import SizedStream

SWAGGER_TAG = "storage"


class StorageViewSet(viewsets.SystemViewSet):
    action_permission_map = {("temporary_download", "temporary_upload"): []}

    def get_default_permission_class(self):
        return [StoragePermission()]

    @common_swagger_auto_schema(
        operation_summary=_("批量获取文件内容"), request_body=BatchFetchFileContentSerializer(), tags=[SWAGGER_TAG]
    )
    @action(methods=["POST"], detail=False, serializer_class=BatchFetchFileContentSerializer)
    def batch_fetch_file_content(self, request):
        file_path_list = self.params_validate(self.get_serializer_class())["file_path_list"]
        return Response(StorageHandler().batch_fetch_file_content(file_path_list=file_path_list))

    @common_swagger_auto_schema(
        operation_summary=_("批量下载文件"), request_body=BatchDownloadFileSerializer(), tags=[SWAGGER_TAG]
    )
    @action(methods=["POST"], detail=False, serializer_class=BatchDownloadFileSerializer)
    def batch_download(self, request):
        file_path_list = self.params_validate(self.get_serializer_class())["file_path_list"]
        return StorageHandler().batch_download(file_path_list)

    @common_swagger_auto_schema(
        operation_summary=_("临时下载文件"),
        query_serializer=TemporaryDownloadSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(
        methods=["GET"],
        detail=False,
        serializer_class=TemporaryDownloadSerializer,
        url_path=r"generic/temporary/download/(?P<project>[\.\w-]+)/(?P<repo>[\.\w-]+)/(?P<path>[\./\w-]+)",
    )
    def temporary_download(self, request, *args, **kwargs):
        # core/urls.py 单独注册的路由不带 action 的 serializer_class，需显式指定
        data = self.params_validate(TemporaryDownloadSerializer)
        return StorageHandler().temporary_download(
            project=kwargs["project"],
            repo=kwargs["repo"],
            path=kwargs["path"],
            token=data["token"],
            force_download=data["download"],
        )

    @common_swagger_auto_schema(
        operation_summary=_("临时上传文件"),
        query_serializer=TemporaryUploadSerializer(),
        tags=[SWAGGER_TAG],
    )
    def temporary_upload(self, request, *args, **kwargs):
        """路由在 core/urls.py 中单独注册"""
        data = self.params_validate(TemporaryUploadSerializer, init_params=request.query_params)
        content = SizedStream(request.stream, int(request.META.get("CONTENT_LENGTH") or 0))
        try:
            return StorageHandler().temporary_upload(
                project=kwargs["project"],
                repo=kwargs["repo"],
                path=kwargs["path"],
                token=data["token"],
                content=content,
            )
        except TemporaryUploadError as err:
            # 前端按 HTTP 状态码判断上传结果，不能按平台惯例返回 200
            return Response(
                {"result": False, "code": err.code, "data": None, "message": err.message},
                status=status.HTTP_400_BAD_REQUEST,
            )

    @common_swagger_auto_schema(operation_summary=_("获取文件内容"), query_serializer=FileSerializer(), tags=[SWAGGER_TAG])
    @action(methods=["GET"], detail=False, serializer_class=FileSerializer)
    def fetch_file_content(self, request):
        file_path = self.params_validate(self.get_serializer_class())["file_path"]
        return Response(StorageHandler().batch_fetch_file_content(file_path_list=[file_path])[0])

    @common_swagger_auto_schema(operation_summary=_("删除文件"), request_body=FileSerializer(), tags=[SWAGGER_TAG])
    @action(methods=["DELETE"], detail=False, serializer_class=FileSerializer)
    def delete_file(self, request):
        file_path = self.params_validate(self.get_serializer_class())["file_path"]
        return Response(StorageHandler().delete_file(file_path=file_path))

    @common_swagger_auto_schema(
        operation_summary=_("获取临时凭证"),
        request_body=CreateTokenSerializer(),
        tags=[SWAGGER_TAG],
        responses={status.HTTP_200_OK: CreateTokenSerializerResponseSerializer()},
    )
    @action(methods=["POST"], detail=False, serializer_class=CreateTokenSerializer)
    def create_bkrepo_access_token(self, request):
        file_path = self.params_validate(self.get_serializer_class())["file_path"]
        return Response(StorageHandler().create_bkrepo_access_token(path=file_path))

    @common_swagger_auto_schema(
        operation_summary=_("批量获取临时凭证"),
        request_body=BatchDownloadFileSerializer(),
        tags=[SWAGGER_TAG],
        responses={status.HTTP_200_OK: BatchTokenFileSerializerResponseSerializer()},
    )
    @action(methods=["POST"], detail=False, serializer_class=BatchDownloadFileSerializer)
    def batch_create_bkrepo_access_token(self, request):
        file_path_list = self.params_validate(self.get_serializer_class())["file_path_list"]
        return Response(StorageHandler().batch_create_bkrepo_access_token(file_path_list=file_path_list))

    @common_swagger_auto_schema(
        operation_summary=_("指定目录下载（返回下载链接）"),
        request_body=DirDownloadSerializer(),
        tags=[SWAGGER_TAG],
    )
    @action(methods=["POST"], detail=False, serializer_class=DirDownloadSerializer, pagination_class=None)
    def download_dirs(self, requests, *args, **kwargs):
        data = self.params_validate(self.get_serializer_class())
        return Response(StorageHandler().download_dirs(data["file_path_list"], data["force_download"]))
