# -*- coding: utf-8 -*-
from django.utils.translation import gettext_lazy as _

from backend.db_meta.exceptions import DBMetaBaseException


class ExecHostNotAvailableException(DBMetaBaseException):
    ERROR_CODE = "027"
    MESSAGE = _("无空闲执行机")
    MESSAGE_TPL = _("云区域 {bk_cloud_id} 地域 {region} 无空闲 ExecHost，请注册机器或等待当前任务结束")
