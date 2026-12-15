# tasker — 多智能体任务编排器（Claude Agent SDK × Codex App Server）

输入一个目标，由 LLM 把它拆成**有依赖关系的子任务**，分派给 **Claude Agent SDK** 和 **Codex App Server** 并行/串行执行；CLI 按层级展示文本、工具调用、交互、审批和最终结果，并支持中途注入消息。

> macOS、Windows、Linux 均支持 headless 任务编排；执行器统一通过 SDK / App Server 接入。

---

## 特性

| 能力 | 说明 |
|---|---|
| 🧠 分层事件 | 默认显示核心事件；`display.level=verbose` 增加 thinking/system/usage；`debug` 显示 raw |
| 🔧 工具调用 | `tool_use`（工具名 + 参数 JSON）与 `tool_result`（stdout/stderr/是否报错） |
| 🔁 交互事件 | 子代理启动/进度/通知、任务轮次 |
| 🛡️ 审批请求 | 权限拒绝、`permission_request`/`permission_result` 实时浮现；`approval` 策略可 auto/log/ask |
| 💬 中途修改 | 运行中 `@claude/@codex/@all <消息>` 注入当前 SDK / App Server 会话 |
| 🎯 依赖编排 | LLM 拆出依赖图 → 分层并发；上游输出自动作为下游上下文 |
| 🧭 自适应拆分 | 有模板时按模板编排；无模板时用 ReAct 风格多轮拆分 |
| 🛟 降级执行 | 拆分 LLM 不可用时，将完整目标交给一个 code agent 执行 |

---

## 安装

```bash
# 1) 准备两个执行器
claude                 # Claude Agent SDK 使用的 Claude Code CLI
npm install -g @openai/codex   # Codex App Server

# 2) 安装 tasker（命令名 tasker，PyPI 包名 multicc）
pip install multicc                    # 从 PyPI（需联网）
# 或离线：源码机 python scripts/build_wheel.py 得到 .whl 后 pip install <whl>
# 或源码直接跑：python tasker_cli.py

tasker verify-config     # 检查环境

# 3) 配置（可选项，见下方"配置"）
tasker init && $EDITOR config.json
```

Python ≥ 3.10。完整打包 / 发布说明见 [RELEASE.md](RELEASE.md)。

---

## 快速开始

```bash
# 进入 REPL（LLM 拆分 → claude/codex 执行 → CLI 实时输出）
python -m tasker repl

# 只打印计划
python -m tasker plan "重构这个项目" --json

```

### 终端交互

交互终端使用接近 Codex 的滚动对话布局：`›` 输入区、运行状态与耗时、底部快捷键提示。
空闲和任务运行时共用输入历史；后台输出不会覆盖正在编辑的内容，任务结束后未发送的草稿保留。

- `Enter` 发送，`Alt+Enter` 或 `Ctrl+J` 换行；支持终端的 bracketed paste 多行粘贴。
- 方向键编辑与查阅历史，`Ctrl+R` 搜索本次进程的输入历史。
- 输入 `/` 查看当前状态可用的命令，`Tab` 补全；运行中支持 `@all`、`@claude`、`@codex` 补全。
- `Esc` 优先关闭审批或补全菜单，否则停止当前任务；`Ctrl+C` 有草稿时清空，空输入时停止当前任务（空闲时退出）。
- `Ctrl+D` 在空输入时退出；`/quit` 停止并退出。
- 审批显示完整请求参数，用 `/allow [id]`、`/deny [id]` 决定；人工审查用 `/approve`、`/reject <反馈>`。
- `/pause` 暂停消息转发，`/resume` 恢复；审批和停止命令仍可使用。

