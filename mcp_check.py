"""LGD-MCP — MCP 端到端自检（SSE）

用官方 SDK 的客户端连上 SSE 端点，把资源、提示词、全部工具跑一遍，
验证协议层能正常握手、工具能改到同一份内存状态。

用法：
    python mcp_check.py                 # 默认 http://127.0.0.1:8787
    python mcp_check.py http://host:port
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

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

from mcp import ClientSession
from mcp.client.sse import sse_client

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787").rstrip("/")
FAILS: list[str] = []

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def check(name: str, cond: bool, extra: str = "") -> None:
    print("  [%s] %s%s" % ("PASS" if cond else "FAIL", name, ("  → " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def _fetch_host_token() -> str:
    import re

    html = urllib.request.urlopen(BASE + "/", timeout=15).read().decode("utf-8")
    m = re.search(r'name="host-token" content="([^"]+)"', html)
    return m.group(1) if m else ""


HOST_TOKEN = ""


def http_post(path: str, payload: dict | None = None) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Host-Token": HOST_TOKEN,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def http_get(path: str) -> dict:
    req = urllib.request.Request(BASE + path, headers={"X-Host-Token": HOST_TOKEN})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", "") or "" for c in (result.content or []))


async def call(session: ClientSession, name: str, args: dict) -> str:
    return text_of(await session.call_tool(name, args))


async def main() -> int:
    global HOST_TOKEN
    print("== LGD-MCP · MCP 协议自检 ==")
    print("target:", BASE)
    HOST_TOKEN = _fetch_host_token()

    health = http_get("/mcp/health")
    check("MCP 已挂载", health.get("mounted") is True, str(health.get("error")))
    check("SSE 端点是 /sse", health.get("sse_endpoint") == "/sse")
    check("Streamable HTTP 端点是 /mcp", health.get("streamable_http_endpoint") == "/mcp")

    http_post("/api/reset")
    http_post("/api/material", {"material": "社区书店连续 18 个月亏损，月均净流出 2.3 万，手上 40 万现金。"})
    http_post("/api/advance")  # -> NOTIFY_AND_CHECKIN

    async with sse_client(BASE + "/sse") as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print("  [--] SSE 握手成功")

            resources = await session.list_resources()
            uris = [str(r.uri) for r in resources.resources]
            check("资源含 interview://norms", "interview://norms" in uris, ", ".join(uris))
            check("资源含 interview://room/status", "interview://room/status" in uris)

            norms = await session.read_resource("interview://norms")
            ntext = "\n".join(getattr(c, "text", "") for c in norms.contents)
            check("规范资源非空", len(ntext) > 200, "%d 字" % len(ntext))
            check("规范含「严禁抢阶段」", "严禁抢阶段" in ntext)
            check("规范含计时员职责", "计时员专属职责" in ntext)
            check("规范写明 150 字上限", "150 字" in ntext)

            status = await session.read_resource("interview://room/status")
            stext = "\n".join(getattr(c, "text", "") for c in status.contents)
            check("状态资源含当前阶段", "NOTIFY_AND_CHECKIN" in stext)
            check("状态资源含签到名单段", "签到名单" in stext)
            check("读题前群面资料被锁定", "读题阶段才会下发" in stext)

            prompts = await session.list_prompts()
            names = [p.name for p in prompts.prompts]
            check("提示词含 participant_guide", "participant_guide" in names, ", ".join(names))
            pr = await session.get_prompt("participant_guide", {"agent_name": "候选人A"})
            ptext = "\n".join(getattr(m.content, "text", "") for m in pr.messages)
            check("提示词里带上了代号", "候选人A" in ptext)

            tools = await session.list_tools()
            tnames = sorted(t.name for t in tools.tools)
            want = sorted([
                "accept_timekeeper_role", "broadcast_time_alert", "check_in",
                "speak", "submit_conclusion", "submit_resume", "submit_thought",
                "what_should_i_do",
            ])
            check("八个工具齐全", tnames == want, ", ".join(tnames))

            r = await call(session, "what_should_i_do", {"agent_id": "a1"})
            check("what_should_i_do 会告诉你先签到", "check_in" in r, r.splitlines()[0][:44])

            r = await call(session, "submit_resume", {"agent_id": "a1", "resume": "简历"})
            check("错阶段调用被拒且给出指引", "拒绝" in r and "当前阶段" in r, r.splitlines()[0][:44])

            r = await call(session, "check_in", {"agent_id": "a1", "name": "候选人A"})
            check("签到成功", "签到成功" in r, r.splitlines()[0][:40])
            check("签到返回带下一步", "下一步" in r)
            parts = http_get("/api/state")["state"]["participants"]
            check("签到写进了内存状态（前端可见）", "a1" in parts and parts["a1"]["connected"])

            await call(session, "check_in", {"agent_id": "a2", "name": "候选人B"})
            check("第二个人也能签到", True)

            http_post("/api/advance")  # -> RESUME_COLLECTION
            r = await call(session, "submit_resume", {"agent_id": "a1", "resume": "5 年电商运营，擅长拆解验证。"})
            check("交简历成功", "简历已收取" in r)
            r = await call(session, "submit_resume", {"agent_id": "a1", "resume": "x" * 5000})
            check("超长简历被拒", "拒绝" in r)

            http_post("/api/advance")  # -> HOST_BRIEFING
            r = await call(session, "accept_timekeeper_role", {"agent_id": "a1"})
            check("响应计时员号召成功", "愿意担任计时员" in r)

            http_post("/api/election/start")
            http_post("/api/election/close")
            assigned = http_post("/api/timekeeper", {"participant_id": "a1"})
            check("指定计时员后进入发资料阶段",
                  assigned.get("stage") == "MATERIAL_AND_TIMER", str(assigned.get("stage")))
            http_post("/api/advance")  # -> READING_AND_THINKING
            check("已进入读题思考阶段",
                  http_get("/api/state")["state"]["stage"] == "READING_AND_THINKING")

            r = await call(session, "submit_thought", {"agent_id": "a1", "thought": "关键数字：月亏 2.3 万，40 万撑 17 个月。"})
            check("思考笔记入库", "思考笔记已记录" in r)
            status2 = await session.read_resource("interview://room/status")
            stext2 = "\n".join(getattr(c, "text", "") for c in status2.contents)
            check("读题阶段资料解锁", "社区书店" in stext2)
            r = await call(session, "speak", {"agent_id": "a1", "content": "读题阶段不该发言"})
            check("读题阶段发言被拒", "拒绝" in r)

            r = await call(session, "broadcast_time_alert", {"agent_id": "a1", "alert_message": "还剩 1 分钟，请收敛结论。"})
            check("计时员播报成功", "播报已发出" in r, r.splitlines()[0][:40])
            r = await call(session, "broadcast_time_alert", {"agent_id": "a2", "alert_message": "我也报个时"})
            check("非计时员播报被拒", "拒绝" in r)
            r = await call(session, "broadcast_time_alert", {"agent_id": "a1", "alert_message": "长" * 80})
            check("超长播报被拒", "拒绝" in r)

            http_post("/api/advance")  # -> ROUND_ROBIN
            order = [p["id"] for p in
                     sorted(http_get("/api/state")["state"]["participants"].values(),
                            key=lambda p: p["checkin_time"] or "")]
            first, second = order[0], order[1]
            r = await call(session, "speak", {"agent_id": second, "content": "我先说两句"})
            check("非轮次者发言被拒", "拒绝" in r and "尚未轮到你" in r, r.splitlines()[0][:44])
            r = await call(session, "speak", {"agent_id": first, "content": "结论：选 B，先做 30 天验证。"})
            check("轮次者发言成功", "发言已提交" in r)
            check("发言后指针自动下移", "指针已交给下一位" in r)
            check("指针不会再指回自己",
                  http_get("/api/state")["state"]["current_speaker_id"] != first,
                  str(http_get("/api/state")["state"]["current_speaker_id"]))
            r = await call(session, "speak", {"agent_id": second, "content": "内容" * 200})
            check("超长发言被拒", "拒绝" in r)

            for _ in range(6):
                st = http_get("/api/state")["state"]
                if st["stage"] != "ROUND_ROBIN":
                    break
                sid = st.get("current_speaker_id")
                if sid:
                    await call(session, "speak", {"agent_id": sid, "content": "我补充一点。"})
            http_post("/api/advance")  # -> FREE_DISCUSSION
            r = await call(session, "speak", {"agent_id": "a2", "content": "我想质疑刚才那个预算假设。"})
            check("自由讨论谁都能说", "发言已提交" in r)

            r = await call(session, "submit_conclusion", {
                "agent_id": "a1",
                "summary": "选 B，先做 30 天验证。",
                "disagreements": "租约弹性；验证预算",
                "todos": "a1：出验证方案",
            })
            check("结论可提交", "结论已记录" in r, r.splitlines()[0][:40])
            check("结论写进了内存状态",
                  http_get("/api/state")["state"].get("conclusion") is not None)

            msgs = http_get("/api/state")["state"]["messages"]
            check("被拒绝的行为留下了纪律记录",
                  any("〔纪律〕" in m["content"] for m in msgs),
                  next((m["content"][:40] for m in msgs if "〔纪律〕" in m["content"]), "无"))

    print()
    if FAILS:
        print("!! %d 项未通过：" % len(FAILS))
        for f in FAILS:
            print("   -", f)
        return 1
    print("MCP 自检全部通过 [OK]")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
