# 多形态被测目标注册表与通用适配器设计（第一期）

**日期：** 2026-12-08  
**状态：** 待评审  
**所属路线图：** 真实业务与大模型日常评测能力演进 · 第一期（后续规划：第二期多数据集管理与筛选；第三期弹性工具断言、`pass@k`/`pass^k` 与可配置裁判）

---

## 1. 背景与目标（Intent & Why）

当前框架已完成离线评测引擎、CI 质量门禁与现代化前端工作台，但只能通过单个环境变量 `HARNESS_AGENT_FACTORY` 挂载一个本地 Python 进程内工厂，`RunOptions.agent` 也被写死为 `demo | demo-regression | custom`。

现阶段希望将 `agent-eval-harness` 用于日常评测真实业务 Agent 与大模型，且被测对象的技术形态尚未锁定（可能是本地 Python/SDK Agent、独立部署的 HTTP 微服务/工作流，或直接对接 OpenAI 兼容大模型 API 对比模型与 Prompt）。因此第一期需要建立一套**不绑死单一框架、CI 与工作台共享、严守凭据安全边界**的多形态目标注册与适配层，为后续多数据集与评测增强提供真实样本入口。

### 目标（Goals）
1. 支持通过一份受运维/仓库托管的配置文件同时注册多个被测目标，在 API、前端工作台和 `pytest` CI 门禁中按目标 ID 统一选择。
2. 一次性内置 3 类覆盖主流真实场景的通用适配器：`python`、`http`、`openai_chat`，均复用现有 `AgentSession` 协议、`AttemptTrace` 脱敏采集、重试与超时熔断机制。
3. 提供开箱即用的 `openai_chat` + 内置工单工具集（`support_demo`）及 `targets.example.json` 预设样例，用户仅需复制样例并填入模型地址、模型名与密钥环境变量，即可直接拿现有 `datasets/golden_cases.jsonl` 评测真实大模型。
4. 100% 向后兼容现有 `demo`、`demo-regression` 与 `HARNESS_AGENT_FACTORY` 驱动的 `custom`，零数据库表结构迁移，零新增第三方 Python/npm 依赖。

### 非目标（Non-Goals）
- **不在本期实现**：网页 UI 动态增删改目标或将目标配置/密钥写入数据库（属方案 B）。
- **不在本期实现**：多数据集管理与按分类/标签筛选运行（属第二期）。
- **不在本期实现**：非严格工具匹配、`pass@k`/`pass^k` 多次采样统计、裁判 Prompt/阈值动态配置（属第三期）。
- **不在本期实现**：特定商业平台（Dify、Coze、LangGraph Server 等）的专用私有协议适配器——这些服务均可通过 `http` 或 `python` 适配器接入。
- **不在本期实现**：本地 CLI 子进程适配器（可在确认有明确需求后作为新目标类型按同一注册表扩展）。

### 反目标（Anti-Goals）
- **绝不破坏现有安全边界**：HTTP 请求体（`POST /api/runs`）和数据库不得接收任意 Python 模块路径、任意外部 URL（防 SSRF）或明文 API Key。
- **绝不泄露密钥或私密推理**：`GET /api/targets`、评测报错信息、Trace 步骤及导出报告不得包含环境变量解析后的真实密钥值、完整请求头或未脱敏的推理过程（`<think>`/`reasoning_content`）。
- **绝不让配置改动强依赖重启**：修改目标配置文件后，无需重启 FastAPI 进程即可在下次查询或提交运行时生效。

---

## 2. 备选方案与选型（Approaches）

在规划阶段对比了三种方案，最终选定**方案 A**：

| 方案 | 做法摘要 | 主要权衡 |
| --- | --- | --- |
| **方案 A：配置文件注册表 + 3 类内置通用适配器（已选定）** | 由 `HARNESS_TARGETS_FILE`（JSON）托管多个目标，内置 `python` / `http` / `openai_chat` 三种适配器；`GET /api/targets` 返回脱敏元数据，API/UI/pytest 统一按目标 ID 调用。 | CI 与工作台天然共用同一份版本化配置，守住安全边界且覆盖常见形态；缺点是修改目标需改配置文件而非网页表单。 |
| 方案 B：工作台 UI 可视化配置（落库管理） | 数据库新增 `targets` 表及 CRUD API，前端提供目标管理页。 | 网页调试方便，但引入表迁移、密钥/SSRF 防护与整套 UI，体量过大且 CI 与看板配置容易割裂。 |
| 方案 C：极简桥接（仅 `python` + `http`） | 不内置 `openai_chat`，大模型直连需用户自写 Python 胶水代码。 | 核心最轻，但用户在未定死形态前无法直接配模型 Key 跑黄金集，上手成本高。 |