原有 `:` 命令前缀保持兼容。重定向输出或 `TERM=dumb` 时使用普通文本，不输出编辑器重绘控制码。
终端输入依赖 `prompt_toolkit`（随项目安装）；它负责 Unicode 编辑、窗口缩放、粘贴和终端恢复。
图片附件支持 `/attach <路径>`、拖入图片路径后按 Enter，以及 `Ctrl+V` 粘贴剪贴板图片。
输入区显示 `[Image N]` 与文件名，`/detach N` 移除指定附件；只发送图片也可以。
支持 PNG、JPEG、GIF、WebP，每条消息最多 5 张、单张最多 5 MiB。附件先复制到私有临时目录，
提交后保存到会话工作区的 `attachments/`，初始目标的附件随会话恢复；运行中附件随消息定向发送并记录在事件中。
Codex 接收 `localImage`，Claude 接收 base64 图片内容块；普通文本消息保持兼容。
剪贴板支持取决于操作系统环境，不可用时会提示改用 `/attach`；文本仍使用终端粘贴快捷键。

Agent 正文和结果支持 Markdown 标题、强调、列表、引用、表格、链接和代码高亮，随终端宽度换行。
重定向输出时保留 Markdown 原文。图片以附件标签展示，不在终端绘制像素缩略图。

审批按请求 ID 排队，使用 ↑↓ 选择、Enter 确认，默认选中拒绝；人工审查驳回时可填写反馈。
Esc 收起菜单，Ctrl+G 重新打开。新审批不会抢占正在编辑的草稿；提交审批或反馈后草稿仍保留。
旧的 `/allow`、`/deny`、`/approve`、`/reject` 命令继续有效。菜单仅对需人工确认的请求显示，
可设置 `approval.mode=ask_console`；不会增加会话级永久授权。
渲染和图片处理分别使用 Rich 与 Pillow；尚未移植 Codex 的 Vim 模式。

测试：`python -m unittest discover -s tests -v`（先安装项目依赖）。
协议测试使用模拟客户端验证多模态输入结构，不需要 API key，也不会执行真实模型任务。

### 运行中随时输入

```
@all <消息>          发给所有运行中的 agent
@claude <消息>       只发给 claude 执行的任务
@codex <消息>        只发给 codex 执行的任务
@t2 <消息>           发给指定任务
<裸文本>              等同 @all <文本>
:allow [<id>]        批准最近/指定审批请求
:deny  [<id>]        拒绝最近/指定审批请求
:done  [<taskid>]    手动收尾任务（关闭其 stdin 让进程退出）
:status              各任务进度（思考/工具/审批/注入计数）
:plan                重打计划
:stop /stop          中止当前任务并返回 tasker>（可用 /continue 继续）
:quit                终止全部并退出
```

> Claude 子任务使用持久的 SDK 会话；Codex 子任务使用持久的 App Server thread，运行中注入的消息会进入当前会话。

执行结束后，结果区会先列出每个子任务的状态、耗时、尝试次数、工作目录、交付结果和错误，再显示总体 goal 结果。空闲提示符 `tasker>` 下可使用：

```
/continue              继续当前 tasker 会话；复用成功任务，重新执行未完成任务
/resume <session_id>   恢复指定的中断会话
/restart <task_id>     从指定子任务重新执行，并重跑它的所有下游任务
/status                查看当前会话的子任务状态
/new <目标>             新建一个独立任务会话
```

`/continue` 和 `/restart` 会复用相同的 tasker session、任务工作区、成功任务输出和事件日志，但会为重新执行的任务创建新的 runner 尝试；它们不是把已经结束的 Claude SDK 对话或 Codex turn 原样重新连接。运行中的消息注入仍使用 `@t2`、`@claude`、`@codex` 或 `@all`。

`/restart t3` 会保留 `t3` 的上游成功任务，只清除 `t3` 及其下游任务的当前快照，然后按依赖顺序重跑；事件日志和历史记录仍保留。`/delete <session_id>` 只标记会话为已删除，保留计划、事件日志和工作区，可用 `/restore <session_id>` 恢复。

---

## 架构

