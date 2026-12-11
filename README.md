<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.svg" />
    <img alt="Agent Eval Harness" src="docs/assets/logo-light.svg" height="64" />
  </picture>

  <p><strong>面向工具调用型 Agent 的轨迹与结果质量评测框架</strong></p>

  <p>
    <img src="https://img.shields.io/badge/Python-3.11+-09090B?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
    <img src="https://img.shields.io/badge/FastAPI-0.115+-09090B?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
    <img src="https://img.shields.io/badge/SQLAlchemy-2.0_Async-09090B?style=flat-square" alt="SQLAlchemy 2.0 Async" />
    <img src="https://img.shields.io/badge/React-18-09090B?style=flat-square&logo=react&logoColor=white" alt="React 18" />
    <img src="https://img.shields.io/badge/TypeScript-5.9-09090B?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript 5.9" />
    <img src="https://img.shields.io/badge/Vite-7-09090B?style=flat-square&logo=vite&logoColor=white" alt="Vite 7" />
    <img src="https://img.shields.io/badge/PostgreSQL-16_%7C_SQLite-09090B?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL 16 | SQLite" />
    <img src="https://img.shields.io/badge/Docker-Compose-09090B?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" />
  </p>
</div>

---

用同一份 JSONL 黄金集同时检验 Agent 的**工具调用轨迹**与**最终回答质量**。一次运行产出用例级评分、逐步脱敏 Trace、版本对比与 CI 质量门禁结果；内置工单助手与确定性规则评估器，支持完全离线运行。

## 技术栈

| 层级 | 技术选型 | 用途说明 |
| --- | --- | --- |
| **后端服务与契约** | Python 3.11+ · FastAPI · Uvicorn · Pydantic v2 | 异步任务调度、REST API 与严格类型契约（`extra="forbid"`） |
| **评测与追踪核心** | asyncio · ContextVar · jsonschema (Draft 2020-12) · httpx | 并发运行器、超时熔断、公开轨迹采集与凭据/CoT 脱敏、规则与 LLM 裁判 |
| **持久化与并发控制** | SQLAlchemy 2.0 Async · aiosqlite · asyncpg · PostgreSQL 16 / SQLite | 事务化结果存储、摘要/详情分离、Worker 租约心跳与异常恢复 |
| **CI 质量门禁** | pytest 自定义插件 (`plugins/pytest_harness.py`) · GitHub Actions | 数据驱动黄金集用例、整组通过率阈值裁决与 JSON 报告导出 |
| **前端评测工作台** | React 18 · TypeScript 5.9 · Vite 7 · Tailwind CSS · ECharts 5 · Lucide | 中性浅/深双主题工作台、趋势图、水平维度条、Waterfall 瀑布流轨迹回放与 JSON 高亮 |
| **容器与部署** | Docker · Docker Compose · Nginx | 一键编排 PostgreSQL + FastAPI + 前端静态资源与 `/api` 反向代理 |

## 工作台亮点

- **中性浅/深双主题**：极简 Zinc 色板与 232px 左侧边栏布局，支持一键切换浅色/炭黑深色模式并持久化。
- **高效概览与版本对比**：KPI 指标栏、双主题趋势折线图、四维度水平进度条（对比页支持基线/候选双条与百分点 Delta）。
- **DevTools 级轨迹回放**：左侧瀑布流耗时比例条（支持键盘 `↑`/`↓` 步进与空格播放），右侧 Inspector 与最终输出支持 JSON 语法高亮与一键复制。
- **灵活新建评测抽屉与数据集浏览**：新增只读 **「数据集」** 页面用于浏览用例、轮次与预期配置，支持按分类、标签、画像筛选并一键带入新建抽屉；快捷键 `N` 呼出右侧抽屉，动态加载 `GET /api/targets` 注册目标与 `GET /api/datasets` 数据集，支持按分类 / 标签 / 画像 / 用例 ID 进行子集筛选（实时统计匹配用例数），未就绪目标或无效数据集展示配置提示并禁用提交，同时支持并发度、超时、重试与 LLM 裁判配置。

## 本地启动

需要 Python 3.11+，前端使用 Node.js 22.12+ 与 npm。在仓库根目录用 PowerShell 安装依赖、验证门禁并启动 API：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m pytest -q --min-pass-rate=0.85 --eval-report=artifacts/gate.json
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload
```

Linux 和 macOS 可将 `.\.venv\Scripts\python.exe` 换为 `.venv/bin/python`。默认 SQLite 存在 `data/harness.sqlite3`，API 文档位于 `http://127.0.0.1:8000/docs`。在另一个终端启动前端：

```sh
cd frontend
npm ci
npm run dev
```

