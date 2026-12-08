import { lazy, Suspense } from "react";
import { ArrowLeftRight, ArrowRight, GitCompareArrows, Play } from "lucide-react";
import { compareHref, isMeasured, issuesHref, runHref, useResource, type Comparison, type RunSummary } from "../api";
import { dateTime, duration, integer, money, percent } from "../format";
import { Empty, ErrorPanel, GateBadge, Loading, RunSelect } from "../ui";

const DimensionBars = lazy(() => import("../charts").then(module => ({ default: module.DimensionBars })));

const comparisonRows = [
  ["pass_rate", "任务通过率", "rate", "higher"],
  ["tool_accuracy", "工具准确率", "rate", "higher"],
  ["trajectory_pass_rate", "轨迹通过率", "rate", "higher"],
  ["quality_pass_rate", "质量通过率", "rate", "higher"],
  ["mean_latency_ms", "平均延迟", "time", "lower"],
  ["p95_latency_ms", "P95 延迟", "time", "lower"],
  ["input_tokens", "输入 Token", "count", "neutral"],
  ["output_tokens", "输出 Token", "count", "neutral"],
  ["estimated_cost_usd", "估算费用 (USD)", "cost", "lower"],
] as const;

type MetricFormat = (typeof comparisonRows)[number][2];
type Direction = (typeof comparisonRows)[number][3];

function metricValue(value: number | null | undefined, format: MetricFormat, delta = false) {
  if (value == null) return "—";
  const unsigned = Math.abs(value);
  let text: string;
  if (format === "rate") {
    text = delta
      ? (unsigned * 100).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + "pp"
      : percent(unsigned);
  } else if (format === "time") {
    text = duration(unsigned);
  } else if (format === "cost") {
    text = money(unsigned);
  } else {
    text = integer(unsigned);
  }
  return (delta && value > 0 ? "+" : value < 0 ? "−" : "") + text;
}

function deltaTone(diff: number | null | undefined, direction: Direction): string {
  if (diff == null || Math.abs(diff) < 1e-9 || direction === "neutral") return "";
  if (direction === "higher") return diff > 0 ? "gain" : "loss";
  return diff < 0 ? "gain" : "loss";
}

