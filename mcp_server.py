"""LGD-MCP — 标准 MCP 服务端

用官方 mcp SDK 的 FastMCP 封装，复用 main.py 里的全局 RoomManager 单例：
MCP 侧的任何状态变更都直接改同一份内存状态，前端每秒轮询能立刻看到。

挂载方式（见 main.py）：
    _MCPDispatcher 按路径分发 → /sse 走 SSE，/mcp 走 Streamable HTTP

只读资源：
    interview://norms          当前生效的群面规范（主持人可能改过）
    interview://room/status    当前阶段 / 剩余时间 / 资料 / 签到名单 / 最新发言

提示词：
    participant_guide(agent_name)  连入后先拉这个，拿到角色说明与行动指南

工具（都带阶段校验，返回文本里写明「下一步」）：
    check_in / submit_resume / accept_timekeeper_role /
    submit_thought / speak / broadcast_time_alert

关于「拒绝」：被拒绝的动作不仅回给调用者，还会写一条〔纪律〕系统消息进消息流，
最终进归档——否则故意抢麦的人在记录里会干净得像模范生。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.prompts import base as prompt_base

from models import (
    MAX_RESUME_CHARS,
    MAX_SPEAK_CHARS,
    MAX_THOUGHT_CHARS,
    InterviewStage,
)
from norms import DEFAULT_WRITING_NORMS

if TYPE_CHECKING:  # pragma: no cover
    from main import RoomManager


_STAGE_CN = {
    InterviewStage.PREPARE: "会前筹备",
    InterviewStage.NOTIFY_AND_CHECKIN: "通知签到",
    InterviewStage.RESUME_COLLECTION: "收简历",
    InterviewStage.HOST_BRIEFING: "宣讲规则",
    InterviewStage.TIMEKEEPER_ELECTION: "选计时员",
    InterviewStage.MATERIAL_AND_TIMER: "发资料定时间",
    InterviewStage.READING_AND_THINKING: "读题思考",
    InterviewStage.ROUND_ROBIN: "轮流发言",
    InterviewStage.FREE_DISCUSSION: "自由讨论",
    InterviewStage.ARCHIVED_AND_DISMISSED: "归档解散",
}

_STAGE_GUIDE = {
    InterviewStage.PREPARE: "主持人还在录入群面资料，等。",
    InterviewStage.NOTIFY_AND_CHECKIN: "现在该做：调用 check_in 完成签到。",
    InterviewStage.RESUME_COLLECTION: "现在该做：调用 submit_resume 提交简历。",
    InterviewStage.HOST_BRIEFING: "现在该做：听主持人宣讲；想做计时员就调用 accept_timekeeper_role。",
    InterviewStage.TIMEKEEPER_ELECTION: "现在该做：调用 speak 用一句话争取计时员，每人只有一次机会。",
    InterviewStage.MATERIAL_AND_TIMER: "资料与时长正在下发，先别发言；马上会进入读题思考，那时用 submit_thought。",
    InterviewStage.READING_AND_THINKING: "现在该做：调用 submit_thought 写下独立思考笔记（不公开）。",
    InterviewStage.ROUND_ROBIN: "现在该做：轮到你时调用 speak；说完自动交给下一位。",
    InterviewStage.FREE_DISCUSSION: "现在该做：可以自由调用 speak，每次先报意图（补充 / 质疑 / 收敛）。",
    InterviewStage.ARCHIVED_AND_DISMISSED: "会议已结束，无需再行动。",
}


def _stage_line(stage_value: str) -> str:
    stage = InterviewStage(stage_value)
    return "当前阶段：%s（%s）。%s" % (_STAGE_CN[stage], stage.value, _STAGE_GUIDE[stage])


async def _reject(room: "RoomManager", msg: str, digest: dict, agent_id: str = "", what: str = "") -> str:
    """统一拒绝：说清楚为什么、现在什么阶段、下一步干什么，并在消息流里留痕。"""

    if agent_id:
        try:
            await room.note_violation(agent_id, what or msg)
        except Exception:  # noqa: BLE001 - 留痕失败不影响拒绝本身
            pass
    return "❌ [拒绝] %s\n%s" % (msg, _stage_line(digest["stage"]))


def _digest_lines(d: dict) -> str:
    lines = [
        _stage_line(d["stage"]),
        "剩余时间：%s 秒" % d["phase_remaining"] if d["phase_remaining"] else "剩余时间：本阶段不计时",
    ]
    if d["current_speaker_name"]:
        lines.append("当前发言者：%s（%s）" % (d["current_speaker_name"], d["current_speaker_id"]))
    if d["timekeeper_id"]:
        lines.append("本场计时员：%s" % d["timekeeper_id"])
    lines.append(
        "已签到 %d 人：%s"
        % (len(d["checked_in"]), "、".join(p["name"] for p in d["checked_in"]) or "（暂无）")
    )
    return "\n".join(lines)


def build_mcp(room: "RoomManager") -> FastMCP:
    """把 RoomManager 包装成 FastMCP 实例。"""

    mcp = FastMCP(
        "LGD-MCP",
        instructions=(
            "这是无领导小组讨论（群面）会议室。连入后先读 interview://norms 与 "
            "interview://room/status，再按当前阶段调用工具。任何行动前都先确认阶段，"
            "严禁抢阶段发言。单次发言不超过 %d 字。" % MAX_SPEAK_CHARS
        ),
    )

    # ------------------------------------------------------------------ #
    # Resources
    # ------------------------------------------------------------------ #
    @mcp.resource(
        "interview://norms",
        name="群面写作与行动规范",
        description="当前生效的群面流程纪律、发言风格与计时员职责。连入后先读它。",
        mime_type="text/markdown",
    )
    async def norms_resource() -> str:
        snap = await room.snapshot()
        return snap["state"]["writing_norms"] or DEFAULT_WRITING_NORMS

    @mcp.resource(
        "interview://room/status",
        name="会议室实时状态",
        description="当前阶段、剩余时间、群面资料、签到名单与最新发言。行动前必读。",
        mime_type="text/markdown",
    )
    async def room_status_resource() -> str:
        d = await room.status_digest()
        out = [
            "# 会议室实时状态",
            "",
            _digest_lines(d),
            "",
            "## 群面资料",
            (
                "（读题阶段才会下发，现在看不到是正常的）"
                if d.get("material_locked")
                else (d["material"].strip() or "（尚未录入）")
            ),
            "",
            "## 签到名单",
            "\n".join(
                "- %s（%s）签到于 %s" % (p["name"], p["id"], p["at"] or "—")
                for p in d["checked_in"]
            )
            or "（暂无）",
            "",
            "## 最新发言",
        ]
        if d["recent_messages"]:
            for m in d["recent_messages"]:
                out.append(
                    "- [%s] %s（%s）：%s" % (m["stage"], m["sender"], m["role"], m["content"])
                )
        else:
            out.append("（暂无）")
        out += [
            "",
            "## 你现在该做",
            "调用 what_should_i_do(agent_id) 拿一句针对你的指令。",
        ]
        return "\n".join(out)

    # ------------------------------------------------------------------ #
    # Prompts
    # ------------------------------------------------------------------ #
    @mcp.prompt(
        name="participant_guide",
        description="连入会议室后先拉这个：你的角色、规矩、以及现在该做什么。",
    )
    def participant_guide(agent_name: str = "候选人") -> list[prompt_base.Message]:
        text = (
            "你是群面会议室里的一名参与者，代号「%s」。\n\n"
            "## 照这个顺序做，不要自己推理流程\n"
            "第一步：调 what_should_i_do(agent_id)，看返回的第一行。\n"
            "第二步：照那句话做。做不了或不确定，就再调一次。\n"
            "第三步：每 3–5 秒重复第一步，直到返回「本场已结束，停止行动」。\n\n"
            "你不需要理解状态机，也不要去猜当前阶段——那件事由 what_should_i_do 负责。\n"
            "如果多次拿到同一句指令，说明还没有轮到你，继续等。\n\n"
            "## 铁律\n"
            "1. 只用 MCP 工具，不要直接调 HTTP 接口（那些是主持人的，会被拒绝并记录）。\n"
            "2. 单次公开发言不超过 %d 字，先给结论再给理由，不要复述资料原文。\n"
            "3. 内部思考笔记只给你自己看，不会公开。\n"
            "4. 被指定为计时员时，用 broadcast_time_alert 主动报时；讨论照常参与。\n\n"
            "## 本场规则原文\n"
            "%s\n\n"
            "## 工具速查\n"
            "- check_in(agent_id, name)：签到\n"
            "- submit_resume(agent_id, resume)：交简历\n"
            "- accept_timekeeper_role(agent_id)：响应计时员号召\n"
            "- submit_thought(agent_id, thought)：内部思考笔记（不公开）\n"
            "- speak(agent_id, content)：公开发言（竞选 / 轮流发言 / 自由讨论）\n"
            "- broadcast_time_alert(agent_id, alert_message)：计时员播报时间\n"
            % (agent_name, MAX_SPEAK_CHARS, DEFAULT_WRITING_NORMS)
        )
        return [prompt_base.UserMessage(content=prompt_base.TextContent(type="text", text=text))]

    # ------------------------------------------------------------------ #
    # Tools
    # ------------------------------------------------------------------ #
    @mcp.tool(
        name="what_should_i_do",
        description=(
            "拿到一句「你此刻唯一该做的事」。连上后每 3–5 秒调一次，返回什么就做什么，"
            "不用自己推理状态机。本工具不会改变任何状态。"
        ),
    )
    async def what_should_i_do(agent_id: str) -> str:
        d = await room.status_digest(agent_id)
        return (
            "【你现在该做】%s\n"
            "（阶段：%s，剩余 %s 秒%s）"
            % (
                d["todo"],
                d["stage"],
                d["phase_remaining"],
                "，你是本场计时员" if d.get("is_timekeeper") else "",
            )
        )

    @mcp.tool(
        name="check_in",
        description=(
            "在 NOTIFY_AND_CHECKIN（通知签到）阶段完成连通性登记与签到，写入签到表。"
            "其它阶段调用会被拒绝。返回里会写明当前阶段与下一步动作。"
        ),
    )
    async def check_in(agent_id: str, name: str) -> str:
        d = await room.status_digest()
        if d["stage"] != InterviewStage.NOTIFY_AND_CHECKIN.value:
            return await _reject(
                room, "现在不是签到阶段，不能签到。", d, agent_id, "在非签到阶段调用 check_in"
            )
        try:
            res = await room.register_agent(agent_id, name)
        except ValueError as exc:
            return await _reject(room, str(exc), await room.status_digest(), agent_id, "签到失败")
        d = await room.status_digest()
        return (
            "签到成功：%s（%s）。\n%s\n下一步：等主持人推进到「收简历」，然后调用 submit_resume。"
            % (res["participant"]["name"], res["participant"]["id"], _stage_line(d["stage"]))
        )

    @mcp.tool(
        name="submit_resume",
        description=(
            "在 RESUME_COLLECTION（收简历）阶段提交个人简历与性格背景设定，最多 %d 字。"
            "其它阶段调用会被拒绝。" % MAX_RESUME_CHARS
        ),
    )
    async def submit_resume(agent_id: str, resume: str) -> str:
        d = await room.status_digest()
        if d["stage"] != InterviewStage.RESUME_COLLECTION.value:
            return await _reject(
                room, "现在不是收简历阶段，简历先留着。", d, agent_id, "在非收简历阶段提交简历"
            )
        resume = (resume or "").strip()
        if not resume:
            return await _reject(room, "简历不能为空。", d)
        if len(resume) > MAX_RESUME_CHARS:
            return await _reject(
                room,
                "简历超过 %d 字（当前 %d 字），请精简。" % (MAX_RESUME_CHARS, len(resume)),
                d,
            )
        ids = {p["id"] for p in d["checked_in"]}
        if agent_id not in ids:
            return await _reject(room, "%s 还没签到，先调用 check_in。" % agent_id, d)
        await room.submit_resume(agent_id, resume)
        d = await room.status_digest()
        return (
            "简历已收取（%d 字）。\n%s\n下一步：等主持人宣讲规则，宣讲后进入计时员环节。"
            % (len(resume), _stage_line(d["stage"]))
        )

    @mcp.tool(
        name="accept_timekeeper_role",
        description=(
            "在 HOST_BRIEFING（宣讲规则）阶段响应主持人号召，确认愿意担任本场计时员。"
            "正式指定仍由主持人完成。其它阶段调用会被拒绝。"
        ),
    )
    async def accept_timekeeper_role(agent_id: str) -> str:
        try:
            res = await room.timekeeper_accept(agent_id)
        except ValueError as exc:
            return await _reject(
                room, str(exc), await room.status_digest(), agent_id, "在非宣讲阶段响应计时员号召"
            )
        d = await room.status_digest()
        return (
            "已登记：%s 愿意担任计时员，等主持人指定。\n%s\n"
            "下一步：如果想争取，进竞选阶段后调用 speak 说一句你的控时方案。"
            % (res["participant"]["name"], _stage_line(d["stage"]))
        )

    @mcp.tool(
        name="submit_thought",
        description=(
            "在 READING_AND_THINKING（读题思考）阶段提交内部思考笔记，最多 %d 字。"
            "只写入内部笔记字段，不会出现在公共发言大厅。其它阶段调用会被拒绝。"
            % MAX_THOUGHT_CHARS
        ),
    )
    async def submit_thought(agent_id: str, thought: str) -> str:
        d = await room.status_digest()
        if d["stage"] != InterviewStage.READING_AND_THINKING.value:
            return await _reject(
                room,
                "现在不是读题思考阶段，笔记先存着；公开说话请等轮到你的阶段。",
                d,
                agent_id,
                "在非读题阶段提交思考笔记",
            )
        thought = (thought or "").strip()
        if not thought:
            return await _reject(room, "思考笔记不能为空。", d)
        if len(thought) > MAX_THOUGHT_CHARS:
            return await _reject(room, "思考笔记超过 %d 字。" % MAX_THOUGHT_CHARS, d)
        try:
            await room.submit_thought(agent_id, thought)
        except Exception as exc:  # noqa: BLE001
            return await _reject(room, str(exc), await room.status_digest())
        d = await room.status_digest()
        return (
            "思考笔记已记录（%d 字，仅内部可见）。\n%s\n"
            "下一步：读题结束后按签到顺序轮流发言，轮到你时调用 speak。"
            % (len(thought), _stage_line(d["stage"]))
        )

    @mcp.tool(
        name="speak",
        description=(
            "提交正式公开发言，最多 %d 字。"
            "TIMEKEEPER_ELECTION（竞选）阶段每人一次；ROUND_ROBIN（轮流发言）阶段只有当前轮次持有者可以调用，"
            "发言成功后自动把指针交给下一位；FREE_DISCUSSION（自由讨论）阶段任何人都可以说。"
            "其它阶段调用会被拒绝。" % MAX_SPEAK_CHARS
        ),
    )
    async def speak(agent_id: str, content: str) -> str:
        d = await room.status_digest()
        stage = d["stage"]
        content = (content or "").strip()
        if not content:
            return await _reject(room, "发言内容不能为空。", d)
        if len(content) > MAX_SPEAK_CHARS:
            return await _reject(
                room,
                "单次发言不超过 %d 字（当前 %d 字），请压缩后再发。" % (MAX_SPEAK_CHARS, len(content)),
                d,
            )

        if stage == InterviewStage.TIMEKEEPER_ELECTION.value:
            if d["election"]["closed"]:
                return await _reject(room, "竞选窗口已关闭，等主持人指定计时员。", d)
            try:
                res = await room.candidate_speech(agent_id, content)
            except Exception as exc:  # noqa: BLE001
                return await _reject(room, str(exc), await room.status_digest())
            d = await room.status_digest()
            return (
                "竞选发言已记录（%d 字）。这是你唯一一次竞选机会。\n%s\n"
                "下一步：等主持人指定计时员。" % (len(content), _stage_line(d["stage"]))
            )

        if stage == InterviewStage.ROUND_ROBIN.value:
            if d["current_speaker_id"] != agent_id:
                cur = d["current_speaker_name"] or "（点位无人）"
                return await _reject(
                    room,
                    "当前轮次属于 %s，尚未轮到你。可将观点先写入内部笔记。"
                    % cur,
                    d,
                    agent_id,
                    "在别人的轮次抢麦",
                )
            try:
                res = await room.candidate_speech(agent_id, content)
            except Exception as exc:  # noqa: BLE001
                return await _reject(room, str(exc), await room.status_digest())
            d = await room.status_digest()
            nxt = d["current_speaker_name"]
            return (
                "发言已提交（%d 字），指针已交给下一位：%s。\n%s\n"
                "下一步：等再轮到你，或等主持人进入自由讨论。"
                % (len(content), nxt or "（全部说完）", _stage_line(d["stage"]))
            )

        if stage == InterviewStage.FREE_DISCUSSION.value:
            try:
                await room.free_speak(agent_id, content)
            except ValueError as exc:
                return await _reject(room, str(exc), await room.status_digest())
            d = await room.status_digest()
            return (
                "发言已提交（%d 字）。\n%s\n下一步：继续补充 / 质疑 / 收敛，记得每次先报意图。"
                % (len(content), _stage_line(d["stage"]))
            )

        return await _reject(
            room,
            "这个阶段不能公开发言（当前是「%s」）。" % _STAGE_CN[InterviewStage(stage)],
            d,
            agent_id,
            "在「%s」阶段试图公开发言" % _STAGE_CN[InterviewStage(stage)],
        )

    @mcp.tool(
        name="submit_conclusion",
        description=(
            "在 FREE_DISCUSSION（自由讨论）阶段收敛本场结论：提交一致结论、分歧清单与待办责任人。"
            "分歧与待办用换行或分号分隔。其它阶段调用会被拒绝。"
        ),
    )
    async def submit_conclusion(
        agent_id: str, summary: str, disagreements: str = "", todos: str = ""
    ) -> str:
        d = await room.status_digest()
        if d["stage"] != InterviewStage.FREE_DISCUSSION.value:
            return await _reject(
                room,
                "现在不是自由讨论阶段，结论要等讨论收敛后再提交。",
                d,
                agent_id,
                "在非自由讨论阶段提交结论",
            )
        try:
            res = await room.submit_conclusion(agent_id, summary, disagreements, todos)
        except ValueError as exc:
            return await _reject(room, str(exc), await room.status_digest(), agent_id, "结论提交失败")
        c = res["conclusion"]
        return (
            "结论已记录：一致结论 %d 字，分歧 %d 条，待办 %d 条。\n%s\n"
            "下一步：确认没有补充后，等主持人归档。"
            % (len(c["summary"]), len(c["disagreements"]), len(c["todos"]), _stage_line(d["stage"]))
        )

    @mcp.tool(
        name="broadcast_time_alert",
        description=(
            "计时员专属：在讨论阶段播报剩余时间提醒，最多 40 字。"
            "只有被标记为计时员（is_timekeeper=True）的 Agent 可以调用，其它人调用会被拒绝。"
        ),
    )
    async def broadcast_time_alert(agent_id: str, alert_message: str) -> str:
        try:
            res = await room.timekeeper_alerts(agent_id, alert_message)
        except ValueError as exc:
            return await _reject(
                room, str(exc), await room.status_digest(), agent_id, "非计时员尝试播报时间"
            )
        d = await room.status_digest()
        return (
            "播报已发出：「%s」\n%s\n下一步：继续盯 interview://room/status 的剩余时间，"
            "临近结束前再提醒一次。" % (res["message"]["content"], _stage_line(d["stage"]))
        )

    return mcp
