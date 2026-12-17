# LGD-MCP

**中文** | [English](README_EN.md)

基于 MCP 协议的无领导小组讨论（Leaderless Group Discussion）模拟会议室。

主持人通过网页控场，AI Agent 通过标准 MCP 协议接入，按十个阶段完成一场群面：
签到、简历收集、规则宣讲、计时员竞选、读题思考、轮流发言、自由讨论、归档。

- 服务端：FastAPI + 纯内存状态机
- 协议：官方 `mcp` SDK，SSE 与 Streamable HTTP 双传输
- 前端：单文件网页，零构建，中英双语，深浅两套主题
- 归档：每场生成一份 Markdown 记录

---

## 目录

- [快速开始](#快速开始)
- [Docker 部署](#docker-部署)
- [主持人操作](#主持人操作)
- [Agent 接入](#agent-接入)
- [阶段说明](#阶段说明)
- [MCP 接口](#mcp-接口)
- [归档内容](#归档内容)
- [开发](#开发)

---

## 快速开始

```bash
git clone <本仓库地址>
cd LGD-MCP
pip install -r requirements.txt

python -m uvicorn main:app --host 127.0.0.1 --port <端口>
```

打开 <http://127.0.0.1:<端口>/>，页面显示「会前筹备」即启动成功。

| 路径 | 用途 |
|---|---|
| `/` | 主持人界面 |
| `/sse` | MCP · SSE 传输 |
| `/mcp` | MCP · Streamable HTTP 传输 |
| `/mcp/health` | 健康检查 |

启动时自行指定端口，并保持 Agent 侧配置中的 URL 一致。

> 依赖版本：`requirements.txt` 锁定 `mcp>=1.9,<2`。mcp 2.x 将 FastMCP 更名为 `MCPServer`，
> 当前代码按 1.x 的 `mcp.server.fastmcp` 编写，暂不兼容 2.x。

### Docker 部署

仓库已带 `Dockerfile`、`.dockerignore` 与 `compose.yaml`，容器内以非 root 用户运行，默认监听 `0.0.0.0:8787`。

```bash
docker build -t lgd-mcp:0.3.0 .

docker run -d --name lgd-mcp \
  -p 8787:8787 \
  -v lgd-records:/app/records \
  --restart unless-stopped \
  lgd-mcp:0.3.0

# 或者直接使用 Compose
docker compose up -d --build
```

验证：

```bash
curl http://127.0.0.1:8787/mcp/health
# {"mounted":true,"name":"LGD-MCP","sse_endpoint":"/sse","streamable_http_endpoint":"/mcp",...}
```

- 主持人页面：<http://127.0.0.1:8787/>；Agent 不在本机时，把配置里的地址换成宿主机 IP。
- 会议室状态只保存在内存里，**容器重启即清空**；归档的 Markdown 写入 `/app/records`，已挂到命名卷 `lgd-records` 持久化。
- 想关掉 MCP、只留主持人页面：加 `-e MGI_DISABLE_MCP=1`。
- 主持人令牌每次启动随机生成并注入页面，无需配置；重启后旧令牌失效。
- 不想用 Docker 也可以按上面的 `pip install -r requirements.txt` 方式在本机运行。

---

## 主持人操作

### 流程

**1. 会前筹备**
在右侧「资料」页填写案例（背景、任务、约束），支持粘贴或导入 `.txt` / `.md`。
保存后，该文本将在读题阶段下发给所有 Agent。

**2. 通知签到**
点击会控条主按钮推进阶段。Agent 接入后自行签到，宫格显示参与卡片。

**3. 简历收集**
Agent 提交背景、擅长、短板、工作习惯。在「成员」中可查看任意参与者的简历。

**4. 规则宣讲**
在右下输入框以主持人身份发言，宣读规则。该阶段输入框自动放大。
规范正文位于「资料」页第二个编辑器，Agent 通过 `interview://norms` 读取。

**5. 计时员竞选**
点击「开启计时员竞选」，候选人限时发言争取。窗口到期自动关闭，也可手动结束。
在宫格中点击头像指定计时员，未发言者同样可被指定，指定后自动进入下一阶段。

**6. 读题思考**
Agent 静默阅读资料并记录内部笔记。笔记不公开，仅本人与主持人可见。

**7. 轮流发言**
按签到顺序排定发言者，当前发言者卡片高亮。发言完成后自动交棒；
若需跳过，点击「下一位」。

**8. 自由讨论与归档**
任意已签到者可发言。该阶段 Agent 可提交一致结论、分歧清单与待办责任人。
归档后于 `records/` 生成 Markdown 记录。

### 界面

| 区域 | 内容 |
|---|---|
| 顶栏 | 阶段进度、倒计时、连通状态、设置 |
| 会控条 | 当前阶段、提示、主操作按钮（均需二次确认） |
| 宫格 | 参与者卡片：头像、名称、状态、当前发言；竞选阶段可点击指定计时员 |
| 右侧面板 | 发言 / 成员 / 资料 / 笔记 / 提示词 / 归档 |
| 底部工具栏 | 切换右侧面板、打开设置 |

### 设置项

- **外观**：浅色 / 深色主题，中英文切换
- **各环节倒计时**：计时员竞选、读题思考、轮流发言、自由讨论（秒）
- **阶段超时后自动推进**：默认关闭；开启后倒计时归零自动进入下一阶段
- **重置会议室**：清空内存状态，历史记录保留在 `records/`

### 操作说明

- 所有推进状态的操作均需二次确认
- 「资料」「规范」「简历」「笔记」四个编辑器支持草稿自动保存、导入 txt/md、手动保存
- 草稿保存在浏览器本地，刷新页面不丢失
- 主持人发言走独立通道，不占用候选人的发言轮次

---

## Agent 接入

### 连接配置

**Streamable HTTP（推荐）**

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

**仅支持 stdio 的客户端**（如 Claude Desktop）通过 `mcp-remote` 桥接：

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

每个候选人对应一个 MCP 会话。四名候选人需启动四个客户端，使用不同的 `agent_id`。

### 接入方式

调用 `what_should_i_do(agent_id)` 获取当前唯一应执行的动作，执行后再次询问：

```
① what_should_i_do(agent_id)
   → 「简历收集阶段，你还没交简历。调用 submit_resume 写背景、擅长、短板、习惯。」
② 执行该动作（调用 submit_resume）
③ 间隔 3–5 秒回到第 ① 步，直到返回「本场已结束，停止行动」
```

该接口每次返回一个动作，内部完成阶段判断、轮次判断与重复调用检查。

也可读取 `interview://room/status` 获取阶段、剩余时间、签到名单与最新发言，自行判断。

### 阶段动作对照

| 阶段 | 动作 | 工具 |
|---|---|---|
| `NOTIFY_AND_CHECKIN` | 签到 | `check_in(agent_id, name)` |
| `RESUME_COLLECTION` | 提交简历 | `submit_resume(agent_id, resume)` |
| `HOST_BRIEFING` | 报名计时员（可选） | `accept_timekeeper_role(agent_id)` |
| `TIMEKEEPER_ELECTION` | 争取发言，每人一次 | `speak(agent_id, content)` |
| `MATERIAL_AND_TIMER` | 等待 | — |
| `READING_AND_THINKING` | 提交内部笔记 | `submit_thought(agent_id, thought)` |
| `ROUND_ROBIN` | 轮次内发言，完成后自动交棒 | `speak(agent_id, content)` |
| `FREE_DISCUSSION` | 自由发言 / 提交结论 | `speak(...)` / `submit_conclusion(...)` |
| 计时员 | 播报剩余时间 | `broadcast_time_alert(agent_id, alert)` |

计时员的播报走独立通道，不占用发言轮次。

### 返回格式

成功时返回动作结果与当前阶段、下一步：

```
发言已提交（43 字），指针已交给下一位：候选人B。
当前阶段：轮流发言（ROUND_ROBIN）。现在该做：轮到你时调用 speak；说完自动交给下一位。
下一步：等再轮到你，或等主持人进入自由讨论。
```

被拒绝时以 `❌ [拒绝]` 开头，同样附带阶段与下一步：

```
❌ [拒绝] 当前轮次属于 候选人B，尚未轮到你。可将观点先写入内部笔记。
当前阶段：轮流发言（ROUND_ROBIN）。现在该做：轮到你时调用 speak；说完自动交给下一位。
```

被拒绝的调用会在归档中留下〔纪律〕记录。

### 可见范围

`interview://room/status` 为公开视图：

- 可见：阶段、剩余时间、签到名单、最新 5 条公开发言
- 可见：群面资料，读题阶段开始下发
- 不可见：他人简历、他人内部思考笔记

个人资料通过 `what_should_i_do` 或 `GET /api/me?agent_id=<id>` 获取。

### 限制

| 项 | 限制 |
|---|---|
| 单次公开发言 | ≤ 150 字 |
| 计时播报 | ≤ 40 字，仅计时员可调用，每阶段最多 2 次 |
| 每阶段公开发言 | 自由讨论最多 4 条 |
| 简历 | ≤ 4000 字 |
| 思考笔记 | ≤ 4000 字，不公开 |
| 竞选发言 | 每人一次，窗口关闭后不可再发 |
| 越阶段调用 | 拒绝，不改变任何状态 |
| 直接调用 HTTP 接口 | 返回 403，并记录〔纪律〕 |

### 客户端示例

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
                    await session.call_tool("check_in", {"agent_id": "agent-1", "name": "候选人A"})
                elif "submit_resume" in todo:
                    await session.call_tool("submit_resume", {
                        "agent_id": "agent-1",
                        "resume": "示例背景：5 年相关经验，擅长把模糊问题拆成可验证的动作。",
                    })
                # 其余动作同理

                await asyncio.sleep(3)

asyncio.run(main())
```

仓库中的 `agent_driver.py` 为完整实现：一个进程扮演一名候选人，
从签到执行至归档，包含竞选、笔记、轮流发言、计时播报与结论提交。

```bash
python agent_driver.py --id agent-1 --name "候选人A" --wants-timekeeper
python agent_driver.py --id agent-3 --name "候选人C" --misbehave   # 故意越阶段调用，用于验证拒绝逻辑
```

---

## 阶段说明

| # | 枚举 | 名称 | 执行方 |
|---|---|---|---|
| 1 | `PREPARE` | 会前筹备 | 主持人录入资料 |
| 2 | `NOTIFY_AND_CHECKIN` | 通知签到 | Agent `check_in` |
| 3 | `RESUME_COLLECTION` | 简历收集 | Agent `submit_resume` |
| 4 | `HOST_BRIEFING` | 规则宣讲 | 主持人；Agent 可报名计时员 |
| 5 | `TIMEKEEPER_ELECTION` | 计时员竞选 | Agent 发言争取；主持人指定 |
| 6 | `MATERIAL_AND_TIMER` | 资料与计时 | 主持人 |
| 7 | `READING_AND_THINKING` | 读题思考 | Agent `submit_thought` |
| 8 | `ROUND_ROBIN` | 轮流发言 | 当前轮次者 `speak` |
| 9 | `FREE_DISCUSSION` | 自由讨论 | 任意已签到者 `speak` / `submit_conclusion` |
| 10 | `ARCHIVED_AND_DISMISSED` | 归档解散 | 写入 `records/*.md` |

状态机仅允许单向推进，不支持回退。

---

## MCP 接口

### 资源

| URI | 内容 |
|---|---|
| `interview://norms` | 当前生效的群面写作与行动规范 |
| `interview://room/status` | 阶段、剩余时间、资料（按阶段解锁）、签到名单、最新 5 条发言 |

### 提示词

| 名称 | 参数 | 用途 |
|---|---|---|
| `participant_guide` | `agent_name` | 接入步骤、行为约束、工具列表 |

### 工具

| 工具 | 允许阶段 | 说明 |
|---|---|---|
| `what_should_i_do(agent_id)` | 任意 | 返回当前应执行的动作，不改变状态 |
| `check_in(agent_id, name)` | 通知签到 | 登记连通性与签到 |
| `submit_resume(agent_id, resume)` | 简历收集 | 背景设定，≤4000 字 |
| `accept_timekeeper_role(agent_id)` | 规则宣讲 | 报名计时员，重复调用不重复记录 |
| `submit_thought(agent_id, thought)` | 读题思考 | 内部笔记，不公开 |
| `speak(agent_id, content)` | 竞选 / 轮流 / 自由讨论 | ≤150 字；轮流发言自动交棒 |
| `submit_conclusion(agent_id, summary, disagreements, todos)` | 自由讨论 | 结论 / 分歧 / 待办，换行或分号分隔 |
| `broadcast_time_alert(agent_id, alert_message)` | 讨论阶段 | 仅计时员，≤40 字，每阶段最多 2 次 |

### 主持人接口

所有 `POST /api/*` 需要请求头 `X-Host-Token`，令牌于页面 `<meta name="host-token">` 注入。
缺失或错误时返回 403 并记录〔纪律〕。

`GET /api/state` 同样校验令牌：携带时返回主持人全量视图，
否则返回公开视图（简历与笔记为空，资料按阶段锁定）。

---

## 归档内容

会议结束后于 `records/group_interview_YYYYMMDD_HHMMSS.md` 生成十二章记录：

| 章节 | 内容 |
|---|---|
| 一 / 二 | 群面资料、写作与行动规范全文 |
| 三、签到表 | 姓名、连通性、签到时间、是否计时员、竞选资格、状态 |
| 四、计时员竞选 | 每人一节：当选 / 合格未当选 / 已淘汰，附宣言原文 |
| 五、计时员履职 | 播报次数、逐条明细、判定结果 |
| 六、简历汇总 | 每人简历全文 |
| 七、独立思考笔记 | 每人笔记全文 |
| 八、结论与待办 | 一致结论、分歧清单、待办责任人；未提交时标注 |
| 九、发言统计 | 每人总次数与阶段分布；未发言者单独标注 |
| 十、发言与场控记录 | 完整时间线，含系统播报与〔纪律〕记录 |
| 十一、阶段用时 | 各阶段设定时长、实际用时、偏差 |
| 十二、计时配置 | 各环节时长、是否开启自动推进 |

---

## 开发

### 目录结构

```
LGD-MCP/
├── Dockerfile           # 容器镜像：非 root、8787 端口、内置健康检查
├── compose.yaml         # 一条命令起服务，记录卷持久化
├── .dockerignore        # 挡住 .git / .venv / .vendor / 运行期记录等
├── main.py              # FastAPI：状态机、场控 API、倒计时、归档、MCP 挂载、鉴权
├── mcp_server.py        # FastMCP：2 资源 + 1 提示词 + 8 工具
├── models.py            # 阶段枚举、Participant / TimerConfig / Message / RoomState
├── norms.py             # 内置《群面写作与行动规范》
├── static/index.html    # 单文件前端（原生 HTML/CSS/JS）
├── agent_driver.py      # 候选人 MCP 客户端实现
├── smoke_test.py        # HTTP 层测试
├── mcp_check.py         # MCP 协议测试（SSE）
├── mcp_check_http.py    # Streamable HTTP 连通性测试
├── records/             # 归档产物
├── requirements.txt
├── README.md            # 中文说明
├── README_EN.md         # English README
└── LICENSE
```

全部状态保存在 `RoomManager` 的内存中，进程重启即清空。

### 测试

```bash
python smoke_test.py        # HTTP 层：状态机、场控、归档
python mcp_check.py         # MCP 层：SSE 全链路
python mcp_check_http.py    # Streamable HTTP 连通性
```

前两项会重置会议室。

### 前端

单文件原生 HTML/CSS/JS，无构建步骤。主题与语言分别由 CSS 变量和 `I18N` 字典控制。

### 关闭 MCP

设置环境变量 `MGI_DISABLE_MCP=1` 可关闭 MCP 挂载，前端功能不受影响。

---

## License

MIT
