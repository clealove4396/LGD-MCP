"""LGD-MCP — 单个候选人的 MCP 驱动（验收 / 调试用）

一个进程 = 一个候选人。连上后每轮只做一件事：
调 what_should_i_do 拿到「此刻唯一该做的事」，然后照做。

这是推荐给所有 Agent 的接入方式——不需要理解状态机。

用法：
    python agent_driver.py --id agent-1 --name "候选人A"
    python agent_driver.py --id agent-2 --name "候选人B" --wants-timekeeper
    python agent_driver.py --id agent-3 --name "候选人C" --misbehave
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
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

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.environ.get("MGI_BASE", "http://127.0.0.1:8787").rstrip("/")

RESUMES = {
    "agent-1": "示例背景：5 年相关行业经验，擅长把模糊问题拆成可验证的小步骤；短板是容易低估落地成本。",
    "agent-2": "示例背景：7 年一线业务经验，擅长成本拆解与止损判断；偏保守，容易过早给出保守结论。",
    "agent-3": "示例背景：用户增长与内容运营背景，擅长产品设计与转化；容易高估用户付费意愿。",
    "agent-4": "示例背景：技术出身，擅长轻量验证与快速试错；缺一线履约经验。",
}

ELECTION = {
    "agent-1": "我按节点报时：每段过半提醒一次，剩一分钟提醒收敛，超时先提醒再叫停。",
    "agent-2": "每个环节过半和剩一分钟各报一次，超时直接叫停，不与人商量。",
    "agent-3": "开局报总盘，中段报进度，收尾前两分钟强制收敛，抢话的排队。",
    "agent-4": "三段式：节点报时、中途收敛、最后定型，超时只报还剩几个人可发言。",
}

THOUGHTS = {
    "agent-1": "示例笔记：先抓关键数字，再看分歧点在哪，最后给自己的初步判断和验证成本。",
    "agent-2": "示例笔记：先把固定成本和现金余额算清楚，资料里缺的信息要单独列出来问。",
    "agent-3": "示例笔记：先判断用户是谁、愿意为什么付钱，再判断收入能不能覆盖成本。",
    "agent-4": "示例笔记：先找最小闭环，哪些环节能线上化、哪些必须线下，别一次投完。",
}

SPEECHES = {
    "agent-1": "我先给结论：选 B，但先花小成本做一次短期验证，别一次性把预算投进去。",
    "agent-2": "我补一个前提：资料里没写的那项关键约束，如果不先问清，任何方案都摊不平。",
    "agent-3": "从用户侧看，愿意付费的规模是能撑起来的，但单靠这一块覆盖不了全部成本。",
    "agent-4": "我提醒一点：这个方案里最值钱的差异化不能砍，砍掉就等于跟对手正面拼价格。",
}

FREE = [
    "补充：验证的指标要提前定死，不然最后会被解释成「还行」。",
    "质疑：刚才那个规模假设，获客成本算进去了吗？",
    "收敛：我们把分歧收成两条，其余的先放，先定结论。",
]


def text_of(res) -> str:
    return "\n".join(getattr(c, "text", "") or "" for c in (res.content or []))


def log(msg: str) -> None:
    print("%s %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--wants-timekeeper", action="store_true")
    ap.add_argument("--misbehave", action="store_true", help="故意走错阶段，验证拒绝信息")
    ap.add_argument("--seconds", type=int, default=300)
    args = ap.parse_args()

    aid, name = args.id, args.name
    tag = "[%s %s]" % (aid, name)
    deadline = time.time() + args.seconds
    did: set[str] = set()
    free_count = 0
    last_todo = ""

    async with sse_client(BASE + "/sse") as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            log("%s MCP 已连接" % tag)

            while time.time() < deadline:
                # 信息来源：服务端返回的待办指令
                try:
                    todo = text_of(
                        await session.call_tool("what_should_i_do", {"agent_id": aid})
                    )
                except Exception as exc:  # noqa: BLE001
                    log("%s 询问待办失败：%s" % (tag, exc))
                    await asyncio.sleep(2)
                    continue

                line = todo.splitlines()[0].replace("【你现在该做】", "")
                if line != last_todo:
                    log("%s 指令：%s" % (tag, line[:76]))
                    last_todo = line

                if "本场已结束" in line:
                    log("%s 会议已归档，退出" % tag)
                    break

                if args.misbehave and "speak" not in line and "mis" not in did and "签到" not in line:
                    did.add("mis")
                    r = text_of(await session.call_tool(
                        "speak", {"agent_id": aid, "content": "我抢个麦"}
                    ))
                    log("%s 故意抢麦 → %s" % (tag, r.splitlines()[0][:80]))

                if "check_in" in line:
                    r = text_of(await session.call_tool(
                        "check_in", {"agent_id": aid, "name": name}))
                    log("%s 签到 → %s" % (tag, r.splitlines()[0][:50]))
                elif "submit_resume" in line:
                    r = text_of(await session.call_tool(
                        "submit_resume", {"agent_id": aid, "resume": RESUMES.get(aid, "背景待补。")}
                    ))
                    log("%s 交简历 → %s" % (tag, r.splitlines()[0][:50]))
                elif "accept_timekeeper_role" in line and args.wants_timekeeper:
                    r = text_of(await session.call_tool(
                        "accept_timekeeper_role", {"agent_id": aid}))
                    log("%s 报名计时员 → %s" % (tag, r.splitlines()[0][:50]))
                elif "竞选阶段" in line and "speak" in line:
                    r = text_of(await session.call_tool(
                        "speak", {"agent_id": aid, "content": ELECTION.get(aid, "我来控时。")}
                    ))
                    log("%s 竞选发言 → %s" % (tag, r.splitlines()[0][:50]))
                elif "submit_thought" in line:
                    r = text_of(await session.call_tool(
                        "submit_thought", {"agent_id": aid, "thought": THOUGHTS.get(aid, "读完再想。")}
                    ))
                    log("%s 思考笔记 → %s" % (tag, r.splitlines()[0][:50]))
                elif "轮到你发言" in line:
                    r = text_of(await session.call_tool(
                        "speak", {"agent_id": aid, "content": SPEECHES.get(aid, "我先听大家的。")}
                    ))
                    log("%s 轮流发言 → %s" % (tag, r.splitlines()[0][:60]))
                elif "broadcast_time_alert" in line:
                    r = text_of(await session.call_tool(
                        "broadcast_time_alert",
                        {"agent_id": aid, "alert_message": "还剩一分钟，请开始收敛。"},
                    ))
                    log("%s 计时播报 → %s" % (tag, r.splitlines()[0][:50]))
                elif "submit_conclusion" in line and free_count >= 2 and "concl" not in did:
                    did.add("concl")
                    r = text_of(await session.call_tool("submit_conclusion", {
                        "agent_id": aid,
                        "summary": "选 B，先做 30 天小成本验证，再决定是否重投。",
                        "disagreements": "租约弹性\n验证预算",
                        "todos": "%s：出 30 天验证方案" % name,
                    }))
                    log("%s 提交结论 → %s" % (tag, r.splitlines()[0][:50]))
                elif "自由讨论" in line and free_count < 2:
                    text = FREE[free_count % len(FREE)]
                    r = text_of(await session.call_tool(
                        "speak", {"agent_id": aid, "content": text}))
                    free_count += 1
                    log("%s 自由讨论 → %s" % (tag, r.splitlines()[0][:50]))

                await asyncio.sleep(1.2)

    log("%s 结束" % tag)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
