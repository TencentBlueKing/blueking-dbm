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
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, TypedDict

# 输出适配器接收类似 print 的位置参数；Shell 使用 print，工程调用可注入收集器或静默函数。
Output = Callable[..., None]
# 动作元组依次为：动作类型、进程 ID、目标节点 ID、动作附加参数。
# execute/replay_end 的附加参数是所属流程 ID，schedule 的附加参数是调度对象 ID。
RecoveryAction = tuple[str, int, str, Any]
# 允许自动补发的动作集合。属于执行边界，不作为可由请求或环境任意扩大的配置。
SAFE_RECOVERY_KINDS = (
    "execute",
    "schedule",
    "replay_end",
    "replay_running",
    "wake_converge",
    "resume_fork",
    "repair_ack",
    "deduplicate_stack",
    "start_root",
    "advance_subprocess",
    "finish_control",
    "finish_service",
    "clear_finished_lock",
)


class RecoveryStatus(str, Enum):
    """单条恢复动作的处理结果；SENT 不代表业务节点已完成。"""

    # 仅预览，没有调用引擎修改状态或发送消息。
    PREVIEW = "preview"
    # 引擎发送调用已正常返回，后续由 worker 异步推进。
    SENT = "sent"
    REPAIRED = "repaired"  # 终态记录已修复，无消息派发。
    # 发送前复查发现现场变化，放弃该条旧建议。
    SKIPPED_CHANGED = "skipped_changed"


class DiagnosticRow(TypedDict):
    """进程诊断快照，包含仍关联运行中活动的异常死亡进程。"""

    subprocess: dict[str, Any] | None

    # 进程及父进程标识，asleep 表示引擎进程是否休眠。
    pid: int
    case: str | None  # 新增扫描场景的稳定标识，普通诊断为空。
    dead: bool
    version: str | None
    parent: int
    asleep: bool
    ack: str  # 已收到/需要的子进程汇聚确认数，例如 "1/2"。
    # idle 的单位为秒；heartbeat 为查询时读取到的最后心跳时间，用于发送前复查。
    idle: int
    heartbeat: Any
    node: str  # 当前进程指针指向的节点，不一定等于 action 中的补发目标节点。
    type: str | None
    name: str | None
    state: str | None
    schedule: tuple | None  # 调度类型名称、是否完成、已调度次数；无调度对象时为 None。
    verdict: str  # 中文判定及人工处理建议，不能仅凭该文本认定消息确实丢失。
    action: RecoveryAction | None  # 建议动作；None 表示等待、人工核查或没有自动恢复依据。


@dataclass(frozen=True)
class RecoveryItem:
    """不可变的单条恢复记录，保留动作参数以便追踪处理结果。"""

    action: RecoveryAction
    status: RecoveryStatus


@dataclass
class RecoveryReport:
    """一次根流程恢复的结果；执行异常向调用方抛出，不自动重试。"""

    root_id: str
    dry_run: bool  # True 表示预览，默认不实际补发。
    items: list[RecoveryItem] = field(default_factory=list)  # 每个报告使用独立列表，避免共享可变默认值。
    skipped_unsafe: bool = False  # 批量计划含不允许自动执行的动作，整条根流程跳过。

    def to_dict(self) -> dict:
        """递归转换为字典，供接口序列化；时间值等交由调用方的序列化器处理。"""
        return asdict(self)


@dataclass
class DuplicateReport:
    """重复执行的只读证据报告，区分业务重入、重试和无法判定的节点。"""

    root_id: str
    repeated_nodes: list[dict]  # loop>1 的节点及执行历史，包含可能正常重放的网关/事件。
    abnormal_processes: list[dict]  # 无需汇聚却残留 ack，或实际 ack 超过需要数的进程。
    retried_nodes: list[dict]  # retry>0 的节点；仅有重试不算重复执行证据。
    duplicate_suspected: bool  # 已识别业务节点重入或存在异常 ack，需要人工核实业务影响。
    inconclusive: bool  # 存在无法读取定义的重入节点；即使未发现已知证据也不能断言无重复。

    def to_dict(self) -> dict:
        """返回可交给接口序列化的报告字典，不修改核查结果。"""
        return asdict(self)
