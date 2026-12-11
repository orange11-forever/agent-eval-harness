import { useEffect, useId, useMemo, useRef, useState } from "react";
import { init, use, type ECharts, type EChartsCoreOption } from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { RunMetrics, RunSummary } from "./api";
import { dimensions, duration, integer, percent, shortId } from "./format";
import { useTheme } from "./theme";

use([LineChart, GridComponent, TooltipComponent, CanvasRenderer]);

const chartFont = 'Inter, -apple-system, "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
type Measured = RunSummary & { metrics: RunMetrics };

function Plot({ option, label, className }: { option: EChartsCoreOption; label: string; className: string }) {
  const box = useRef<HTMLDivElement>(null);
  const instance = useRef<ECharts | null>(null);
  useEffect(() => {
    const host = box.current!;
    const chart = init(host, undefined, { renderer: "canvas" });
    instance.current = chart;
    const observer = new ResizeObserver(() => {
      if (host.clientWidth && host.clientHeight) chart.resize();
    });
    observer.observe(host);
    return () => { observer.disconnect(); chart.dispose(); instance.current = null; };
  }, []);
  useEffect(() => {
    instance.current?.setOption({ ...option, animation: false, textStyle: { fontFamily: chartFont } }, { notMerge: true });
  }, [option]);
  return <div ref={box} className={className} role="img" aria-label={label} />;
}

type TrendType = "pass" | "latency" | "tokens";
const trendTypes: { id: TrendType; name: string }[] = [
  { id: "pass", name: "通过率" },
  { id: "latency", name: "延迟" },
  { id: "tokens", name: "Token" },
];

function trendValues(run: Measured, type: TrendType) {
  const metrics = run.metrics;
  if (type === "pass") return [metrics.pass_rate * 100, run.min_pass_rate * 100];
  if (type === "latency") return [metrics.mean_latency_ms, metrics.p95_latency_ms];
  return [metrics.input_tokens, metrics.output_tokens];
}

function trendFormat(value: number | null, type: TrendType) {
  if (value == null) return "—";
  if (type === "pass") return percent(value / 100);
  return type === "latency" ? duration(value) : integer(value);
}

const legendNames: Record<TrendType, [string, string]> = {
  pass: ["实际通过率", "门禁阈值"],
  latency: ["平均延迟", "P95 延迟"],
  tokens: ["输入 Token", "输出 Token"],
};

