import { useCallback, useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, GitCompareArrows, Search } from "lucide-react";
import {
  apiRun, compareHref, hasActive, isActive, isMeasured, issuesHref, runHref,
  useResource, type Persona, type Run, type RunHistoryPage, type RunSummary,
} from "../api";
import { dateTime, integer, percent } from "../format";
import {
  CaseTable, Empty, ErrorPanel, FirstRun, GateBadge, Loading,
  MetricStrip, ProgressLine, RunBadge, RunTable,
} from "../ui";

function SearchBox({ value, onChange, label }: { value: string; onChange: (value: string) => void; label: string }) {
  return (
    <label className="search-box">
      <Search size={14} aria-hidden="true" />
      <input
        type="search"
        aria-label={label}
        placeholder={label}
        value={value}
        onChange={e => onChange(e.target.value)}
      />
    </label>
  );
}

function Pager({ page, total, pageSize, onPage }: { page: number; total: number; pageSize: number; onPage: (page: number) => void }) {
  const pages = Math.ceil(total / pageSize);
  if (pages < 2) return null;
  return (
    <nav className="pager" aria-label="结果分页">
      <small>共 {integer(total)} 条</small>
      <button className="icon-btn" onClick={() => onPage(page - 1)} aria-label="上一页" disabled={page <= 0}>
        <ChevronLeft size={15} />
      </button>
      <span className="mono">{page + 1} / {pages}</span>
      <button className="icon-btn" onClick={() => onPage(page + 1)} aria-label="下一页" disabled={page + 1 >= pages}>
        <ChevronRight size={15} />
      </button>
    </nav>
  );
}

const statusTabs = [
  { value: "", label: "全部" },
  { value: "active", label: "运行中" },
  { value: "completed", label: "已完成" },
  { value: "failed", label: "失败" },
] as const;

const historyPageSize = 15;

export function RunsPage({ activeRuns, revision, start }: { activeRuns: boolean; revision: number; start: () => void }) {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<(typeof statusTabs)[number]["value"]>("");
  const [page, setPage] = useState(0);
  const term = search.trim();
  const params = new URLSearchParams({ limit: String(historyPageSize), offset: String(page * historyPageSize) });
  if (term) params.set("q", term);
  if (status) params.set("status", status);
  const poll = useCallback((result: RunHistoryPage) => activeRuns || hasActive(result.items), [activeRuns]);
  const history = useResource<RunHistoryPage>("/runs/history?" + params.toString(), poll, revision);
  const result = history.data;
  // As active runs finish, the last page of a status filter can disappear.
  useEffect(() => {
    if (result && !result.items.length && page > 0) {
      setPage(Math.max(0, Math.ceil(result.total / historyPageSize) - 1));
    }
  }, [page, result]);

  if (result?.total === 0 && !term && !status && !history.error) return <FirstRun onStart={start} />;

  return (
    <section className="panel">
      <div className="filters">
        <div className="seg" role="group" aria-label="运行状态筛选">
          {statusTabs.map(tab => (
            <button
              key={tab.value || "all"}
              aria-pressed={status === tab.value}
              onClick={() => { setStatus(tab.value); setPage(0); }}
            >
              {tab.label}
            </button>
          ))}
        </div>
        <SearchBox
          label="搜索版本、Agent、数据集或 ID"
          value={search}
          onChange={v => { setSearch(v); setPage(0); }}
        />
      </div>
      {history.error && <ErrorPanel message={history.error} retry={history.retry} />}
      {!result && !history.error && <Loading />}
      {result && (result.items.length > 0 ? (
        <>
          <RunTable runs={result.items} />
          <Pager page={page} total={result.total} pageSize={historyPageSize} onPage={setPage} />
        </>
      ) : page === 0 && (
        <Empty title="没有匹配的运行" description="尝试清空关键词或切换状态筛选。">
          <button className="btn quiet" onClick={() => { setSearch(""); setStatus(""); setPage(0); }}>清除筛选</button>
        </Empty>
      ))}
    </section>
  );
}