```
prompt
  │  LLM API（anthropic / openai 兼容）
  ▼
planner ──► Plan {tasks[], depends_on[], executor: claude|codex}
  │            ├─ 有模板：模板编排 LLM
  │            ├─ 无模板：ReAct（候选 → 复核 → 收敛）
  │            └─ LLM 不可用：单个 code agent 执行完整目标
  ▼
 GoalLoop（外层 goal 收敛）
   └─► GraphExecutor（按依赖分层，max_parallel 并发）
        ├─► SdkClaudeRunner ─► Claude Agent SDK 会话
        │        │             SDK query → receive_response → @all/@claude 注入
        │        ▼
        │     消息: System / Assistant / User / Result + blocks
        ├─► CodexAppServerRunner ─► codex app-server（JSON-RPC）
        │        │             approval_request / tool_call / reasoning / completed
        │        ▼
        ├─► session workspace ─► 中间产物、读取结果和会话事件
        │    同层仅显式 workspace_access=read_only 的任务并发，含写任务的层串行
        └─► repository tasks ─► tasker 启动目录（无代码时由用户确认仓库目录）
             事件写入 ~/.tasker/sessions/<session_id>/events/<task>.events.jsonl
            │
            ▼
      用户在终端输入 → 输入线程 → 路由给对应 runner
```

事件模型（`tasker/models.py`）：
`thinking` `text` `tool_use` `tool_result` `permission_request` `permission_result` `user_message` `interaction` `usage` `system` `error` `result` `raw`

文件结构：

```
tasker/
  main.py          CLI 入口（repl / plan / verify-config / init）
  repl.py          REPL、session 生命周期和运行中输入路由
  goal_loop.py     外层 goal loop 与 session workspace
  graph_executor.py 依赖分层、并发、任务生命周期和审批接线
  planner.py       模板编排 / ReAct 拆分 / 单 agent 降级 + 依赖校验/环检测
  sdk_runner.py    Claude Agent SDK 事件采集 + 会话注入 + 完成判定
  codex_app_server_runner.py  Codex App Server 事件采集 + thread/turn 注入
  live.py          LiveTui：实时打印 + 后台输入线程 + 指令解析
  approvals.py     审批策略（auto / log / ask_console）
  llm.py / config.py / spawn.py / models.py / console.py
```

`SubTask.workspace_access` 可取 `read_only` 或 `write`，由模板或规划 LLM 显式声明；缺失或非法值统一按 `write` 处理，不再根据关键词推断。同层只有纯只读任务允许并发，避免多个 agent 同时覆盖文件。`SubTask.workdir_scope` 可取 `session` 或 `repository`，也由模板或规划 LLM 显式声明；缺失或非法值统一按 `session` 处理，旧模板中的 `repository` 布尔字段仍作为兼容格式读取。`SubTask.executor` 同样只使用显式的 `claude`、`codex` 或 `human`，缺失或非法值使用配置默认 executor，不再根据任务文本改写。tasker 启动目录没有代码文件时，进入 REPL 前会询问仓库目录。

---

## 配置（config.json）