---

## 3. 核心架构与详细设计

> 说明：用户已明确选定**方案 A** 与“支持多种真实形态”的大方向；下列具体契约、字段命名、默认值与协议细节属于**架构默认约定**，审阅时可按需调整。

### 3.1 目标注册表配置（`targets.json`）

- **配置格式（默认约定）**：采用标准 JSON（无须引入 PyYAML 等新依赖），仓库根目录提供示例模板 `targets.example.json`（不自动生效，避免污染默认离线行为）。
- **配置路径发现（默认约定）**：
  - API 服务：通过环境变量 `HARNESS_TARGETS_FILE` 指定（同时在 `docker-compose.yml` 中透传）；`create_app()` 支持可选 `targets_path` 参数便于测试注入。
  - `pytest` 插件：新增 `--eval-targets` 选项，未传时回退读取 `HARNESS_TARGETS_FILE`。
  - 未配置路径时，仅暴露内置目标（`demo`、`demo-regression`，以及按 `HARNESS_AGENT_FACTORY` 存在的 `custom`）。
  - 若显式配置了路径但文件不存在或校验失败：`GET /api/targets` 和 `POST /api/runs`（解析目标时）返回清晰的错误（`503` 配置不可用），不静默吞错。
- **按需读取（默认约定）**：与现有 `read_dataset()` 一致，每次 `GET /api/targets` 或 `POST /api/runs` 实时读取并校验配置文件（通过 `asyncio.to_thread`），编辑配置即时生效、无需重启服务。
- **保留目标 ID 与兼容性**：
  - `demo`、`demo-regression` 为内置保留 ID，配置文件中禁止覆盖（校验报错）。
  - `custom` 保持兼容：若配置文件未定义 `custom`，则继续回退使用 `HARNESS_AGENT_FACTORY` 环境变量；若配置文件中显式定义了 `custom`，允许覆盖（便于渐进迁移）。
  - 目标 ID 校验规则：`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`。

#### 配置文件结构（Pydantic v2 严格模型，`extra="forbid"`）

```json
{
  "version": 1,
  "targets": {
    "support-gpt4o": {
      "type": "openai_chat",
      "title": "GPT-4o Mini Support",
      "description": "使用内置工单工具集的 OpenAI 兼容模型",
      "base_url": "https://api.openai.com/v1",
      "model": "gpt-4o-mini",
      "api_key_env": "OPENAI_API_KEY",
      "system_prompt": "You are a support desk assistant...",
      "temperature": 0,
      "max_tokens": 1024,
      "max_tool_rounds": 6,
      "response_format": "json_object",
      "toolset": "support_demo"
    },
    "order-bot-staging": {
      "type": "http",
      "title": "Staging Order Agent",
      "description": "预发环境业务 Agent HTTP 服务",
      "url": "https://staging-agent.internal/eval/turn",
      "headers": {
        "Authorization": "env:STAGING_AGENT_AUTH",
        "X-Eval-Source": "agent-eval-harness"
      },
      "timeout_s": 25
    },
    "my-langgraph-v2": {
      "type": "python",
      "title": "Local LangGraph Agent",
      "description": "本地进程内 Python 工厂",
      "factory": "my_agents.support:build_agent",
      "kwargs": {
        "prompt_variant": "v2"
      }
    }
  }
}
```

### 3.2 三类内置适配器规格

所有适配器均通过 `TargetRegistry.build_factory(target_id)` 返回无参 `AgentFactory = Callable[[], AgentSession]`，每次用例执行与每次重试都会创建全新会话实例，与现有 `Runner` 和 `UserSimulator` 无缝对接。

#### 1) `python` 适配器
- **配置字段**：
  - `type`: `"python"`
  - `title` (可选), `description` (可选)
  - `factory`: `module.path:callable_name`（复用现有合法标识符校验规则，拒绝非标识符路径）
  - `kwargs`: `dict[str, JsonValue]`（默认 `{}`）
- **行为**：每次创建会话时调用 `factory(**kwargs)`，返回的实例需满足 `AgentSession`（`async respond(message: str) -> JsonValue`）。保留旧函数 `configured_factory()` 向后兼容。

