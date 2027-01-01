# -*- coding: utf-8 -*-
"""
TenDBCluster 接入层全毁灾难恢复单据校验。

⚠️ 校验阶段尚未分配/补齐 *_new_ip_list（新机器信息后续才会确定），
   因此本 Validator 不做任何依赖 new 列表的校验，仅做与 new 无关的元数据/参数校验：
     - 集群存在性 / 类型 / 在线状态（phase，不校验 status == NORMAL，避免接入层全毁 ABNORMAL 误杀）
     - 重复 cluster_id 校验
     - spider_port / ctl_port 端口解析
     - privilege_recovery_mode 合法性（备份存在性由流程构建期统一判定）
   涉及 new/old IP 列表、中控探活、SLAVE_ENTRY 存在等校验，
   需在资源分配后由 flow 自身或专门的 pre-flight 阶段执行。
"""
from collections import Counter

from django.utils.translation import gettext as _

from backend.db_meta.enums import ClusterPhase, ClusterType
from backend.db_meta.models import Cluster
from backend.flow.engine.validate.mysql_base_validate import MysqlBaseValidator
from backend.flow.utils.spider.spider_disaster_recover import resolve_spider_ctl_ports


class PrivilegeRecoveryMode:
    FROM_SPIDER_GRANT_BACKUP = "from_spider_grant_backup"
    ACCOUNT_RULES_ONLY = "account_rules_only"


class TenDBClusterSpiderLayerDisasterRecoverFlowValidator(MysqlBaseValidator):
    """TenDBCluster 接入层灾难恢复单据参数校验器。"""

    def run_check_for_info(self, info: dict, index: int) -> list:
        """校验单条集群恢复参数：存在性、集群类型、在线状态、端口解析与权限恢复模式。"""
        error_msg_list: list = []

        cluster = Cluster.objects.filter(id=int(info["cluster_id"])).first()
        if not cluster:
            error_msg_list.append(_("集群 {} 不存在\n").format(info["cluster_id"]))
            return error_msg_list

        if cluster.cluster_type != ClusterType.TenDBCluster.value:
            error_msg_list.append(_("集群 {} 类型非 TenDBCluster，无法执行接入层灾难恢复\n").format(cluster.id))
            return error_msg_list

        # 接入层全毁时 cluster.status 会置为 ABNORMAL，不可调用强校验 NORMAL 的 cluster.can_access()；
        # 实例状态白名单由 TendbBaseOperateDetailSerializer 统一控制，此处仅拦截已禁用集群。
        if cluster.phase != ClusterPhase.ONLINE.value:
            error_msg_list.append(
                _("集群 {}（{}）当前处于非在线状态（{}），无法执行接入层灾难恢复\n").format(cluster.id, cluster.immute_domain, cluster.phase)
            )
            return error_msg_list

        try:
            resolve_spider_ctl_ports(cluster, info.get("spider_port"), info.get("ctl_port"))
        except ValueError as exc:
            error_msg_list.append("{}\n".format(str(exc)))

        mode = info.get("privilege_recovery_mode") or PrivilegeRecoveryMode.FROM_SPIDER_GRANT_BACKUP
        if mode not in (PrivilegeRecoveryMode.FROM_SPIDER_GRANT_BACKUP, PrivilegeRecoveryMode.ACCOUNT_RULES_ONLY):
            error_msg_list.append(_("privilege_recovery_mode 非法\n"))
        # 备份存在性不在此阻断：流程构建期由 _maybe_add_priv_recover 统一查询，
        # 查不到时在域名恢复段前插入 Pause 人工确认节点，提示用户手动恢复权限。

        return error_msg_list

    def __call__(self):
        """执行整单校验：安全判重 cluster_id（避免不存在 ID 触发 DoesNotExist）并逐行校验集群参数。"""
        error_msgs = []
        infos = self.data.get("infos") or []
        cluster_id_counts = Counter(int(info["cluster_id"]) for info in infos if info.get("cluster_id") is not None)
        for cluster_id, count in cluster_id_counts.items():
            if count > 1:
                error_msgs.append(_("在单据中，存在重复集群填入 [{}]，请检查\n").format(cluster_id))
        for index, info in enumerate(infos):
            error_msgs += self.run_check_for_info(info, index)
        if error_msgs:
            return error_msgs
        return None