| 段 | 键 | 默认 | 说明 |
|---|---|---|---|
| `llm` | `provider` | `anthropic` | 拆分用 LLM；`openai` 可接任意 OpenAI 兼容接口（DeepSeek/Ollama/网关） |
| `llm` | `base_url` | `""` | 兼容接口地址，如 `https://api.deepseek.com/v1` |
| `llm` | `api_key_env` | `ANTHROPIC_API_KEY` | 从该环境变量取 key |
| `llm` | `model` | `claude-sonnet-5` | 拆分模型 |
| `claude` | `permission_mode` | `acceptEdits` | headless 下自动允许工作区内编辑；要全自主（含 Bash）改 `bypassPermissions` |
| `claude` | `allowed_tools` | `[]` | 预授权工具白名单 |
| `claude` | `completion_idle` | `5.0` | 最终 result 后无活动秒数 → 关闭 stdin 收尾 |
| `codex` | `sandbox` | `workspace-write` | `read-only` / `workspace-write` / `danger-full-access` |
| `codex` | `approval_policy` | `on-request` | Codex App Server 的审批策略 |
| `session` | `workspace_dir` | `~/.tasker/workspace` | session 中间产物目录；代码任务改用用户确认的 repository 目录 |
| `display` | `level` | `minimal` | `minimal` 核心事件；`verbose` 详情；`debug` 原始协议事件 |
| `approval` | `mode` | `auto` | `auto` / `log` / `ask_console` |
| `approval` | `default_allow` | `true` | auto 模式的默认决定 |
| `retry` | `max_retries` | `1` | 同一 executor 对临时/超时/协议失败的最大重试次数 |
| `retry` | `initial_delay` / `max_delay` | `1` / `30` | Full Jitter 每次在 0 到本轮上限之间均匀随机等待。上限从 `initial_delay` 秒开始，逐轮翻倍，最高为 `max_delay` 秒 |
| `dispatch` | `failover_enabled` | `true` | Claude/Codex 任务失败时是否切换另一 agent 重试 |
| `dispatch` | `max_failover_attempts` | `1` | 每个任务最多允许的备用 agent 尝试次数；`0` 表示关闭故障转移 |
| `review` | `enabled` | `false` | 是否启用独立 reviewer + 证据验证阶段 |
| `review` | `reviewer_count` / `min_confidence` | `2` / `80` | reviewer 数量（最多 3 个角度）和验证通过置信度阈值 |
| `tools` | `entries` | `[]` | 注册额外工具元数据；只描述能力，不执行配置中的命令 |
| `hooks` | `rules` | `[]` | 工具调用前/后的字符串、路径策略；支持 `warn` / `block` |
| `runtime` | `*_queue_maxsize` / `max_*_chars` | 见示例 | 限制事件、输入队列和注入上下文，避免长任务无限增长 |
| — | `max_parallel` | `2` | 同层并发数 |
| — | `timeout_per_task` | `900` | 单任务超时 |

---

## 自动摘要压缩

默认开启 `runtime.summarize_outputs`。成功任务的输出超过
`runtime.max_dependency_chars`（默认 8000 字符）时，使用已有 `llm` 配置生成
最多 1500 字符的交接摘要，保留结论、路径、测试证据和未完成事项。
摘要随任务快照保存；下游任务、每轮执行摘要和恢复后的任务会复用它，完整输出和事件日志仍保留。
跨会话摘要检索由下方的 `runtime.project_memory` 单独控制。

每个任务快照最多尝试一次摘要；没有有效 API key、请求失败或返回空内容时，
继续使用原文及现有截断逻辑。摘要请求最多等待 30 秒，输入超过 32000 字符时
只取头尾各 16000 字符，因此摘要可能遗漏中间信息，关键结论仍应核对文件和日志。
摘要会产生额外的 LLM 请求费用，可设置 `runtime.summarize_outputs=false` 关闭新摘要生成。
旧会话没有摘要字段时仍可正常读取，沿用原有输出。

## 上下文管理

任务 Prompt 默认最多 16,000 字符，优先保留目标、任务约束、验收标准和重试反馈。直接依赖共享最多 8,000 字符，启用 MemoryManager 时还受工作记忆上限约束（默认 6,000 字符），短结果未用完的空间分给其他依赖。累计状态共享 2,000 字符。预算不足时按段保留首尾，极小预算仍可能丢失要求。

每轮从用户补充、助手文本、任务结果和失败诊断中提取摘要，写入会话的 `conversation_summary`，供下一轮规划和执行使用。重试会带上上次尝试的摘要。以下配置可合并到已有配置段。