本地复验 PostgreSQL 时，将 `HARNESS_TEST_POSTGRES_URL` 指向专用测试库后运行 pytest。若 Windows 受限工作区的 pytest 临时目录返回 `WinError 5`，可在同一 PowerShell 会话执行 `$env:TMPDIR = (New-Item -Force -ItemType Directory artifacts/tmp).FullName` 后重试。

打开 `http://127.0.0.1:5173`，点击侧边栏 **「新建评测」**（或按 `N`），先运行 `demo`，再以不同版本名运行 `demo-regression`。在 **「版本对比」** 选择两次运行，打开候选版本的失败用例：`vpn_ticket` 的两个版本都能创建 `INC-101`，但回归版本跳过了开单前的 `search_kb`，因此结果质量检查通过，工具轨迹检查失败。

## 黄金集与 CI 门禁

框架默认从多数据集目录 `HARNESS_DATASETS_DIR`（默认 `datasets/`）发现并加载评测集：目录内包含 `datasets.json` 清单文件以及多个 `.jsonl` 数据集（内置 `golden_cases.jsonl` 全量黄金集与 `smoke_cases.jsonl` 冒烟集），同时保留单文件环境变量 `HARNESS_DATASET` 的向后兼容。

每个 `.jsonl` 文件每行对应一条 `GoldenCase` 用例。`turns` 按顺序驱动同一个会话，`persona` 标注常规用户（`normal`）、模糊追问（`ambiguous`）或受限请求（`boundary`），可选的 `tags` 字符串列表用于按主题或回归维度分组筛选。模拟器只向被测 Agent 传入当前用户消息，`expected` 和 `rubric` 由评估器读取。以下是一条可独立加入自定义数据集的用例：

```json
{"id":"ask_for_id","title":"Ask for a ticket ID","category":"tool-arguments","persona":"ambiguous","tags":["smoke","clarification"],"turns":["What is the status of my ticket?"],"expected":{"answer_pattern":"(?i)ticket ID","tools":[]}}
```

| 配置 | 检查方式 |
| --- | --- |
| `expected.output_schema` | 按 JSON Schema Draft 2020-12 校验最终公开输出。 |
| `expected.answer_pattern` | 对字符串答案或对象的 `answer` 字段匹配正则，其余 JSON 使用排序后的紧凑表示。 |
| `expected.tools` | 依次匹配工具名、显式提供的完整参数及调用成功状态。空数组要求零次调用，省略该字段会跳过工具准确率检查。 |
| `expected.max_repeats` | 每一用户轮次中相同工具与参数允许出现的次数，默认 2 次。 |
| `expected.per_turn` | 用 `turn`（从 1 开始）为某轮单独指定 `tools`、`answer_pattern` 或 `output_schema`。例如第 1 轮追问 ID，第 2 轮收到 ID 后再查询。 |
| `tags` | 可选标签列表（`string[]`），用于工作台和 pytest `--eval-tag` 子集筛选。 |
| `rubric` | 将维度名映射到判分说明。开启模型裁判后，每个维度均须达到 0.8。 |

```sh
python -m pytest tests/test_golden.py --eval-agent=demo-regression --min-pass-rate=0.85 --eval-report=artifacts/regression.json
python -m pytest tests/test_golden.py --eval-datasets-dir=datasets --eval-dataset=smoke_cases --eval-concurrency=4 --eval-timeout=30 --eval-retries=1 --min-pass-rate=1.0
python -m pytest tests/test_golden.py --eval-dataset=datasets/smoke_cases.jsonl --eval-category=knowledge-base --eval-tag=smoke --eval-persona=normal --eval-case-id=smoke_vpn_reset
```

可通过 `--eval-datasets-dir` 指定数据集目录、`--eval-dataset=<id|path>` 选择清单 ID 或直接指定 JSONL 路径，并结合 `--eval-category`、`--eval-tag`、`--eval-persona`、`--eval-case-id`（均支持重复传入或逗号分隔多值）执行子集验证。

每个用例须通过全部适用断言。通过率分母包括失败、运行错误和超时用例。pytest 将未通过的黄金用例逐条标记为 `XFAIL`，插件按整组阈值裁决。第一条命令的预期结果为 `5/6`、退出码 `1`。显式门禁或报告要求执行完整数据集（或当前筛选子集），漏跑用例也会阻断；其他单元测试失败保留其失败退出码。GitHub Actions 运行 SQLite 和 PostgreSQL 集成测试、同一门禁以及前端构建，并上传 JSON 报告。仓库管理员可在分支保护中将 `evaluate` 和 `dashboard` 设为必需检查。

