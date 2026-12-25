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

from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.utils.translation import gettext_lazy as _


class VersionPhase(StrStructuredEnum):
    ALPHA = EnumField("alpha", _("alpha"))
    BETA = EnumField("beta", _("beta"))
    RC = EnumField("rc", _("rc"))
    RELEASE = EnumField("release", _("release"))


class PkgSeries(StrStructuredEnum):
    LATEST = EnumField("latest", _("latest"))  # 通常给周边介质使用, 可以有不同的 phase
    NIGHTLY = EnumField("nightly", _("nightly"))  # 通常给周边介质使用, 灰度系列，不跟 alpha,beta 抢名字了, nightly没有 Phase
