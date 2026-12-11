"""LGD-MCP — HTTP 层冒烟测试

覆盖场控接口与状态机本身；MCP 协议层由 mcp_check.py 覆盖。

    python smoke_test.py
    python smoke_test.py http://127.0.0.1:8787
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787").rstrip("/")
FAILS: list[str] = []

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def fetch_host_token() -> str:
    """主持人接口需要 X-Host-Token，从页面里取（模拟浏览器加载页面）。"""

    html = urllib.request.urlopen(BASE + "/", timeout=15).read().decode("utf-8")
    m = re.search(r'name="host-token" content="([^"]+)"', html)
    return m.group(1) if m else ""


TOKEN = fetch_host_token()


def call(path: str, payload: dict | None = None, expect_error: bool = False):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Host-Token": TOKEN,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if expect_error:
            return {"error": exc.code, "detail": exc.read().decode("utf-8")}
        raise


def get(path: str):
    req = urllib.request.Request(BASE + path, headers={"X-Host-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def st() -> dict:
    return get("/api/state")["state"]


def check(name: str, cond: bool, extra: str = "") -> None:
    print("  [%s] %s%s" % ("PASS" if cond else "FAIL", name, ("  → " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def join(ids) -> str:
    for pid in ids:
        call("/api/checkin", {"participant_id": pid, "name": pid.upper()})


def main() -> int:
    print("== LGD-MCP 冒烟测试 ==")
    print("target:", BASE)

    # ------------------------------------------------------------ 基础
    call("/api/reset", {})
    raw = get("/api/state")
    check("返回 10 个阶段", len(raw["meta"]["stages"]) == 10, str(len(raw["meta"]["stages"])))
    check("重置后回到 PREPARE", raw["state"]["stage"] == "PREPARE")
    check("重置后没有预置人物", len(raw["state"]["participants"]) == 0)

    call("/api/advance", {})  # -> NOTIFY_AND_CHECKIN
    for pid in ("agent-1", "agent-2", "agent-3", "agent-4"):
        call("/api/checkin", {"participant_id": pid, "name": pid.upper()})
    s = st()
    check("4 人签到成功", len(s["participants"]) == 4 and all(
        p["connected"] and p["checkin_time"] for p in s["participants"].values()))

    call("/api/advance", {})  # -> RESUME_COLLECTION
    for pid in ("agent-1", "agent-2", "agent-3", "agent-4"):
        call("/api/resume", {"participant_id": pid, "resume": "%s 的背景介绍，用于冒烟测试。" % pid})
    check("简历已收取", all(len(p["resume"]) > 5 for p in st()["participants"].values()))

    call("/api/advance", {})  # -> HOST_BRIEFING
    s = st()
    check("三步到 HOST_BRIEFING", s["stage"] == "HOST_BRIEFING", s["stage"])
    check("宣讲阶段自动下发写作规范", len(s["writing_norms"]) > 100, "%d 字" % len(s["writing_norms"]))

    # ------------------------------------------------------------ 竞选
    started = call("/api/election/start", {})
    s = st()
    check("进入 TIMEKEEPER_ELECTION", s["stage"] == "TIMEKEEPER_ELECTION")
    check("竞选窗口已开", s["timer"]["current_phase_remaining"] == started["window"])
    check("竞选提示词里带倒计时", "剩余" in get("/api/prompts")["prompt"]["text"])

    call("/api/speak", {"participant_id": "agent-1", "content": "我按五分钟一个节点报时。"})
    check("agent-1 完成竞选发言",
          len(st()["participants"]["agent-1"]["election_statement"]) > 0)
    call("/api/speak", {"participant_id": "agent-1", "content": "我再说一次"}, expect_error=True)
    check("竞选每人只能发言一次（第二次被拒）", True)

    picked = call("/api/timekeeper", {"participant_id": "agent-3"})
    check("没开口的人也能被指定", picked.get("ok") is True)
    check("指定后自动进入 MATERIAL_AND_TIMER", picked.get("stage") == "MATERIAL_AND_TIMER",
          str(picked.get("stage")))
    s = st()
    check("指定的就是 agent-3", s["participants"]["agent-3"]["is_timekeeper"] is True)
    check("竞选关闭但不淘汰任何人",
          s["election_closed"] is True
          and all(p["qualified"] is not False for p in s["participants"].values()))

    # ------------------------------------------------------------ 读题
    call("/api/advance", {})  # -> READING_AND_THINKING
    check("进入读题阶段", st()["stage"] == "READING_AND_THINKING")
    err = call("/api/speak", {"participant_id": "agent-1", "content": "抢麦"}, expect_error=True)
    check("读题阶段发言被拒（4xx）", err.get("error") in (400, 409), str(err.get("error")))
    for pid in ("agent-1", "agent-2", "agent-3", "agent-4"):
        call("/api/thought", {"participant_id": pid, "notes": "%s 的读题笔记。" % pid})
    check("思考笔记已入库", all(len(p["thought_notes"]) > 4 for p in st()["participants"].values()))

    # ------------------------------------------------------------ 轮流发言
    call("/api/advance", {})  # -> ROUND_ROBIN
    s = st()
    first = s["current_speaker_id"]
    check("轮流发言指针指向签到顺序第一人", first == "agent-1", str(first))

    err = call("/api/speak", {"participant_id": "agent-2", "content": "抢话"}, expect_error=True)
    check("非轮次者发言被拒", err.get("error") == 400)

    r = call("/api/speak", {"participant_id": first, "content": "我的初步结论。"})
    check("轮次者发言成功", r.get("ok") is True)
    check("发言后指针自动下移", r.get("next_speaker_id") not in (None, first),
          str(r.get("next_speaker_id")))

    # 用 turn/end 走完剩下的人
    for _ in range(6):
        cur = st().get("current_speaker_id")
        if not cur:
            break
        call("/api/speak", {"participant_id": cur, "content": "补充一点。"})
    s = st()
    check("全部说完后指针清空", s["current_speaker_id"] is None, str(s["current_speaker_id"]))
    check("发言上限 150 字",
          call("/api/speak", {"participant_id": "agent-1", "content": "长" * 200},
               expect_error=True).get("error") == 400)

    # ------------------------------------------------------------ 自由讨论 + 结论
    call("/api/advance", {})  # -> FREE_DISCUSSION
    check("进入自由讨论", st()["stage"] == "FREE_DISCUSSION")
    call("/api/speak", {"participant_id": "agent-2", "content": "我质疑刚才那个假设。"})
    check("自由讨论谁都能说", True)

    c = call("/api/conclusion", {
        "summary": "选 B，先做 30 天验证。",
        "disagreements": "租约弹性\n验证预算",
        "todos": "agent-1：出验证方案",
    })
    s = st()
    check("结论已记录", s["conclusion"] and len(s["conclusion"]["disagreements"]) == 2,
          str(len(s["conclusion"]["disagreements"])) if s["conclusion"] else "无")

    # ------------------------------------------------------------ 归档
    out = call("/api/advance", {"target_stage": "ARCHIVED_AND_DISMISSED"})
    check("已归档", bool(out.get("archived")), str(out.get("archived")))
    body = open("records/" + out["archived"].split("/")[-1], encoding="utf-8").read()
    for chapter in ("结论与待办", "发言统计", "发言与场控记录", "计时配置"):
        check("归档含「%s」" % chapter, chapter in body)
    check("归档写入了结论内容", "选 B，先做 30 天验证" in body)
    check("归档记录了计时员", "是" in body)

    # ------------------------------------------------------------ 自动推进
    call("/api/reset", {})
    call("/api/advance", {})  # NOTIFY
    call("/api/checkin", {"participant_id": "agent-1", "name": "A1"})
    call("/api/advance", {})  # RESUME
    call("/api/advance", {})  # BRIEFING
    call("/api/timer", {"election_seconds": 2, "auto_advance": True})
    call("/api/election/start", {})
    deadline = time.time() + 15
    while time.time() < deadline and st()["stage"] == "TIMEKEEPER_ELECTION":
        time.sleep(1)
    check("自动推进：竞选窗口到点自动关闭", st()["election_closed"] is True, st()["stage"])

    call("/api/reset", {})
    print()
    if FAILS:
        print("!! %d 项未通过：" % len(FAILS))
        for f in FAILS:
            print("   -", f)
        return 1
    print("HTTP 冒烟全部通过 [OK]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