## API 与持久化

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/targets` | 返回内置与 `HARNESS_TARGETS_FILE` 注册的评测目标摘要（类型、模型与就绪状态，不泄露密钥或 URL）。 |
| `GET /api/datasets` | 列出已注册的数据集摘要（ID、标题、默认标记、校验状态、用例数及分类/标签/画像维度）。 |
| `GET /api/datasets/{id}` | 读取指定数据集的只读详情与用例预览列表。 |
| `POST /api/runs` | 提交配置（支持可选 `dataset` 与 `categories` / `tags` / `personas` / `case_ids` 子集筛选）并返回 HTTP 202 与运行 ID。 |
| `GET /api/runs?limit=50` | 按时间倒序返回摘要，支持 1–500 条。 |
| `GET /api/runs/history` | 返回当前页的 `items` 和匹配总数 `total`。用 `limit`、`offset` 翻页，`q` 搜索整个历史中的版本、Agent、数据集或 ID，`status=active` 包含排队和运行中的评测。 |
| `GET /api/runs/{id}` | 查看运行状态、参数、进度、指标与用例目录。 |
| `GET /api/runs/{id}/cases/{case_id}` | 读取该用例所有尝试的 Trace、最终输出和扣分理由。 |
| `GET /api/compare?baseline={id}&candidate={id}` | 比较两次已完成运行，差值为候选减基线。 |
| `GET /api/health` | 检查数据库连通性。 |

```powershell
$run = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/api/runs' -ContentType 'application/json' -Body '{"version":"candidate-42","agent":"demo-regression","concurrency":4,"min_pass_rate":0.85}'
Invoke-RestMethod "http://127.0.0.1:8000/api/runs/$($run.id)"
```

运行从 `queued` 进入 `running`，完成所有用例后标为 `completed`，`metrics.gate_passed` 保存质量门禁判决。每条用例的进度与 Trace 在同一事务提交，列表只读取摘要。进程中断后，其他工作进程会在租约过期并完成下一次巡检时，将残留任务标为 `failed`，已提交的 Trace 可继续查询。`HARNESS_MAX_ACTIVE_RUNS` 控制每进程同时运行的任务数，默认 4。

每次运行默认最多并发 4 个用例，每次尝试限时 30 秒。Agent 的连接异常、超时或适配器声明的暂时错误可重试，默认最多重试 1 次。连续 3 个用例耗尽尝试并超时后，本批次触发熔断，尚未启动的用例记为超时（尝试次数为 0）。API 的 `timeout_breaker_threshold` 或 pytest 的 `--eval-timeout-trip` 可调整阈值，`0` 表示关闭。

## 指标口径

平均耗时与 P95 使用实际执行过的用例，计入其重试和评估时间，P95 使用最近秩。熔断跳过的用例计入通过率分母，全部用例都跳过时延迟指标为 `null`。工具准确率是声明工具断言的用例中，工具序列与参数全部匹配的比例。两个维度的通过率按用例汇总，各维度须通过其全部适用断言。每次运行记录数据集字节的 SHA-256，便于识别不同版本的样本。

Token 用量累计被测 Agent 在所有尝试中报告的输入与输出，Demo 的估算值在 Trace 标为 `estimated`。同时设置 `HARNESS_INPUT_USD_PER_MILLION` 和 `HARNESS_OUTPUT_USD_PER_MILLION` 后，将按各自单价计算估算美元成本；未设置价格时返回 `null`。裁判服务的账单单独核算。

## 接入业务 Agent 与模型裁判

推荐通过配置文件一次注册多个被测目标（可参考仓库根目录的 [targets.example.json](targets.example.json)），并通过环境变量 `HARNESS_TARGETS_FILE` 指向该 JSON 文件；API 会在 `GET /api/targets` 和 `POST /api/runs` 时按需热加载，修改配置后无需重启服务即可生效（若显式设置的配置文件缺失或格式错误，API 返回 HTTP `503`；目标不存在或缺少环境变量则返回 HTTP `422`）。工作台的新建评测抽屉会自动展示所有已注册目标及就绪状态，未配置环境变量的目标会显示提示并禁用提交。

```powershell
Copy-Item targets.example.json targets.json
$env:HARNESS_TARGETS_FILE = 'targets.json'
python -m pytest tests/test_golden.py --eval-targets=targets.json --eval-agent=local-python --eval-version=local-v1 --min-pass-rate=0.85
```

`targets.json` 支持三种适配器类型（内置保留 ID `demo` 与 `demo-regression` 不可被覆盖）：

1. **`python`（进程内工厂）**：指定 `factory`（`module.path:callable`）与可选的 `kwargs`。工厂每次调用返回一个新会话对象，实现 `async respond(self, message: str)` 并返回可序列化的 JSON 值；同一用例的多轮消息共用会话，重试会创建新会话。`@trace_tool(actor="ticket-desk")` 可包装同步或异步工具；已有 SDK 回调可以调用 `record_tool`、`record_decision` 和 `record_usage`。Trace 展示适配器显式提供的公开决策摘要、工具入出参和参与者。
2. **`http`（远程 HTTP 协议）**：向配置的 `url` 发送 `POST` JSON 请求，请求体为 `{"evaluation_id": "...", "session_id": "...", "turn": 1, "message": "..."}`（当 `evaluation_id` 存在时附带请求头 `X-Idempotency-Key: <evaluation_id>:<turn>`），响应返回 JSON `{"output": ..., "decisions": [...], "tool_calls": [...], "usage": {"input_tokens": ..., "output_tokens": ..., "source": ...}}`。`headers` 中可使用 `"env:VAR"` 引用环境变量，解析后的密钥与内网地址不会进入 Trace 或 `/api/targets` 摘要。
3. **`openai_chat`（OpenAI 兼容模型）**：配置 `base_url`、`model`、`api_key_env`、`system_prompt`、`temperature`、`max_tokens`、`max_tool_rounds` 与 `response_format`（`text` 或 `json_object`），请求 `<base_url>/chat/completions`。将 `toolset` 设为 `"support_demo"` 可直接挂载内置工单工具集评测开放模型，也可填入 `module:factory` 返回自定义 `ToolSpec` 列表；模型推理内容与 API Key 会自动脱敏，不进入 Trace。

HTTP 目标在同一用例的多轮对话和重试中复用 `session_id`。远端服务应按逐轮幂等键缓存已完成的操作，使重放能恢复原对话进度。

OpenAI 适配器在调用工具前按声明的 JSON Schema 校验参数。模型的公开拒答作为回答评分，截断和内容过滤的结束原因记入轨迹。同步工具在工作线程运行，已开始的同步操作可能在用例超时后继续执行，带写入的工具应使用幂等键。

Python 适配器把同步工具交给普通线程池或把回调注册给 SDK 时，请在当前 `respond` 里用 `bind_trace_context` 绑定它所属的尝试和轮次。直接使用 `asyncio.to_thread` 时，上下文会自动传递。

```python
import asyncio

