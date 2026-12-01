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


from django.utils.translation import gettext_lazy as _

from ..exceptions import CoreBaseException


class FilesBaseException(CoreBaseException):
    MODULE_CODE = 3001


class FilesRegisterCredentialError(CoreBaseException):
    MESSAGE = _("注册凭证失败")
    ERROR_CODE = 1


class FilesStorageTypeError(CoreBaseException):
    MESSAGE = _("文件源类型错误")
    ERROR_CODE = 2


class FilesRegisterFileSourceError(CoreBaseException):
    MESSAGE = _("注册文件失败")
    ERROR_CODE = 3


class FilesTransferError(CoreBaseException):
    MESSAGE = _("文件传输失败")
    ERROR_CODE = 4


class StagingFileError(CoreBaseException):
    MESSAGE = _("暂存区文件异常")
    ERROR_CODE = 5


class TemporaryDownloadError(CoreBaseException):
    MESSAGE = _("临时下载文件失败")
    ERROR_CODE = 6


class TemporaryUploadError(CoreBaseException):
    MESSAGE = _("临时上传文件失败")
    ERROR_CODE = 7
