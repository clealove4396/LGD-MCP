"""验证 Streamable HTTP 传输（/mcp）也能握手并列工具。"""

import asyncio
import os
import sys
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
from mcp.client.streamable_http import streamablehttp_client

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787").rstrip("/")
CANDIDATES = ["/mcp"]


async def probe(url: str) -> bool:
    try:
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                print("  连上了：", url)
                print("  server:", init.serverInfo.name, init.serverInfo.version)
                tools = await session.list_tools()
                print("  tools:", ", ".join(sorted(t.name for t in tools.tools)))
                res = await session.read_resource("interview://room/status")
                text = "\n".join(getattr(c, "text", "") for c in res.contents)
                print("  status:", text.splitlines()[0][:50])
                out = await session.call_tool("check_in", {"agent_id": "h1", "name": "HTTP 测试"})
                msg = "\n".join(getattr(c, "text", "") for c in out.content)
                print("  check_in:", msg.splitlines()[0][:50])
        return True
    except Exception as exc:  # noqa: BLE001
        print("  失败：%s → %s: %s" % (url, type(exc).__name__, str(exc)[:120]))
        return False


async def main() -> int:
    for path in CANDIDATES:
        print("探测", BASE + path)
        if await probe(BASE + path):
            print("Streamable HTTP [OK] 可用端点：%s" % (BASE + path))
            return 0
    print("Streamable HTTP [FAIL]")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