from backend.app.core.tracer import bind_trace_context

# 在异步 respond 方法内，将同步 lookup 提交给默认线程池。
result = await asyncio.get_running_loop().run_in_executor(None, bind_trace_context(lookup), message)
```

框架同时保留单一环境变量 `HARNESS_AGENT_FACTORY` 的向后兼容方式（若未在 `targets.json` 中显式覆盖 `custom`，该入口继续可用）：

```powershell
$env:HARNESS_AGENT_FACTORY = 'backend.app.demo_agent:DemoAgent'
python -m pytest tests/test_golden.py --eval-agent=custom --eval-version=my-adapter --min-pass-rate=0.85
```

把示例工厂换成业务模块即可。API 使用相同环境变量，并接受 `{"agent":"custom","version":"my-adapter"}`。业务写操作可用 `backend.app.core.tracer.current_evaluation_id()`、轮次和操作名组成幂等键，交给工具服务去重。只读评测和使用隔离测试数据的写操作适合自动重放。

模型裁判按需开启。设置 `JUDGE_BASE_URL`（含 API 前缀，通常为 `/v1`）、`JUDGE_MODEL`，并按供应商要求设置 `JUDGE_API_KEY`。使用 `--eval-judge=llm` 或在 API 配置中传入 `"judge":"llm"`。裁判向兼容的 `/chat/completions` 接口发送公开证据与评分标准，要求逐维返回分数和简短理由。请求失败、维度缺失或响应无效均会产生未通过的评分。

## 容器与部署

```sh
docker compose up --build
```

看板位于 `http://127.0.0.1:8080`。Compose 默认启动 PostgreSQL 16 并使用 `pgdata` 卷。数据库连接可通过 `DATABASE_URL` 配置，例如 `postgresql+asyncpg://user:password@host/dbname`。示例端口绑定回环地址，Compose 凭据用于本机开发；接入团队环境时，通过认证代理限制任务触发和 Trace 读取，并配置数据库凭据、备份及留存期限。

Compose 会将 `HARNESS_AGENT_FACTORY`、`HARNESS_TARGETS_FILE`、`HARNESS_DATASETS_DIR`、`HARNESS_DATASET` 和 `HARNESS_MAX_ACTIVE_RUNS` 传给 API。对于镜像外的业务模块、`targets.json` 和数据集目录/文件，可在 Compose 覆盖文件的 `api.volumes` 中将其只读挂载到 `/app`，工厂名、目标配置和数据集路径按容器内的位置填写。