| 配置 | 默认值 | 行为 |
|---|---|---|
| `runtime.max_context_tokens` | `0` | 正整数启用额外预算。按 UTF-8 字节数保守估算子任务 Prompt，不含 SDK 协议和后续对话 |
| `runtime.llm_summary` | `false` | 开启后额外调用规划模型合并历史摘要、本轮记录与反馈。调用失败回退到本地提取 |
| `runtime.max_tool_result_chars` | `4000` | 超长工具事件提取错误行及首尾，普通任务已关联的超长结果由 ToolRuntime 按 artifacts 配置保存原文，路径见事件 `data.artifact`。同一次尝试的重复结果引用首次事件序号 |
| `runtime.project_memory` | `false` | 开启后从同一仓库路径下也开启记忆的成功会话中选取最近 32 份不同摘要。排除当前及已删除会话，独立审查和评估不直接召回历史记忆 |
| `runtime.rag_files` | `[]` | 例如 `["README.md", "tasker/config.py"]`。最多 16 个仓库内相对路径，每个文件读取前 128 KiB，仅向仓库任务注入文件片段 |
| `llm.prompt_caching` | `false` | 对含固定系统提示词的规划、模板推断和滚动摘要请求启用系统提示词缓存参数。Anthropic 使用 `cache_control`，OpenAI 使用 `prompt_cache_key`。INFO 日志记录服务端返回的缓存用量 |

本地 BM25 按任务标题、描述和目标检索，历史摘要和指定文件各最多返回 3 个相关片段，标明来源和字符偏移。只配置允许提供给执行模型的资料。逻辑删除保留磁盘原文，工具输出可能包含敏感信息。

工具事件过滤发生在 SDK 或 App Server 发出事件之后，无法控制其内部上下文。缓存是否命中取决于服务端。可运行 `python3 -m pytest -q` 离线验证。

## 执行器行为说明

普通任务的 Claude/Codex 工具开始、结果事件会同步记录到会话目录的 `tool_calls/`，再进入展示队列；大结果按 artifacts 配置外置。后端结束却未收到结果的调用标记为 `unknown`，重复开始通知不会覆盖已记录结果。这是后端执行事实记录，不会重新执行原生工具，也不保证外部操作幂等；审批仍走原有回调。没有工具开始通知的结果无法关联，reviewer/evaluator 暂不接入该日志。

- **Claude**：由 `claude-agent-sdk` 管理会话、工具调用和权限回调。
- **Codex**：由 `codex app-server --listen stdio://` 管理 thread/turn、事件流和审批请求。
- **权限**：两种执行器都通过统一的 `permission_request` / `permission_result` 事件接入审批策略。
- **工具发现**：planner 和 worker 会从有界的 `ToolCatalog` 中按提示搜索工具；搜索结果仍需经过 executor、读写权限、工作目录、allow/deny 和审批策略校验。
- **故障转移**：先对临时、超时和协议失败做有限指数退避，再按策略切换另一种 agent；每次尝试保存 `attempt_id`、父尝试、失败分类和转换原因。人工审查拒绝、权限拒绝和主动停止不会通过切换 agent 绕过。
- **独立审查**：`review.enabled=true` 时，代码任务结束后运行多个只读审查角度，再由验证 reviewer 核对文件/测试证据；不通过会进入下一轮目标循环。
- **阶段工作流**：模板可选 `workflow.stages`，Tasker 会增加阶段屏障和阶段事件，但不会改写模板目标、任务标题、描述、验收标准或任务数量。
- **编码**：全程 UTF-8；Windows、macOS、Linux 均使用 headless 事件采集。
- **SIGINT**：收到系统中断时停止任务；交互输入区的 `Ctrl+C` 行为见上方快捷键。

## Codex App Server 的说明

- Codex 任务使用持久 thread；`@codex` 注入通过 `turn/steer` 或新的 `turn/start` 进入当前任务。
- 未安装或版本不支持 App Server 时，含 Codex 的任务会失败并给出错误；拆分 LLM 不可用时会降级为单个 code agent 任务。

