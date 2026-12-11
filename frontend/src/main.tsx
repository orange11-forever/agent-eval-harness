import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity, ArrowRight, ChevronRight, Database, GitCompareArrows,
  LayoutDashboard, Layers3, Menu, Moon, Plus, RefreshCw, Sun, X,
} from "lucide-react";
import { hasActive, isActive, runHref, useResource, useRoute, type RunPreset, type RunSummary } from "./api";
import { percent, shortId } from "./format";
import { ComparePage } from "./pages/Comparison";
import { Dashboard } from "./pages/Dashboard";
import { DatasetsPage } from "./pages/Datasets";
import { RunPage, RunsPage } from "./pages/Runs";
import { TraceReplay } from "./pages/TraceReplay";
import { useTheme } from "./theme";
import { Empty, ErrorPanel, Loading, NewRunDrawer } from "./ui";
import "./styles.css";

const navigation = [
  { href: "#/", segment: "", label: "评测概览", icon: LayoutDashboard },
  { href: "#/runs", segment: "runs", label: "运行记录", icon: Layers3 },
  { href: "#/datasets", segment: "datasets", label: "数据集", icon: Database },
  { href: "#/compare", segment: "compare", label: "版本对比", icon: GitCompareArrows },
];

function dotTone(run: RunSummary): string {
  if (isActive(run)) return "active";
  if (run.status === "failed") return "bad";
  if (run.metrics) return run.metrics.gate_passed ? "good" : "bad";
  return "";
}

