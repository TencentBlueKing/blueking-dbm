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
import datetime
import json
import logging
import os
import subprocess

from bk_notice_sdk import config as notice_config
from bk_notice_sdk.views import api_call
from blueapps.account.models import User
from django.conf import settings
from django.core.management import call_command
from django.http import HttpRequest
from django.utils import timezone

from backend import env
from backend.bk_dataview.grafana.views import SwitchOrgView
from backend.components import BKMonitorV3Api, CCApi
from backend.components import ItsmApiAdapter as ItsmApi
from backend.components import JobApi
from backend.components.constants import SSL_KEY
from backend.components.dbconfig.sync_dbconfig import sync_dbconfig
from backend.components.mysql_backup.client import MysqlBackupApi
from backend.components.utils.handlers import get_admin_user
from backend.configuration.constants import DBM_REPORT_INITIAL_VALUE, SystemSettingsEnum
from backend.configuration.models.system import SystemSettings
from backend.core.storages.constants import FileCredentialType, StorageType
from backend.core.storages.file_source import BkJobFileSourceManager
from backend.core.storages.storage import get_storage
from backend.db_meta.models import AppMonitorTopo
from backend.db_monitor.utils import create_bklog_collector, create_bkmonitor_action
from backend.db_services.cmdb.biz import get_or_create_pending_module, get_or_create_resource_module
from backend.db_services.ipchooser.constants import DEFAULT_CLOUD
from backend.dbm_init.constants import CC_APP_ABBR_ATTR, CC_HOST_DBM_ATTR
from backend.exceptions import ApiError
from backend.iam_app.dataclass import generate_iam_migration_json, migrate_iamv4_model
from backend.utils.time import datetime2str

logger = logging.getLogger("root")