---

## 常见问题

**任务拆分 LLM 报 401 / 网络错？**
`llm` 段用独立 API key。若你的 `ANTHROPIC_API_KEY` 是 Claude Code 网关专用 key，无法直接访问 api.anthropic.com —— 设 `llm.base_url` 指向你的网关，或换 `provider=openai` + DeepSeek/Ollama。拆分 LLM 失败时不会再猜测拆分，而是将完整目标交给一个 code agent。

**headless 下"审批请求"不弹窗？**
审批请求会进入 Tasker 的统一事件流；`approval.mode=ask_console` 时，在当前 REPL 终端输入 `:allow` 或 `:deny`。

**运行卡住不结束？**
执行器发完最终结果后，Tasker 根据 `result` / `turn/completed` 和 `completion_idle` 收尾；可 `:done` 手动收尾。
# taskdispatcher




## 拆分模式与耗时测试

默认 `dispatch.planning_mode=single`：一次生成任务图，本地校验失败时最多调用模型修正一次。网络请求失败直接沿用原有降级处理。需要三轮拆分、复核、定稿时设为 `react`。模板编排保持原有流程。本地校验检查结构与依赖，不保证需求无遗漏。

运行 `python3 scripts/test_planner_timing.py "你的任务" --repeat 3 --output timing.json` 测量当前模式；`--offline` 仅验证计时流程，不代表模型性能。

## 注册可调用的本地工具

在 `config.json` 的 `tools.entries` 中增加以下配置（未设置 `execution_mode` 的旧条目仍然只提供元数据）：

```json
{
  "tools": {
    "entries": [{
      "name": "text_length",
      "description": "统计文本的 Unicode 字符数",
      "execution_mode": "tasker_local",
      "handler": "tasker.registered_tools:text_length",
      "access": "read_only",
      "side_effect": "none",
      "idempotency": "safe",
      "approval": "never",
      "input_schema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": false
      }
    }]
  }
}
```

然后给 worker 一个明确任务，例如“调用 text_length 统计 `你好abc` 的字符数，报告结果”。预期结果为 `{"length": 5}`。

`handler` 是已安装或可导入的 Python 模块中的同步函数，签名为 `handler(arguments, invocation)`，返回可序列化结果。模块与函数在初始化时解析，缺失实现直接报错。自定义处理函数运行在 TaskDispatcher 进程中，必须是可信代码；它不继承 Claude/Codex 的子进程沙箱，处理函数自行限制文件路径、网络访问及执行时长。异步函数暂不支持。

两种执行器共用 `ToolRuntime` 校验、审批和调用日志：Claude 使用内嵌 MCP 服务（工具名 `mcp__taskdispatcher__text_length`），Codex 使用 App Server 的实验性 `dynamicTools` / `item/tool/call` 协议。Codex 需要支持包含 `type=function` 的动态工具协议；不支持时线程初始化报错，不会悄悄只提供工具描述。权限受工具定义、任务工作区权限及现有配置共同约束；需要审批时使用 `approval.mode`，拒绝或审批超时不会执行处理函数。

当前配置支持本地函数工具。远端 MCP 服务器注册、自动连接及任意命令工具不在本次实现范围。后端原生工具仍由后端执行，不能从此入口重复执行。模型是否选择调用工具取决于任务提示；协议测试验证工具发现、调用、错误回传和日志，不依赖在线模型。

验证：`python -m pytest tests/tools/test_registered_tools.py -q`。

检查配置：`tasker --config ~/.tasker/config.json verify-config`

查看任务计划(不使用模版)：
`tasker --config ~/.tasker/config.json plan "分析当前项目的代码结构" --json`

查看任务计划（使用模版）：
`tasker --config ~/.tasker/config.json plan "分析当前项目的代码结构" --json`

实际执行：
`tasker --config ~/.tasker/config.json repl --template ./template.json`