#### 2) `http` 适配器
- **配置字段**：
  - `type`: `"http"`
  - `title` (可选), `description` (可选)
  - `url`: `http://` 或 `https://` URL（禁止包含 userinfo，复用 `LLMJudge` 的 URL 合法性检查）
  - `headers`: `dict[str, str]`（默认 `{}`）。支持两种值：
    - 字面值（非敏感标识，如 `"X-App": "eval"`）
    - 环境变量引用：`"env:VAR_NAME"`（解析时从 `os.getenv(VAR_NAME)` 读取；缺失时在提交前或会话启动时明确报错，不发送空凭据）
    - **安全约定**：任何指向敏感 Header（如 `Authorization`、`X-Api-Key`、`Cookie` 等）或以 `env:` 解析出的实际密钥值，都会被收集到 `sensitive_literals` 列表中，在写入 Trace 前做明文脱敏。
  - `timeout_s`: `float | None`（默认继承单次请求的剩余超时，与 `Runner` 外层 `asyncio.timeout_at` 协同）
- **会话与请求协议（默认约定）**：
  - 每个 `HttpAgentSession` 初始化时生成唯一 `session_id = str(uuid4())`，并在实例内维护递增的 `turn` 计数（从 1 开始）。
  - 每轮调用向 `url` 发送 `POST application/json`：
    ```json
    {
      "evaluation_id": "<current_evaluation_id() or null>",
      "session_id": "<session_id>",
      "turn": 1,
      "message": "<当前用户消息>"
    }
    ```
  - 请求附带幂等键头 `X-Idempotency-Key: <evaluation_id>:<turn>`（当 `evaluation_id` 存在时），便于业务侧去重。
- **响应协议与 Trace 写入（默认约定）**：
  - 响应体上限 `512 KiB`（防异常大包撑爆内存），必须是有效 JSON 对象（允许以下字段，未识别字段忽略以兼容业务服务附加元数据）：
    ```json
    {
      "output": { "action": "lookup", "answer": "Ticket INC-100 is open.", "ticket_id": "INC-100" },
      "decisions": [
        { "summary": "Look up ticket INC-100.", "actor": "support" }
      ],
      "tool_calls": [
        {
          "name": "get_ticket",
          "arguments": { "ticket_id": "INC-100" },
          "result": { "ticket_id": "INC-100", "status": "open" },
          "error": null,
          "actor": "ticket-desk",
          "duration_ms": 12.4
        }
      ],
      "usage": {
        "input_tokens": 120,
        "output_tokens": 45,
        "source": "reported"
      }
    }
    ```
    - `output`（必填）：任意有限 `JsonValue`（字符串或 JSON 对象均可）。
    - `decisions`（可选）：支持字符串或 `{summary, actor?}`，逐条调用 `record_decision`。
    - `tool_calls`（可选）：逐条调用 `record_tool`，与现有 `RuleEvaluator` 的工具轨迹校验直接打通。
    - `usage`（可选）：调用 `record_usage`（默认 `source="reported"`）。
  - 写入前对响应内提取的文本/值执行 `public_value(..., sensitive_literal=...)` 脱敏。
- **错误与重试语义（与现有 `Runner` 对齐，无需修改 `runner.py`）**：
  - `httpx.TimeoutException` 及 HTTP `408` / `504` 抛出 `TimeoutError`（使 `Runner` 记为 `status="timeout"`、执行重试并计入连续超时熔断计数）。
  - 非超时传输异常（如 `httpx.ConnectError`、`httpx.RemoteProtocolError`）及 HTTP `429` / `500` / `502` / `503` 抛出 `TransientAgentError`（触发 `Runner` 重试，最终耗尽记为 `status="error"`，不误触超时熔断）。
  - 其他 4xx（如 `400`/`401`/`403`/`404`）或非法响应体抛出不可重试错误（不暴露原始响应体中的凭据）。