class Services:
    """
    相关服务的初始化操作
    """

    @staticmethod
    def auto_create_itsm_service() -> int:
        """
        创建/更新 bk dbm的itsm服务
        """

        project_key = env.BK_ITSM_PROJECT_KEY
        dbm_catalog_name = "bk_dbm"

        try:
            with open("backend/dbm_init/json_files/itsm/itsm_dbm.json", "r") as f:
                dbm_service_json = json.load(f)
        except FileNotFoundError as e:
            raise Exception("服务json文件不存在，请确保json文件存在后进行创建/更新itsm服务, err: %s", e)

        # 查询dbm服务目录的id，如果不存在则创建服务目录
        catalogs_data = ItsmApi.get_service_catalogs({"project_key": project_key}, use_admin=True)[0]
        root_id = catalogs_data["id"]
        children_catalogs_map = {data["name"]: data["id"] for data in catalogs_data["children"]}
        dbm_catalog_id = children_catalogs_map.get(dbm_catalog_name)
        if dbm_catalog_name not in children_catalogs_map.keys():
            dbm_catalog_data = ItsmApi.create_service_catalog(
                {"project_key": project_key, "parent__id": root_id, "name": dbm_catalog_name}, use_admin=True
            )
            dbm_catalog_id = dbm_catalog_data["id"]

        # 在服务目录中查询服务列表
        services_data = ItsmApi.get_services({"project_key": project_key, "catalog_id": dbm_catalog_id})
        children_services_map = {data["name"]: data["id"] for data in services_data}

        # 对服务进行创建/更新
        dbm_service_json["project_key"] = project_key
        dbm_service_json["catalog_id"] = dbm_catalog_id
        if dbm_service_json.get("owners") == "admin":
            dbm_service_json["owners"] = get_admin_user()
        dbm_service_name = dbm_service_json["name"]

        for_update = dbm_service_json.pop("for_update", False)
        approve_key = dbm_service_json.pop("approve_key")
        remark_key = dbm_service_json.pop("remark_key")

        dbm_service_id = 0

        try:
            if dbm_service_name not in children_services_map.keys():
                # 服务不存在则创建服务
                dbm_service_id = ItsmApi.import_service(params=dbm_service_json, use_admin=True)["id"]
                logger.info("itsm服务创建成功，服务id为: %s", dbm_service_id)
            elif for_update:
                # 服务存在则更新服务
                dbm_service_id = children_services_map[dbm_service_name]
                dbm_service_json["id"] = dbm_service_id
                ItsmApi.update_service(params=dbm_service_json, use_admin=True)
                logger.info("itsm服务更新成功，服务id为: %s", dbm_service_id)
        except ApiError as e:
            raise Exception("服务创建/更新失败，请联系管理员。错误信息: %s", e)

        # 更新到系统配置中
        if dbm_service_id:
            SystemSettings.insert_setting_value(key=SystemSettingsEnum.BK_ITSM_SERVICE_ID, value=str(dbm_service_id))
            SystemSettings.insert_setting_value(key=SystemSettingsEnum.ITSM_APPROVAL_KEY, value=approve_key)
            SystemSettings.insert_setting_value(key=SystemSettingsEnum.ITSM_REMARK_KEY, value=remark_key)
            logger.info("服务创建/更新成功")
        else:
            logger.info("本次更新跳过...")
        return dbm_service_id

    @staticmethod
    def auto_create_itsm_v4_service():
        """
        创建/迁移 bk dbm 的 ITSM V4 系统流程
        """

        file_name = "system_bk-dbm-itsm-v4.json"
        file_path = os.path.join(settings.BASE_DIR, "backend", "dbm_init", "json_files", "itsm", file_name)

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                system_json = json.load(f)
        except FileNotFoundError as e:
            raise Exception("ITSM V4系统流程json文件不存在，请确认json文件存在后再进行创建/迁移, err: %s", e)

        system_id = system_json["system"]["code"]
        workflow_key = next(iter(system_json["key_mapping"]["workflows"].keys()))
        system_id_setting_key = SystemSettingsEnum.ITSM_V4_SYSTEM_ID.value
        workflow_key_setting_key = SystemSettingsEnum.ITSM_V4_WORKFLOW_KEY.value

        if (
            SystemSettings.objects.filter(key=system_id_setting_key).exists()
            and SystemSettings.objects.filter(key=workflow_key_setting_key).exists()
        ):
            logger.info("ITSM V4系统流程配置已存在，本次迁移跳过...")
            return {
                "system_id": SystemSettings.get_setting_value(system_id_setting_key),
                "workflow_key": SystemSettings.get_setting_value(workflow_key_setting_key),
            }

        try:
            with open(file_path, "rb") as f:
                result = ItsmApi.migrate_system(params={"file": f})
        except ApiError as e:
            raise Exception("ITSM V4系统流程创建/迁移失败，请联系管理员。错误信息: %s", e)

        SystemSettings.insert_setting_value(key=system_id_setting_key, value=system_id)
        SystemSettings.insert_setting_value(key=workflow_key_setting_key, value=workflow_key)

        logger.info("ITSM V4系统流程创建/迁移成功，system_id: %s, workflow_key: %s", system_id, workflow_key)
        return result

    @staticmethod
    def auto_create_bklog_service(startswith: str = "") -> bool:
        """
        创建/更新 日志平台 采集项
        """
        create_bklog_collector(startswith=startswith)
        return True

    @staticmethod
    def init_cc_dbm_meta(bk_biz_id=env.DBA_APP_BK_BIZ_ID):

        # 初始化主机自定义属性，用于system数据拷贝
        logger.info("[%s] init cc biz custom field <%s> for monitor's dbm_system copy.", bk_biz_id, CC_HOST_DBM_ATTR)
        model_attrs = CCApi.search_object_attribute(
            {
                "bk_biz_id": bk_biz_id,
                "bk_obj_id": "host",
            },
            use_admin=True,
        )

        exist_dbm_attr = [attr for attr in model_attrs if attr["bk_property_id"] == CC_HOST_DBM_ATTR]
        if exist_dbm_attr:
            logger.info("skip exist dbm attr in host model")
            return True
        resp = CCApi.create_biz_custom_field(
            {
                "bk_biz_id": bk_biz_id,
                "bk_obj_id": "host",
                "bk_property_name": CC_HOST_DBM_ATTR,
                "bk_property_id": CC_HOST_DBM_ATTR,
                "bk_property_group": "default",
                "unit": "",
                "placeholder": "dbm专用字段",
                "bk_property_type": "longchar",
                # 必须为True，否则字段只读
                "editable": True,
                "isrequired": False,
                "option": "",
            },
            use_admin=True,
            raw=True,
        )
        if resp.get("result"):
            return

        # 已经存在，忽略即可
        if resp.get("code") in [CCApi.ErrorCode.CUSTOM_FIELD_ALREADY_EXISTS, CCApi.ErrorCode.TASK_ALREADY_EXISTS]:
            logger.warning(f"create_biz_custom_field({CC_HOST_DBM_ATTR}), resp:{resp}")
        else:
            raise ApiError(f"create_biz_custom_field({CC_HOST_DBM_ATTR}) error, resp:{resp}")

    @staticmethod
    def auto_create_bkcc_service() -> bool:
        """初始化cc配置:
        - 主机模型增加dbm_meta自定义字段
        - 业务模型增加db_app_abbr字段
        - 初始化cc拓扑
        - 初始化临时中转拓扑
        """

        # 初始化DB业务拓扑
        logger.info("init cc topo for monitor discover.")
        AppMonitorTopo.init_topo()

        # 初始化db的管理集群和相关模块
        get_or_create_resource_module()
        get_or_create_pending_module()

        # 初始化主机自定义属性，用于system数据拷贝
        Services.init_cc_dbm_meta()

        # 为业务模型增加dbm_app_abbr字段
        logger.info("init cc db_app_abbr for english app")
        model_attrs = CCApi.search_object_attribute(
            {
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                "bk_obj_id": "biz",
            },
            use_admin=True,
        )
        exist_dbm_attr = [attr for attr in model_attrs if attr["bk_property_id"] == CC_APP_ABBR_ATTR]
        if exist_dbm_attr:
            logger.warning("skip exist dbm attr in biz model")
            return True

        CCApi.create_object_attribute(
            {
                "bk_obj_id": "biz",
                "bk_property_name": CC_APP_ABBR_ATTR,
                "bk_property_id": CC_APP_ABBR_ATTR,
                "bk_property_group": "default",
                "unit": "",
                "placeholder": "",
                "bk_property_type": "singlechar",
                "editable": True,
                "isrequired": False,
                "option": "^[A-Za-z0-9_-]+$",
            },
            use_admin=True,
        )

        logger.warning("create dbm attr in biz model success")

        return True

    @staticmethod
    def init_custom_metric_and_event():
        """初始化自定义指标和采集项"""

        custom_name = "dbm_report_channel"
        logger.info("init_custom_metric_and_event: create metric/event channel for dbmon and mysqlcrond")

        # 自定义指标
        res = BKMonitorV3Api.custom_time_series(
            {
                "search_key": custom_name,
                "page": 1,
                "page_size": 10,
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            }
        )
        if res.get("total") > 0:
            logger.info("init_custom_metric_and_event: dbm metric exists, skip create")
            time_series_group_id = res["list"][0]["time_series_group_id"]
        else:
            res_custom_time_series = BKMonitorV3Api.create_custom_time_series(
                {
                    "name": custom_name,
                    "scenario": "component",
                    "data_label": custom_name,
                    "is_platform": True,
                    "protocol": "json",
                    "desc": "for dbmon and mysqlcrond",
                    "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                }
            )
            time_series_group_id = res_custom_time_series["time_series_group_id"]
            logger.info(res_custom_time_series)

        # 更新dataid和token
        res = BKMonitorV3Api.custom_time_series_detail(
            {"time_series_group_id": time_series_group_id, "bk_biz_id": env.DBA_APP_BK_BIZ_ID}
        )
        DBM_REPORT_INITIAL_VALUE["metric"].update(
            {
                "data_id": res["bk_data_id"],
                "token": res["access_token"],
            }
        )

        # 自定义事件
        res = BKMonitorV3Api.query_custom_event_group(
            {
                "search_key": custom_name,
                "page": 1,
                "page_size": 10,
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            }
        )
        if res.get("total") > 0:
            bk_event_group_id = res["list"][0]["bk_event_group_id"]
            logger.info("init_custom_metric_and_event: dbm event exists, skip create")
        else:
            res_custom_event = BKMonitorV3Api.create_custom_event_group(
                {
                    "name": custom_name,
                    "scenario": "component",
                    "data_label": custom_name,
                    "is_platform": True,
                    "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
                }
            )
            bk_event_group_id = res_custom_event["bk_event_group_id"]
            logger.info(res_custom_event)

        # 更新dataid和token
        logger.info(
            "init_custom_metric_and_event: time_series_group_id=%s, bk_event_group_id=%s",
            time_series_group_id,
            bk_event_group_id,
        )
        # TODO: 监控提供的是页面接口，需要提供时间范围查询详情
        end = datetime.datetime.now(timezone.utc)
        start = end - datetime.timedelta(hours=1)
        res = BKMonitorV3Api.get_custom_event_group(
            {
                "time_range": "{} -- {}".format(datetime2str(start), datetime2str(end)),
                "bk_event_group_id": bk_event_group_id,
                "bk_biz_id": env.DBA_APP_BK_BIZ_ID,
            }
        )
        DBM_REPORT_INITIAL_VALUE["event"].update(
            {
                "data_id": res["bk_data_id"],
                "token": res["access_token"],
            }
        )

        # 上报地址
        proxies = BKMonitorV3Api.proxy_host_info({"bk_biz_id": env.DBA_APP_BK_BIZ_ID})
        for proxy in proxies:
            if proxy["bk_cloud_id"] == DEFAULT_CLOUD:
                DBM_REPORT_INITIAL_VALUE["proxy"] = f'http://{proxy["ip"]}:{proxy["port"]}/v2/push/'
                break

        logger.info("init_custom_metric_and_event: %s", DBM_REPORT_INITIAL_VALUE)
        SystemSettings.objects.update_or_create(
            defaults={
                "value": DBM_REPORT_INITIAL_VALUE,
                "type": "dict",
                "creator": "system",
                "updater": "system",
            },
            key=SystemSettingsEnum.BKM_DBM_REPORT.value,
        )

    @staticmethod
    def auto_create_bkmonitor_alarm() -> bool:
        """初始化bkmonitor配置"""
        from backend.db_monitor.models import CollectInstance, MonitorPolicy

        logger.info("auto_create_bkmonitor_service")

        callback_actions = create_bkmonitor_action()

        # 加载采集策略
        CollectInstance.sync_collect_strategy()

        # 加载告警策略
        MonitorPolicy.sync_plat_monitor_policy(callback_actions=callback_actions)

        return True

    @staticmethod
    def auto_create_bkmonitor_channel() -> bool:
        """初始化自定义上报通道"""

        Services.init_custom_metric_and_event()
        Services.auto_init_bkm_dbm_token()

        return True

    @staticmethod
    def auto_init_grafana() -> bool:
        request = HttpRequest()
        user = User.objects.filter(is_superuser=True).first()
        if user is None:
            return False
        request.user = User.objects.filter(is_superuser=True).first()
        request.org_name = "dbm"
        SwitchOrgView().initial(request)
        return True

    @staticmethod
    def auto_create_ssl_service() -> bool:
        """生成c/s密钥对"""
        script_root_dir = os.path.join(settings.BASE_DIR, "scripts/")
        ssl_script = os.path.join(script_root_dir, "make_ssl_pairs.sh")
        ssl_dir = os.path.join(script_root_dir, "ssls")

        # 避免重复初始化
        if SystemSettings.objects.filter(key=SSL_KEY).exists():
            logger.info("auto_create_ssl_service skip initialized task")
            return True

        try:
            os.chdir(script_root_dir)
            exit_code = subprocess.call(ssl_script)
            if exit_code != 0:
                logger.info("auto_create_ssl_service script failed")
                return False
        except Exception as e:
            logger.info("auto_create_ssl_service exception failed, %s", str(e))
            return False

        # 由SystemSettings中的DBM_SSL控制是否重新生成证书，这里直接覆盖
        storage = get_storage(file_overwrite=True)
        dbm_ssl = {}
        for ssl_file_name in os.listdir(ssl_dir):
            with open(os.path.join(ssl_dir, ssl_file_name), "rb") as ssl_file:
                storage.save(name=os.path.join(settings.BKREPO_SSL_PATH, ssl_file_name), content=ssl_file)
                logger.error("auto_create_ssl_service upload %s success", ssl_file_name)

                # 重置文件指针，重新读取文件并写入dict
                ssl_file.seek(0)
                dbm_ssl[ssl_file_name] = str(ssl_file.read().decode())

        # 入库到系统配置，提供给组件接口使用
        SystemSettings.insert_setting_value(key=SystemSettingsEnum.DBM_SSL.value, value=dbm_ssl)

        logger.info("auto_create_ssl_service success")
        return True

    @classmethod
    def auto_create_backup_bucket(cls) -> bool:
        """初始化 backup 服务使用的 BKRepo 桶配置"""

        bucket_name = "dbm-backup-bkrepo"
        try:
            payload = {
                "bucket_name": bucket_name,
                "region": f"{settings.BKREPO_PROJECT}/{settings.BKREPO_BUCKET}",
                "storage_type": "bkrepo",
            }
            check_bucket = MysqlBackupApi.check_bucket(params=payload)
        except Exception as e:
            logger.error("auto_create_backup_bucket check_bucket failed, %s", str(e))
            return False

        if check_bucket.get("exists"):
            logger.info("backup_bucket is already exists, skip create bucket")
            return True

        try:
            payload = {
                "bucket_name": bucket_name,
                "secret_id": settings.BKREPO_USERNAME,
                "secret_key": settings.BKREPO_PASSWORD,
                "region": f"{settings.BKREPO_PROJECT}/{settings.BKREPO_BUCKET}",
                "bk_cloud_id": 0,
                "bk_biz_id": -1,
                "storage_type": "bkrepo",
                "endpoint": settings.BKREPO_ENDPOINT_URL,
            }
            MysqlBackupApi.add_bucket(params=payload)
            logger.info("auto_create_backup_bucket success, bucket_name=%s", bucket_name)
            return True
        except Exception as e:
            logger.error("auto_create_backup_bucket add_bucket failed, %s", str(e))
            return False

    @classmethod
    def auto_create_dbm_services(cls) -> bool:
        """初始化 DBM 各个微服务"""
        # 初始化ssl
        cls.auto_create_ssl_service()
        # 初始化备份桶
        cls.auto_create_backup_bucket()
        # 初始化dbconfig服务
        cls.auto_sync_dbconfig()
        # 初始化 DBM access_token
        cls.auto_create_dbm_access_token()
        return True

    @classmethod
    def auto_create_bkjob_service(cls):
        """初始化文件源、凭证，以及业务集上的 mysql 执行账号"""

        BkJobFileSourceManager.get_or_create_file_source(
            bk_biz_id=env.JOB_BLUEKING_BIZ_ID,
            storage_type=StorageType.BLUEKING_ARTIFACTORY.value,
            credential_type=FileCredentialType.USERNAME_PASSWORD.value,
            credential_auth_info={
                "credential_username": settings.BKREPO_USERNAME,
                "credential_password": settings.BKREPO_PASSWORD,
            },
            access_params={"base_url": settings.BKREPO_ENDPOINT_URL},
        )
        cls.auto_create_job_user(["mysql"])
        logger.info("auto_create_bkjob_service success")

    @classmethod
    def auto_register_application(cls):
        """初始化注册 dbm 到通知中心"""
        try:
            response = api_call(
                api_method="register_application",
                tenant_id=notice_config.BK_APP_TENANT_ID if notice_config.ENABLE_MULTI_TENANT_MODE else "default",
                success_message="注册平台成功",
                error_message="注册平台异常",
                success_code=201,
            )
            if response.get("result") is True:
                logger.info("dbm成功注册平台到通知中心")
            else:
                logger.info("dbm注册平台失败:" + response["message"])
        except Exception as e:
            logger.info("dbm注册平台异常: %s" % str(e))

    @classmethod
    def auto_create_iam_migrations(cls):
        """自动注册iam"""
        # V4 模型迁移
        if env.ENABLE_IAM_V4:
            try:
                migrate_iamv4_model(dry_run=False)
            except Exception as e:
                logger.info("dbm生成iam模型异常: %s" % str(e))
            return

        # V3 模型迁移
        try:
            generate_iam_migration_json(json_name="initial.json")
            call_command("iam_makemigrations", "initial.json")
        except Exception as e:
            logger.info("dbm生成iam模型异常: %s" % str(e))

    @classmethod
    def auto_sync_dbconfig(cls, namespace=None, conf_type=None, conf_file=None, max_workers=1, force=False):
        """自动同步dbconfig"""
        try:
            sync_dbconfig(
                namespace=namespace, conf_type=conf_type, conf_file=conf_file, max_workers=max_workers, force=force
            )
            logger.info("dbm同步dbconfig成功")
        except Exception as e:
            raise Exception("dbm同步dbconfig异常: %s" % str(e))

    @classmethod
    def auto_create_dbm_access_token(cls):
        """将 DBM_APP_USER 及 DBM_APP_ACCESS_TOKEN 写入 bkoauth 的 access_token 表，供后台任务鉴权使用"""
        try:
            from bkoauth.django_conf import ENV_NAME
            from bkoauth.models import AccessToken
        except ImportError:
            logger.warning("bkoauth 未安装或未启用，跳过初始化 DBM access_token")
            return

        user_id = env.DBM_APP_USER
        access_token = env.DBM_APP_ACCESS_TOKEN
        if not user_id or not access_token:
            logger.warning("DBM_APP_USER 或 DBM_APP_ACCESS_TOKEN 未配置，跳过初始化 DBM access_token")
            return

        try:
            # 设置一个较长的过期时间，避免后台任务取用时触发自动续期（无 refresh_token 会失败）
            expires = timezone.now() + datetime.timedelta(days=365 * 10)
            token, created = AccessToken.objects.update_or_create(
                env_name=ENV_NAME,
                user_id=user_id,
                defaults={"access_token": access_token, "expires": expires},
            )
            action = "创建" if created else "更新"
            logger.info("dbm{} access_token 成功: user_id={}, env_name={}".format(action, user_id, ENV_NAME))
        except Exception as e:
            logger.error("dbm 初始化 access_token 异常: %s" % str(e))

    @classmethod
    def auto_create_job_user(cls, account_list: list):
        """自动创建job用户"""
        for account in account_list:
            try:
                payload = {
                    "bk_scope_type": "biz_set",
                    "bk_scope_id": str(env.JOB_BLUEKING_BIZ_ID),
                    "account": account,
                    "type": 1,
                    "category": 1,
                }
                job_counter = JobApi.get_account_list(payload)
                if job_counter.get("total") > 0:
                    logger.info("job用户 : {} 已存在".format(account))
                else:
                    job_user = JobApi.create_account(payload)
                    logger.info("dbm创建job用户成功 : {}".format(job_user.get("account")))
            except Exception as e:
                logger.info("dbm创建job用户: {} 异常: {}".format(account, str(e)))

    @classmethod
    def auto_init_bkm_dbm_token(cls):
        """将环境变量 bkmDbmToken 初始化/更新到 SystemSettings(BKM_DBM_TOKEN)"""
        token = os.environ.get("BKM_DBM_TOKEN")
        if not token:
            logger.warning("环境变量 BKM_DBM_TOKEN 未设置或为空，跳过初始化 BKM_DBM_TOKEN")
            return

        try:
            key = SystemSettingsEnum.BKM_DBM_TOKEN.value
            existed = SystemSettings.objects.filter(key=key).exists()
            SystemSettings.insert_setting_value(key=key, value=token, value_type="str", user="admin")
            action = "更新" if existed else "新增"
            logger.info("dbm{} BKM_DBM_TOKEN 成功".format(action))
        except Exception as e:
            logger.error("dbm 初始化 BKM_DBM_TOKEN 异常: %s" % str(e))