function RunCases({ run, issuesOnly }: { run: Run; issuesOnly: boolean }) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const failed = run.cases.filter(item => item.status !== "passed");
  const term = query.trim().toLowerCase();
  const list = (issuesOnly ? failed : run.cases).filter(item =>
    [item.title, item.case_id, item.category].some(value => value.toLowerCase().includes(term)),
  );
  const current = Math.min(page, Math.max(0, Math.ceil(list.length / 20) - 1));

  return (
    <section className="panel">
      <div className="section-head">
        <h2>用例结果</h2>
        <span className="count">{run.cases.length} cases</span>
      </div>
      {run.cases.length === 0 ? (
        <Empty
          title={isActive(run) ? "等待用例结果" : "暂无用例结果"}
          description={isActive(run) ? "执行完成的用例会自动刷新显示。" : "此次运行没有记录用例结果。"}
        />
      ) : (
        <>
          <div className="filters">
            <div className="seg" aria-label="用例状态筛选">
              <a href={runHref(run.id)} aria-current={!issuesOnly ? "true" : undefined} onClick={() => setPage(0)}>
                全部 {run.cases.length}
              </a>
              <a href={issuesHref(run.id)} aria-current={issuesOnly ? "true" : undefined} onClick={() => setPage(0)}>
                未通过 {failed.length}
              </a>
            </div>
            <SearchBox label="搜索用例、ID 或类别" value={query} onChange={v => { setQuery(v); setPage(0); }} />
          </div>
          {list.length ? (
            <>
              <CaseTable runId={run.id} cases={list.slice(current * 20, (current + 1) * 20)} />
              <Pager page={current} pageSize={20} total={list.length} onPage={setPage} />
            </>
          ) : (
            <Empty
              title={issuesOnly && !failed.length ? "所有已记录用例均通过" : "没有匹配的用例"}
              description={issuesOnly && !failed.length ? "切换到全部用例可查看每条执行轨迹。" : "尝试调整搜索关键词。"}
            />
          )}
        </>
      )}
    </section>
  );
}

const personaLabels: Record<Persona, string> = {
  normal: "常规",
  ambiguous: "追问",
  boundary: "边界",
};

function subsetSummaryText(run: Run): string | null {
  const opts = run.options;
  if (!opts) return null;
  const parts: string[] = [];
  if (opts.categories?.length) parts.push(`分类: ${opts.categories.join(", ")}`);
  if (opts.tags?.length) parts.push(`标签: ${opts.tags.join(", ")}`);
  if (opts.personas?.length) {
    parts.push(`画像: ${opts.personas.map(p => personaLabels[p] ?? p).join(", ")}`);
  }
  if (opts.case_ids?.length) parts.push(`用例: ${integer(opts.case_ids.length)} 条`);
  return parts.length > 0 ? parts.join(" / ") : null;
}

export function RunPage({ id, runs, issuesOnly }: { id: string; runs: RunSummary[]; issuesOnly: boolean }) {
  const data = useResource<Run>(apiRun(id), isActive);
  const run = data.data;
  const baseline = run && isMeasured(run)
    ? runs.find(r => r.id !== run.id && isMeasured(r) && r.dataset_sha256 === run.dataset_sha256)
      ?? runs.find(r => r.id !== run.id && isMeasured(r))
    : undefined;
  const subsetSummary = run ? subsetSummaryText(run) : null;
  const datasetLabel = run ? (run.dataset ?? run.options?.dataset ?? "默认") : "默认";

  return (
    <>
      {!run && !data.error && <Loading />}
      {data.error && <ErrorPanel message={data.error} retry={data.retry} />}
      {run && (
        <>
          <div className="page-bar">
            <div className="page-bar-title">
              <h1>{run.version}</h1>
              <span className="tag">{run.agent}</span>
              {run.dataset && <span className="tag">{run.dataset}</span>}
              {run.is_subset && <span className="badge active">子集</span>}
              <RunBadge status={run.status} />
              {run.metrics && <GateBadge passed={run.metrics.gate_passed} />}
              <span className="page-bar-sub">{dateTime(run.created_at)}</span>
            </div>
            <div className="page-bar-actions">
              {baseline && (
                <a className="btn quiet" href={compareHref(baseline.id, run.id)}>
                  <GitCompareArrows size={14} />与 {baseline.version} 对比
                </a>
              )}
            </div>
          </div>

          {isActive(run) && <ProgressLine run={run} />}
          {run.error && (
            <div className="failure-note" role="alert">
              <strong>运行错误</strong>
              <p>{run.error}</p>
            </div>
          )}

          {run.metrics && (
            <section className="panel">
              <MetricStrip metrics={run.metrics} />
            </section>
          )}

          <RunCases run={run} issuesOnly={issuesOnly} />

          <section className="panel">
            <div className="section-head">
              <h2>运行配置与元数据</h2>
              <span className="count">{run.id}</span>
            </div>
            <dl className="meta-grid">
              <div><dt>门禁阈值</dt><dd className="mono">{percent(run.min_pass_rate)}</dd></div>
              <div><dt>完成时间</dt><dd className="mono">{dateTime(run.completed_at)}</dd></div>
              <div><dt>数据集</dt><dd className="mono">{datasetLabel}</dd></div>
              {subsetSummary && <div><dt>子集筛选</dt><dd>{subsetSummary}</dd></div>}
              {run.options && (
                <>
                  <div><dt>LLM 裁判</dt><dd className="mono">{run.options.judge === "llm" ? "已启用" : "关闭"}</dd></div>
                  <div><dt>并发 / 超时 / 重试</dt><dd className="mono">{run.options.concurrency} / {run.options.timeout_s}s / {run.options.retries}</dd></div>
                </>
              )}
              <div><dt>数据集 SHA-256</dt><dd className="code">{run.dataset_sha256.slice(0, 24)}…</dd></div>
            </dl>
          </section>
        </>
      )}
    </>
  );
}