#### 3) `openai_chat` 适配器
- **配置字段**：
  - `type`: `"openai_chat"`
  - `title` (可选), `description` (可选)
  - `base_url`: OpenAI 兼容 API 前缀（如 `https://api.openai.com/v1`、`http://127.0.0.1:11434/v1`，禁止 userinfo）
  - `model`: 模型名（如 `gpt-4o-mini`、`deepseek-chat`、`qwen2.5`）
  - `api_key_env`: `str | None`（可选，例如 `"OPENAI_API_KEY"`；本地 Ollama/vLLM 可省略；若填写但环境变量为空则报错）
  - `system_prompt`: `str`（默认 `""`；运行时严格按配置值透传，不隐式注入隐藏提示词。配套 `support_demo` 跑 `datasets/golden_cases.jsonl` 的完整提示词模板放在 `targets.example.json` 中供直接复制和修改）
  - `temperature`: `float`（默认 `0.0`，范围 `0..2`）
  - `max_tokens`: `int`（默认 `1024`，范围 `1..32768`）
  - `max_tool_rounds`: `int`（默认 `6`，范围 `0..20`；设为 `0` 时不向模型下发 `tools`，单轮直接生成回复）
  - `response_format`: `Literal["text", "json_object"]`（默认 `"text"`；设为 `"json_object"` 时在每次 `/chat/completions` 请求中均传入 `response_format={"type": "json_object"}`——保证首轮不调工具的用例也能输出合法 JSON——并在最终回复阶段将文本解析为 JSON 对象返回给评估器）
  - `toolset`: `str | None`（默认 `None`）：
    - `None`：纯对话模式，不传 `tools`。
    - `"support_demo"`：内置工单工具集，封装现有 `SupportTools`（`search_kb`、`get_ticket`、`create_ticket`）及其 OpenAI Function Calling JSON Schema，按会话隔离实例，开箱即可跑 `datasets/golden_cases.jsonl`。
    - `"module.path:factory"`：自定义工具集工厂，每次会话无参调用，返回一组标准工具声明 `ToolSpec(name, description, parameters, handler, actor="agent")`（支持同步或异步 `handler`）。
- **多轮与工具调用循环行为**：
  - 会话内维护标准 OpenAI `messages` 列表（若 `system_prompt` 非空，初始化放入 `{"role": "system", "content": system_prompt}`）。
  - 每轮 `respond(message)` 追加 `{"role": "user", "content": message}`，按以下确定性循环调用 `{base_url}/chat/completions`：
    - 最多执行 `max_tool_rounds` 轮携带 `tools` 的请求；每次请求收到 `usage.prompt_tokens` / `usage.completion_tokens` 时调用 `record_usage(..., source="reported")`。
    - 若模型返回 `tool_calls`：
      - 逐个解析 `function.name` 与 `function.arguments`（JSON 解析失败或工具不存在时，记录带 `error` 的 `record_tool`，并将错误消息作为 `role: "tool"` 回传给模型，让其有机会自我纠正，同时如实留痕供评估器扣分）。
      - 调用对应工具处理器（通过 `record_tool` 或 `@trace_tool` 记录真实入参、出参、耗时与错误），将序列化后的结果作为 `role: "tool"` 追加进 `messages` 并继续下一轮请求。
    - 若执行完 `max_tool_rounds` 轮工具调用后仍未产生最终回答，则发起**最后 1 次不携带 `tools` 参数**的 `/chat/completions` 收尾请求，迫使模型基于已有工具结果给出最终回复（兼容不支持 `tool_choice="none"` 的各类服务）。若收尾请求正常返回文本，则照常进入 `RuleEvaluator`（保留完整的工具与循环评分）；若收尾请求既无文本内容仍返回异常结构，则抛出 `RuntimeError` 由 `Runner` 记为 `status="error"`。
    - 若模型返回文本 `content` 且无 `tool_calls`：
      - 若配置 `response_format == "json_object"`，尝试解析为 JSON（自动剥离模型偶尔包裹的 ````json ... ```` 围栏）；解析失败则保留脱敏后的原始字符串（让 `RuleEvaluator` 的 schema 断言明确判失败而不是崩溃）。
      - 返回最终结果，由 `UserSimulator` 经 `record_response` 自动脱敏并记录。
  - **错误与重试**：与 `http` 适配器一致——`httpx.TimeoutException` 和 HTTP `408`/`504` 抛出 `TimeoutError`（触发超时重试与熔断）；非超时传输异常与 HTTP `429`/`500`/`502`/`503` 抛出 `TransientAgentError`；同样支持注入 `httpx.AsyncBaseTransport` 以便离线单元测试完整覆盖所有分支。

### 3.3 契约、API、CLI 与前端联动

