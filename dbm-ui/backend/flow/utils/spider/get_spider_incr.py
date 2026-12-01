"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import copy
import logging

from django.utils.translation import gettext_lazy as _

from backend.components import DRSApi
from backend.db_meta.models import Cluster
from backend.flow.engine.bamboo.scene.spider.common.exceptions import FailedToAssignIncrException
from backend.flow.utils.spider.spider_bk_config import calc_spider_max_count, get_spider_version_and_charset

logger = logging.getLogger("root")


def get_spider_master_incr(
    cluster: Cluster, add_spiders: list, cold_disaster_recover: bool = False, new_db_module_id: int = 0
) -> list:
    """
    根据待加入的spider-master/spider_mnt节点信息，计算出每个待加入节点的分片初始值
    每个spider节点每个分配到的值目前阶段必须小于等于37
    @param cluster: 集群元数据对象
    @param add_spiders: 待加入的spider-master/spider_mnt节点信息
    @param cold_disaster_recover: 接入层全毁冷启动，无法连中控读取自增元数据时，按序号本地预分配
    @param new_db_module_id: 新的db模块id， 默认是0，表示这次不切换db模块，用cluster记录的模块信息
    """
    new_add_spiders = copy.deepcopy(add_spiders)
    if cold_disaster_recover:
        for idx, spider in enumerate(new_add_spiders, start=1):
            spider["incr_number"] = idx
        return new_add_spiders

    ctl_address = cluster.tendbcluster_ctl_primary_address(v2=True)  # 随便拿一个spider-master接入层

    # 切换用v2版本接口请求，V1版本接口，如果路由表有节点异常，该SQL返回结果会受到影响
    res = DRSApi.v2_short_rpc(
        {
            "addresses": [ctl_address],
            "cmds": ["set tc_admin=0", "select * from information_schema.TDBCTL_SPIDER_AUTO_INCREMENT"],
            "force": False,
            "bk_cloud_id": cluster.bk_cloud_id,
            "skip_set_names": True,
        }
    )

    if res[0]["error_msg"]:
        raise FailedToAssignIncrException(
            message=_("select spider_auto_increment failed: {}".format(res[0]["error_msg"]))
        )

    if not res[0]["cmd_results"][1]["table_data"]:
        raise FailedToAssignIncrException(message=_("select spider_auto_increment is null, check "))

    # 生成对比list
    tmp_list = [int(info["SPIDER_AUTO_INCREMENT_MODE_VALUE"]) for info in res[0]["cmd_results"][1]["table_data"]]

    # 生成对比SPIDER_AUTO_INCREMENT_MODE_SWITCH的list
    increment_mode_switch_list = [
        info["SPIDER_AUTO_INCREMENT_MODE_SWITCH"] for info in res[0]["cmd_results"][1]["table_data"]
    ]
    # 巡检存量的spider全局自增是否统一打开/关闭
    if len(set(increment_mode_switch_list)) > 1:
        raise FailedToAssignIncrException(
            message=_(f"there are several different auto_increment_mode_switch in cluster[{cluster.immute_domain}]")
        )

    # 检查存量的spider
    increment_step_list = list(
        set([int(info["SPIDER_AUTO_INCREMENT_STEP"]) for info in res[0]["cmd_results"][1]["table_data"]])
    )
    if len(increment_step_list) > 1:
        raise FailedToAssignIncrException(
            message=_(f"there are several different self incrementing steps in cluster[{cluster.immute_domain}]")
        )
    max_spider_master_count = increment_step_list[0]
    logger.info("get the spider_auto_increment_step val: {}".format(max_spider_master_count))

    # 判断集群当前的spider_auto_increment_step值，与准备安装的spider节点的spider_auto_increment_step值，是否一致
    # 判断集群当前的spider_auto_increment_mode_switch值，与准备安装的spider节点的spider_auto_increment_mode_switch值，是否一致
    # 获取Spider版本号
    # 获取真实的目标db_module_id
    target_db_module_id = new_db_module_id if new_db_module_id else cluster.db_module_id
    __, spider_version = get_spider_version_and_charset(cluster.bk_biz_id, target_db_module_id)
    switch_on_in_bk_config, max_spider_master_count_in_bk_config = calc_spider_max_count(
        bk_biz_id=cluster.bk_biz_id,
        db_version=spider_version,
        db_module_id=target_db_module_id,
        immute_domain=cluster.immute_domain,
    )
    # 对比bk_config配置模板，和集群实际使用的SPIDER_AUTO_INCREMENT_STEP值，是否一致
    if max_spider_master_count != max_spider_master_count_in_bk_config:
        raise FailedToAssignIncrException(
            message=_(
                f"The value of SPIDER_AUTO_INCREMENT_STEP differs between the "
                f"cluster [{cluster.immute_domain}]:{max_spider_master_count} "
                f"and bk-config{max_spider_master_count_in_bk_config}. Please check."
            )
        )
    # 对比bk_config配置模板，和集群实际使用的SPIDER_AUTO_INCREMENT_MODE_SWITCH值，是否一致
    if increment_mode_switch_list[0] != switch_on_in_bk_config:
        raise FailedToAssignIncrException(
            message=_(
                f"The value of SPIDER_AUTO_INCREMENT_MODE_SWITCH differs between the "
                f"cluster [{cluster.immute_domain}]:{increment_mode_switch_list[0]} "
                f"and bk-config{switch_on_in_bk_config}. Please check."
            )
        )
    # 如果集群 SPIDER_AUTO_INCREMENT_MODE_SWITCH = OFF， 则默认节点都是传1
    if switch_on_in_bk_config == "OFF":
        for spider in new_add_spiders:
            spider["incr_number"] = 1

    # 如果集群 SPIDER_AUTO_INCREMENT_MODE_SWITCH = ON, 则循环去取值
    # 验证通过后开始预分配 SPIDER_AUTO_INCREMENT_MODE_VALUE 值
    # incr_number 从1开始寻找，如果已使用则跳过，直至到未使用则赋值给对应的待加入的spider-master节点，且跳出
    elif switch_on_in_bk_config == "ON":
        start = 0
        for spider in new_add_spiders:
            for incr_number in range(start + 1, max_spider_master_count + 1):
                if incr_number not in tmp_list:
                    spider["incr_number"] = incr_number
                    break

            if not spider.get("incr_number"):
                # 如果没有分配到，则这里判断必定为空，证明这次添加spider-master已经大于到MAX_SPIDER_MASTER_COUNT预设值，需要退出
                raise FailedToAssignIncrException(
                    message=_("The obtained incr is greater than MAX_SPIDER_MASTER_COUNT, check")
                )
            start = spider["incr_number"]

    return new_add_spiders
