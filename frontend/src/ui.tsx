import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  AlertCircle, ArrowRight, Check, ChevronRight, Inbox,
  LoaderCircle, Play, RotateCw, X,
} from "lucide-react";
import {
  caseHref, isActive, request, runHref, useResource,
  type Agent, type CaseStatus, type CaseSummary,
  type RunForm, type RunMetrics, type RunStatus, type RunSummary,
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
        <dd>{milliseconds(metrics.mean_latency_ms)}<em>ms</em></dd>
        <small>P95 {duration(metrics.p95_latency_ms)}</small>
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
                <small className="code">{run.agent} · {shortId(run.id)}</small>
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

export function NewRunDrawer({ onClose, onCreated }: { onClose: () => void; onCreated: (run: RunSummary) => void }) {
  const submitting = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const targetsResource = useResource<TargetSummary[]>("/targets");
  const targets = targetsResource.data ?? fallbackTargets;
  const [agent, setAgent] = useState<Agent>("demo");
  const [version, setVersion] = useState("demo-v1");
  const [versionTouched, setVersionTouched] = useState(false);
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
            <button className="btn primary" type="submit" disabled={busy || targetsError || selectedUnconfigured}>
              {busy ? <LoaderCircle size={15} className="spinner" /> : <Play size={14} />}
              {busy ? "创建中…" : "开始评测"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
