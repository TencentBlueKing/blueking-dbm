# -*- coding:utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

SPEC_DATA = {
    "spec_id": 8,
    "creator": "admin",
    "create_at": "2023-04-24 17:36:45",
    "updater": "admin",
    "update_at": "2023-04-24 17:36:45",
    "spec_name": "test5",
    "spec_cluster_type": "kafka",
    "spec_machine_type": "zookeeper",
    "cpu": {"max": 100, "min": 1},
    "mem": {"max": 100, "min": 1},
    "device_class": ["VM1", "VM2"],
    "storage_spec": {"size": 500, "type": "ssd", "mount_point": "/data"},
    "desc": ".....",
}

RESOURCE_LIST_DATA = [
    {
        "bk_cloud_id": 0,
        "bk_biz_id": 2005000100,
        "bk_host_id": 2000012345,
        "ip": "127.0.0.1",
        "asset_id": "",
        "device_class": "",
        "svr_type_name": "",
        "storage_device": {
            "/data": {"size": 1000, "disk_id": 1, "disk_type": "SSD", "file_type": "dev"},
            "/data1": {"size": 2000, "disk_id": 2, "disk_type": "SSD", "file_type": "dev"},
        },
        "raid": "",
        "city_id": "",
        "city": "",
        "sub_zone": "",
        "sub_zone_id": "",
        "rack_id": "",
        "net_device_id": "",
        "label": "null",
        "status": "Unused",
        "consume_time": "1970-01-01T08:00:01+08:00",
        "update_time": "2023-05-15T11:10:05+08:00",
        "create_time": "2023-05-15T11:10:05+08:00",
        "bk_cloud_name": "default area",
        "agent_status": True,
        "bk_mem": 15,
        "bk_cpu": 8,
        "bk_disk": 0,
        "resource_type": "influxdb",
        "for_biz": {"bk_biz_id": 2005000100, "bk_biz_name": "xxxx"},
    },
]

RECOMMEND_SPEC_DATA = [
    {
        "spec_id": 1,
        "creator": "admin",
        "create_at": "2023-06-26 16:30:22",
        "updater": "admin",
        "update_at": "2023-06-26 16:30:22",
        "spec_name": "mysql",
        "spec_cluster_type": "tendbsingle",
        "spec_machine_type": "backend",
        "cpu": {"max": 10000, "min": 1},
        "mem": {"max": 10000, "min": 1},
        "device_class": [],
        "storage_spec": [{"type": "", "max_size": 100000000, "min_size": 1, "mount_point": ""}],
        "desc": "mysql",
        "instance_num": 1,
    }
]

RESOURCE_UPDATE_PARAMS = {
    "bk_host_ids": [192],
    "for_biz": 3,
    "resource_type": "tendbcluster",
    "set_empty_biz": False,
    "set_empty_resource_type": False,
    "storage_device": {"/data3": {"size": 200, "disk_type": "HDD"}},
}

INVENTORY_OVERVIEW_DATA = {
    "stat_time": "2026-12-22T15:00:00+08:00",
    "total": 120,
    "unused": 80,
    "idle_gt_30": 40,
    "idle_gt_60": 25,
    "idle_gt_90": 10,
    "idle_gt_180": 3,
}

INVENTORY_GROUPS_DATA = {
    "stat_time": "2026-12-22T15:00:00+08:00",
    "groups": [
        {
            "group_value": "mysql",
            "total": 50,
            "unused": 30,
            "idle_gt_30": 12,
            "idle_gt_60": 8,
            "idle_gt_90": 4,
            "idle_gt_180": 1,
            "hcm_replenish": 25,
            "import_resource": 6,
            "return_offline": 18,
            "return_terminate": 0,
            "return_fault": 5,
            "return_recycle": 3,
            "apply_resource": 12,
            "to_fault": 19,
            "to_recycle": 2,
            "undo_import": 1,
            "hcm_remove": 2,
            "recycled": 0,
            "remove_host": 1,
        }
    ],
}

RESOURCE_SUMMARY_DATA = {
    "summary_data": [
        {
            "dedicated_biz": 3,
            "for_biz_name": "业务1",
            "city": "上海",
            "spec_id": 1,
            "spec_name": "2核4G100G磁盘",
            "spec_machine_type": "single",
            "count": 1,
            "sub_zone_detail": {"上海-宝信": 1},
        },
        {
            "dedicated_biz": 1001,
            "for_biz_name": "业务2",
            "city": "上海",
            "device_class": "S5.4XLARGE32",
            "disk_summary": "",
            "cpu_mem_summary": "16核32000G",
            "count": 1,
            "sub_zone_detail": {"上海-宝信": 1},
        },
    ],
    "no_spec_ip_list": [],
}

DEVICE_CLASS_DATA = {
    "count": 1,
    "results": [
        {
            "require_type": 1,
            "region": "ap-nanjing",
            "zone": "ap-nanjing-1",
            "device_type": "xxxxxx",
            "cpu": 10,
            "mem": 100,
            "disk": 100,
            "remark": "",
            "label": {"device_group": "标准型", "device_size": "大核心"},
            "capacity_flag": 0,
            "enable_apply": False,
            "score": 0,
            "comment": "xxxx",
        }
    ],
}
