"""LGD-MCP — 群面状态机、场控 API 与 MCP 挂载

纯内存状态机 + FastAPI 场控接口 + 单文件前端 + MCP 服务端（SSE / Streamable HTTP）。
外部 Agent 通过 MCP 工具改变状态，前端每秒轮询同一份内存状态。
"""

from __future__ import annotations

import asyncio
import itertools
import os
import re
import secrets
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

# --------------------------------------------------------------------------- #
# 可选依赖路径
# 依赖也可以放在项目内的 .vendor 目录，这里自动挂进 sys.path。
# --------------------------------------------------------------------------- #
_ROOT = Path(__file__).resolve().parent
_VENDOR = _ROOT / ".vendor"
if _VENDOR.is_dir():
    for _sub in ("", "win32", "win32" + os.sep + "lib", "pythonwin", "pywin32_system32"):
        _p = str((_VENDOR / _sub) if _sub else _VENDOR)
        if _p not in sys.path:
            sys.path.append(_p)
    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        for _sub in ("pywin32_system32", "win32", "pythonwin"):
            _d = _VENDOR / _sub
            if _d.is_dir():
                try:
                    os.add_dll_directory(str(_d))
                except OSError:
                    pass

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from models import (
    MAX_ALERT_CHARS,
    MAX_RESUME_CHARS,
    MAX_SPEAK_CHARS,
    MAX_THOUGHT_CHARS,
    ROLE_LABELS,
    STAGE_HINTS,
    STAGE_LABELS,
    STAGE_ORDER,
    STATUS_LABELS,
    TIMED_STAGES,
    AdvanceRequest,
    AvatarRequest,
    Conclusion,
    ConclusionRequest,
    HostSpeechRequest,
    InterviewStage,
    MaterialRequest,
    Message,
    NormsRequest,
    Participant,
    ParticipantStatus,
    RenameRequest,
    ResumeRequest,
    RoleType,
    RoomState,
    StageLog,
    SpeakRequest,
    ThoughtNoteRequest,
    TimekeeperRequest,
    TimerRequest,
    now_str,
)
from norms import DEFAULT_WRITING_NORMS

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
RECORDS_DIR = BASE_DIR / "records"
DEFAULT_PORT = 8787


# --------------------------------------------------------------------------- #
# 默认文本
# --------------------------------------------------------------------------- #
DEFAULT_MATERIAL = """【案例背景】
某二线城市的一家社区书店，连续 18 个月亏损，月均净流出 2.3 万元。
店主手上有 40 万元现金，可以选择：A. 立刻关店止损；B. 转型做会员制阅读空间；C. 整体转让；D. 保留门店、把图书业务搬到线上。

【任务】
请小组在 40 分钟内达成一致：给出一个明确的行动方案，并说明
1) 你选哪条路，为什么；
2) 第一步的 30 天动作清单；
3) 最大的风险是什么，如何兜底。

【约束】
- 只能选一条主路径，可以叠加辅助手段；
- 不得假设外部融资；
- 结论必须能落到「谁、什么时候、做什么」。"""

DEFAULT_NORMS = DEFAULT_WRITING_NORMS


