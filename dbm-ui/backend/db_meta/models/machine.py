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
import gzip
import io
import json
from collections import defaultdict
from dataclasses import asdict

from django.db import models
from django.db.models import Q
from django.forms import model_to_dict
from django.utils.translation import gettext_lazy as _

from backend.bk_web.models import AuditedModel
from backend.components import CCApi
from backend.constants import INT_MAX, CommonHostDBMeta, MongoDBHostDBMeta
from backend.db_meta.enums import AccessLayer, ClusterType, MachineType
from backend.db_meta.exceptions import HostDoseNotExistInCmdbException
from backend.db_meta.models import AppCache, BKCity
from backend.exceptions import ApiRequestError
from backend.utils.batch_request import batch_request
from backend.utils.string import base64_encode


class Machine(AuditedModel):
    ip = models.GenericIPAddressField(default="", help_text=_("IP 地址"))
    bk_biz_id = models.IntegerField(default=0)
    db_module_id = models.IntegerField(default=0)
    access_layer = models.CharField(max_length=64, choices=AccessLayer.get_choices(), default="")
    machine_type = models.CharField(max_length=64, choices=MachineType.get_choices(), default="")
    cluster_type = models.CharField(max_length=64, choices=ClusterType.get_choices(), default="")
    bk_city = models.ForeignKey(BKCity, on_delete=models.PROTECT)
    bk_host_id = models.PositiveBigIntegerField(primary_key=True, default=0)
    bk_os_name = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("操作系统"))
    bk_idc_area = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("区域"))
    bk_idc_area_id = models.IntegerField(default=0, help_text=_("区域 ID"))
    bk_sub_zone = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("子 Zone, 即将废弃"))
    bk_sub_zone_id = models.IntegerField(default=0, help_text=_("子 Zone ID, 即将废弃"))
    bk_rack = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("机架"))
    bk_rack_id = models.IntegerField(default=0, help_text=_("机架 ID"))
    bk_svr_device_cls_name = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("标准设备类型"))
    bk_idc_name = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("机房"))
    bk_idc_id = models.IntegerField(default=0, help_text=_("机房 ID"))
    bk_cloud_id = models.IntegerField(default=0, help_text=_("云区域 ID"))
    bk_agent_id = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("Agent ID"))
    cloud_inst_id = models.CharField(
        max_length=128, default="", blank=True, null=True, help_text=_("云主机实例 ID，例如 ins-xxx")
    )
    net_device_id = models.CharField(max_length=256, default="", blank=True, null=True)  # 这个 id 是个逗号分割的字符串
    spec_id = models.PositiveBigIntegerField(default=0, help_text=_("虚拟规格ID"))
    spec_config = models.JSONField(default=dict, help_text=_("当前的虚拟规格配置"))
    system_info = models.JSONField(default=dict, help_text=_("机器采集的系统信息"))
    storage_device = models.JSONField(
        null=True,
        blank=True,
        default=dict,
        help_text=_(
            "主机真实磁盘块设备信息: "
            '{"/data": {"size": 100, "disk_id": "disk-xxx", "disk_type": "CLOUD_PREMIUM", "file_type": "ext4"}}'
        ),
    )
    # 代替 bk_city
    bk_cloud_region = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("云上的地域"))
    # 代替 bk_sub_zone,bk_sub_zone_id
    # 值类似为 ap-xxx-1, 对应的本地化如 "xx 一区" 信息不在元数据冗余存储, 统一用翻译表
    bk_cloud_zone = models.CharField(max_length=128, default="", blank=True, null=True, help_text=_("云可用区"))

    class Meta:
        unique_together = ("ip", "bk_cloud_id")
        verbose_name = verbose_name_plural = _("机器主机(Machine)")

    def __str__(self):
        return self.ip

    @property
    def dbm_meta(self) -> dict:
        proxies = self.proxyinstance_set.order_by("-create_at").all()
        storages = self.storageinstance_set.order_by("-create_at").all()

        host_labels = []
        context = defaultdict(dict)

        def compress_dbm_meta_content(dbm_meta: dict) -> str:
            """
            压缩 dbm_meta
            """
            # 使用gzip压缩
            # python3.6 gzip 不支持 mtime 参数，python3.10 可以直接使用 gzip.compress 压缩
            buf = io.BytesIO()
            with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as f:
                f.write(json.dumps(dbm_meta).encode("utf-8"))
            compressed_data = buf.getvalue()

            # 将压缩后的字节转换为Base64编码的字符串
            base64_encoded_str = base64_encode(compressed_data)
            return base64_encoded_str

        def dbm_meta_label_context(ctx):
            from backend.db_services.mongodb.resources.query import MongoDBListRetrieveResource

            # 提前查询一些上下文，用于标签信息补充
            if self.cluster_type == ClusterType.MongoShardedCluster:
                __, shard_map = MongoDBListRetrieveResource.query_storage_shard(Q(machine__bk_host_id=self.bk_host_id))
                ctx.update(shard_map=shard_map)

        dbm_meta_label_context(context)

        for proxy in proxies:
            for cluster in proxy.cluster.all():
                tendb_cluster_spider_ext = getattr(proxy, "tendbclusterspiderext", None)
                host_labels.append(
                    asdict(
                        CommonHostDBMeta(
                            app=AppCache.get_app_attr(cluster.bk_biz_id, default=cluster.bk_biz_id),
                            appid=str(cluster.bk_biz_id),
                            cluster_type=cluster.cluster_type,
                            cluster_domain=cluster.immute_domain,
                            db_type=ClusterType.cluster_type_to_db_type(cluster.cluster_type),
                            # tendbcluster中扩展了proxy的类型，需要特殊处理
                            instance_host=self.ip,
                            instance_role=tendb_cluster_spider_ext.spider_role
                            if tendb_cluster_spider_ext
                            else "proxy",
                            instance_port=str(proxy.port),
                        )
                    )
                )

        for storage in storages:
            # influxdb需要单独处理
            if storage.cluster_type == ClusterType.Influxdb.value:
                host_labels.append(
                    asdict(
                        CommonHostDBMeta(
                            app=AppCache.get_app_attr(storage.bk_biz_id, default=storage.bk_biz_id),
                            appid=str(storage.bk_biz_id),
                            cluster_domain=storage.machine.ip,
                            cluster_type=storage.cluster_type,
                            db_type=ClusterType.cluster_type_to_db_type(storage.cluster_type),
                            instance_host=self.ip,
                            instance_role=storage.instance_role,
                            instance_port=str(storage.port),
                        )
                    )
                )
                continue

            for cluster in storage.cluster.all():
                common_label = asdict(
                    CommonHostDBMeta(
                        app=AppCache.get_app_attr(cluster.bk_biz_id, default=cluster.bk_biz_id),
                        appid=str(cluster.bk_biz_id),
                        cluster_domain=cluster.immute_domain,
                        cluster_type=cluster.cluster_type,
                        db_type=ClusterType.cluster_type_to_db_type(cluster.cluster_type),
                        instance_host=self.ip,
                        instance_role=storage.instance_role,
                        instance_port=str(storage.port),
                    )
                )
                if storage.cluster_type == ClusterType.MongoShardedCluster:
                    mongodb_label = asdict(MongoDBHostDBMeta(shard=context["shard_map"].get(storage.id)))
                    common_label.update(mongodb_label)
                host_labels.append(common_label)

        return {"version": "v2", "content": compress_dbm_meta_content({"common": {}, "custom": host_labels})}

    @classmethod
    def get_host_info_from_cmdb(cls, bk_host_id: int) -> dict:
        """获取主机的基本信息"""
        host_info = CCApi.list_hosts_without_biz(
            {
                "fields": [
                    "bk_host_id",
                    "bk_os_name",
                    "bk_host_innerip",
                    "idc_city_name",
                    "idc_city_id",
                    "sub_zone",
                    "rack",
                    "bk_svr_device_cls_name",
                    "bk_idc_area",
                    "idc_name",
                    "idc_id",
                    "bk_cloud_name",
                    "net_device_id",
                    "bk_cpu",
                    "bk_disk",
                    "bk_mem",
                    "bk_agent_id",
                    "bk_cloud_inst_id",
                    "bk_cloud_region",
                    "bk_cloud_zone",
                ],
                "host_property_filter": {
                    "condition": "AND",
                    "rules": [
                        {"field": "bk_host_id", "operator": "equal", "value": bk_host_id},
                    ],
                },
            }
        )

        try:
            exact_host_info = host_info["info"][0]
            # 格式化idc信息
            exact_host_info["bk_idc_name"] = exact_host_info.pop("idc_name", "")
            exact_host_info["bk_idc_id"] = exact_host_info.pop("idc_id", "")
            exact_host_info["bk_idc_city_name"] = exact_host_info.pop("idc_city_name", "")
            exact_host_info["bk_idc_city_id"] = exact_host_info.pop("idc_city_id", "")
            return exact_host_info
        except IndexError:
            raise HostDoseNotExistInCmdbException(bk_host_id=bk_host_id)

    @classmethod
    def is_refer_spec(cls, spec_ids):
        """是否引用了相关规格"""
        return cls.objects.filter(spec_id__in=spec_ids).exists()

    @property
    def simple_desc(self):
        return model_to_dict(self)

    @property
    def mount_points(self) -> list:
        """返回所有挂载点列表，例如 ['/data', '/data1']"""
        return list((self.storage_device or {}).keys())

    @property
    def data_mount_point(self):
        """优先返回 /data1，否则 /data，再否则取首个；全部为空返回 None"""
        devices = self.storage_device or {}
        for mp in ("/data1", "/data"):
            if mp in devices:
                return mp
        return next(iter(devices), None)

    def get_disk_info(self, mount_point: str):
        """返回指定挂载点的完整磁盘信息 dict，挂载点不存在返回 None"""
        return (self.storage_device or {}).get(mount_point)

    def get_disk_type(self, mount_point: str):
        """返回指定挂载点的磁盘类型，例如 SSD / HDD"""
        info = self.get_disk_info(mount_point)
        return info.get("disk_type") if info else None

    def get_disk_id(self, mount_point: str):
        """返回指定挂载点的云盘 ID，例如 disk-xxx"""
        info = self.get_disk_info(mount_point)
        return info.get("disk_id") if info else None

    def get_disk_size(self, mount_point: str):
        """返回指定挂载点的磁盘容量（GB）"""
        info = self.get_disk_info(mount_point)
        return info.get("size") if info else None

    def get_disk_file_type(self, mount_point: str):
        """返回指定挂载点的文件系统类型，例如 ext4 / xfs"""
        info = self.get_disk_info(mount_point)
        return info.get("file_type") if info else None


