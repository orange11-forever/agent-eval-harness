import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  AlertCircle, ArrowRight, Check, ChevronRight, Inbox,
  LoaderCircle, Play, RotateCw, X,
} from "lucide-react";
import {
  apiDataset, caseHref, isActive, request, runHref, useResource,
  type Agent, type CaseStatus, type CaseSummary,
  type DatasetDetail, type DatasetSummary, type Persona,
  type RunForm, type RunMetrics, type RunPreset, type RunStatus, type RunSummary,
  type TargetKind, type TargetSummary,
} from "./api";
import {
  caseLabels, dateTime, duration, integer,
  milliseconds, money, percent, runLabels, shortId,
} from "./format";

export function ErrorPanel({ message, retry }: { message: string; retry?: () => void }) {
  return (
    <div className="error-panel" role="alert">
      <AlertCircle size={16} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <strong>请求失败</strong>
        <p>{message}</p>
      </div>
      {retry && (
        <button className="btn quiet" onClick={retry}>
          <RotateCw size={13} />重试
        </button>
      )}
    </div>
  );
}

export function Loading({ label = "正在读取评测数据…" }: { label?: string }) {
  return (
    <div className="loading" role="status">
      <LoaderCircle size={16} className="spinner" />
      <span>{label}</span>
    </div>
  );
}

export function Empty({ title, description, children }: { title: string; description: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <Inbox size={20} strokeWidth={1.6} aria-hidden="true" />
      <h3>{title}</h3>
      <p>{description}</p>
      {children}
    </div>
  );
}

export function FirstRun({ onStart }: { onStart: () => void }) {
  return (
    <section className="panel">
      <Empty
        title="尚无评测记录"
        description="启动一次内置参考实现（demo）或回归示例（demo-regression）评测，即可查看通过率、维度分布与逐步骤轨迹。"
      >
        <button className="btn primary" onClick={onStart}>
          <Play size={14} />新建首次评测
        </button>
      </Empty>
    </section>
  );
}

function StatusBadge({ text, tone }: { text: string; tone: string }) {
  return <span className={"badge " + tone}><i aria-hidden="true" />{text}</span>;
}

export function RunBadge({ status }: { status: RunStatus }) {
  const tone = { queued: "pending", running: "active", completed: "neutral", failed: "bad" }[status];
  return <StatusBadge text={runLabels[status]} tone={tone} />;
}

export function CaseBadge({ status }: { status: CaseStatus }) {
  const tone = status === "passed" ? "good" : status === "timeout" ? "warn" : "bad";
  return <StatusBadge text={caseLabels[status]} tone={tone} />;
}

export function GateBadge({ passed }: { passed: boolean }) {
  return <StatusBadge text={passed ? "门禁通过" : "门禁未通过"} tone={passed ? "good" : "bad"} />;
}

export function RunSelect({ label, value, runs, onChange, disabledId }: {
  label: string; value: string; runs: RunSummary[]; onChange: (id: string) => void; disabledId?: string;
}) {
  return (
    <label className="select-field">
      <span>{label}</span>
      <select value={value} onChange={ev => onChange(ev.target.value)}>
        {runs.map(run => (
          <option key={run.id} value={run.id} disabled={run.id === disabledId}>
            {run.version} · {shortId(run.id)}
          </option>
        ))}
      </select>
    </label>
  );
}

export function MetricStrip({ metrics }: { metrics: RunMetrics }) {
  return (
    <dl className="metric-strip">
      <div>
        <dt>
          <span>任务通过率</span>
          <GateBadge passed={metrics.gate_passed} />
        </dt>
        <dd>{percent(metrics.pass_rate)}</dd>
        <small>{integer(metrics.passed_cases)} / {integer(metrics.total_cases)} 个用例通过</small>
      </div>
      <div>
        <dt>平均延迟</dt>
        <dd>{metrics.mean_latency_ms == null ? "—" : <>{milliseconds(metrics.mean_latency_ms)}<em>ms</em></>}</dd>
        <small>{metrics.p95_latency_ms == null ? "无延迟样本" : "P95 " + duration(metrics.p95_latency_ms)}</small>
      </div>
      <div>
        <dt>Token 消耗</dt>
        <dd>{integer(metrics.input_tokens + metrics.output_tokens)}</dd>
        <small>输入 {integer(metrics.input_tokens)}<span className="sep">/</span>输出 {integer(metrics.output_tokens)}</small>
      </div>
      <div>
        <dt>估算费用</dt>
        <dd>{money(metrics.estimated_cost_usd)}</dd>
        <small>{metrics.estimated_cost_usd == null ? "未配置单价" : "该次运行合计 (USD)"}</small>
      </div>
    </dl>
  );
}

