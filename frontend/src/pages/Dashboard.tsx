import { lazy, Suspense } from "react";
import { ArrowRight, Play } from "lucide-react";
import { apiRun, isActive, isMeasured, runHref, useResource, type RunSummary } from "../api";
import { dateTime } from "../format";
import { Empty, ErrorPanel, FirstRun, Loading, MetricStrip, RunSelect, RunTable } from "../ui";

const TrendChart = lazy(() => import("../charts").then(module => ({ default: module.TrendChart })));
const DimensionBars = lazy(() => import("../charts").then(module => ({ default: module.DimensionBars })));

export function Dashboard({ runs, currentId, start }: { runs: RunSummary[]; currentId: string | null; start: () => void }) {
  const listed = runs.find(run => run.id === currentId);
  const historical = useResource<RunSummary>(currentId && !listed ? apiRun(currentId) : null, isActive);
  const requested = listed ?? historical.data;
  const measured = (historical.data ? [...runs, historical.data] : runs).filter(isMeasured);
  const selected = currentId ? measured.find(run => run.id === currentId) : measured[0];
  const history = selected
    ? measured.slice(measured.indexOf(selected)).filter(run => run.dataset_sha256 === selected.dataset_sha256).slice(0, 12).reverse()
    : [];
  const active = runs.filter(isActive);

  return (
    <>
      {runs.length === 0 && !currentId && <FirstRun onStart={start} />}

      {active.length > 0 && (
        <div className="active-banner">
          <span className="live-dot" aria-hidden="true" />
          <div>
            <strong>{active.length} 次评测正在进行</strong>
            <small>{active[0].version} · 已完成 {active[0].finished_cases} / {active[0].total_cases} 个用例</small>
          </div>
          <a className="inline-link" href={runHref(active[0].id)}>查看进度<ArrowRight size={14} /></a>
        </div>
      )}

      {currentId && !selected && (
        <>
          {historical.error && <ErrorPanel message={historical.error} retry={historical.retry} />}
          {!requested && !historical.error && <Loading label="正在读取所选运行…" />}
          {requested && (
            <section className="panel">
              <Empty title="该次运行暂无汇总指标" description={requested.version}>
                <a className="btn quiet" href={runHref(requested.id)}>查看运行详情</a>
              </Empty>
            </section>
          )}
        </>
      )}

      {selected && (
        <>
          <div className="page-bar">
            <div className="page-bar-title">
              <h1>{selected.version}</h1>
              <span className="tag">{selected.agent}</span>
              <span className="page-bar-sub">完成于 {dateTime(selected.completed_at)}</span>
            </div>
            <div className="page-bar-actions">
              <RunSelect
                label="切换运行"
                value={selected.id}
                runs={measured}
                onChange={id => { window.location.hash = "/?run=" + encodeURIComponent(id); }}
              />
              <a className="btn quiet" href={runHref(selected.id)}>
                运行详情<ArrowRight size={14} />
              </a>
            </div>
          </div>

          <section className="panel">
            <MetricStrip metrics={selected.metrics} />
          </section>

          <Suspense fallback={<Loading label="正在加载图表…" />}>
            <div className="chart-layout">
              <TrendChart runs={history} />
              <DimensionBars candidate={selected} />
            </div>
          </Suspense>
        </>
      )}

      {runs.length > 0 && !currentId && !selected && active.length === 0 && (
        <section className="panel">
          <Empty title="暂无已完成的评测" description="可以在运行记录中排查失败原因，或重新启动一次评测。">
            <button className="btn primary" onClick={start}><Play size={14} />新建评测</button>
          </Empty>
        </section>
      )}

      {runs.length > 0 && (
        <section className="panel">
          <div className="section-head">
            <h2>最近运行</h2>
            <a className="inline-link" href="#/runs">全部记录<ArrowRight size={14} /></a>
          </div>
          <RunTable runs={runs.slice(0, 6)} />
        </section>
      )}
    </>
  );
}