1. **共享契约（[trace.py](file:///E:/agent-eval-harness/backend/app/models/trace.py)）**：
   - `RunOptions.agent` 从 `Literal["demo", "demo-regression", "custom"]` 放宽为目标 ID 字符串（`default="demo"`, `pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"`）。
   - 新增 `TargetSummary(Contract)`：
     - `id: str`
     - `kind: Literal["builtin", "python", "http", "openai_chat"]`
     - `title: str`
     - `description: str = ""`
     - `model: str | None = None`（仅 `openai_chat` 填充模型名，便于前端展示）
     - `configured: bool = True`（如内置 `custom` 未设置 `HARNESS_AGENT_FACTORY` 或 `api_key_env` 未就绪时标为 `False` 并给出脱敏提示，避免前端盲目提交报错）
     - `status_hint: str = ""`（脱敏后的状态说明，例如 `"Missing env: OPENAI_API_KEY"`，绝不输出实际值）
2. **HTTP API（[main.py](file:///E:/agent-eval-harness/backend/app/main.py)）**：
   - 新增 `GET /api/targets -> list[TargetSummary]`：返回内置目标与注册表目标的脱敏清单。
   - `POST /api/runs`：通过 `TargetRegistry.resolve(options.agent)` 解析工厂；未知目标 ID 或缺少必备环境变量时返回 `HTTP 422` 与清晰提示。
   - 保持 `GET /api/runs`、`GET /api/runs/{id}`、`GET /api/runs/{id}/cases/{case_id}`、`GET /api/compare`、`GET /api/health` 100% 向后兼容。
3. **pytest 插件（[pytest_harness.py](file:///E:/agent-eval-harness/plugins/pytest_harness.py)）**：
   - `--eval-agent` 移除硬编码 `choices`，接受任意已注册目标 ID（默认仍为 `"demo"`）。
   - 新增 `--eval-targets`（默认读取 `HARNESS_TARGETS_FILE`）。
   - 在 `_harness_batch`（及提前配置校验阶段）通过 `TargetRegistry.resolve(...)` 解析目标，未知目标或配置缺失以 `pytest.UsageError` 清晰退出。
4. **前端工作台（[api.ts](file:///E:/agent-eval-harness/frontend/src/api.ts)、[ui.tsx](file:///E:/agent-eval-harness/frontend/src/ui.tsx)）**：
   - `api.ts` 将 `Agent` 放宽为 `string`，新增 `TargetSummary` 接口。
   - `NewRunDrawer` 打开时调用 `GET /api/targets` 动态渲染可选目标列表（显示名称、类型徽标如 `HTTP` / `OpenAI` / `Python` / `内置`、可选模型名与 `description`；若 `configured === false` 则展示状态提示并禁用提交或给出明确提示），同时保留加载中与异常回退体验。
   - 切换目标时自动更新默认版本名（如 `<target_id>-v1`，仅在用户未手动改写版本名时触发）。
5. **配置示例与文档**：
   - 新增 [targets.example.json](file:///E:/agent-eval-harness/targets.example.json)（覆盖 `openai_chat` + `support_demo`、`http`、`python` 三类可直接抄改的样例）。
   - 更新 `docker-compose.yml` 透传 `HARNESS_TARGETS_FILE`，更新 `README.md` 补充多目标接入与 HTTP 协议说明。

---

## 4. 关键约束与测试策略

- **零新增外部依赖**：后端复用 `httpx` + `pydantic` + 标准库 `json`/`importlib`；前端复用现有 React + Lucide + CSS 变量。
- **完全离线可测**：所有新增单元测试（`python`、`http`、`openai_chat`、注册表校验、API `GET /api/targets`、pytest `--eval-targets`）使用 `httpx.MockTransport` 与临时配置文件运行，不依赖真实外网模型调用。
- **安全测试必测项**：
  - `GET /api/targets` 响应不得包含任何 `api_key`、`Authorization` 解析值、`url` 或 `factory` 内部实现路径。
  - `http` / `openai_chat` 异常或响应体中包含密钥原文时，Trace 和错误信息中均被脱敏为 `[redacted]`。
  - 配置文件包含非法 URL（含 userinfo / 非 http(s)）、覆盖保留 ID（`demo` / `demo-regression`）、非法模块路径时拒绝加载。

---

## 5. 留给实现阶段决定的细节（Left to the Builder）

- 适配器代码在 `backend/app/core/` 下的文件拆分方式（例如拆分为 `backend/app/core/adapters/` 子包还是独立模块 `targets.py`、`http_adapter.py`、`openai_adapter.py`，只需保持 `from backend.app.core.adapters import configured_factory` 向后兼容）。
- `targets.example.json` 中 `support-gpt4o` 样例提示词的具体措辞与排版。
- `NewRunDrawer` 在目标数量较多（如 > 5 个）时的滚动容器高度与分组/筛选展示细节，需与现有 Zinc 浅/深双主题设计规范保持一致。