export function ProgressLine({ run }: { run: RunSummary }) {
  const ratio = run.total_cases > 0 ? Math.min(100, (run.finished_cases / run.total_cases) * 100) : 0;
  return (
    <div className="run-progress" role="status">
      <div className="run-progress-head">
        <strong>{runLabels[run.status]}</strong>
        <span className="mono">{run.finished_cases} / {run.total_cases}</span>
      </div>
      <div className="progress-track" aria-label="评测进度">
        <div className="progress-fill" style={{ width: `${ratio}%` }} />
      </div>
    </div>
  );
}

export function RunTable({ runs }: { runs: RunSummary[] }) {
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th>版本</th>
            <th>启动时间</th>
            <th>状态</th>
            <th className="numeric">通过率</th>
            <th>门禁</th>
            <th><span className="sr-only">查看</span></th>
          </tr>
        </thead>
        <tbody>
          {runs.map(run => (
            <tr key={run.id}>
              <td>
                <a className="row-link" href={runHref(run.id)}>{run.version}</a>
                <small className="code run-subline">
                  <span>{run.agent} · {run.dataset ? `${run.dataset} · ${shortId(run.id)}` : shortId(run.id)}</span>
                  {run.is_subset && <span className="tag tag-compact">子集</span>}
                </small>
              </td>
              <td className="compact muted">{dateTime(run.created_at)}</td>
              <td><RunBadge status={run.status} /></td>
              <td className="numeric">
                {run.metrics ? (
                  <span className="rate-cell">
                    <span className={"mini-bar" + (run.metrics.gate_passed ? "" : " bad")} aria-hidden="true">
                      <i style={{ width: `${Math.round(run.metrics.pass_rate * 100)}%` }} />
                    </span>
                    <span className="mono">{percent(run.metrics.pass_rate)}</span>
                  </span>
                ) : isActive(run) ? (
                  <span className="mono muted">{run.finished_cases}/{run.total_cases}</span>
                ) : "—"}
              </td>
              <td>{run.metrics ? <GateBadge passed={run.metrics.gate_passed} /> : <span className="muted">—</span>}</td>
              <td>
                <a className="row-arrow" href={runHref(run.id)} aria-label={"查看运行 " + run.version}>
                  <ArrowRight size={15} />
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function CaseTable({ cases, runId }: { cases: CaseSummary[]; runId: string }) {
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th>用例</th>
            <th>类别</th>
            <th>状态</th>
            <th className="numeric">耗时</th>
            <th className="numeric">Token</th>
            <th><span className="sr-only">回放</span></th>
          </tr>
        </thead>
        <tbody>
          {cases.map(item => (
            <tr key={item.case_id}>
              <td>
                <a className="row-link" href={caseHref(runId, item.case_id)}>{item.title}</a>
                <small className="code">{item.case_id}</small>
              </td>
              <td><span className="tag">{item.category}</span></td>
              <td><CaseBadge status={item.status} /></td>
              <td className="numeric mono">{duration(item.duration_ms)}</td>
              <td className="numeric mono">{integer(item.input_tokens + item.output_tokens)}</td>
              <td className="numeric">
                <a className="inline-link nowrap" href={caseHref(runId, item.case_id)} aria-label={"回放用例 " + item.title}>
                  轨迹<ChevronRight size={14} />
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const fallbackTargets: TargetSummary[] = [
  {
    id: "demo",
    kind: "builtin",
    title: "demo",
    description: "内置参考实现（工具顺序完整）",
    model: null,
    configured: true,
    status_hint: "",
  },
  {
    id: "demo-regression",
    kind: "builtin",
    title: "demo-regression",
    description: "内置回归示例（跳过开单前查库）",
    model: null,
    configured: true,
    status_hint: "",
  },
  {
    id: "custom",
    kind: "builtin",
    title: "custom",
    description: "自定义业务适配器（需配置 HARNESS_AGENT_FACTORY）",
    model: null,
    configured: false,
    status_hint: "请确认服务端已配置 HARNESS_AGENT_FACTORY",
  },
];

const targetKindLabels: Record<TargetKind, string> = {
  builtin: "内置",
  python: "Python",
  http: "HTTP",
  openai_chat: "OpenAI",
};

const personaLabels: Record<Persona, string> = {
  normal: "常规",
  ambiguous: "追问",
  boundary: "边界",
};

function toggleItem<T>(list: T[], item: T): T[] {
  return list.includes(item) ? list.filter(v => v !== item) : [...list, item];
}

export function NewRunDrawer({ onClose, onCreated, initialPreset }: {
  onClose: () => void;
  onCreated: (run: RunSummary) => void;
  initialPreset?: RunPreset;
}) {
  const submitting = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const targetsResource = useResource<TargetSummary[]>("/targets");
  const targets = targetsResource.data ?? fallbackTargets;
  const datasetsResource = useResource<DatasetSummary[]>("/datasets");
  const datasets = datasetsResource.data ?? [];

  const [agent, setAgent] = useState<Agent>("demo");
  const [version, setVersion] = useState("demo-v1");
  const [versionTouched, setVersionTouched] = useState(false);
  const [datasetId, setDatasetId] = useState<string>(() => initialPreset?.dataset ?? "");
  const [categories, setCategories] = useState<string[]>(() => initialPreset?.categories ?? []);
  const [tags, setTags] = useState<string[]>(() => initialPreset?.tags ?? []);
  const [personas, setPersonas] = useState<Persona[]>(() => initialPreset?.personas ?? []);
  const [caseIds, setCaseIds] = useState<string[]>(() => initialPreset?.case_ids ?? []);
  const hasInitialFilters = Boolean(
    initialPreset && (
      (initialPreset.categories?.length ?? 0) > 0 ||
      (initialPreset.tags?.length ?? 0) > 0 ||
      (initialPreset.personas?.length ?? 0) > 0 ||
      (initialPreset.case_ids?.length ?? 0) > 0
    ),
  );
  const [subsetOpen, setSubsetOpen] = useState(hasInitialFilters);
  const [threshold, setThreshold] = useState("85");
  const [judge, setJudge] = useState(false);
  const [concurrency, setConcurrency] = useState("4");
  const [timeoutS, setTimeoutS] = useState("30");
  const [retries, setRetries] = useState("1");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const targetsError = Boolean(targetsResource.error);
  const selectedTarget = targets.find(item => item.id === agent);
  const selectedUnconfigured = selectedTarget ? !selectedTarget.configured : false;

  const defaultDataset = datasets.find(ds => ds.is_default) ?? datasets[0];
  const activeDatasetId = datasetId || defaultDataset?.id || "";
  const selectedDataset = datasets.find(ds => ds.id === activeDatasetId);

  const detailResource = useResource<DatasetDetail>(
    selectedDataset?.valid ? apiDataset(selectedDataset.id) : null,
  );
  const detail = detailResource.data;

  const hasSubsetFilters =
    categories.length > 0 || tags.length > 0 || personas.length > 0 || caseIds.length > 0;
  const matchedCases = detail
    ? detail.cases.filter(item =>
        (categories.length === 0 || categories.includes(item.category)) &&
        (tags.length === 0 || tags.some(t => item.tags.includes(t))) &&
        (personas.length === 0 || personas.includes(item.persona)) &&
        (caseIds.length === 0 || caseIds.includes(item.id)),
      )
    : [];
  const totalCount = detail?.cases.length ?? selectedDataset?.case_count ?? 0;
  const matchedCount = detail ? matchedCases.length : totalCount;

  const datasetsLoading = !datasetsResource.data && !datasetsResource.error;
  const datasetsError = Boolean(datasetsResource.error);
  const datasetMissing = Boolean(datasetsResource.data && !selectedDataset);
  const datasetInvalid = Boolean(datasetsResource.data && selectedDataset && !selectedDataset.valid);
  const subsetEmpty = Boolean(detail && matchedCount === 0);
  const submitDisabled =
    busy || targetsError || selectedUnconfigured ||
    datasetsLoading || datasetsError || datasetMissing || datasetInvalid || subsetEmpty;

  useEffect(() => {
    inputRef.current?.focus();
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  function changeAgent(next: Agent) {
    if (!versionTouched) {
      setVersion(next + "-v1");
    }
    setAgent(next);
  }

  function changeDataset(nextId: string) {
    if (nextId === activeDatasetId) return;
    setDatasetId(nextId);
    setCategories([]);
    setTags([]);
    setPersonas([]);
    setCaseIds([]);
  }

  function clearSubsetFilters() {
    setCategories([]);
    setTags([]);
    setPersonas([]);
    setCaseIds([]);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return;
    if (targetsError) {
      setError("请先重试加载目标列表。");
      return;
    }
    if (selectedUnconfigured) {
      setError(selectedTarget?.status_hint || "当前所选目标尚未完成配置，无法启动评测。");
      return;
    }
    if (datasetsLoading) {
      setError("数据集列表仍在加载，请稍候再试。");
      return;
    }
    if (datasetsError) {
      setError("请先重试加载数据集列表。");
      return;
    }
    if (datasetMissing) {
      setError("请选择有效的数据集。");
      return;
    }
    if (datasetInvalid && selectedDataset) {
      setError(selectedDataset.error || "当前所选数据集校验失败，无法启动评测。");
      return;
    }
    if (subsetEmpty) {
      setError("当前筛选条件未匹配任何用例，请调整后再运行。");
      return;
    }
    if (!version.trim()) { setError("请输入版本名称。"); return; }
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      const payload: RunForm = {
        version: version.trim(),
        agent,
        min_pass_rate: Number(threshold) / 100,
        judge: judge ? "llm" : "off",
        concurrency: Number(concurrency) || 4,
        timeout_s: Number(timeoutS) || 30,
        retries: Math.max(0, Number(retries) || 0),
        ...(selectedDataset ? { dataset: selectedDataset.id } : activeDatasetId ? { dataset: activeDatasetId } : {}),
        ...(categories.length > 0 ? { categories } : {}),
        ...(tags.length > 0 ? { tags } : {}),
        ...(personas.length > 0 ? { personas } : {}),
        ...(caseIds.length > 0 ? { case_ids: caseIds } : {}),
      };
      const run = await request<RunSummary>("/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      onCreated(run);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  const subsetSummary = detailResource.error
    ? "子集筛选（用例详情加载失败）"
    : detail
      ? (hasSubsetFilters
        ? `子集筛选（将运行 ${integer(matchedCount)} / ${integer(totalCount)} 条用例）`
        : `子集筛选（将运行全部 ${integer(totalCount)} 条用例）`)
      : selectedDataset && !selectedDataset.valid
        ? "子集筛选（数据集校验失败）"
        : detailResource.loading && selectedDataset?.valid
          ? "子集筛选（正在读取用例…）"
          : "子集筛选";

  return (
    <div
      className="drawer-backdrop"
      role="presentation"
      onClick={ev => { if (ev.target === ev.currentTarget && !busy) onClose(); }}
    >
      <div className="drawer-panel" role="dialog" aria-modal="true" aria-labelledby="drawer-title">
        <div className="drawer-head">
          <h2 id="drawer-title">新建评测</h2>
          <button type="button" className="icon-btn bare" aria-label="关闭" disabled={busy} onClick={onClose}>
            <X size={17} />
          </button>
        </div>
        <form onSubmit={submit} style={{ display: "contents" }}>
          <div className="drawer-body">
            <div className="form-field">
              <span>Agent 实现</span>
              {targetsResource.error && (
                <ErrorPanel
                  message={"读取目标列表失败：" + targetsResource.error}
                  retry={targetsResource.retry}
                />
              )}
              <div className="agent-cards" role="group" aria-label="选择 Agent 实现">
                {targets.map(opt => {
                  const unconfigured = !opt.configured;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      className={"agent-option" + (unconfigured ? " unconfigured" : "")}
                      aria-pressed={agent === opt.id}
                      disabled={busy}
                      onClick={() => changeAgent(opt.id)}
                    >
                      <div className="target-body">
                        <div className="target-head">
                          <strong>{opt.title}</strong>
                          {opt.title !== opt.id && <code className="target-id">{opt.id}</code>}
                          <div className="target-badges">
                            <span className="target-kind">{targetKindLabels[opt.kind] ?? opt.kind}</span>
                            {opt.model && <span className="target-model">{opt.model}</span>}
                          </div>
                        </div>
                        {opt.description && <span className="target-desc">{opt.description}</span>}
                        {unconfigured && (
                          <span className="target-hint">
                            <AlertCircle size={12} aria-hidden="true" />
                            <span>{opt.status_hint || "尚未完成配置"}</span>
                          </span>
                        )}
                      </div>
                      {agent === opt.id && <Check size={15} />}
                    </button>
                  );
                })}
              </div>
              {selectedUnconfigured && selectedTarget && (
                <div className="target-hint" role="status">
                  <AlertCircle size={13} aria-hidden="true" />
                  <span>所选目标暂不可用：{selectedTarget.status_hint || "请先完成环境变量或目标配置。"}</span>
                </div>
              )}
            </div>

            <div className="form-field">
              <span>数据集</span>
              {datasetsResource.error && (
                <ErrorPanel
                  message={"读取数据集列表失败：" + datasetsResource.error}
                  retry={datasetsResource.retry}
                />
              )}
              {!datasetsResource.error && datasetsResource.loading && !datasetsResource.data && (
                <small>正在读取数据集列表…</small>
              )}
              {!datasetsResource.error && datasetsResource.data && datasets.length === 0 && (
                <div className="target-hint" role="status">
                  <AlertCircle size={13} aria-hidden="true" />
                  <span>未在服务端发现任何数据集。</span>
                </div>
              )}
              {datasets.length > 0 && (
                <div className="dataset-cards" role="group" aria-label="选择数据集">
                  {datasets.map(ds => {
                    const invalid = !ds.valid;
                    const active = selectedDataset?.id === ds.id;
                    return (
                      <button
                        key={ds.id}
                        type="button"
                        className={"agent-option dataset-option" + (invalid ? " unconfigured" : "")}
                        aria-pressed={active}
                        disabled={busy}
                        onClick={() => changeDataset(ds.id)}
                      >
                        <div className="target-body">
                          <div className="target-head">
                            <strong>{ds.title}</strong>
                            {ds.title !== ds.id && <code className="target-id">{ds.id}</code>}
                            <div className="target-badges">
                              {ds.is_default && <span className="badge active">默认</span>}
                              <span className="target-kind">
                                {ds.valid ? `${integer(ds.case_count)} 条` : "校验失败"}
                              </span>
                            </div>
                          </div>
                          {ds.description && <span className="target-desc">{ds.description}</span>}
                        </div>
                        {active && <Check size={15} />}
                      </button>
                    );
                  })}
                </div>
              )}
              {datasetsResource.data && datasetId && !selectedDataset && datasets.length > 0 && (
                <div className="target-hint" role="status">
                  <AlertCircle size={13} aria-hidden="true" />
                  <span>未找到预设数据集「{datasetId}」，请从列表重新选择。</span>
                </div>
              )}
              {selectedDataset && !selectedDataset.valid && (
                <div className="target-hint" role="status">
                  <AlertCircle size={13} aria-hidden="true" />
                  <span>数据集不可用：{selectedDataset.error || "校验失败，请检查数据集文件。"}</span>
                </div>
              )}
            </div>

            <details
              className="advanced-box subset-box"
              open={subsetOpen}
              onToggle={ev => setSubsetOpen(ev.currentTarget.open)}
            >
              <summary>{subsetSummary}</summary>
              <div className="subset-body">
                {detailResource.error && (
                  <ErrorPanel
                    message={"读取数据集明细失败：" + detailResource.error}
                    retry={detailResource.retry}
                  />
                )}
                {detailResource.loading && !detail && selectedDataset?.valid && (
                  <small className="muted">正在加载筛选维度与用例列表…</small>
                )}
                {detail && (
                  <>
                    {hasSubsetFilters && (
                      <div className="subset-header">
                        <span className="count">已匹配 {integer(matchedCount)} / {integer(totalCount)} 条</span>
                        <button
                          type="button"
                          className="btn ghost subset-clear"
                          onClick={clearSubsetFilters}
                          disabled={busy}
                        >
                          清空筛选
                        </button>
                      </div>
                    )}

                    {detail.categories.length > 0 && (
                      <div className="subset-group">
                        <span className="subset-group-label">分类</span>
                        <div className="chip-row" role="group" aria-label="按分类筛选">
                          {detail.categories.map(cat => (
                            <button
                              key={cat}
                              type="button"
                              className="chip"
                              aria-pressed={categories.includes(cat)}
                              disabled={busy}
                              onClick={() => setCategories(prev => toggleItem(prev, cat))}
                            >
                              {cat}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {detail.personas.length > 0 && (
                      <div className="subset-group">
                        <span className="subset-group-label">用户画像</span>
                        <div className="chip-row" role="group" aria-label="按用户画像筛选">
                          {detail.personas.map(persona => (
                            <button
                              key={persona}
                              type="button"
                              className="chip"
                              aria-pressed={personas.includes(persona)}
                              disabled={busy}
                              onClick={() => setPersonas(prev => toggleItem(prev, persona))}
                            >
                              {personaLabels[persona] ?? persona}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {detail.tags.length > 0 && (
                      <div className="subset-group">
                        <span className="subset-group-label">标签</span>
                        <div className="chip-row" role="group" aria-label="按标签筛选">
                          {detail.tags.map(tag => (
                            <button
                              key={tag}
                              type="button"
                              className="chip"
                              aria-pressed={tags.includes(tag)}
                              disabled={busy}
                              onClick={() => setTags(prev => toggleItem(prev, tag))}
                            >
                              {tag}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {detail.cases.length > 0 && (
                      <div className="subset-group">
                        <span className="subset-group-label">指定用例（可选，{integer(caseIds.length)} 已选）</span>
                        <div className="subset-case-list" role="group" aria-label="按用例 ID 筛选">
                          {detail.cases.map(item => (
                            <label key={item.id} className="subset-case-item">
                              <input
                                type="checkbox"
                                checked={caseIds.includes(item.id)}
                                disabled={busy}
                                onChange={() => setCaseIds(prev => toggleItem(prev, item.id))}
                              />
                              <span className="subset-case-title">{item.title}</span>
                              <code className="target-id">{item.id}</code>
                            </label>
                          ))}
                        </div>
                      </div>
                    )}

                    {matchedCount === 0 && (
                      <div className="target-hint subset-warning" role="status">
                        <AlertCircle size={13} aria-hidden="true" />
                        <span>当前筛选条件未匹配任何用例，请调整后再运行。</span>
                      </div>
                    )}
                  </>
                )}
              </div>
            </details>

            <label className="form-field">
              <span>版本名称</span>
              <input
                ref={inputRef}
                value={version}
                maxLength={100}
                required
                placeholder="例如 support-v2"
                onChange={ev => {
                  setVersionTouched(true);
                  setVersion(ev.target.value);
                }}
                disabled={busy}
              />
            </label>

            <label className="form-field">
              <span>门禁最低通过率（%）</span>
              <input
                type="number"
                min="0"
                max="100"
                step="any"
                value={threshold}
                required
                onChange={ev => setThreshold(ev.target.value)}
                disabled={busy}
              />
            </label>

            <label className="switch-row">
              <div>
                <strong>启用 LLM 裁判</strong>
                <small>使用服务端配置的 OpenAI 兼容模型按 Rubric 评分。</small>
              </div>
              <input
                type="checkbox"
                className="switch-input"
                checked={judge}
                onChange={ev => setJudge(ev.target.checked)}
                disabled={busy}
              />
            </label>

            <details className="advanced-box">
              <summary>高级运行参数</summary>
              <div className="advanced-grid">
                <label className="form-field">
                  <span>并发度</span>
                  <input type="number" min="1" max="64" value={concurrency} onChange={ev => setConcurrency(ev.target.value)} disabled={busy} />
                </label>
                <label className="form-field">
                  <span>超时 (s)</span>
                  <input type="number" min="1" max="600" step="any" value={timeoutS} onChange={ev => setTimeoutS(ev.target.value)} disabled={busy} />
                </label>
                <label className="form-field">
                  <span>重试次数</span>
                  <input type="number" min="0" max="5" value={retries} onChange={ev => setRetries(ev.target.value)} disabled={busy} />
                </label>
              </div>
            </details>

            {error && <ErrorPanel message={error} />}
          </div>

          <div className="drawer-foot">
            <button className="btn quiet" type="button" onClick={onClose} disabled={busy}>取消</button>
            <button className="btn primary" type="submit" disabled={submitDisabled}>
              {busy ? <LoaderCircle size={15} className="spinner" /> : <Play size={14} />}
              {busy ? "创建中…" : "开始评测"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
