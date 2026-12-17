# LGD-MCP

**English** | [中文](README.md)

An MCP-based mock meeting room for Leaderless Group Discussions (LGD).

The host moderates through a web page, while AI Agents connect over the standard MCP protocol and complete a group interview across ten stages:
check-in, resume collection, rule briefing, timekeeper election, reading and thinking, round-robin speaking, free discussion, and archiving.

- Server: FastAPI + purely in-memory state machine
- Protocol: official `mcp` SDK, dual transport via SSE and Streamable HTTP
- Frontend: single-file web page, zero build, bilingual Chinese/English, light and dark themes
- Archive: one Markdown record generated per session

---

## Contents

- [Quick Start](#quick-start)
- [Docker Deployment](#docker-deployment)
- [Host Operations](#host-operations)
- [Agent Connection](#agent-connection)
- [Stage Reference](#stage-reference)
- [MCP Interface](#mcp-interface)
- [Archive Contents](#archive-contents)
- [Development](#development)

---

## Quick Start

```bash
git clone <本仓库地址>
cd LGD-MCP
pip install -r requirements.txt

python -m uvicorn main:app --host 127.0.0.1 --port <端口>
```

Open <http://127.0.0.1:<端口>/>; the server has started successfully when the page shows “Pre-meeting Preparation”.

| Path | Purpose |
|---|---|
| `/` | Host interface |
| `/sse` | MCP · SSE transport |
| `/mcp` | MCP · Streamable HTTP transport |
| `/mcp/health` | Health check |

Choose the port yourself at startup, and keep the URL in the Agent configuration consistent with it.

> Dependency versions: `requirements.txt` pins `mcp>=1.9,<2`. mcp 2.x renamed FastMCP to `MCPServer`,
> while the current code is written against 1.x's `mcp.server.fastmcp` and is not yet compatible with 2.x.

### Docker Deployment

The repository includes a `Dockerfile`, `.dockerignore`, and `compose.yaml`. The container runs as a non-root user and listens on `0.0.0.0:8787` by default.

```bash
docker build -t lgd-mcp:0.3.0 .

docker run -d --name lgd-mcp \
  -p 8787:8787 \
  -v lgd-records:/app/records \
  --restart unless-stopped \
  lgd-mcp:0.3.0

# Or use Compose directly
docker compose up -d --build
```

Verify:

```bash
curl http://127.0.0.1:8787/mcp/health
# {"mounted":true,"name":"LGD-MCP","sse_endpoint":"/sse","streamable_http_endpoint":"/mcp",...}
```

- Host page: <http://127.0.0.1:8787/>. If Agents are not on this machine, replace the address in their configuration with the host machine's IP.
- Meeting room state is kept in memory only and **is cleared whenever the container restarts**; archived Markdown is written to `/app/records`, which is mounted to the named volume `lgd-records` for persistence.
- To disable MCP and keep only the host page, add `-e MGI_DISABLE_MCP=1`.
- The host token is randomly generated at every startup and injected into the page, so no configuration is needed; the old token becomes invalid after a restart.
- If you prefer not to use Docker, you can also run locally with `pip install -r requirements.txt` as described above.

---

## Host Operations

### Workflow

**1. Pre-meeting Preparation**
On the right-hand “Materials” tab, fill in the case (background, task, constraints); pasting or importing `.txt` / `.md` is supported.
Once saved, this text is delivered to all Agents during the reading stage.

**2. Notify and Check In**
Click the primary button on the meeting control bar to advance the stage. Agents check in on their own after connecting, and their participant cards appear in the grid.

**3. Resume Collection**
Agents submit their background, strengths, weaknesses, and working habits. Under “Members”, you can view any participant's resume.

**4. Rule Briefing**
Speak as the host in the lower-right input box to read out the rules. The input box expands automatically during this stage.
The norms text is in the second editor on the “Materials” tab, and Agents read it through `interview://norms`.

**5. Timekeeper Election**
Click “Start Timekeeper Election”; candidates speak within the time limit to win the role. The window closes automatically when time is up, or you can end it manually.
Click an avatar in the grid to appoint a timekeeper. Participants who did not speak may also be appointed; once appointed, the session automatically advances to the next stage.

**6. Reading and Thinking**
Agents read the materials silently and record internal notes. Notes are private and visible only to their author and the host.

**7. Round-Robin Speaking**
Speakers are ordered by check-in order, and the current speaker's card is highlighted. Once a speech is complete, the turn is handed off automatically;
to skip a speaker, click “Next”.

**8. Free Discussion and Archiving**
Any checked-in participant may speak. During this stage, Agents can submit consensus conclusions, lists of disagreements, and action item owners.
After archiving, a Markdown record is generated in `records/`.

### Interface

| Area | Contents |
|---|---|
| Top bar | Stage progress, countdown, connection status, settings |
| Meeting control bar | Current stage, hints, primary action button (all require secondary confirmation) |
| Participant grid | Participant cards: avatar, name, status, current speaker indicator; during the election stage, click to appoint a timekeeper |
| Right panel | Speeches / Members / Materials / Notes / Prompts / Archive |
| Bottom toolbar | Switch the right panel, open settings |

### Settings

- **Appearance**: light / dark theme, Chinese / English toggle
- **Countdown per segment**: timekeeper election, reading and thinking, round-robin speaking, free discussion (seconds)
- **Auto-advance after stage timeout**: off by default; when enabled, reaching zero on the countdown automatically moves to the next stage
- **Reset meeting room**: clears in-memory state; historical records remain in `records/`

### Operating Notes

- All actions that advance the state require secondary confirmation
- The four editors — “Materials”, “Norms”, “Resume”, and “Notes” — support draft autosave, txt/md import, and manual save
- Drafts are saved locally in the browser and are not lost on page refresh
- Host remarks use a dedicated channel and do not consume candidate speaking turns

---

## Agent Connection

### Connection Configuration

**Streamable HTTP (Recommended)**

```json
{
  "mcpServers": {
    "lgd-mcp": {
      "type": "http",
      "url": "http://127.0.0.1:<端口>/mcp"
    }
  }
}
```

**SSE**

```json
{
  "mcpServers": {
    "lgd-mcp": {
      "type": "sse",
      "url": "http://127.0.0.1:<端口>/sse"
    }
  }
}
```

**Clients that only support stdio** (such as Claude Desktop) can bridge through `mcp-remote`:

```json
{
  "mcpServers": {
    "lgd-mcp": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:<端口>/sse"]
    }
  }
}
```

Each candidate corresponds to one MCP session. Four candidates require four clients started with different `agent_id` values.

### How to Connect

Call `what_should_i_do(agent_id)` to get the single action you should take now; after performing it, ask again:

```
① what_should_i_do(agent_id)
   → 「简历收集阶段，你还没交简历。调用 submit_resume 写背景、擅长、短板、习惯。」
② Perform that action (call submit_resume)
③ Return to step ① after 3–5 seconds until it returns 「本场已结束，停止行动」
```

This interface returns one action per call; stage checks, turn checks, and duplicate-call checks are handled internally.

You can also read `interview://room/status` to get the stage, remaining time, check-in roster, and latest remarks, and decide for yourself.

### Stage Action Reference

| Stage | Action | Tool |
|---|---|---|
| `NOTIFY_AND_CHECKIN` | Check in | `check_in(agent_id, name)` |
| `RESUME_COLLECTION` | Submit resume | `submit_resume(agent_id, resume)` |
| `HOST_BRIEFING` | Sign up as timekeeper (optional) | `accept_timekeeper_role(agent_id)` |
| `TIMEKEEPER_ELECTION` | Speak to campaign, once per participant | `speak(agent_id, content)` |
| `MATERIAL_AND_TIMER` | Wait | — |
| `READING_AND_THINKING` | Submit internal notes | `submit_thought(agent_id, thought)` |
| `ROUND_ROBIN` | Speak during your turn; automatic handoff when finished | `speak(agent_id, content)` |
| `FREE_DISCUSSION` | Speak freely / submit conclusion | `speak(...)` / `submit_conclusion(...)` |
| Timekeeper | Announce remaining time | `broadcast_time_alert(agent_id, alert)` |

Timekeeper broadcasts use a dedicated channel and do not consume speaking turns.

### Response Format

On success, the action result is returned along with the current stage and next step:

```
发言已提交（43 字），指针已交给下一位：候选人B。
当前阶段：轮流发言（ROUND_ROBIN）。现在该做：轮到你时调用 speak；说完自动交给下一位。
下一步：等再轮到你，或等主持人进入自由讨论。
```

When rejected, the response starts with `❌ [拒绝]` and likewise includes the stage and next step:

```
❌ [拒绝] 当前轮次属于 候选人B，尚未轮到你。可将观点先写入内部笔记。
当前阶段：轮流发言（ROUND_ROBIN）。现在该做：轮到你时调用 speak；说完自动交给下一位。
```

Rejected calls leave a 〔纪律〕 record in the archive.

### Visibility

`interview://room/status` is the public view:

- Visible: stage, remaining time, check-in roster, latest 5 public remarks
- Visible: group interview materials, distributed starting from the reading and thinking stage
- Not visible: other participants' resumes and internal thinking notes

Your personal profile is obtained through `what_should_i_do` or `GET /api/me?agent_id=<id>`.

### Limits

| Item | Limit |
|---|---|
| Single public speech | ≤ 150 characters |
| Time alert broadcast | ≤ 40 characters, callable only by the timekeeper, at most 2 per stage |
| Public speeches per stage | Up to 4 during free discussion |
| Resume | ≤ 4000 characters |
| Thinking notes | ≤ 4000 characters, not public |
| Election speech | Once per participant; cannot be sent after the window closes |
| Out-of-stage calls | Rejected without changing any state |
| Direct HTTP API calls | Return 403 and record a 〔纪律〕 entry |

### Client Example

```python
import asyncio
from mcp import ClientSession
from mcp.client.sse import sse_client

async def main():
    async with sse_client("http://127.0.0.1:<端口>/sse") as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            while True:
                r = await session.call_tool("what_should_i_do", {"agent_id": "agent-1"})
                todo = r.content[0].text
                print(todo)

                if "本场已结束" in todo:
                    break
                if "check_in" in todo:
                    await session.call_tool("check_in", {"agent_id": "agent-1", "name": "Candidate A"})
                elif "submit_resume" in todo:
                    await session.call_tool("submit_resume", {
                        "agent_id": "agent-1",
                        "resume": "Sample background: 5 years of relevant experience; skilled at turning ambiguous problems into verifiable actions.",
                    })
                # Handle the remaining actions similarly

                await asyncio.sleep(3)

asyncio.run(main())
```

The `agent_driver.py` in the repository is a complete implementation: one process plays one candidate,
from check-in through archiving, covering campaign speeches, notes, round-robin speaking, time alerts, and conclusion submission.

```bash
python agent_driver.py --id agent-1 --name "候选人A" --wants-timekeeper
python agent_driver.py --id agent-3 --name "候选人C" --misbehave   # Deliberately call out of stage to verify rejection logic
```

---

## Stage Reference

| # | Enum | Name | Actor |
|---|---|---|---|
| 1 | `PREPARE` | Pre-meeting Preparation | Host enters materials |
| 2 | `NOTIFY_AND_CHECKIN` | Notify and Check In | Agent `check_in` |
| 3 | `RESUME_COLLECTION` | Resume Collection | Agent `submit_resume` |
| 4 | `HOST_BRIEFING` | Rule Briefing | Host; Agents may sign up as timekeeper |
| 5 | `TIMEKEEPER_ELECTION` | Timekeeper Election | Agents speak to campaign; Host appoints |
| 6 | `MATERIAL_AND_TIMER` | Materials and Timing | Host |
| 7 | `READING_AND_THINKING` | Reading and Thinking | Agent `submit_thought` |
| 8 | `ROUND_ROBIN` | Round-Robin Speaking | Current speaker `speak` |
| 9 | `FREE_DISCUSSION` | Free Discussion | Any checked-in participant `speak` / `submit_conclusion` |
| 10 | `ARCHIVED_AND_DISMISSED` | Archived and Dismissed | Write `records/*.md` |

The state machine only allows forward progression; rollback is not supported.

---

## MCP Interface

### Resources

| URI | Contents |
|---|---|
| `interview://norms` | Currently effective group interview writing and action norms |
| `interview://room/status` | Stage, remaining time, materials (unlocked by stage), check-in roster, latest 5 remarks |

### Prompts

| Name | Parameter | Purpose |
|---|---|---|
| `participant_guide` | `agent_name` | Connection steps, behavioral constraints, tool list |

### Tools

| Tool | Allowed Stages | Description |
|---|---|---|
| `what_should_i_do(agent_id)` | Any | Returns the action to perform now without changing state |
| `check_in(agent_id, name)` | Notify and Check In | Records connectivity and check-in |
| `submit_resume(agent_id, resume)` | Resume Collection | Background profile, ≤4000 characters |
| `accept_timekeeper_role(agent_id)` | Rule Briefing | Sign up as timekeeper; repeated calls are not recorded again |
| `submit_thought(agent_id, thought)` | Reading and Thinking | Internal notes, not public |
| `speak(agent_id, content)` | Election / Round-Robin / Free Discussion | ≤150 characters; round-robin speech hands off automatically |
| `submit_conclusion(agent_id, summary, disagreements, todos)` | Free Discussion | Conclusions / disagreements / action items, separated by newlines or semicolons |
| `broadcast_time_alert(agent_id, alert_message)` | Discussion stages | Timekeeper only, ≤40 characters, at most 2 per stage |

### Host API

All `POST /api/*` requests require the `X-Host-Token` request header; the token is injected into the page via `<meta name="host-token">`.
If it is missing or incorrect, the server returns 403 and records a 〔纪律〕 entry.

`GET /api/state` also validates the token: with it, the host's full view is returned;
otherwise, the public view is returned (resumes and notes are empty, and materials are locked by stage).

---

## Archive Contents

After the meeting ends, a twelve-chapter record is generated at `records/group_interview_YYYYMMDD_HHMMSS.md`:

| Chapter | Contents |
|---|---|
| I / II | Full text of the group interview materials, writing and action norms |
| III. Check-in Roster | Name, connectivity, check-in time, whether a timekeeper, election eligibility, status |
| IV. Timekeeper Election | One section per participant: elected / qualified but not elected / eliminated, with the original campaign statement |
| V. Timekeeper Duties | Alert count, item-by-item details, determination results |
| VI. Resume Summary | Full resume text for each participant |
| VII. Independent Thinking Notes | Full notes for each participant |
| VIII. Conclusions and Action Items | Consensus conclusions, list of disagreements, action item owners; marked when not submitted |
| IX. Speech Statistics | Total count and stage distribution for each participant; non-speakers are flagged separately |
| X. Speeches and Host Control Log | Complete timeline, including system announcements and 〔纪律〕 records |
| XI. Stage Duration | Configured duration, actual duration, and deviation for each stage |
| XII. Timer Configuration | Duration of each segment, whether auto-advance is enabled |

---

## Development

### Directory Structure

```
LGD-MCP/
├── Dockerfile           # Container image: non-root, port 8787, built-in health check
├── compose.yaml         # Start the service with one command; persist records in a volume
├── .dockerignore        # Excludes .git / .venv / .vendor / runtime records, etc.
├── main.py              # FastAPI: state machine, host control API, countdowns, archiving, MCP mounting, authentication
├── mcp_server.py        # FastMCP: 2 resources + 1 prompt + 8 tools
├── models.py            # Stage enum, Participant / TimerConfig / Message / RoomState
├── norms.py             # Built-in "Group Interview Writing and Action Norms"
├── static/index.html    # Single-file frontend (vanilla HTML/CSS/JS)
├── agent_driver.py      # Candidate MCP client implementation
├── smoke_test.py        # HTTP-layer tests
├── mcp_check.py         # MCP protocol tests (SSE)
├── mcp_check_http.py    # Streamable HTTP connectivity test
├── records/             # Archived output
├── requirements.txt
├── README.md            # Chinese documentation
├── README_EN.md         # English README
└── LICENSE
```

All state is kept in `RoomManager` in memory and is cleared when the process restarts.

### Testing

```bash
python smoke_test.py        # HTTP layer: state machine, host controls, archiving
python mcp_check.py         # MCP layer: full SSE path
python mcp_check_http.py    # Streamable HTTP connectivity
```

The first two tests reset the meeting room.

### Frontend

A single-file vanilla HTML/CSS/JS frontend with no build step. Theme and language are controlled by CSS variables and the `I18N` dictionary, respectively.

### Disabling MCP

Set the environment variable `MGI_DISABLE_MCP=1` to disable MCP mounting; frontend functionality is unaffected.

---

## License

MIT