export function TrendChart({ runs }: { runs: Measured[] }) {
  const { theme } = useTheme();
  const [type, setType] = useState<TrendType>("pass");
  const labelId = useId();
  const names = legendNames[type];

  const option = useMemo<EChartsCoreOption>(() => {
    const dark = theme === "dark";
    const primary = dark ? "#60a5fa" : "#2563eb";
    const secondary = dark ? "#71717a" : "#a1a1aa";
    const axisColor = dark ? "#71717a" : "#71717a";
    const splitColor = dark ? "#27272a" : "#f0f0f2";
    const surfaceBg = dark ? "#111113" : "#ffffff";
    const tooltipBg = dark ? "#18181b" : "#ffffff";
    const tooltipBorder = dark ? "#27272a" : "#e4e4e7";
    const tooltipText = dark ? "#fafafa" : "#09090b";

    const points = runs.map(run => trendValues(run, type));
    const colors = [primary, secondary];

    return {
      grid: { top: 14, right: 16, bottom: 28, left: type === "tokens" ? 48 : 44, containLabel: false },
      tooltip: {
        trigger: "axis",
        confine: true,
        backgroundColor: tooltipBg,
        borderColor: tooltipBorder,
        borderWidth: 1,
        textStyle: { color: tooltipText, fontSize: 12 },
        axisPointer: { type: "line", lineStyle: { color: splitColor, width: 1 } },
        valueFormatter: (value: number | null) => trendFormat(value, type),
      },
      xAxis: {
        type: "category",
        data: runs.map(run => run.version + " · " + shortId(run.id)),
        boundaryGap: true,
        axisTick: { show: false },
        axisLine: { lineStyle: { color: splitColor } },
        axisLabel: {
          color: axisColor,
          margin: 10,
          fontSize: 11,
          hideOverlap: true,
          formatter: (_: string, index: number) => {
            const value = runs[index].version;
            return value.length > 14 ? value.slice(0, 13) + "…" : value;
          },
        },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: type === "pass" ? 100 : undefined,
        splitNumber: 4,
        minInterval: type === "tokens" ? 1 : undefined,
        splitLine: { lineStyle: { color: splitColor, type: "solid" } },
        axisLabel: {
          color: axisColor,
          fontSize: 11,
          formatter: (value: number) => (type === "pass" ? value + "%" : String(value)),
        },
      },
      series: names.map((name, index) => ({
        type: "line",
        name,
        data: points.map(point => point[index]),
        color: colors[index],
        showSymbol: runs.length <= 16,
        symbol: "circle",
        symbolSize: index === 0 ? 6 : 4,
        lineStyle: { color: colors[index], width: index === 0 ? 2 : 1.5, type: index === 0 ? "solid" : "dashed" },
        itemStyle: { color: surfaceBg, borderColor: colors[index], borderWidth: 2 },
        areaStyle: index === 0
          ? { color: dark ? "rgba(96, 165, 250, 0.08)" : "rgba(37, 99, 235, 0.06)" }
          : undefined,
        z: index === 0 ? 4 : 3,
      })),
    };
  }, [runs, type, names, theme]);

  return (
    <figure className="panel trend-panel" aria-labelledby={labelId}>
      <div className="chart-head">
        <div>
          <h2 id={labelId}>运行趋势</h2>
          <p>同一评测集，最近 {runs.length} 次已完成运行</p>
        </div>
        <div className="seg" aria-label="趋势指标">
          {trendTypes.map(item => (
            <button key={item.id} aria-pressed={item.id === type} onClick={() => setType(item.id)}>
              {item.name}
            </button>
          ))}
        </div>
      </div>
      <div className="chart-legend">
        <span><i className="line-key" />{names[0]}</span>
        <span><i className="line-key dashed" />{names[1]}</span>
        {type === "latency" && <small>单位 ms</small>}
      </div>
      <Plot option={option} label={names.join("与") + "的历史趋势。详细数值可展开图表数据。"} className="trend-canvas" />
      <details className="chart-data">
        <summary>展开原始数据</summary>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>运行版本</th>
                {names.map(name => <th key={name} className="numeric">{name}</th>)}
              </tr>
            </thead>
            <tbody>
              {runs.map(run => (
                <tr key={run.id}>
                  <td>{run.version} <small className="code">{shortId(run.id)}</small></td>
                  {trendValues(run, type).map((value, i) => (
                    <td key={i} className="numeric">{trendFormat(value, type)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

function formatDeltaPp(diff: number) {
  const abs = Math.abs(diff * 100).toLocaleString("zh-CN", { maximumFractionDigits: 1 });
  if (Math.abs(diff) < 0.0005) return "0pp";
  return (diff > 0 ? "+" : "−") + abs + "pp";
}

export function DimensionBars({ candidate, baseline }: { candidate: Measured; baseline?: Measured }) {
  const labelId = useId();
  return (
    <figure className="panel dim-panel" aria-labelledby={labelId}>
      <div className="chart-head">
        <div>
          <h2 id={labelId}>评测维度</h2>
          <p>{baseline ? "基线与候选各维度达成率对比" : "四项核心维度的通过率与准确率"}</p>
        </div>
      </div>
      <div className="dim-list">
        {dimensions.map(dim => {
          const candVal = candidate.metrics[dim.key];
          const baseVal = baseline?.metrics[dim.key];
          const diff = baseline && candVal != null && baseVal != null ? candVal - baseVal : null;
          const deltaTone = diff == null ? "" : Math.abs(diff) < 0.0005 ? "flat" : diff > 0 ? "gain" : "loss";
          const singleTone = !baseline && candVal != null
            ? (candVal >= candidate.min_pass_rate ? "good" : "bad")
            : "";

          return (
            <div key={dim.key} className="dim-item">
              <div className="dim-head">
                <span className="dim-label">{dim.label}</span>
                <span className="dim-vals">
                  {baseline && <span className="dim-val base">{percent(baseVal)}</span>}
                  {baseline && <span className="muted">→</span>}
                  <span className="dim-val">{percent(candVal)}</span>
                  {diff !== null && <span className={"dim-delta " + deltaTone}>{formatDeltaPp(diff)}</span>}
                </span>
              </div>
              <div className="dim-tracks">
                {baseline && (
                  <div className="bar-track" aria-hidden="true">
                    <div className="bar-fill base" style={{ width: baseVal != null ? `${Math.max(0, Math.min(100, baseVal * 100))}%` : "0%" }} />
                  </div>
                )}
                <div className="bar-track" aria-hidden="true">
                  <div
                    className={"bar-fill " + singleTone}
                    style={{ width: candVal != null ? `${Math.max(0, Math.min(100, candVal * 100))}%` : "0%" }}
                  />
                </div>
              </div>
            </div>
          );
        })}
      </div>
      {baseline && (
        <div className="dim-legend">
          <span><i className="swatch base" />基线 · {baseline.version}</span>
          <span><i className="swatch cand" />候选 · {candidate.version}</span>
        </div>
      )}
    </figure>
  );
}
