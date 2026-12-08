# 多数据集管理与按子集运行设计（第二期）

**日期：** 2026-12-08  
**状态：** 待评审  
**所属路线图：** 真实业务与大模型日常评测能力演进 · 第二期（第一期多形态目标注册表与通用适配器已合入 `main`；第三期为面向真实大模型的弹性断言、`pass@k`/`pass^k` 与可配置裁判）

---

## 1. 背景与目标（Intent & Why）

第一期已打通多形态被测目标（`python`、`http`、`openai_chat`），但目前服务端与工作台仍绑定在单一 JSONL 数据集（`HARNESS_DATASET`，默认 [golden_cases.jsonl](file:///E:/agent-eval-harness/datasets/golden_cases.jsonl)）：
- 无法在日常评测中按场景切换不同评测集（如完整黄金集、快速冒烟集、安全边界专项集或各业务线独立数据集）；
- 无法在不改 JSONL 文件的情况下按分类、标签、用户画像或指定用例 ID 做快速子集复测；
- 工作台里缺少只读的数据集与用例浏览视图，用户发起评测前看不到数据集结构与断言覆盖。

第二期延续第一期**Git/目录托管、CI 与工作台同源、零数据库迁移、严格运维信任边界**的架构原则，建立多数据集目录发现、子集筛选运行、API/CLI 联动及工作台只读「数据集」浏览页。

### 目标（Goals）
1. 支持由服务端扫描受控数据集目录（`HARNESS_DATASETS_DIR`，默认 `datasets/` 下的 `*.jsonl`，可选 `datasets.json` 清单补充标题/描述/默认集），每次请求热读取，改完 JSONL 即刻生效；同时 100% 向后兼容现有 `HARNESS_DATASET` 单文件配置。
2. 为 `GoldenCase` 增加可选 `tags`，为 `RunOptions` 增加可选 `dataset` 与子集筛选条件（`categories`、`tags`、`personas`、`case_ids`），并对全量与子集运行产出确定性指纹，避免版本对比误配不同子集。
3. 提供 `GET /api/datasets` 与 `GET /api/datasets/{dataset_id}`（脱敏、不暴露绝对路径），打通 `POST /api/runs`、`pytest` CLI（`--eval-datasets-dir`、`--eval-dataset=<id|path>`、`--eval-category`/`--eval-tag`/`--eval-persona`/`--eval-case-id`）与前端工作台。
4. 在前端工作台侧边栏新增只读 **「数据集」** 页（浏览数据集与用例断言，支持一键带筛选条件唤起新建评测），并在 `NewRunDrawer` 中支持选择数据集与实时子集筛选预览。
5. 保持 `datasets/golden_cases.jsonl` 字节完全不变，新增开箱可用的示例多数据集（`datasets/smoke_cases.jsonl` 与 `datasets/datasets.json`），零数据库表迁移，零新增第三方 Python/npm 依赖。

### 非目标（Non-Goals）
- **不在本期实现**：网页在线上传 JSONL、在线增删改用例或将数据集/用例写入数据库表（属方案 C）。
- **不在本期实现**：弹性工具参数匹配、无序/黑名单工具断言、`pass@k`/`pass^k` 多次采样统计或裁判 Prompt 自定义（属第三期）。
- **不在本期实现**：递归子目录扫描或多级文件夹嵌套命名空间（首期仅扫描受控目录顶层 `*.jsonl`，保持 ID 扁平安全）。

### 反目标（Anti-Goals）
- **绝不允许路径穿越**：HTTP API（`GET /api/datasets/{id}`、`POST /api/runs`）严禁接收文件路径、相对路径或 `..`，只允许按 `DATASET_ID_PATTERN` 校验后的受控目录 ID 查询，且拒绝指向目录外部的符号链接。
- **绝不静默跳过空子集或漏跑**：子集筛选结果为空或包含不存在的 `case_id` 时，API 返回 `422`、`pytest` 返回 `UsageError`（退出码 `4`），绝不以 `0/0` 假通过。
- **绝不泄露服务端绝对路径**：`GET /api/datasets` 报错摘要与 `GET /api/datasets/{id}` 校验错误仅返回文件名与行号/字段错误，不暴露宿主机绝对目录路径。
- **绝不破坏旧数据与旧对比逻辑**：历史 SQLite/PostgreSQL 中不含 `dataset` 或筛选字段的 `RunRow.options` 必须无感反序列化；无子集筛选时 `dataset_sha256` 保持原始 JSONL 字节 SHA-256 完全不变。

---

## 2. 备选方案与选型（Approaches）

| 方案 | 做法摘要 | 主要权衡 |
| --- | --- | --- |
| **方案 A：Git/目录托管数据集目录 + 侧边栏只读「数据集」页 + 按子集运行（已选定）** | `HARNESS_DATASETS_DIR` 扫描顶层 `*.jsonl`（+ 可选 `datasets.json`），API/pytest/工作台共享同一数据源；侧边栏新增只读「数据集」页与抽屉子集筛选。 | CI 与工作台严格同源、Git 可 Diff/Review、零 DB 迁移，且具备看用例 → 选子集冒烟 → 跑全量门禁的完整体验；缺点是改用例需在本地编辑器/Git 中修改 JSONL。 |
| 方案 B：只做目录注册与抽屉选择 | 后端与 pytest 与方案 A 相同，前端仅在 `NewRunDrawer` 里加选择与筛选，不新增「数据集」浏览页。 | 前端改动更小，但日常跑评测前看不到用例内容、标签和断言，定位复测用例不直观。 |
| 方案 C：数据库托管 + 网页在线上传/CRUD | 数据库新增数据集与用例表，前端支持上传与在线编辑。 | 非研发也可在网页改用例，但需引入 DB 迁移且容易造成 CI 与看板数据集漂移，体量翻倍。 |

---

## 3. 核心架构与详细设计

> 说明：用户已明确选定**方案 A**；下列具体清单 Schema、筛选组合逻辑、指纹规则、API 字段与 UI 交互属于**架构默认约定**，审阅时可按需调整。

### 3.1 数据集目录发现与清单（`backend/app/core/dataset.py`）

保留现有 `DEFAULT_DATASET` 与 `read_dataset(path)` 签名和行为完全不变，在此基础上扩展受控目录目录服务 `DatasetCatalog` 与 `load_dataset_catalog(...)`：

- **ID 规则**：`DATASET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z"`（与 `TARGET_ID_PATTERN` 对齐，且用于 Pydantic 字段时采用 `r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"` 配合 `.fullmatch` 防止末尾换行）。
- **默认目录发现顺序（兼容本地开发、Docker `/app/datasets` 与非 editable wheel 安装）**：
  1. 仓库根目录 `Path(__file__).resolve().parents[3] / "datasets"`（存在且含 `golden_cases.jsonl` 时）
  2. 当前工作目录 `Path.cwd() / "datasets"`（存在且含 `golden_cases.jsonl` 时，覆盖 Docker 容器内 `/app/datasets` 及挂载卷）
  3. Wheel 数据目录 `Path(sysconfig.get_path("data")) / "share" / "agent-eval-harness"`（`pyproject.toml` `data-files` 同步打包 `datasets/golden_cases.jsonl`、`datasets/smoke_cases.jsonl`、`datasets/datasets.json`）
- **路径与模式优先级（默认约定）**：
  - `create_app(*, database_url=None, dataset_path=None, datasets_dir=None, targets_path=None)`：
  1. **显式目录模式**：若传入 `datasets_dir` 参数或设置环境变量 `HARNESS_DATASETS_DIR`（非空）：
     - 校验该路径存在且为目录，否则抛出 `DatasetConfigError`（API 返回 `503`）。
     - 扫描顶层 `*.jsonl`（按文件名升序，忽略 `.` 开头隐藏文件与 `stem` 不符合 `DATASET_ID_PATTERN` 的文件；校验每个文件 `resolve()` 位于目录 `resolve()` 之内，**越界符号链接直接跳过、绝不打开也不列入目录**，对其 ID 的 `GET /api/datasets/{id}` 返回 `404`、`POST /api/runs` 返回 `422`）。
     - 若目录内存在 `datasets.json`：先校验其 `resolve()` 未越界（越界符号链接视为非法清单，抛 `DatasetConfigError` 返回 `503`），再按严格模型 `DatasetsManifest(Contract)`（`version: Literal[1] = 1`, `default: str | None = None`, `datasets: dict[str, DatasetMeta]`，其中 `DatasetMeta` 仅含 `title: str | None = None`, `description: str = ""`）解析（`utf-8-sig`，拒重复键）；清单格式损坏、`datasets` 中任一键名非法或对应 `.jsonl` 文件不存在、或 `default` 指向不存在的 ID 时，一律抛出 `DatasetConfigError`（API 返回 `503`）。
     - 未显式配置 `default` 时：若存在 `"golden_cases"` 则默认为 `"golden_cases"`，否则取排序后的第一个有效数据集（若目录内存在 `.jsonl` 但全部内容损坏，则仍取排序后的第一个文件 ID 为默认并在 `GET /api/datasets` 中标为 `valid=False`；仅当目录内没有任何合法命名的 `.jsonl` 文件时抛出 `DatasetConfigError` 返回 `503`）。
  2. **显式单文件兼容模式**：未设置 `datasets_dir` / `HARNESS_DATASETS_DIR`，但传入 `dataset_path` 或设置 `HARNESS_DATASET`：
     - 仅暴露该单一文件作为默认数据集（不扫描同目录其他文件，避免把测试临时目录中的无关文件误纳入目录），ID 取校验后的文件 `stem`（若 `stem` 不符合 `DATASET_ID_PATTERN` 则回退为 `"default"`）。
     - 若该显式单文件缺失或损坏，与现有行为一致抛出 `DatasetConfigError`（API 返回 `503`）。
  3. **默认开箱模式**：两者均未设置时，按上述顺序扫描 `DEFAULT_DATASETS_DIR`，规则同显式目录模式。
- **单文件损坏隔离与错误边界（目录模式下）**：
  - 目录本身和 `datasets.json` 合法，但某个单独的 `foo.jsonl` 内容有语法/Schema 错误时（即使它是默认集或目录下所有 `.jsonl` 均损坏）：
    - `GET /api/datasets` 仍返回 `200`，包含所有数据集，其中损坏集标记 `valid=False` 且 `error` 为脱敏后的错误（仅保留 `<filename>:<line>: ...`，不泄露宿主机绝对路径），便于前端工作台直接定位坏文件与行号。
    - `GET /api/datasets/foo` 和 `POST /api/runs` 指定 `foo`（显式指定或命中默认集）返回 `HTTP 422`（`DatasetValidationError`）。
    - 仅目录/清单级错误（目录不存在、目录内无任何 `.jsonl`、`datasets.json` 损坏/引用不存在文件/越界、显式单文件 `HARNESS_DATASET` 缺失或损坏）返回 `503`（`DatasetConfigError`）。
- **热读取**：与 `targets.json` 一致，每次 `GET /api/datasets`、`GET /api/datasets/{id}`、`POST /api/runs` 均经 `asyncio.to_thread` 实时扫描与读取，编辑或新增 JSONL 无需重启服务。

### 3.2 契约扩展、子集筛选与指纹规则（`backend/app/models/trace.py` & `dataset.py`）

1. **`GoldenCase` 扩展**：
   - 新增 `tags: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list)`（去重保序或校验非空白字符串；旧 JSONL 无此字段时默认 `[]`）。
2. **`RunOptions` 扩展（全可选默认值，零 DB 迁移）**：
   - `dataset: str | None = Field(default=None, pattern=DATASET_ID_PATTERN)`
   - `categories: list[str] = Field(default_factory=list)`
   - `tags: list[str] = Field(default_factory=list)`
   - `personas: list[Literal["normal", "ambiguous", "boundary"]] = Field(default_factory=list)`
   - `case_ids: list[str] = Field(default_factory=list)`
   - 校验：去除列表内空白/重复项（保序），任一空字符串项拒绝（`422`）。
3. **`RunSummary` 扩展（零 DB 迁移）**：
   - 新增 `dataset: str | None = None`（`database.py:summary(row)` 从 `row.options.get("dataset")` 读取，老记录自动为 `None`，新提交在 `Jobs.submit` 落库前将解析出的实际 `dataset_id` 写入 `options.dataset`）。
   - 新增 `is_subset: bool = False`（`database.py:summary(row)` 根据 `row.options` 中 `categories`/`tags`/`personas`/`case_ids` 任一非空推导，便于 `RunTable` 与 `RunPage` 展示“子集”标识）。
4. **筛选组合规则（`filter_cases(cases, *, categories, tags, personas, case_ids)`）**：
   - **校验未知 `case_ids`**：若 `case_ids` 中存在不在当前数据集内的 ID，立即抛出 `ValueError("Unknown case ID(s): ...")`（API `422` / pytest `UsageError`）。
   - **跨维度 AND、同维度 OR**：
     - `categories` 非空：`case.category in set(categories)`
     - `tags` 非空：`bool(set(case.tags) & set(tags))`
     - `personas` 非空：`case.persona in set(personas)`
     - `case_ids` 非空：`case.id in set(case_ids)`
   - **保序**：输出严格保持原数据集中的用例顺序。
   - **空结果拒绝**：筛选后 `len(selected) == 0` 时抛出 `ValueError("No cases matched the selected filters.")`。
5. **指纹规则（`dataset_sha256`）**：
   - 无任何筛选条件（四个筛选列表均为空）：直接返回原始 JSONL 文件字节的 `SHA-256`（与历史值 100% 一致）。
   - 存在任意筛选条件（即使结果恰好等于全集，也视为显式子集? **默认约定**：只要选中集合等于全集 `len(selected) == len(all_cases)` 仍返回原文件 `SHA-256`，真子集时返回 `sha256(b"subset:v1\n" + file_sha256.encode("ascii") + b"\n" + "\n".join(c.id for c in selected).encode("utf-8")).hexdigest()`）。
   - 效果：全量运行保持历史哈希兼容；相同数据集文件 + 相同选中用例集合产出一致哈希；真子集与全量运行哈希不同，`Comparison.tsx` 不会把 2 条冒烟运行误配到 6 条全量运行上。

### 3.3 HTTP API 与 pytest CLI 联动

#### 新增 HTTP API（[main.py](file:///E:/agent-eval-harness/backend/app/main.py)）
- `GET /api/datasets -> list[DatasetSummary]`
  - `DatasetSummary(Contract)` 字段：`id`, `title`, `description`, `is_default`, `valid`, `error`, `case_count`, `categories`（去重排序）, `tags`（去重排序）, `personas`（去重排序）, `sha256`。
  - 目录或清单错误返回 `503`。
- `GET /api/datasets/{dataset_id} -> DatasetDetail`
  - 继承 `DatasetSummary` 并增加 `cases: list[DatasetCasePreview]`。
  - `DatasetCasePreview(Contract)`：`id`, `title`, `category`, `persona`, `tags`, `turns`, `expected_tools: list[str]`, `has_output_schema: bool`, `has_answer_pattern: bool`, `per_turn_count: int`, `rubric_keys: list[str]`, `reference: str`。
  - 未知 ID 或非法 ID 格式返回 `404`；目标 JSONL 校验失败返回 `422`；目录/清单损坏返回 `503`。
- `POST /api/runs`
  - 通过 `load_dataset_catalog(self.datasets_dir, default_path=self.dataset)` 解析 `options.dataset`（为 `None` 时用默认集），再应用子集筛选并计算指纹；把解析后的具体 `dataset` ID 写回待持久化的 `options`。
  - 异常映射：`DatasetConfigError` → `503`；`DatasetNotFoundError` / `DatasetValidationError` / `ValueError`（筛选为空或未知 `case_id`）→ `422`。

#### pytest 插件扩展（[pytest_harness.py](file:///E:/agent-eval-harness/plugins/pytest_harness.py)）
- 新增选项：
  - `--eval-datasets-dir`（默认 `None`，回退 `HARNESS_DATASETS_DIR`）
  - `--eval-category`（可重复传参或逗号分隔，如 `--eval-category knowledge-base,tool-order`）
  - `--eval-tag`（可重复传参或逗号分隔）
  - `--eval-persona`（可重复传参或逗号分隔，校验 `normal|ambiguous|boundary`）
  - `--eval-case-id`（可重复传参或逗号分隔）
- `--eval-dataset` 兼容双模式与确定性优先级：
  - 若显式传入 `--eval-dataset=<value>`：
    - 若 `<value>` 包含路径分隔符（`/`、`\`）、以 `.jsonl` 结尾或本地存在同名文件：按文件路径直接 `read_dataset`（文件模式优先，即使同时传了 `--eval-datasets-dir` / `HARNESS_DATASETS_DIR`，100% 兼容现有命令与测试）。
    - 否则按数据集 ID 从 `load_dataset_catalog(datasets_dir=opt("--eval-datasets-dir"))`（未传时回退 `HARNESS_DATASETS_DIR` 或 `DEFAULT_DATASETS_DIR`）解析。
  - 若省略 `--eval-dataset`（默认 `None`）：严格与 API 优先级保持一致——`--eval-datasets-dir` > `HARNESS_DATASETS_DIR` > `HARNESS_DATASET` > `DEFAULT_DATASETS_DIR` 默认集（`golden_cases`）。
- 门禁与报告语义：
  - 筛选在 `get_gate(config)` 内完成，`gate.cases` 即目标子集，`gate.digest` 为对应指纹，`gate.options` 记录解析后的 `dataset` 与筛选条件并写入 `--eval-report` JSON。
  - 显式 `--min-pass-rate` / `--eval-report` 按 `gate.cases` 裁决，若用户又叠加 pytest `-k` 漏跑目标子集内用例，仍正常标记 `missing_case_ids` 并阻断。
  - 筛选错误或数据集不存在统一转为 `pytest.UsageError`（退出码 `4`）。

### 3.4 前端工作台升级（`frontend/src/`）

- **导航与路由（[main.tsx](file:///E:/agent-eval-harness/frontend/src/main.tsx)）**：
  - 侧边栏新增 **「数据集」**（`#/datasets`，`Database` 图标），位于「运行记录」与「版本对比」之间；支持 `#/datasets` 及 `#/datasets/:id` 直达指定数据集。
  - `App` 维护可选 `runPreset` 状态，使「数据集」页点击 **「用当前筛选新建评测」** 时可直接打开 `NewRunDrawer` 并预填 `dataset` / `categories` / `tags` / `personas` / `case_ids`。
- **新建只读页面 `frontend/src/pages/Datasets.tsx`**：
  - 左侧/顶部展示可用数据集列表（标题、ID、默认徽标、用例数、短 SHA-256、异常数据集告警状态）。
  - 主区域展示选中数据集的统计标签与筛选栏（关键词搜索 ID/标题/首轮话术 + 分类/标签/画像筛选胶囊），以及用例列表（可展开查看完整多轮话术、期望工具序列、Schema/正则/Rubric 覆盖、参考答案 `reference`）。
  - 右上角提供 **「用当前筛选新建评测（N 条）」** 按钮（数据集异常或筛选结果为空时禁用）。
- **增强 `NewRunDrawer`（[ui.tsx](file:///E:/agent-eval-harness/frontend/src/ui.tsx)）**：
  - 拉取 `GET /api/datasets` 渲染 **数据集选择**（展示名称、用例数、无效提示；无效或加载失败时禁提）。
  - 选中有效数据集后按需拉取 `GET /api/datasets/{id}`，在可折叠的 **「子集筛选」** 面板提供分类、标签、画像多选胶囊与可选用例多选列表，并在摘要处实时显示 **「将运行 X / Y 条用例」**（`X === 0` 时禁提并提示调整筛选）。
- **运行记录与详情展示（[Runs.tsx](file:///E:/agent-eval-harness/frontend/src/pages/Runs.tsx)、[ui.tsx](file:///E:/agent-eval-harness/frontend/src/ui.tsx)）**：
  - `RunTable` 与 `RunPage` 元数据区展示 `dataset` ID 与 `子集` 标签（若有筛选条件，展示具体筛选摘要），`Comparison.tsx` 保持按 `dataset_sha256` 自动配对同数据集同子集的运行，并在选到不同 `dataset_sha256` 的两次运行对比时给出温和的提示条（“两次运行的数据集或子集范围不同，指标对比仅供参考”）。

### 3.5 示例数据集、容器与文档

- 保持 [datasets/golden_cases.jsonl](file:///E:/agent-eval-harness/datasets/golden_cases.jsonl) 字节完全不变。
- 新增 `datasets/smoke_cases.jsonl`（3 条带 `tags` 的快速冒烟用例，如 `["smoke", "kb"]`、`["smoke", "ticket"]`、`["smoke", "safety"]`，均可由内置 `demo` Agent 100% 通过）与 `datasets/datasets.json` 清单（为 `golden_cases` 和 `smoke_cases` 提供中文标题与描述，设置 `"default": "golden_cases"`）。
- `pyproject.toml` 的 `share/agent-eval-harness` `data-files` 同步包含 `datasets/golden_cases.jsonl`、`datasets/smoke_cases.jsonl`、`datasets/datasets.json`。
- `docker-compose.yml` 将 `HARNESS_DATASET` 默认值改为 `${HARNESS_DATASET:-}`（不再硬编码单文件路径），并透传 `HARNESS_DATASETS_DIR: ${HARNESS_DATASETS_DIR:-}`，使 `docker compose up` 开箱即扫描 `/app/datasets` 多数据集目录，同时仍支持运维按需用 `HARNESS_DATASET` 或 `HARNESS_DATASETS_DIR` 覆盖。
- `README.md` 补充 `GET /api/datasets`、`GET /api/datasets/{id}`、多数据集目录与清单格式、子集筛选 API/CLI 参数说明。

---

## 4. 关键约束与测试策略

- **零新增依赖、零 DB 迁移**：复用 stdlib + Pydantic v2 + FastAPI + React 18 + Lucide。
- **完全离线可测**：所有后端测试基于 `tmp_path` 与 `TestClient` / pytest 子进程离线运行；前端以 `tsc --noEmit && vite build` 验证。
- **必测边界与安全项**：
  - 路径穿越防御：`dataset="../secret"`、`dataset="foo/bar"`、指向目录外的 symlink 均被拒绝。
  - 单文件损坏隔离：目录中存在一个坏 `.jsonl` 时，`GET /api/datasets` 仍返回其他有效集，坏集 `valid=False` 且 `error` 不含绝对路径，`GET /api/datasets/{bad}` 与 `POST /api/runs` 返回 `422`。
  - 筛选语义：多维度 AND + 同维度 OR、未知 `case_id` 返回 `422`/退出码 `4`、空子集返回 `422`/退出码 `4`、原序保持。
  - 指纹与兼容：无筛选时 `dataset_sha256` 严格等于原始文件 SHA-256；真子集指纹确定且不同于全量指纹；老数据库记录（`options` 无 `dataset`/筛选字段）正常读取。
  - 热更新：向 `HARNESS_DATASETS_DIR` 新增或编辑 `.jsonl` 后，无需重启即可在 `GET /api/datasets` 与 `POST /api/runs` 生效。

---

## 5. 留给实现阶段决定的细节（Left to the Builder）

- `DatasetCatalog` 相关代码放在 `backend/app/core/dataset.py` 内部还是拆出同级 `backend/app/core/dataset_catalog.py`（只需保证 `from backend.app.core.dataset import DEFAULT_DATASET, read_dataset` 向后兼容）。
- `Datasets.tsx` 中数据集列表与用例列表在宽屏/窄屏下的栅格断点排版，需遵循现有 `styles.css` 的 Zinc 浅/深双主题变量与 1px hairline 边框风格。
- `datasets/smoke_cases.jsonl` 内 3 条冒烟用例的具体文案与标签命名（需确保内置 `demo` Agent 3/3 通过）。