class RoomManager:
    """整间会议室的唯一管理者。所有状态都在这个对象的内存里。"""

    def __init__(self) -> None:
        self.state = RoomState()
        self._lock = asyncio.Lock()
        self._seq = itertools.count(1)
        self._countdown_task: Optional[asyncio.Task] = None
        self._stage_started_dt: Optional[datetime] = None

    # ------------------------------------------------------------------ #
    # 内部工具（都要求调用方已持有 _lock）
    # ------------------------------------------------------------------ #
    def _append(
        self,
        role: RoleType,
        sender_name: str,
        content: str,
        sender_id: str = "",
        stage: Optional[InterviewStage] = None,
    ) -> Message:
        msg = Message(
            id="m%04d" % next(self._seq),
            sender_id=sender_id,
            sender_name=sender_name,
            role_type=role,
            stage=(stage or self.state.stage).value,
            content=content,
            timestamp=now_str(),
        )
        self.state.messages.append(msg)
        return msg

    def _timekeeper(self) -> Optional[Participant]:
        for p in self.state.participants.values():
            if p.is_timekeeper:
                return p
        return None

    def _enter_stage(self, stage: InterviewStage) -> None:
        """进入一个阶段：结算上一阶段用时、重置计时、刷新各人状态、由系统播报。"""

        state = self.state
        now = datetime.now()

        # 0) 结算上一阶段的实际用时（复盘节奏用）
        if self._stage_started_dt is not None:
            prev = state.stage
            planned = {
                InterviewStage.TIMEKEEPER_ELECTION: state.timer.election_seconds,
                InterviewStage.READING_AND_THINKING: state.timer.reading_seconds,
                InterviewStage.ROUND_ROBIN: state.timer.round_robin_seconds,
                InterviewStage.FREE_DISCUSSION: state.timer.free_discussion_seconds,
            }.get(prev, 0)
            state.stage_log.append(
                StageLog(
                    stage=prev.value,
                    label=STAGE_LABELS.get(prev.value, prev.value),
                    started=self._stage_started_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    ended=now.strftime("%Y-%m-%d %H:%M:%S"),
                    seconds=int((now - self._stage_started_dt).total_seconds()),
                    planned=planned,
                )
            )
        self._stage_started_dt = now

        state.stage = stage

        # 1) 计时器
        seconds = {
            InterviewStage.TIMEKEEPER_ELECTION: state.timer.election_seconds,
            InterviewStage.READING_AND_THINKING: state.timer.reading_seconds,
            InterviewStage.ROUND_ROBIN: state.timer.round_robin_seconds,
            InterviewStage.FREE_DISCUSSION: state.timer.free_discussion_seconds,
        }.get(stage, 0)
        state.timer.current_phase_remaining = seconds

        # 2) 参会者状态
        for p in state.participants.values():
            p.alert_count = 0
            p.speak_count = 0
        if stage == InterviewStage.TIMEKEEPER_ELECTION:
            state.election_closed = False
            for p in state.participants.values():
                if p.connected:
                    p.status = ParticipantStatus.WAITING
                    p.qualified = True
                    p.election_statement = ""
                    p.eliminated_reason = ""
            state.current_speaker_id = None
        elif stage == InterviewStage.READING_AND_THINKING:
            for p in state.participants.values():
                if p.connected:
                    p.status = ParticipantStatus.THINKING
            state.current_speaker_id = None
        elif stage == InterviewStage.ROUND_ROBIN:
            for p in state.participants.values():
                if p.connected:
                    p.status = ParticipantStatus.WAITING
            first = self._first_in_checkin_order()
            state.current_speaker_id = first.id if first else None
            if first:
                first.status = ParticipantStatus.SPEAKING
        elif stage == InterviewStage.FREE_DISCUSSION:
            for p in state.participants.values():
                if p.connected:
                    p.status = ParticipantStatus.WAITING
            state.current_speaker_id = None
        elif stage == InterviewStage.HOST_BRIEFING:
            if not state.writing_norms:
                state.writing_norms = DEFAULT_NORMS
        elif stage == InterviewStage.ARCHIVED_AND_DISMISSED:
            state.current_speaker_id = None
            for p in state.participants.values():
                p.status = ParticipantStatus.WAITING

        # 3) 系统播报
        self._append(RoleType.SYSTEM, "系统", STAGE_HINTS[stage.value], stage=stage)

        if stage == InterviewStage.TIMEKEEPER_ELECTION:
            connected = [p for p in state.participants.values() if p.connected]
            self._append(
                RoleType.SYSTEM,
                "系统",
                "竞选规则：窗口 %d 秒，每位候选人仅有一次发言机会，请用一句话说明控时方案；"
                "窗口结束后由主持人指定人选，未发言者同样具备资格。"
                % state.timer.election_seconds,
                stage=stage,
            )
            if not connected:
                self._append(
                    RoleType.SYSTEM, "系统", "当前尚无已签到的候选人，请先完成签到再开启竞选。", stage=stage
                )

        if stage == InterviewStage.ROUND_ROBIN and state.current_speaker_id:
            speaker = state.participants[state.current_speaker_id]
            self._append(
                RoleType.SYSTEM,
                "系统",
                "按签到顺序，首位发言者为 %s。" % speaker.name,
                stage=stage,
            )

    def _checkin_order(self) -> list[Participant]:
        pool = [p for p in self.state.participants.values() if p.connected]
        pool.sort(key=lambda p: (p.checkin_time or "9999", p.id))
        return pool

    def _first_in_checkin_order(self) -> Optional[Participant]:
        pool = self._checkin_order()
        return pool[0] if pool else None

    def _close_election(self, by_timeout: bool) -> None:
        """关掉竞选窗口。不淘汰任何人：没说话的只是「没参与竞争」，随时可以照样被指定。"""

        st = self.state
        if st.election_closed:
            return
        st.election_closed = True
        window = st.timer.election_seconds

        for p in self._checkin_order():
            if p.status == ParticipantStatus.SPEAKING:
                p.status = ParticipantStatus.WAITING
            p.eliminated_reason = ""

        spoke = [p.name for p in self._checkin_order() if p.election_statement.strip()]
        silent = [p.name for p in self._checkin_order() if not p.election_statement.strip()]

        self._append(
            RoleType.SYSTEM,
            "系统",
            "竞选窗口已关闭（%d 秒）。已发言：%s。" % (window, "、".join(spoke) if spoke else "无"),
        )
        if silent:
            self._append(
                RoleType.SYSTEM,
                "系统",
                "未发言：%s（不影响指定）。" % "、".join(silent),
            )
        self._append(RoleType.SYSTEM, "系统", "请主持人指定本场计时员。")
        st.current_speaker_id = None

    def _set_speaker(self, speaker: Participant) -> None:
        for p in self.state.participants.values():
            if p.id != speaker.id and p.status == ParticipantStatus.SPEAKING:
                p.status = ParticipantStatus.WAITING
        speaker.status = ParticipantStatus.SPEAKING
        self.state.current_speaker_id = speaker.id

    def _rotate_speaker(self) -> bool:
        """轮流发言阶段：把发言权交给下一位还没发言的人。返回是否发生了轮转。"""

        order = self._checkin_order()
        if not order:
            return False
        spoken = {
            m.sender_id
            for m in self.state.messages
            if m.stage == InterviewStage.ROUND_ROBIN.value
            and m.role_type == RoleType.CANDIDATE
        }
        current = self.state.current_speaker_id
        idx = next((i for i, p in enumerate(order) if p.id == current), -1)
        candidates = order[idx + 1:] + order[: max(idx + 1, 0)]
        for p in candidates:
            if p.id not in spoken:
                # 只换发言权，不再往消息流里写「接下来请 X 发言」，避免刷屏
                self._set_speaker(p)
                return True
        return False

    def _auto_advance_locked(self) -> None:
        """倒计时归零后自动进入下一阶段（需要有锁的一方调用）。"""

        idx = STAGE_ORDER.index(self.state.stage)
        if idx >= len(STAGE_ORDER) - 1:
            return
        nxt = STAGE_ORDER[idx + 1]
        self._enter_stage(nxt)
        if nxt == InterviewStage.ARCHIVED_AND_DISMISSED:
            self._archive()

    def _render_archive(self) -> str:
        """把整场数据渲染成一份 Markdown。"""

        st = self.state
        stage_name = STAGE_LABELS.get(st.stage.value, st.stage.value)
        lines = [
            "# 无领导小组讨论记录 · LGD-MCP",
            "",
            "| 项目 | 内容 |",
            "| --- | --- |",
            "| 归档时间 | %s |" % now_str(),
            "| 结束阶段 | %s（%s） |" % (stage_name, st.stage.value),
            "| 参会人数 | %d |" % len(st.participants),
            "| 签到人数 | %d |" % sum(1 for p in st.participants.values() if p.connected),
            "| 发言条数 | %d |" % len(st.messages),
            "",
            "---",
            "",
            "## 一、会前群面资料",
            "",
            st.material.strip() or "（未录入）",
            "",
            "## 二、群面写作与行动规范",
            "",
            st.writing_norms.strip() or "（未下发）",
            "",
            "## 三、签到表",
            "",
            "| 序号 | 姓名 | 连通性 | 签到时间 | 计时员 | 竞选资格 | 状态 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for i, p in enumerate(self._sorted_participants(), 1):
            lines.append(
                "| %d | %s | %s | %s | %s | %s | %s |"
                % (
                    i,
                    p.name,
                    "已连通" if p.connected else "未连通",
                    p.checkin_time or "—",
                    "是" if p.is_timekeeper else "—",
                    "合格" if p.qualified else "淘汰",
                    STATUS_LABELS.get(p.status.value, p.status.value),
                )
            )

        lines += ["", "## 四、计时员竞选", ""]
        if not any(p.election_statement or not p.qualified for p in self._sorted_participants()):
            lines += ["（本场未进行竞选）", ""]
        else:
            for p in self._sorted_participants():
                if p.is_timekeeper:
                    verdict = "**当选计时员**"
                elif p.qualified:
                    verdict = "合格，未当选"
                else:
                    verdict = "已淘汰"
                lines += ["### %s · %s" % (p.name, verdict), ""]
                if p.election_statement.strip():
                    lines += ["> " + p.election_statement.strip().replace("\n", "\n> "), ""]
                else:
                    lines += ["（竞选窗口内没有发言）", ""]
                if p.eliminated_reason:
                    lines += ["淘汰原因：%s" % p.eliminated_reason, ""]

        # 计时员履职：报了几次、什么时候报的
        tk = self._timekeeper()
        alerts = [m for m in st.messages if m.role_type == RoleType.TIMEKEEPER]
        lines += ["", "## 五、计时员履职", ""]
        if tk is None:
            lines += ["（本场未指定计时员）", ""]
        else:
            verdict = "未履职" if not alerts else ("已履职" if len(alerts) >= 2 else "部分履职")
            lines += [
                "- 计时员：**%s**" % tk.name,
                "- 播报次数：**%d**" % len(alerts),
                "- 判定：%s" % verdict,
                "",
            ]
            if alerts:
                lines += ["| 时间 | 阶段 | 播报内容 |", "| --- | --- | --- |"]
                for m in alerts:
                    lines.append(
                        "| %s | %s | %s |"
                        % (m.timestamp[-8:], STAGE_LABELS.get(m.stage, m.stage), m.content)
                    )
                lines.append("")
            else:
                lines += [
                    "> ⚠ 全程一次时都没报。真实群面里计时员不报时属于角色未履职。",
                    "",
                ]

        lines += ["## 六、简历汇总", ""]
        for p in self._sorted_participants():
            lines += ["### %s" % p.name, "", p.resume.strip() or "（未提交）", ""]

        lines += ["## 七、独立思考笔记", ""]
        for p in self._sorted_participants():
            lines += ["### %s" % p.name, "", p.thought_notes.strip() or "（未记录）", ""]

        counts: dict[str, int] = {}
        for m in st.messages:
            if m.role_type == RoleType.CANDIDATE:
                counts[m.sender_id] = counts.get(m.sender_id, 0) + 1

        lines += ["## 八、结论与待办", ""]
        if st.conclusion is None:
            lines += [
                "> ⚠ 本场未提交结论。规范要求会议结束前产出一致结论、分歧清单与待办责任人。",
                "",
            ]
        else:
            c = st.conclusion
            lines += [
                "由 %s 于 %s 提交。" % (c.submitted_by_name or c.submitted_by, c.submitted_at),
                "",
                "### 一致结论",
                "",
                c.summary,
                "",
                "### 分歧清单",
                "",
            ]
            lines += ["- %s" % d for d in c.disagreements] or ["（未列出）", ""]
            lines += ["", "### 待办与责任人", ""]
            lines += ["- %s" % t for t in c.todos] or ["（未列出）", ""]
            lines.append("")

        # 发言统计：总数 + 按阶段分布
        stage_counts: dict[str, dict[str, int]] = {}
        for m in st.messages:
            if m.role_type == RoleType.CANDIDATE:
                stage_counts.setdefault(m.sender_id, {})
                stage_counts[m.sender_id][m.stage] = (
                    stage_counts[m.sender_id].get(m.stage, 0) + 1
                )

        speak_stages = [
            InterviewStage.TIMEKEEPER_ELECTION,
            InterviewStage.ROUND_ROBIN,
            InterviewStage.FREE_DISCUSSION,
        ]
        lines += ["## 九、发言统计", ""]
        header = "| 姓名 | 公开发言 | " + " | ".join(
            STAGE_LABELS[s.value] for s in speak_stages
        ) + " |"
        lines += [header, "|" + " --- |" * (len(speak_stages) + 2)]
        for p in self._sorted_participants():
            per = stage_counts.get(p.id, {})
            cells = [str(per.get(s.value, 0)) for s in speak_stages]
            lines.append(
                "| %s | %d | %s |"
                % (p.name, counts.get(p.id, 0), " | ".join(cells))
            )
        silent = [
            p.name
            for p in self._sorted_participants()
            if p.connected and counts.get(p.id, 0) == 0
        ]
        if silent:
            lines += ["", "> ⚠ 全程没有公开发言：%s" % "、".join(silent)]
        lines.append("")

        lines += ["## 十、发言与场控记录", ""]
        for m in st.messages:
            role = ROLE_LABELS.get(m.role_type.value, m.role_type.value)
            lines.append(
                "- `%s` **%s**（%s · %s）：%s"
                % (m.timestamp, m.sender_name, role, m.stage, m.content)
            )
        if not st.messages:
            lines.append("（无记录）")

        lines += ["", "## 十一、阶段用时", ""]
        if not st.stage_log:
            lines += ["（尚无阶段记录）", ""]
        else:
            lines += [
                "| 阶段 | 设定时长 | 实际用时 | 偏差 |",
                "| --- | --- | --- | --- |",
            ]
            total = 0
            for s in st.stage_log:
                total += s.seconds
                planned = "%d 秒" % s.planned if s.planned else "—"
                if s.planned:
                    diff = s.seconds - s.planned
                    delta = ("+%d" % diff) if diff > 0 else ("%d" % diff)
                    delta += " 秒"
                else:
                    delta = "—"
                lines.append(
                    "| %s | %s | %d 秒 | %s |" % (s.label, planned, s.seconds, delta)
                )
            lines += ["", "合计实际用时：%d 秒（约 %.1f 分钟）。" % (total, total / 60.0), ""]

        lines += [
            "",
            "## 十二、计时配置",
            "",
            "- 计时员竞选：%d 秒" % st.timer.election_seconds,
            "- 读题思考：%d 秒" % st.timer.reading_seconds,
            "- 每人轮流发言：%d 秒" % st.timer.round_robin_seconds,
            "- 自由讨论：%d 秒" % st.timer.free_discussion_seconds,
            "- 阶段超时自动推进：%s" % ("开启" if st.timer.auto_advance else "关闭"),
            "",
            "---",
            "",
            "_由 LGD-MCP 自动生成。_",
            "",
        ]
        return "\n".join(lines)

    def _sorted_participants(self) -> list[Participant]:
        return sorted(
            self.state.participants.values(),
            key=lambda p: (p.checkin_time or "9999", p.id),
        )

    def _archive(self) -> str:
        RECORDS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = RECORDS_DIR / ("group_interview_%s.md" % stamp)
        path.write_text(self._render_archive(), encoding="utf-8")
        rel = path.relative_to(BASE_DIR).as_posix()
        self.state.archive_file_path = rel
        self._append(RoleType.SYSTEM, "系统", "本场记录已归档到 %s。" % rel)
        return rel

    # ------------------------------------------------------------------ #
    # 对外接口（自己加锁）
    # ------------------------------------------------------------------ #
    async def my_view(self, agent_id: str) -> dict:
        """某个 Agent 自己的资料与待办。"""

        async with self._lock:
            p = self.state.participants.get(agent_id)
            if p is None:
                return {"found": False, "agent_id": agent_id, "todo": "你还没签到，先调用 check_in。"}
            return {
                "found": True,
                "agent_id": p.id,
                "name": p.name,
                "is_timekeeper": p.is_timekeeper,
                "resume": p.resume,
                "thought_notes": p.thought_notes,
                "election_statement": p.election_statement,
                "stage": self.state.stage.value,
                "todo": self._todo_for(p),
            }

    def _todo_for_stranger(self) -> str:
        """还没进名单的人，也要按阶段说话，不能一律催签到。"""

        stage = self.state.stage
        if stage == InterviewStage.NOTIFY_AND_CHECKIN:
            return "你还没签到，调用 check_in(agent_id, name) 完成签到。"
        if stage == InterviewStage.PREPARE:
            return "主持人在准备资料，等签到阶段开始。每 5 秒再问一次。"
        if stage == InterviewStage.ARCHIVED_AND_DISMISSED:
            return "本场已结束，停止行动。"
        return (
            "本场已进入「%s」，签到窗口已关闭，你无法再加入。"
            % STAGE_LABELS.get(stage.value, stage.value)
        )

    def _todo_for(self, p: Participant) -> str:
        """给某个 Agent 的一句话指令：此刻唯一该做的事。

        原则：一句话只指一个动作，做完后再说下一句；已经做过的不要重复催。
        """

        st = self.state
        stage = st.stage
        remain = st.timer.current_phase_remaining

        if stage == InterviewStage.ARCHIVED_AND_DISMISSED:
            return "本场已结束，停止行动。"
        if stage == InterviewStage.PREPARE:
            return "主持人在准备资料，等。每 5 秒再问一次。"
        if stage == InterviewStage.NOTIFY_AND_CHECKIN:
            return "签到阶段，调用 check_in(agent_id, name)。"
        if stage == InterviewStage.RESUME_COLLECTION:
            if not p.resume:
                return "简历收集阶段，你还没交简历。调用 submit_resume 写背景、擅长、短板、习惯。"
            return "简历已交，等主持人宣讲。每 5 秒再问一次。"
        if stage == InterviewStage.HOST_BRIEFING:
            if p.tk_accepted:
                return "你已经报名过计时员，等竞选开始。不要重复报名。"
            if p.is_timekeeper:
                return "宣讲阶段。想争取连任就调 accept_timekeeper_role 报名。"
            return "宣讲阶段。想当计时员就调 accept_timekeeper_role 报名；不想就等竞选。"
        if stage == InterviewStage.TIMEKEEPER_ELECTION:
            if st.election_closed:
                return "竞选已关闭，等主持人指定计时员。"
            if p.election_statement.strip():
                return "你已经争取过了，等主持人指定。"
            return "竞选阶段，调用 speak 用一句话说明你的控时方案（每人仅一次）。"
        if stage == InterviewStage.MATERIAL_AND_TIMER:
            return "资料与计时设定中，先别发言，等读题阶段。"
        if stage == InterviewStage.READING_AND_THINKING:
            if not p.thought_notes:
                return "读题阶段，调用 submit_thought 写下关键数字、实质分歧、初步判断。"
            if p.is_timekeeper and p.alert_count == 0 and 0 < remain <= 90:
                return (
                    "笔记已交。你是计时员，本阶段剩余 %d 秒，调用 broadcast_time_alert 报一次时。"
                    % remain
                )
            return "笔记已交，等轮流发言。每 5 秒再问一次。"
        if stage == InterviewStage.ROUND_ROBIN:
            if st.current_speaker_id == p.id:
                return "轮到你发言了，立刻调用 speak 给出你的初步结论（不超过 150 字）。"
            return "还没轮到你，等。每 3 秒再问一次。"
        if stage == InterviewStage.FREE_DISCUSSION:
            if p.speak_count < 2:
                return (
                    "自由讨论，剩余 %d 秒。调用 speak 说一条，先报意图：补充、质疑或收敛。"
                    % remain
                )
            if p.is_timekeeper and p.alert_count == 0 and 0 < remain <= 120:
                return "你已发过言。作为计时员，调用 broadcast_time_alert 提醒一次剩余时间。"
            if st.conclusion is None:
                return "本场还没有结论。可调用 submit_conclusion 提交一致结论、分歧与待办。"
            return "等其他人补充；主持人归档后停止。"
        return "按 interview://room/status 里的当前阶段行动。"

    async def snapshot(self, host: bool = False, viewer: Optional[str] = None) -> dict:
        """状态快照。

        host=True  → 主持人视角，全量（简历、笔记、资料全文都在）
        host=False → 公开视角：简历与内部笔记被抹掉，资料按阶段决定是否可见
        viewer     → 指定某个 agent_id 时，额外返回它自己的私有字段
        """

        async with self._lock:
            idx = STAGE_ORDER.index(self.state.stage)
            st = self.state
            candidates = [
                {
                    "id": p.id,
                    "name": p.name,
                    "statement": p.election_statement,
                    "qualified": p.qualified,
                    "status": p.status.value,
                    "eliminated_reason": p.eliminated_reason,
                }
                for p in self._checkin_order()
            ]

            state = st.model_dump(mode="json")

            if not host:
                # 资料只在读题阶段及之后可见
                if STAGE_ORDER.index(st.stage) < STAGE_ORDER.index(
                    InterviewStage.READING_AND_THINKING
                ):
                    state["material"] = ""
                    state["material_locked"] = True
                for pid, p in state["participants"].items():
                    p["resume"] = ""
                    p["thought_notes"] = ""
                    p["election_statement"] = (
                        p["election_statement"] if st.election_closed or
                        st.stage == InterviewStage.TIMEKEEPER_ELECTION else ""
                    )
                    if pid == viewer:
                        src = st.participants.get(pid)
                        if src is not None:
                            p["resume"] = src.resume
                            p["thought_notes"] = src.thought_notes
                            p["election_statement"] = src.election_statement

            return {
                "state": state,
                "meta": {
                    "stages": [
                        {"value": s.value, "label": STAGE_LABELS[s.value]} for s in STAGE_ORDER
                    ],
                    "stage_index": idx,
                    "stage_hint": STAGE_HINTS[st.stage.value],
                    "status_labels": STATUS_LABELS,
                    "role_labels": ROLE_LABELS,
                    "timed_stages": sorted(TIMED_STAGES),
                    "records_dir": "records",
                    "election": {
                        "active": st.stage == InterviewStage.TIMEKEEPER_ELECTION
                        and not st.election_closed,
                        "closed": st.election_closed,
                        "window_seconds": st.timer.election_seconds,
                        "remaining": st.timer.current_phase_remaining
                        if st.stage == InterviewStage.TIMEKEEPER_ELECTION
                        else 0,
                        "candidates": candidates,
                        "spoken": sum(1 for c in candidates if c["statement"]),
                        "qualified": sum(1 for c in candidates if c["qualified"]),
                    },
                    "prompt": {
                        "stage": st.stage.value,
                        "remaining": st.timer.current_phase_remaining,
                        "text": self._prompt_text(),
                    },
                },
            }

    def _prompt_text(self) -> str:
        """当前阶段下发给 Agent 的提示词（含倒计时，Agent 直接喂给模型）。"""

        st = self.state
        stage = st.stage
        remain = st.timer.current_phase_remaining

        if stage == InterviewStage.TIMEKEEPER_ELECTION:
            if st.election_closed:
                return (
                    "【竞选已关闭】窗口已经结束，你不能再竞选发言。\n"
                    "现在等主持人指定计时员；被指定后你需要按节点播报剩余时间。"
                )
            return (
                "【限时任务 · 计时员竞选】\n"
                "剩余 %d 秒。窗口结束后由主持人指定人选，未发言者同样具备资格。\n"
                "你仅有一次发言机会，请用不超过 80 字说明控时方案："
                "提醒节奏、超时处理、抢话应对。\n"
                "本阶段发言仅作为指定依据，最终人选由主持人决定。" % remain
            )
        if stage == InterviewStage.READING_AND_THINKING:
            return (
                "【限时任务 · 读题与独立思考】\n"
                "剩余 %d 秒，本阶段禁止公开发言。\n"
                "请在笔记中记录三项内容：关键数字、实质分歧、初步判断。" % remain
            )
        if stage == InterviewStage.ROUND_ROBIN:
            cur = st.participants.get(st.current_speaker_id or "")
            return (
                "【限时任务 · 轮流发言】\n"
                "当前发言者：%s。每人 %d 秒，本环节剩余 %d 秒。\n"
                "请先给出结论，再说明理由与依据，避免复述资料原文。"
                % (cur.name if cur else "（未指定）", st.timer.round_robin_seconds, remain)
            )
        if stage == InterviewStage.FREE_DISCUSSION:
            return (
                "【限时任务 · 自由讨论】\n"
                "剩余 %d 秒。可主动接话，但每次发言请先表明意图：补充、质疑或收敛。\n"
                "目标为收敛出一致结论、分歧清单与待办责任人。" % remain
            )
        if stage == InterviewStage.HOST_BRIEFING:
            return "【规则宣讲】请听取主持人宣读规则，本阶段无需发言，规则见《写作与行动规范》。"
        if stage == InterviewStage.NOTIFY_AND_CHECKIN:
            return "【签到】请上报接入状态，完成连通性签到。"
        if stage == InterviewStage.RESUME_COLLECTION:
            return "【简历收集】请提交个人背景、擅长领域、短板与工作习惯。"
        if stage == InterviewStage.MATERIAL_AND_TIMER:
            return "【资料与计时】主持人正在下发群面资料并设定各环节时长，本阶段请勿发言。"
        if stage == InterviewStage.ARCHIVED_AND_DISMISSED:
            return "【已解散】本场会议结束，记录已归档。"
        return "【会前筹备】主持人正在录入本场群面资料。"

    async def start_election(self) -> dict:
        async with self._lock:
            target_idx = STAGE_ORDER.index(InterviewStage.TIMEKEEPER_ELECTION)
            current_idx = STAGE_ORDER.index(self.state.stage)
            if current_idx > target_idx:
                raise HTTPException(status_code=400, detail="已经过了竞选阶段")
            self._enter_stage(InterviewStage.TIMEKEEPER_ELECTION)
            return {
                "ok": True,
                "stage": self.state.stage.value,
                "window": self.state.timer.election_seconds,
            }

    async def close_election(self) -> dict:
        async with self._lock:
            if self.state.stage != InterviewStage.TIMEKEEPER_ELECTION:
                raise HTTPException(status_code=400, detail="当前不在竞选阶段")
            self._close_election(by_timeout=False)
            return {
                "ok": True,
                "qualified": [p.name for p in self._checkin_order() if p.qualified],
                "dropped": [p.name for p in self._checkin_order() if not p.qualified],
            }

    async def set_material(self, material: str) -> dict:
        async with self._lock:
            self.state.material = material
            self._append(RoleType.SYSTEM, "系统", "群面资料已更新（%d 字）。" % len(material))
            return {"ok": True}

    async def set_norms(self, norms: str) -> dict:
        async with self._lock:
            self.state.writing_norms = norms
            self._append(RoleType.SYSTEM, "系统", "群面写作与行动规范已更新（%d 字）。" % len(norms))
            return {"ok": True}

    async def advance(self, target: Optional[InterviewStage] = None) -> dict:
        async with self._lock:
            current_idx = STAGE_ORDER.index(self.state.stage)
            # 轮流发言阶段：先轮转到下一位还没发言的人，所有人都发过才进下一阶段
            if target is None and self.state.stage == InterviewStage.ROUND_ROBIN:
                if self._rotate_speaker():
                    return {
                        "ok": True,
                        "stage": self.state.stage.value,
                        "rotated": True,
                        "current_speaker_id": self.state.current_speaker_id,
                    }
            if target is None:
                if current_idx >= len(STAGE_ORDER) - 1:
                    raise HTTPException(status_code=400, detail="已经是最后一个阶段")
                nxt = STAGE_ORDER[current_idx + 1]
            else:
                if STAGE_ORDER.index(target) <= current_idx:
                    raise HTTPException(status_code=400, detail="状态机只允许向前推进")
                nxt = target
            self._enter_stage(nxt)
            archived = None
            if nxt == InterviewStage.ARCHIVED_AND_DISMISSED:
                archived = self._archive()
            return {"ok": True, "stage": nxt.value, "archived": archived}

    async def host_speech(self, content: str, role: RoleType) -> dict:
        content = content.strip()
        if not content:
            raise HTTPException(status_code=400, detail="发言内容不能为空")
        async with self._lock:
            sender = self._timekeeper() if role == RoleType.TIMEKEEPER else None
            name = sender.name if sender else "主持人"
            sid = sender.id if sender else "host"
            msg = self._append(role, name, content, sender_id=sid)
            return {"ok": True, "message": msg.model_dump(mode="json")}

    async def candidate_speech(self, participant_id: str, content: str) -> dict:
        """候选人发言。竞选阶段 = 竞选宣言（限一次）；轮流发言阶段说完自动交棒。"""

        content = content.strip()
        if not content:
            raise HTTPException(status_code=400, detail="发言内容不能为空")
        if len(content) > MAX_SPEAK_CHARS:
            raise HTTPException(
                status_code=400,
                detail="单次发言不超过 %d 字（当前 %d 字）" % (MAX_SPEAK_CHARS, len(content)),
            )
        async with self._lock:
            stage = self.state.stage
            if stage not in (
                InterviewStage.TIMEKEEPER_ELECTION,
                InterviewStage.ROUND_ROBIN,
                InterviewStage.FREE_DISCUSSION,
            ):
                raise HTTPException(
                    status_code=400,
                    detail="当前阶段（%s）不接受公开发言" % STAGE_LABELS.get(stage.value, stage.value),
                )
            p = self.state.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            if not p.connected:
                raise HTTPException(status_code=400, detail="该候选人尚未连通")

            if stage == InterviewStage.ROUND_ROBIN and self.state.current_speaker_id != participant_id:
                cur = self.state.participants.get(self.state.current_speaker_id or "")
                raise HTTPException(
                    status_code=400,
                    detail="当前轮次属于 %s，尚未轮到你" % (cur.name if cur else "（无人）"),
                )

            if stage == InterviewStage.TIMEKEEPER_ELECTION:
                if self.state.election_closed:
                    raise HTTPException(status_code=400, detail="竞选窗口已关闭")
                if p.election_statement.strip():
                    raise HTTPException(status_code=400, detail="竞选阶段每人只能发言一次")
                p.election_statement = content
                p.status = ParticipantStatus.SPEAKING
                self.state.current_speaker_id = p.id
                msg = self._append(RoleType.CANDIDATE, p.name, content, sender_id=p.id)
                return {"ok": True, "message": msg.model_dump(mode="json"), "election": True}

            self._set_speaker(p)
            msg = self._append(RoleType.CANDIDATE, p.name, content, sender_id=p.id)
            p.speak_count += 1
            rotated = False
            # 轮流发言：说完立刻把指针交给下一位
            if self.state.stage == InterviewStage.ROUND_ROBIN:
                rotated = self._rotate_speaker()
                if not rotated:
                    self.state.current_speaker_id = None
            return {
                "ok": True,
                "message": msg.model_dump(mode="json"),
                "rotated": rotated,
                "next_speaker_id": self.state.current_speaker_id,
            }

    async def end_turn(self, participant_id: str) -> dict:
        """候选人主动结束本轮发言，发言权交给下一位。"""

        async with self._lock:
            st = self.state
            p = st.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            if st.stage != InterviewStage.ROUND_ROBIN:
                raise HTTPException(status_code=400, detail="只有轮流发言阶段需要交棒")
            if st.current_speaker_id != participant_id:
                raise HTTPException(status_code=400, detail="现在不是 %s 的轮次" % p.name)
            p.status = ParticipantStatus.WAITING
            rotated = self._rotate_speaker()
            if not rotated:
                st.current_speaker_id = None
            return {
                "ok": True,
                "rotated": rotated,
                "current_speaker_id": st.current_speaker_id,
            }

    async def assign_timekeeper(self, participant_id: str) -> dict:
        """人类主持人拍板。竞选阶段：先关窗口（不淘汰），再从名单里选。"""

        async with self._lock:
            p = self.state.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            if not p.connected:
                raise HTTPException(status_code=400, detail="该候选人尚未连通，不可担任计时员")

            in_election = self.state.stage == InterviewStage.TIMEKEEPER_ELECTION
            if in_election and not self.state.election_closed:
                self._close_election(by_timeout=False)

            for other in self.state.participants.values():
                other.is_timekeeper = False
            p.is_timekeeper = True
            self._append(
                RoleType.SYSTEM, "系统", "主持人指定 %s 为本场计时员。" % p.name, sender_id=p.id
            )

            if in_election:
                self._enter_stage(InterviewStage.MATERIAL_AND_TIMER)
                return {
                    "ok": True,
                    "timekeeper": p.model_dump(mode="json"),
                    "stage": self.state.stage.value,
                }
            return {"ok": True, "timekeeper": p.model_dump(mode="json")}

    async def set_timer(self, req: TimerRequest) -> dict:
        async with self._lock:
            t = self.state.timer
            if req.reading_seconds is not None:
                t.reading_seconds = max(0, req.reading_seconds)
            if req.round_robin_seconds is not None:
                t.round_robin_seconds = max(0, req.round_robin_seconds)
            if req.free_discussion_seconds is not None:
                t.free_discussion_seconds = max(0, req.free_discussion_seconds)
            if req.election_seconds is not None:
                t.election_seconds = max(0, req.election_seconds)
            if req.auto_advance is not None:
                t.auto_advance = req.auto_advance
            current = {
                InterviewStage.TIMEKEEPER_ELECTION: t.election_seconds,
                InterviewStage.READING_AND_THINKING: t.reading_seconds,
                InterviewStage.ROUND_ROBIN: t.round_robin_seconds,
                InterviewStage.FREE_DISCUSSION: t.free_discussion_seconds,
            }.get(self.state.stage)
            if current is not None and not (
                self.state.stage == InterviewStage.TIMEKEEPER_ELECTION and self.state.election_closed
            ):
                t.current_phase_remaining = current
            self._append(
                RoleType.SYSTEM,
                "系统",
                "计时设置已更新：竞选 %d 秒 / 读题 %d 秒 / 轮流发言 %d 秒 / 自由讨论 %d 秒。"
                % (t.election_seconds, t.reading_seconds, t.round_robin_seconds, t.free_discussion_seconds),
            )
            return {"ok": True, "timer": t.model_dump(mode="json")}

    async def archive(self) -> dict:
        async with self._lock:
            rel = self._archive()
            return {"ok": True, "archive_file_path": rel}

    async def submit_resume(self, participant_id: str, resume: str) -> dict:
        async with self._lock:
            p = self.state.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            if len(resume) > MAX_RESUME_CHARS:
                raise HTTPException(status_code=400, detail="简历超过 %d 字" % MAX_RESUME_CHARS)
            p.resume = resume
            if p.status == ParticipantStatus.ONLINE:
                p.status = ParticipantStatus.RESUME_SUBMITTED
            self._append(
                RoleType.SYSTEM, "系统", "%s 已提交简历（%d 字）。" % (p.name, len(resume)),
                sender_id=p.id,
            )
            return {"ok": True}

    async def submit_thought(self, participant_id: str, notes: str) -> dict:
        async with self._lock:
            p = self.state.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            if self.state.stage != InterviewStage.READING_AND_THINKING:
                raise HTTPException(status_code=400, detail="当前阶段不接受思考笔记")
            if len(notes) > MAX_THOUGHT_CHARS:
                raise HTTPException(status_code=400, detail="思考笔记超过 %d 字" % MAX_THOUGHT_CHARS)
            p.thought_notes = notes
            self._append(
                RoleType.SYSTEM, "系统", "%s 已记录思考笔记（%d 字）。" % (p.name, len(notes)),
                sender_id=p.id,
            )
            return {"ok": True}

    async def set_avatar(self, participant_id: str, avatar: str) -> dict:
        async with self._lock:
            p = self.state.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            if avatar and len(avatar) > 900_000:
                raise HTTPException(status_code=400, detail="头像太大了，请压到 160×160 以内")
            p.avatar = avatar
            self._append(
                RoleType.SYSTEM,
                "系统",
                "%s 更新了头像。" % p.name if avatar else "%s 恢复默认头像。" % p.name,
                sender_id=p.id,
            )
            return {"ok": True, "avatar": p.avatar}

    async def rename(self, participant_id: str, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="昵称不能为空")
        if len(name) > 24:
            raise HTTPException(status_code=400, detail="昵称太长")
        async with self._lock:
            p = self.state.participants.get(participant_id)
            if p is None:
                raise HTTPException(status_code=404, detail="查无此人")
            old = p.name
            p.name = name
            self._append(RoleType.SYSTEM, "系统", "%s 改名为 %s。" % (old, name), sender_id=p.id)
            return {"ok": True, "name": p.name}

    async def checkin(self, participant_id: str, name: Optional[str] = None) -> dict:
        async with self._lock:
            p = self.state.participants.get(participant_id)
            if p is None:
                p = Participant(id=participant_id, name=name or participant_id)
                self.state.participants[participant_id] = p
            p.connected = True
            if name:
                p.name = name
            if not p.checkin_time:
                p.checkin_time = now_str()
            self._append(RoleType.SYSTEM, "系统", "%s 已接入并完成签到。" % p.name, sender_id=p.id)
            return {"ok": True, "participant": p.model_dump(mode="json")}

    async def submit_conclusion(
        self, agent_id: str, summary: str, disagreements: str = "", todos: str = ""
    ) -> dict:
        """自由讨论阶段收敛本场结论：一致结论 / 分歧清单 / 待办与责任人。"""

        def split_items(raw: str) -> list[str]:
            return [x.strip(" -·\t") for x in re.split(r"[\n;；]+", raw or "") if x.strip(" -·\t")]

        summary = (summary or "").strip()
        if not summary:
            raise ValueError("结论不能为空")
        async with self._lock:
            p = self.state.participants.get(agent_id)
            if p is None and agent_id != "host":
                raise ValueError("未找到该参会者，请先完成签到")
            if self.state.stage != InterviewStage.FREE_DISCUSSION:
                raise ValueError(
                    "当前阶段为 %s，仅自由讨论阶段可以提交结论" % self.state.stage.value
                )
            self.state.conclusion = Conclusion(
                summary=summary,
                disagreements=split_items(disagreements),
                todos=split_items(todos),
                submitted_by=agent_id,
                submitted_by_name=p.name if p else "主持人",
                submitted_at=now_str(),
            )
            self._append(
                RoleType.SYSTEM,
                "系统",
                "%s 提交了本场结论。" % (p.name if p else "主持人"),
                sender_id=agent_id,
            )
            return {"conclusion": self.state.conclusion.model_dump(mode="json")}

    async def reset(self) -> dict:
        async with self._lock:
            self.state = RoomState()
            self._seq = itertools.count(1)
            self._stage_started_dt = None
            self._append(RoleType.SYSTEM, "系统", "会议室已重置。")
            return {"ok": True}

    # ------------------------------------------------------------------ #
    # MCP 专用的状态摘要与动作入口
    # ------------------------------------------------------------------ #
    async def status_digest(self, agent_id: str = "") -> dict:
        async with self._lock:
            return self._status_unlocked(agent_id)

    def _status_unlocked(self, agent_id: str = "") -> dict:
        st = self.state
        recent = st.messages[-5:]
        me = st.participants.get(agent_id) if agent_id else None
        # 资料在读题阶段之前不给正文，Agent 不该提前看到案例
        locked = STAGE_ORDER.index(st.stage) < STAGE_ORDER.index(
            InterviewStage.READING_AND_THINKING
        )
        return {
            "stage": st.stage.value,
            "stage_label": STAGE_LABELS.get(st.stage.value, st.stage.value),
            "phase_remaining": st.timer.current_phase_remaining,
            "current_speaker_id": st.current_speaker_id,
            "current_speaker_name": (
                st.participants[st.current_speaker_id].name
                if st.current_speaker_id and st.current_speaker_id in st.participants
                else None
            ),
            "timekeeper_id": next(
                (p.id for p in st.participants.values() if p.is_timekeeper), None
            ),
            "material": "" if locked else st.material,
            "material_locked": locked,
            "todo": self._todo_for(me) if me is not None else self._todo_for_stranger(),
            "is_timekeeper": bool(me and me.is_timekeeper),
            "checked_in": [
                {"id": p.id, "name": p.name, "at": p.checkin_time}
                for p in self._checkin_order()
            ],
            "election": {
                "active": st.stage == InterviewStage.TIMEKEEPER_ELECTION
                and not st.election_closed,
                "closed": st.election_closed,
                "window": st.timer.election_seconds,
            },
            "conclusion": st.conclusion.model_dump(mode="json") if st.conclusion else None,
            "recent_messages": [
                {
                    "sender": m.sender_name,
                    "role": m.role_type.value,
                    "stage": m.stage,
                    "content": m.content,
                }
                for m in recent
            ],
        }

    async def register_agent(self, agent_id: str, name: str) -> dict:
        agent_id = (agent_id or "").strip()
        name = (name or "").strip() or agent_id
        if not agent_id:
            raise ValueError("agent_id 不能为空")
        async with self._lock:
            p = self.state.participants.get(agent_id)
            if p is None:
                p = Participant(id=agent_id, name=name)
                self.state.participants[agent_id] = p
            p.connected = True
            p.name = name
            if not p.checkin_time:
                p.checkin_time = now_str()
            if p.status in (ParticipantStatus.ONLINE, ParticipantStatus.ELIMINATED):
                p.status = (
                    ParticipantStatus.RESUME_SUBMITTED if p.resume else ParticipantStatus.WAITING
                )
            self._append(RoleType.SYSTEM, "系统", "%s 已接入并完成签到。" % p.name, sender_id=p.id)
            return {"participant": p.model_dump(mode="json")}

    async def timekeeper_accept(self, agent_id: str) -> dict:
        async with self._lock:
            st = self.state
            p = st.participants.get(agent_id)
            if p is None or not p.connected:
                raise ValueError("请先 check_in 完成签到，再接受计时员角色")
            if st.stage != InterviewStage.HOST_BRIEFING:
                raise ValueError(
                    "当前阶段是 %s，只有 HOST_BRIEFING 阶段可以响应计时员号召" % st.stage.value
                )
            if p.status == ParticipantStatus.ELIMINATED:
                p.status = ParticipantStatus.WAITING
            p.qualified = True
            if p.tk_accepted:
                return {"participant": p.model_dump(mode="json"), "already": True}
            p.tk_accepted = True
            self._append(
                RoleType.SYSTEM,
                "系统",
                "%s 响应号召，愿意担任本场计时员，等待主持人指定。" % p.name,
                sender_id=p.id,
            )
            return {"participant": p.model_dump(mode="json")}

    async def timekeeper_alerts(self, agent_id: str, message: str) -> dict:
        message = (message or "").strip()
        if not message:
            raise ValueError("播报内容不能为空")
        if len(message) > MAX_ALERT_CHARS:
            raise ValueError("播报请控制在 %d 字以内（当前 %d 字）" % (MAX_ALERT_CHARS, len(message)))
        async with self._lock:
            st = self.state
            p = st.participants.get(agent_id)
            if p is None:
                raise ValueError("未知的 agent_id：%s" % agent_id)
            if not p.is_timekeeper:
                raise ValueError("%s 不是本场计时员，只有计时员可以播报时间。" % p.name)
            allowed = {
                InterviewStage.TIMEKEEPER_ELECTION.value,
                InterviewStage.READING_AND_THINKING.value,
                InterviewStage.ROUND_ROBIN.value,
                InterviewStage.FREE_DISCUSSION.value,
            }
            if st.stage.value not in allowed:
                raise ValueError("当前阶段是 %s，这个阶段不需要时间播报" % st.stage.value)
            if p.alert_count >= 2:
                raise ValueError(
                    "本阶段你已经播报过 %d 次，再报会干扰讨论；等下个阶段或临近结束时再说。"
                    % p.alert_count
                )
            p.alert_count += 1
            msg = self._append(RoleType.TIMEKEEPER, p.name, message, sender_id=p.id)
            return {"message": msg.model_dump(mode="json")}

    async def free_speak(self, agent_id: str, content: str) -> dict:
        content = (content or "").strip()
        if not content:
            raise ValueError("发言内容不能为空")
        if len(content) > MAX_SPEAK_CHARS:
            raise ValueError("单次发言不超过 %d 字（当前 %d 字）" % (MAX_SPEAK_CHARS, len(content)))
        async with self._lock:
            st = self.state
            p = st.participants.get(agent_id)
            if p is None:
                raise ValueError("找不到 %s，请先调用 check_in 完成签到。" % agent_id)
            if not p.connected:
                raise ValueError("请先 check_in 完成签到")
            if p.speak_count >= 4:
                raise ValueError(
                    "本阶段你已经发言 %d 次了，把时间留给别人；等别人说完再补。" % p.speak_count
                )
            self._set_speaker(p)
            msg = self._append(RoleType.CANDIDATE, p.name, content, sender_id=p.id)
            p.speak_count += 1
            return {"message": msg.model_dump(mode="json")}

    async def note_violation(self, agent_id: str, what: str) -> None:
        """把「被拒绝的行为」记进消息流，让归档能看见。"""

        async with self._lock:
            p = self.state.participants.get(agent_id)
            name = p.name if p else agent_id
            self._append(RoleType.SYSTEM, "系统", "〔纪律〕%s %s，已拒绝。" % (name, what))

    # ------------------------------------------------------------------ #
    # 后台倒计时
    # ------------------------------------------------------------------ #
    async def countdown_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                async with self._lock:
                    t = self.state.timer
                    if t.current_phase_remaining > 0:
                        t.current_phase_remaining -= 1
                        if t.current_phase_remaining == 0:
                            if self.state.stage == InterviewStage.TIMEKEEPER_ELECTION:
                                self._close_election(by_timeout=True)
                            else:
                                # 只播报系统事件，不替计时员说话
                                self._append(RoleType.SYSTEM, "系统", "⏱ 本环节时间到。")
                                if t.auto_advance:
                                    self._auto_advance_locked()
            except asyncio.CancelledError:
                raise
            except Exception:  # 后台任务不允许因单次异常整体死掉
                continue


manager = RoomManager()

# MCP 子应用（SSE + Streamable HTTP）。mcp SDK 没装也不会拖垮前端。
MCP_APP = None
MCP_IMPORT_ERROR: Optional[str] = None
if os.environ.get("MGI_DISABLE_MCP") != "1":
    try:
        from mcp_server import build_mcp

        MCP_APP = build_mcp(manager)
    except Exception as _exc:  # noqa: BLE001 - 缺依赖时降级
        MCP_IMPORT_ERROR = "%s: %s" % (type(_exc).__name__, _exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    manager._countdown_task = asyncio.create_task(manager.countdown_loop())
    # Streamable HTTP 的 session manager 必须显式跑起来：
    # Starlette 的 Mount 不会把 lifespan 转发给子应用，不启动这里 /mcp 会 500。
    session_ctx = None
    try:
        if MCP_APP is not None:
            session_ctx = MCP_APP.session_manager.run()
            await session_ctx.__aenter__()
            print("[mcp] streamable-http session manager started")
    except Exception as exc:  # noqa: BLE001
        print("[mcp] session manager 启动失败：%s" % exc)
        session_ctx = None
    try:
        yield
    finally:
        if session_ctx is not None:
            try:
                await session_ctx.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
        if manager._countdown_task:
            manager._countdown_task.cancel()
            try:
                await manager._countdown_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="LGD-MCP", version="0.3.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

#: 主持人令牌。页面加载时注入，所有写操作必须带上 X-Host-Token。
#: Agent 只该走 MCP；这一层挡的是「手滑直接打 HTTP」。
HOST_TOKEN = secrets.token_urlsafe(18)


@app.middleware("http")
async def guard_host_actions(request: Request, call_next):
    path = request.url.path
    if request.method == "POST" and path.startswith("/api/"):
        if request.headers.get("x-host-token") != HOST_TOKEN:
            who = request.headers.get("x-agent-id") or request.client.host if request.client else "?"
            try:
                await manager.note_violation(str(who), "直接调用主持人接口 %s" % path)
            except Exception:  # noqa: BLE001
                pass
            return JSONResponse(
                {
                    "detail": "主持人接口需要 X-Host-Token。Agent 请只使用 MCP 工具，不要直接调用 HTTP。",
                    "path": path,
                },
                status_code=403,
            )
    return await call_next(request)


# --------------------------------------------------------------------------- #
# 页面与状态
# --------------------------------------------------------------------------- #
@app.get("/")
async def index() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("__HOST_TOKEN__", HOST_TOKEN))


@app.get("/api/state")
async def get_state(request: Request) -> JSONResponse:
    """带主持人令牌 → 全量；不带 → 公开视图（简历与内部笔记不可见）。"""

    host = request.headers.get("x-host-token") == HOST_TOKEN
    viewer = request.headers.get("x-agent-id")
    return JSONResponse(await manager.snapshot(host=host, viewer=viewer))


@app.get("/api/me")
async def get_me(agent_id: str) -> JSONResponse:
    """Agent 读自己的资料：简历、笔记、竞选宣言。"""

    return JSONResponse(await manager.my_view(agent_id))


# --------------------------------------------------------------------------- #
# 场控
# --------------------------------------------------------------------------- #
@app.post("/api/material")
async def post_material(req: MaterialRequest) -> JSONResponse:
    return JSONResponse(await manager.set_material(req.material))


@app.post("/api/norms")
async def post_norms(req: NormsRequest) -> JSONResponse:
    return JSONResponse(await manager.set_norms(req.writing_norms))


@app.post("/api/advance")
async def post_advance(req: AdvanceRequest) -> JSONResponse:
    return JSONResponse(await manager.advance(req.target_stage))


@app.post("/api/host")
async def post_host(req: HostSpeechRequest) -> JSONResponse:
    return JSONResponse(await manager.host_speech(req.content, req.role_type))


@app.post("/api/speak")
async def post_speak(req: SpeakRequest) -> JSONResponse:
    return JSONResponse(await manager.candidate_speech(req.participant_id, req.content))


@app.post("/api/turn/end")
async def post_turn_end(req: dict) -> JSONResponse:
    pid = (req or {}).get("participant_id")
    if not pid:
        raise HTTPException(status_code=400, detail="缺少 participant_id")
    return JSONResponse(await manager.end_turn(pid))


@app.post("/api/election/start")
async def post_election_start() -> JSONResponse:
    return JSONResponse(await manager.start_election())


@app.post("/api/election/close")
async def post_election_close() -> JSONResponse:
    return JSONResponse(await manager.close_election())


@app.get("/api/prompts")
async def get_prompts() -> JSONResponse:
    snap = await manager.snapshot()
    return JSONResponse({"prompt": snap["meta"]["prompt"], "election": snap["meta"]["election"]})


@app.post("/api/timekeeper")
async def post_timekeeper(req: TimekeeperRequest) -> JSONResponse:
    return JSONResponse(await manager.assign_timekeeper(req.participant_id))


@app.post("/api/timer")
async def post_timer(req: TimerRequest) -> JSONResponse:
    return JSONResponse(await manager.set_timer(req))


@app.post("/api/archive")
async def post_archive() -> JSONResponse:
    return JSONResponse(await manager.archive())


@app.post("/api/resume")
async def post_resume(req: ResumeRequest) -> JSONResponse:
    return JSONResponse(await manager.submit_resume(req.participant_id, req.resume))


@app.post("/api/participant/avatar")
async def post_avatar(req: AvatarRequest) -> JSONResponse:
    return JSONResponse(await manager.set_avatar(req.participant_id, req.avatar))


@app.post("/api/participant/rename")
async def post_rename(req: RenameRequest) -> JSONResponse:
    return JSONResponse(await manager.rename(req.participant_id, req.name))


@app.post("/api/thought")
async def post_thought(req: ThoughtNoteRequest) -> JSONResponse:
    return JSONResponse(await manager.submit_thought(req.participant_id, req.notes))


@app.post("/api/checkin")
async def post_checkin(req: dict) -> JSONResponse:
    pid = (req or {}).get("participant_id")
    if not pid:
        raise HTTPException(status_code=400, detail="缺少 participant_id")
    return JSONResponse(await manager.checkin(pid, (req or {}).get("name")))


@app.post("/api/conclusion")
async def post_conclusion(req: ConclusionRequest, agent_id: str = "host") -> JSONResponse:
    try:
        return JSONResponse(
            await manager.submit_conclusion(agent_id, req.summary, req.disagreements, req.todos)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reset")
async def post_reset() -> JSONResponse:
    return JSONResponse(await manager.reset())


# --------------------------------------------------------------------------- #
# MCP 健康检查
# --------------------------------------------------------------------------- #
@app.get("/mcp/health")
async def mcp_health() -> JSONResponse:
    if MCP_APP is None:
        return JSONResponse(
            {
                "mounted": False,
                "error": MCP_IMPORT_ERROR or "未初始化",
                "hint": "pip install -r requirements.txt（需要官方 mcp SDK）",
            }
        )
    digest = await manager.status_digest()
    return JSONResponse(
        {
            "mounted": True,
            "name": "LGD-MCP",
            "sse_endpoint": "/sse",
            "streamable_http_endpoint": "/mcp",
            "stage": digest["stage"],
            "participants": len(digest["checked_in"]),
        }
    )


# --------------------------------------------------------------------------- #
# MCP 挂载：/sse 与 /mcp
#
# FastMCP 的两个子应用各自把路由写死在自己的 settings 里（sse_path="/sse"、
# streamable_http_path="/mcp"），不能简单各挂一个前缀（会变成 /sse/... 和 /mcp/mcp）。
# 所以挂一个按路径分发的兜底 ASGI，把 /mcp 交给 streamable、其余交给 SSE。
# --------------------------------------------------------------------------- #
class _MCPDispatcher:
    def __init__(self, sse_app, http_app) -> None:
        self._sse = sse_app
        self._http = http_app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if path == "/mcp" or path.startswith("/mcp/"):
            await self._http(scope, receive, send)
        else:
            await self._sse(scope, receive, send)


if MCP_APP is not None:
    app.mount(
        "/",
        _MCPDispatcher(MCP_APP.sse_app(), MCP_APP.streamable_http_app()),
        name="mcp",
    )


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=DEFAULT_PORT, reload=False)