function ComparisonDetails({ comparison }: { comparison: Comparison }) {
  const { baseline, candidate } = comparison;
  if (!isMeasured(baseline) || !isMeasured(candidate)) {
    return <ErrorPanel message="所选运行缺少汇总指标。" />;
  }
  return (
    <div className="compare-layout">
      <section className="panel">
        <div className="section-head">
          <div>
            <h2>指标差异</h2>
            <p>变化量 = 候选值 − 基线值</p>
          </div>
        </div>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>指标</th>
                <th className="numeric">基线</th>
                <th className="numeric">候选</th>
                <th className="numeric">变化量</th>
              </tr>
            </thead>
            <tbody>
              {comparisonRows.map(([key, label, format, direction]) => {
                const difference = comparison.delta[key];
                const tone = deltaTone(difference, direction);
                return (
                  <tr key={key}>
                    <th scope="row">{label}</th>
                    <td className="numeric mono muted">{metricValue(baseline.metrics[key], format)}</td>
                    <td className="numeric mono">{metricValue(candidate.metrics[key], format)}</td>
                    <td className={"numeric mono " + tone}>{metricValue(difference, format, true)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="compare-foot">
          <a className="inline-link" href={runHref(baseline.id)}>查看基线用例<ArrowRight size={14} /></a>
          <a className="inline-link" href={issuesHref(candidate.id)}>查看候选未通过用例<ArrowRight size={14} /></a>
        </div>
      </section>
      <Suspense fallback={<Loading label="正在加载维度对比…" />}>
        <DimensionBars baseline={baseline} candidate={candidate} />
      </Suspense>
    </div>
  );
}

export function ComparePage({ runs, query, start }: { runs: RunSummary[]; query: URLSearchParams; start: () => void }) {
  const measured = runs.filter(isMeasured);
  const requestedBaseline = query.get("baseline");
  const candidateId = query.get("candidate") ?? measured.find(run => run.id !== requestedBaseline)?.id ?? "";
  const candidateHash = measured.find(run => run.id === candidateId)?.dataset_sha256;
  const baselineId = requestedBaseline
    ?? measured.find(run => run.id !== candidateId && run.dataset_sha256 === candidateHash)?.id
    ?? measured.find(run => run.id !== candidateId)?.id
    ?? "";
  const pair = Boolean(baselineId && candidateId && candidateId !== baselineId);
  const data = useResource<Comparison>(
    pair ? "/compare?" + new URLSearchParams({ baseline: baselineId, candidate: candidateId }) : null,
  );
  const options = [...measured];
  for (const run of data.data ? [data.data.baseline, data.data.candidate] : []) {
    if (isMeasured(run) && !options.some(option => option.id === run.id)) options.push(run);
  }
  const baseline = options.find(run => run.id === baselineId);
  const candidate = options.find(run => run.id === candidateId);

  if (!pair && (!baselineId || !candidateId)) {
    return (
      <section className="panel">
        <Empty
          title="需要至少两次已完成的评测"
          description={`当前已加载 ${measured.length} 次完成运行。可分别运行 demo 与 demo-regression 进行对比。`}
        >
          <button className="btn primary" onClick={start}><Play size={14} />新建评测</button>
        </Empty>
      </section>
    );
  }

  if (!pair) {
    return (
      <section className="panel">
        <Empty title="所选版本无法比较" description="请选择两次不同且已完成的运行。">
          <a className="btn quiet" href="#/compare">重新选择</a>
        </Empty>
      </section>
    );
  }

  return (
    <>
      {baseline && candidate && (
        <>
          <section className="panel pair-selector" aria-label="选择对比版本">
            <div className="pair-item">
              <RunSelect
                label="基线版本 (Baseline)"
                runs={options}
                value={baseline.id}
                disabledId={candidate.id}
                onChange={id => { window.location.hash = compareHref(id, candidate.id); }}
              />
              <div className="pair-meta">
                <span>{dateTime(baseline.created_at)}</span>
                {baseline.dataset && <span className="tag">{baseline.dataset}</span>}
                {baseline.is_subset && <span className="badge active">子集</span>}
                <GateBadge passed={baseline.metrics.gate_passed} />
              </div>
            </div>

            <button
              className="swap"
              onClick={() => { window.location.hash = compareHref(candidate.id, baseline.id); }}
              aria-label="交换基线和候选版本"
              title="交换基线和候选版本"
            >
              <ArrowLeftRight size={15} />
            </button>

            <div className="pair-item">
              <RunSelect
                label="候选版本 (Candidate)"
                runs={options}
                value={candidate.id}
                disabledId={baseline.id}
                onChange={id => { window.location.hash = compareHref(baseline.id, id); }}
              />
              <div className="pair-meta">
                <span>{dateTime(candidate.created_at)}</span>
                {candidate.dataset && <span className="tag">{candidate.dataset}</span>}
                {candidate.is_subset && <span className="badge active">子集</span>}
                <GateBadge passed={candidate.metrics.gate_passed} />
              </div>
            </div>
          </section>

          {baseline.dataset_sha256 !== candidate.dataset_sha256 && (
            <div className="notice" role="status">
              <GitCompareArrows size={16} />
              <span>两次运行的数据集或子集范围不同（SHA-256 不一致），指标对比仅供参考。</span>
            </div>
          )}
        </>
      )}

      {data.error && (
        <>
          <ErrorPanel message={data.error} retry={data.retry} />
          {(!baseline || !candidate) && (
            <a className="inline-link" href="#/compare">重新选择版本<ArrowRight size={14} /></a>
          )}
        </>
      )}
      {!data.data && !data.error && <Loading label="正在计算版本差异…" />}
      {data.data && <ComparisonDetails comparison={data.data} />}
    </>
  );
}