class DeviceClass(models.Model):
    device_type = models.CharField(max_length=128, help_text=_("机型类型"))
    cpu = models.IntegerField(default=0, help_text=_("机型cpu"))
    mem = models.IntegerField(default=0, help_text=_("机型内存(单位GB)"))
    disk = models.IntegerField(default=0, help_text=_("机型磁盘(单位GB)"))
    bandwidth = models.IntegerField(default=INT_MAX, help_text=_("机型带宽(单位Mbps)"))

    class Meta:
        verbose_name = verbose_name_plural = _("机型(DeviceClass)")

    def __str__(self):
        return f"{self.device_type}({self.cpu}C{self.mem}G)"

    @classmethod
    def sync_device_from_hcm(cls):
        """从hcm同步机型，仅适用于内部环境"""
        from backend.components.hcm.client import HCMApi

        # 默认过滤条件是支持申请的机型，且是常规项目
        rules = [
            {"field": "enable_apply", "operator": "equal", "value": True},
            {"field": "require_type", "operator": "equal", "value": 1},
        ]
        dvc_filter = {"condition": "AND", "rules": rules}
        # 全量请求hcm平台获取机型列表，若报错则忽略
        try:
            device_class_list = batch_request(func=HCMApi.list_cvm_device, params={"filter": dvc_filter})
        except (Exception, ApiRequestError):
            device_class_list = []

        # 过滤不重复的机型，并且更新到数据库
        device_class_dict = {
            d["device_type"]: cls(device_type=d["device_type"], cpu=d["cpu"], mem=d["mem"], disk=d["disk"])
            for d in device_class_list
        }
        cls.objects.bulk_create(list(device_class_dict.values()))