function App() {
  const route = useRoute();
  const { theme, toggle: toggleTheme } = useTheme();
  const [creating, setCreating] = useState(false);
  const [runPreset, setRunPreset] = useState<RunPreset | undefined>(undefined);
  const [menuOpen, setMenuOpen] = useState(false);
  const [revision, setRevision] = useState(0);
  const runs = useResource<RunSummary[]>("/runs", hasActive, revision);
  const items = runs.data || [];
  const [section, runId, nested, caseId] = route.parts;
  const trace = section === "runs" && nested === "cases" && Boolean(caseId) && route.parts.length === 4;
  const detail = section === "runs" && Boolean(runId) && route.parts.length === 2;
  const datasetsRoute = section === "datasets" && route.parts.length <= 2;
  const datasetId = section === "datasets" ? route.parts[1] : undefined;
  const historyRoute = section === "runs" && route.parts.length === 1;
  const summaryRoute = (!section || section === "compare") && route.parts.length <= 1;

  const openCreate = () => { setRunPreset(undefined); setMenuOpen(false); setCreating(true); };
  const openCreateWithPreset = (preset: RunPreset) => { setRunPreset(preset); setMenuOpen(false); setCreating(true); };
  const closeCreate = () => { setCreating(false); setRunPreset(undefined); };
  const previousPath = useRef(route.pathname);

  useEffect(() => {
    setMenuOpen(false);
    window.scrollTo({ top: 0 });
    if (previousPath.current !== route.pathname) {
      document.getElementById("main-content")?.focus({ preventScroll: true });
      previousPath.current = route.pathname;
    }
    const view = trace
      ? "用例轨迹"
      : detail
        ? "运行详情"
        : datasetsRoute && datasetId
          ? `数据集 · ${datasetId}`
          : navigation.find(item => item.segment === (section || ""))?.label ?? "页面不存在";
    document.title = view + " · Eval Harness";
  }, [route.pathname, trace, detail, datasetsRoute, datasetId, section]);

  useEffect(() => {
    function onKeyDown(ev: KeyboardEvent) {
      if (creating || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const target = ev.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) {
        return;
      }
      if (ev.key === "n" || ev.key === "N") {
        ev.preventDefault();
        setRunPreset(undefined);
        setCreating(true);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [creating]);

  function created(run: RunSummary) {
    setCreating(false);
    setRunPreset(undefined);
    setRevision(value => value + 1);
    window.location.hash = runHref(run.id);
  }

  const activeRun = runId ? items.find(r => r.id === runId) : undefined;

  return (
    <div className="app-shell">
      <a
        className="skip"
        href="#main-content"
        onClick={ev => { ev.preventDefault(); document.getElementById("main-content")?.focus(); }}
      >
        跳至主要内容
      </a>

      {menuOpen && <div className="sidebar-backdrop" onClick={() => setMenuOpen(false)} aria-hidden="true" />}

      <aside className={"sidebar" + (menuOpen ? " open" : "")} aria-label="侧边导航">
        <div className="sidebar-brand-row">
          <a className="brand" href="#/" aria-label="Eval Harness 首页">
            <span className="brand-mark"><Activity size={14} strokeWidth={2.4} /></span>
            <span>Eval Harness</span>
          </a>
          <span className="brand-tag">v0.1</span>
        </div>

        <button className="btn primary sidebar-cta" onClick={openCreate}>
          <span className="sidebar-cta-left"><Plus size={15} />新建评测</span>
          <span className="kbd" aria-hidden="true">N</span>
        </button>

        <nav className="sidebar-nav" aria-label="主导航">
          {navigation.map(({ href, segment, label, icon: Icon }) => {
            const current = segment === (section || "") && !detail && !trace;
            return (
              <a key={href} href={href} aria-current={current ? "page" : undefined}>
                <Icon size={15} aria-hidden="true" />
                <span>{label}</span>
              </a>
            );
          })}
        </nav>

        <div className="sidebar-section">
          <div className="sidebar-heading">最近运行</div>
          {items.length === 0 ? (
            <p className="muted" style={{ fontSize: 12, padding: "4px 8px" }}>暂无记录</p>
          ) : (
            items.slice(0, 6).map(run => (
              <a
                key={run.id}
                className="sidebar-run"
                href={runHref(run.id)}
                aria-current={runId === run.id ? "page" : undefined}
              >
                <span className={"status-dot " + dotTone(run)} aria-hidden="true" />
                <span className="sidebar-run-name">{run.version}</span>
                <span className="sidebar-run-rate">
                  {run.metrics ? percent(run.metrics.pass_rate) : isActive(run) ? `${run.finished_cases}/${run.total_cases}` : "—"}
                </span>
              </a>
            ))
          )}
        </div>

        <div className="sidebar-footer">
          <div className="connection">
            <i className={runs.error ? "offline" : runs.data ? "online" : ""} />
            <span>{runs.error ? "API 异常" : runs.data ? "API 正常" : "连接中"}</span>
          </div>
          <div className="sidebar-tools">
            <button
              className="icon-btn bare"
              aria-label="刷新运行记录"
              title="刷新运行记录"
              onClick={() => setRevision(value => value + 1)}
              disabled={runs.loading}
            >
              <RefreshCw size={14} />
            </button>
            <button
              className="icon-btn bare"
              aria-label={theme === "dark" ? "切换浅色模式" : "切换深色模式"}
              title={theme === "dark" ? "切换浅色模式" : "切换深色模式"}
              onClick={toggleTheme}
            >
              {theme === "dark" ? <Sun size={14} /> : <Moon size={14} />}
            </button>
          </div>
        </div>
      </aside>

      <div className="shell-main">
        <header className="topbar">
          <div className="topbar-left">
            <button
              className="icon-btn bare mobile-menu-btn"
              aria-label={menuOpen ? "关闭导航" : "打开导航"}
              onClick={() => setMenuOpen(v => !v)}
            >
              {menuOpen ? <X size={17} /> : <Menu size={17} />}
            </button>
            <div className="topbar-crumbs">
              {trace ? (
                <>
                  <a href="#/runs">运行记录</a>
                  <ChevronRight size={13} />
                  <a href={runHref(runId)}>{activeRun?.version ?? shortId(runId)}</a>
                  <ChevronRight size={13} />
                  <strong className="mono">{caseId}</strong>
                </>
              ) : detail ? (
                <>
                  <a href="#/runs">运行记录</a>
                  <ChevronRight size={13} />
                  <strong>{activeRun?.version ?? shortId(runId)}</strong>
                </>
              ) : datasetsRoute && datasetId ? (
                <>
                  <a href="#/datasets">数据集</a>
                  <ChevronRight size={13} />
                  <strong className="mono">{datasetId}</strong>
                </>
              ) : (
                <strong>{navigation.find(item => item.segment === (section || ""))?.label ?? "页面不存在"}</strong>
              )}
            </div>
          </div>

          <div className="topbar-right">
            {items.some(isActive) && (
              <span className="badge active"><i />评测进行中</span>
            )}
          </div>
        </header>

        <main id="main-content" tabIndex={-1} className="main-frame">
          {historyRoute && <RunsPage activeRuns={hasActive(items)} revision={revision} start={openCreate} />}
          {summaryRoute && runs.error && <ErrorPanel message={runs.error} retry={runs.retry} />}
          {summaryRoute && !runs.data && !runs.error && <Loading />}
          {summaryRoute && runs.data && (
            !section
              ? <Dashboard runs={items} currentId={route.query.get("run")} start={openCreate} />
              : <ComparePage runs={items} query={route.query} start={openCreate} />
          )}
          {detail && <RunPage key={runId} id={runId} runs={items} issuesOnly={route.query.get("status") === "issues"} />}
          {trace && <TraceReplay key={runId + "/" + caseId} id={runId} caseId={caseId} query={route.query} drawerOpen={creating} />}
          {datasetsRoute && <DatasetsPage selectedId={datasetId} onStartWithPreset={openCreateWithPreset} />}
          {!summaryRoute && !historyRoute && !detail && !trace && !datasetsRoute && (
            <section className="panel">
              <Empty title="页面不存在" description="可以从侧边栏进入概览、运行记录、数据集或版本对比。">
                <a className="btn quiet" href="#/">返回概览<ArrowRight size={14} /></a>
              </Empty>
            </section>
          )}
        </main>
      </div>

      {creating && <NewRunDrawer onClose={closeCreate} onCreated={created} initialPreset={runPreset} />}
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
