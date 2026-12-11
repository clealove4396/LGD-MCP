"""LGD-MCP — 数据模型

群面（无领导小组讨论）会议室的状态机底座。
本文件只定义纯数据结构，不含任何 IO、网络与协议逻辑。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from norms import DEFAULT_WRITING_NORMS


# --------------------------------------------------------------------------- #
# 枚举
# --------------------------------------------------------------------------- #
class InterviewStage(str, Enum):
    """群面的阶段，顺序即真实业务流程的顺序。"""

    PREPARE = "PREPARE"                                      # 会前筹备：录入群面资料
    NOTIFY_AND_CHECKIN = "NOTIFY_AND_CHECKIN"                # 发通知与连通性签到
    RESUME_COLLECTION = "RESUME_COLLECTION"                  # 收简历
    HOST_BRIEFING = "HOST_BRIEFING"                          # 用户发言与宣讲
    TIMEKEEPER_ELECTION = "TIMEKEEPER_ELECTION"              # 计时员竞选（限时发言，超时淘汰）
    MATERIAL_AND_TIMER = "MATERIAL_AND_TIMER"                # 发资料与定时间
    READING_AND_THINKING = "READING_AND_THINKING"            # 读资料与独立思考
    ROUND_ROBIN = "ROUND_ROBIN"                              # 轮流发言
    FREE_DISCUSSION = "FREE_DISCUSSION"                      # 自由讨论
    ARCHIVED_AND_DISMISSED = "ARCHIVED_AND_DISMISSED"        # 归档解散


#: 阶段顺序，状态机只允许沿这个方向推进。
STAGE_ORDER: List[InterviewStage] = [
    InterviewStage.PREPARE,
    InterviewStage.NOTIFY_AND_CHECKIN,
    InterviewStage.RESUME_COLLECTION,
    InterviewStage.HOST_BRIEFING,
    InterviewStage.TIMEKEEPER_ELECTION,
    InterviewStage.MATERIAL_AND_TIMER,
    InterviewStage.READING_AND_THINKING,
    InterviewStage.ROUND_ROBIN,
    InterviewStage.FREE_DISCUSSION,
    InterviewStage.ARCHIVED_AND_DISMISSED,
]

#: 前端进度条用的中文短名。
STAGE_LABELS: Dict[str, str] = {
    InterviewStage.PREPARE.value: "会前筹备",
    InterviewStage.NOTIFY_AND_CHECKIN.value: "通知签到",
    InterviewStage.RESUME_COLLECTION.value: "收简历",
    InterviewStage.HOST_BRIEFING.value: "宣讲规则",
    InterviewStage.TIMEKEEPER_ELECTION.value: "选计时员",
    InterviewStage.MATERIAL_AND_TIMER.value: "发资料定时间",
    InterviewStage.READING_AND_THINKING.value: "读题思考",
    InterviewStage.ROUND_ROBIN.value: "轮流发言",
    InterviewStage.FREE_DISCUSSION.value: "自由讨论",
    InterviewStage.ARCHIVED_AND_DISMISSED.value: "归档解散",
}

#: 每个阶段进入时由系统播报的一句话。
STAGE_HINTS: Dict[str, str] = {
    InterviewStage.PREPARE.value: "会前筹备：主持人录入本场群面资料。",
    InterviewStage.NOTIFY_AND_CHECKIN.value: "通知与签到：请各位参会 Agent 接入并完成签到。",
    InterviewStage.RESUME_COLLECTION.value: "简历收集：请参会 Agent 提交个人简历与背景设定。",
    InterviewStage.HOST_BRIEFING.value: "规则宣讲：主持人宣读群面规则，下发写作与行动规范。",
    InterviewStage.TIMEKEEPER_ELECTION.value: "计时员竞选：限时发言争取，最终由主持人指定。",
    InterviewStage.MATERIAL_AND_TIMER.value: "资料与计时：下发群面资料，设定各环节时长。",
    InterviewStage.READING_AND_THINKING.value: "读题思考：静默阅读资料并记录内部笔记，本阶段禁止公开发言。",
    InterviewStage.ROUND_ROBIN.value: "轮流发言：按签到顺序逐一发表初步观点。",
    InterviewStage.FREE_DISCUSSION.value: "自由讨论：候选人自由发言、交锋，并收敛出本场结论。",
    InterviewStage.ARCHIVED_AND_DISMISSED.value: "归档解散：汇总本场记录并结束会议。",
}

#: 这些阶段有真实倒计时。
TIMED_STAGES = {
    InterviewStage.TIMEKEEPER_ELECTION.value,
    InterviewStage.READING_AND_THINKING.value,
    InterviewStage.ROUND_ROBIN.value,
    InterviewStage.FREE_DISCUSSION.value,
}


class ParticipantStatus(str, Enum):
    """参会者本人的状态标签（不是房间阶段）。"""

    ONLINE = "online"                    # 在线
    RESUME_SUBMITTED = "resume_submitted"  # 已交简历
    THINKING = "thinking"                # 思考中
    SPEAKING = "speaking"                # 发言中
    WAITING = "waiting"                  # 等待中
    ELIMINATED = "eliminated"            # 已淘汰（竞选超时未发言）


STATUS_LABELS: Dict[str, str] = {
    ParticipantStatus.ONLINE.value: "在线",
    ParticipantStatus.RESUME_SUBMITTED.value: "已交简历",
    ParticipantStatus.THINKING.value: "思考中",
    ParticipantStatus.SPEAKING.value: "发言中",
    ParticipantStatus.WAITING.value: "等待中",
    ParticipantStatus.ELIMINATED.value: "已淘汰",
}


class RoleType(str, Enum):
    """一条发言/记录是以什么身份写下的。"""

    HOST = "host"              # 主持人（人类用户）
    SYSTEM = "system"          # 系统
    TIMEKEEPER = "timekeeper"  # 计时员
    CANDIDATE = "candidate"    # 候选人


ROLE_LABELS: Dict[str, str] = {
    RoleType.HOST.value: "主持人",
    RoleType.SYSTEM.value: "系统",
    RoleType.TIMEKEEPER.value: "计时员",
    RoleType.CANDIDATE.value: "候选人",
}


# --------------------------------------------------------------------------- #
# 核心对象
# --------------------------------------------------------------------------- #
class Participant(BaseModel):
    """参会者（一个外部 Agent，或充当计时员的 Agent）。"""

    id: str
    name: str
    avatar: str = ""               # data:image/... 或 http(s) 图片地址，空则用首字
    connected: bool = False
    checkin_time: Optional[str] = None
    resume: str = ""
    is_timekeeper: bool = False
    thought_notes: str = ""
    status: ParticipantStatus = ParticipantStatus.ONLINE

    # —— 计时员竞选 ——
    election_statement: str = ""   # 竞选发言（本场只允许一次）
    qualified: bool = True         # 是否还有竞选资格
    eliminated_reason: str = ""    # 被淘汰的原因

    # —— 节流与幂等（服务端替 Agent 兜底，避免无脑重复调用）——
    tk_accepted: bool = False      # 本场是否已响应过计时员号召
    alert_count: int = 0           # 本阶段已播报次数
    speak_count: int = 0           # 本阶段已公开发言次数


class TimerConfig(BaseModel):
    """计时配置（秒）。"""

    reading_seconds: int = 300          # 读题与独立思考
    round_robin_seconds: int = 120      # 每人轮流发言
    free_discussion_seconds: int = 600  # 自由讨论总时长
    election_seconds: int = 60          # 计时员竞选发言窗口
    current_phase_remaining: int = 0    # 当前阶段剩余秒数（由状态机维护）
    #: 倒计时归零后是否自动推进到下一阶段（默认手动，打开才有真实群面的时间压力）
    auto_advance: bool = False


class StageLog(BaseModel):
    """一个阶段的实际停留记录（复盘节奏用）。"""

    stage: str
    label: str
    started: str
    ended: str
    seconds: int
    #: 进入该阶段时设定的时长（0 表示该阶段不计时）
    planned: int = 0


class Conclusion(BaseModel):
    """群面收尾产物：一致结论 / 分歧清单 / 待办与责任人。"""

    summary: str = ""
    disagreements: List[str] = Field(default_factory=list)
    todos: List[str] = Field(default_factory=list)
    submitted_by: str = ""
    submitted_by_name: str = ""
    submitted_at: str = ""


class Message(BaseModel):
    """一条发言或系统记录。"""

    id: str
    sender_id: str
    sender_name: str
    role_type: RoleType
    stage: str
    content: str
    timestamp: str


class RoomState(BaseModel):
    """整间会议室的全部状态。"""

    stage: InterviewStage = InterviewStage.PREPARE
    material: str = ""
    writing_norms: str = DEFAULT_WRITING_NORMS
    participants: Dict[str, Participant] = Field(default_factory=dict)
    timer: TimerConfig = Field(default_factory=TimerConfig)
    current_speaker_id: Optional[str] = None
    messages: List[Message] = Field(default_factory=list)
    archive_file_path: Optional[str] = None
    election_closed: bool = False
    conclusion: Optional[Conclusion] = None
    #: 每个阶段的实际用时
    stage_log: List[StageLog] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 请求体
# --------------------------------------------------------------------------- #
class MaterialRequest(BaseModel):
    material: str


#: 单次公开发言的硬上限（服务端强校验，超出直接拒绝）
MAX_SPEAK_CHARS = 150
#: 计时员播报的上限
MAX_ALERT_CHARS = 40
#: 简历上限
MAX_RESUME_CHARS = 4000
#: 内部思考笔记上限
MAX_THOUGHT_CHARS = 4000


class NormsRequest(BaseModel):
    writing_norms: str


class AdvanceRequest(BaseModel):
    target_stage: Optional[InterviewStage] = None


class HostSpeechRequest(BaseModel):
    content: str
    role_type: RoleType = RoleType.HOST


class TimekeeperRequest(BaseModel):
    participant_id: str


class TimerRequest(BaseModel):
    reading_seconds: Optional[int] = None
    round_robin_seconds: Optional[int] = None
    free_discussion_seconds: Optional[int] = None
    election_seconds: Optional[int] = None
    auto_advance: Optional[bool] = None


class SeedRequest(BaseModel):
    count: int = 4


class ResumeRequest(BaseModel):
    participant_id: str
    resume: str


class SpeakRequest(BaseModel):
    participant_id: str
    content: str


class ConclusionRequest(BaseModel):
    summary: str
    disagreements: str = ""
    todos: str = ""


class ThoughtNoteRequest(BaseModel):
    participant_id: str
    notes: str


class AvatarRequest(BaseModel):
    participant_id: str
    avatar: str  # data:image/...base64 或 http(s) 地址，空字符串 = 恢复首字


class RenameRequest(BaseModel):
    participant_id: str
    name: str


def now_str() -> str:
    """统一的本地时间字符串，前端与归档都用它。"""

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
