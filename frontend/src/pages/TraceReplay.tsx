import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle, ArrowDownRight, ArrowUpRight, ChevronLeft, ChevronRight,
  Clock3, ListTree, Pause, Play, Wrench,
} from "lucide-react";
import { apiCase, caseHref, useResource, type CaseResult, type TraceStep } from "../api";
import { duration, integer, percent, stepLabels } from "../format";
import { JsonCode } from "../jsonView";
import { stepInterval } from "../traceTiming";
import { CaseBadge, Empty, ErrorPanel, Loading } from "../ui";

const stepIcons = {
  prompt: ArrowDownRight,
  decision: ListTree,
  tool: Wrench,
  response: ArrowUpRight,
  error: AlertTriangle,
};

const tokenSources = { reported: "服务报告", estimated: "估算", none: "无记录" };
const contentLabels = { prompt: "输入提示", decision: "公开摘要", tool: "记录内容", response: "公开回复", error: "错误信息" };
const turnChecks: Record<string, string> = { regex: "回复正则匹配", schema: "输出结构校验", response: "公开回复记录" };

function turnScoreLabel(name: string) {
  const match = /^turn_([1-9]\d*)_(regex|schema|response)$/.exec(name);
  return match ? `第 ${match[1]} 轮 · ${turnChecks[match[2]]}` : null;
}

function StepDetail({ step, startMs, position, total }: { step: TraceStep; startMs: number; position: number; total: number }) {
  const Icon = stepIcons[step.kind];
  const jsonResponse = step.kind === "response" && step.content_format === "json";
  return (
    <article className="step-detail" aria-label="当前步骤详情">
      <div className="step-detail-head">
        <div className="step-detail-title">
          <span className={"step-symbol " + step.kind}><Icon size={16} /></span>
          <div>
            <h3>{stepLabels[step.kind]}</h3>
            <small className="mono">Step {position + 1} / {total}</small>
          </div>
        </div>
        {step.tool && (
          <span className="tool-pill"><Wrench size={13} />{step.tool.name}</span>
        )}
      </div>

      <dl className="step-meta">
        {step.turn != null && <div><dt>对话轮次</dt><dd>第 {step.turn} 轮</dd></div>}
        <div><dt>执行者</dt><dd className="mono">{step.actor}</dd></div>
        <div><dt>尝试次数</dt><dd>第 {step.attempt} 次</dd></div>
        <div><dt>开始偏移</dt><dd className="mono">+{duration(startMs)}</dd></div>
        <div><dt>步骤耗时</dt><dd className="mono">{duration(step.duration_ms)}</dd></div>
        <div>
          <dt>Token (入/出)</dt>
          <dd className="mono">{integer(step.input_tokens)} / {integer(step.output_tokens)} · {tokenSources[step.token_source]}</dd>
        </div>
      </dl>

      {step.content && (
        <JsonCode
          label={jsonResponse ? "公开回复 (JSON)" : contentLabels[step.kind]}
          value={step.content}
          formattedJson={jsonResponse}
          error={step.kind === "error"}
        />
      )}

      {step.tool && (
        <>
          <JsonCode label="工具参数" value={step.tool.arguments} />
          <JsonCode label="工具返回值" value={step.tool.result} />
          {step.tool.error && <JsonCode label="工具错误" value={step.tool.error} error />}
        </>
      )}

      {!step.content && !step.tool && <p className="muted">此步骤未记录正文。</p>}
    </article>
  );
}

function Replay({
  result,
  runId,
  query,
  drawerOpen,
}: {
  result: CaseResult;
  runId: string;
  query: URLSearchParams;
  drawerOpen: boolean;
}) {
  const steps = useMemo(
    () => [...result.steps].sort((a, b) => a.attempt - b.attempt || a.index - b.index),
    [result.steps],
  );
  const intervals = useMemo(
    () => steps.map(step => stepInterval(step, result.duration_ms)),
    [steps, result.duration_ms],
  );
  const totalSpan = useMemo(() => {
    let maxEnd = result.duration_ms || 0;
    for (const [, end] of intervals) {
      if (end > maxEnd) maxEnd = end;
    }
    return maxEnd > 0 ? maxEnd : 1;
  }, [intervals, result.duration_ms]);

  const requested = query.get("step");
  const attempt = query.get("attempt");
  const initial = requested === null
    ? 0
    : Math.max(0, steps.findIndex(step => String(step.index) === requested && (attempt === null || String(step.attempt) === attempt)));

  const [position, setPosition] = useState(initial);
  const [playing, setPlaying] = useState(false);
  const current = Math.min(position, Math.max(steps.length - 1, 0));

  useEffect(() => { setPosition(initial); setPlaying(false); }, [initial]);

  const choose = useCallback((index: number) => {
    const clamped = Math.max(0, Math.min(index, steps.length - 1));
    setPosition(clamped);
    const step = steps[clamped];
    if (!step) return;
    const href = caseHref(runId, result.case_id) + "?" + new URLSearchParams({ step: String(step.index), attempt: String(step.attempt) });
    window.history.replaceState(null, "", href);
  }, [steps, runId, result.case_id]);

  useEffect(() => {
    if (!playing) return;
    if (current >= steps.length - 1) { setPlaying(false); return; }
    const timer = setTimeout(() => choose(current + 1), 1500);
    return () => clearTimeout(timer);
  }, [playing, current, steps.length, choose]);

  const manual = useCallback((next: number) => {
    setPlaying(false);
    choose(next);
  }, [choose]);

  const togglePlay = useCallback(() => {
    if (steps.length < 2) return;
    if (!playing && current === steps.length - 1) choose(0);
    setPlaying(prev => !prev);
  }, [playing, current, steps.length, choose]);

  useEffect(() => {
    if (drawerOpen || steps.length === 0) return;
    function onKey(ev: KeyboardEvent) {
      if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const target = ev.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) {
        return;
      }
      if (ev.key === "ArrowDown" || ev.key === "ArrowRight") {
        if (current < steps.length - 1) { ev.preventDefault(); manual(current + 1); }
      } else if (ev.key === "ArrowUp" || ev.key === "ArrowLeft") {
        if (current > 0) { ev.preventDefault(); manual(current - 1); }
      } else if (ev.key === " " && target?.tagName !== "BUTTON" && target?.tagName !== "A") {
        ev.preventDefault();
        togglePlay();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerOpen, steps.length, current, manual, togglePlay]);

  return (
    <section className="panel">
      <div className="section-head">
        <div>
          <h2>轨迹时间轴</h2>
          <p>共 {steps.length} 个事件 · 支持键盘 ↑/↓ 步进与空格播放</p>
        </div>
        {steps.length > 0 && (
          <div className="play-controls">
            <button className="icon-btn" aria-label="上一步" title="上一步 (↑)" onClick={() => manual(current - 1)} disabled={current === 0}>
              <ChevronLeft size={15} />
            </button>
            <button className="btn quiet" onClick={togglePlay} aria-pressed={playing} disabled={steps.length < 2}>
              {playing ? <Pause size={13} /> : <Play size={13} />}
              {playing ? "暂停" : "播放"}
            </button>
            <button className="icon-btn" aria-label="下一步" title="下一步 (↓)" onClick={() => manual(current + 1)} disabled={current === steps.length - 1}>
              <ChevronRight size={15} />
            </button>
          </div>
        )}
      </div>

      {steps.length === 0 ? (
        <Empty title="暂无执行事件" description="该用例没有记录步骤，可在下方查看最终输出与评估结果。" />
      ) : (
        <div className="replay-columns">
          <ol className="step-list" aria-label="执行事件瀑布流">
            {steps.map((step, index) => {
              const Icon = stepIcons[step.kind];
              const [start, end] = intervals[index];
              const leftPct = (start / totalSpan) * 100;
              const widthPct = Math.max(2, ((end - start) / totalSpan) * 100);
              return (
                <li key={step.attempt + "/" + step.index + "/" + index}>
                  <button aria-current={index === current ? "step" : undefined} onClick={() => manual(index)}>
                    <span className="step-row-top">
                      <span className={"step-symbol " + step.kind}><Icon size={13} /></span>
                      <span className="step-name">
                        <strong>{step.tool?.name ?? stepLabels[step.kind]}</strong>
                        <small>{step.turn != null ? `T${step.turn} · ` : ""}{step.actor}</small>
                      </span>
                      <span className="step-time">+{duration(start)}</span>
                    </span>
                    <span className="waterfall-track" aria-hidden="true">
                      <span
                        className={"waterfall-bar " + step.kind}
                        style={{ left: `${Math.min(leftPct, 100 - widthPct)}%`, width: `${widthPct}%` }}
                      />
                    </span>
                  </button>
                </li>
              );
            })}
          </ol>
          <StepDetail step={steps[current]} startMs={intervals[current][0]} position={current} total={steps.length} />
        </div>
      )}
    </section>
  );
}

export function TraceReplay({
  id,
  caseId,
  query,
  drawerOpen = false,
}: {
  id: string;
  caseId: string;
  query: URLSearchParams;
  drawerOpen?: boolean;
}) {
  const resource = useResource<CaseResult>(apiCase(id, caseId));
  const result = resource.data;

  return (
    <>
      {resource.error && <ErrorPanel message={resource.error} retry={resource.retry} />}
      {!result && !resource.error && <Loading label="正在读取用例轨迹…" />}
      {result && (
        <>
          <div className="page-bar">
            <div className="page-bar-title">
              <h1>{result.title}</h1>
              <span className="tag">{result.category}</span>
              <CaseBadge status={result.status} />
            </div>
            <div className="case-meta mono">
              <span><Clock3 size={13} />{duration(result.duration_ms)}</span>
              <span>尝试 {result.attempts} 次</span>
              <span>In {integer(result.input_tokens)} / Out {integer(result.output_tokens)}</span>
            </div>
          </div>

          {result.error && (
            <div className="failure-note" role="alert">
              <strong>用例错误</strong>
              <p>{result.error}</p>
            </div>
          )}

          <Replay result={result} runId={id} query={query} drawerOpen={drawerOpen} />

          <div className="result-columns">
            <section className="panel scores">
              <div className="section-head">
                <h2>评估器结果</h2>
                <span className="count">{result.scores.length} items</span>
              </div>
              {!result.scores.length ? (
                <p className="panel-note">该用例没有评分记录。</p>
              ) : (
                <ul>
                  {result.scores.map((score, i) => {
                    const label = turnScoreLabel(score.name);
                    return (
                      <li key={score.name + i}>
                        <div className="score-head">
                          <div>
                            <strong>{label ?? score.name}</strong>
                            <small>
                              {label && <><code>{score.name}</code><span className="sep">/</span></>}
                              {score.dimension === "quality" ? "回答质量" : "执行轨迹"}
                              <span className="sep">/</span>
                              <span className="mono">{percent(score.score)}</span>
                            </small>
                          </div>
                          <CaseBadge status={score.passed ? "passed" : "failed"} />
                        </div>
                        <p>{score.reason || "未记录评分理由。"}</p>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>

            <section className="panel">
              <div className="section-head">
                <h2>最终输出</h2>
              </div>
              <div className="final-output-body">
                <JsonCode value={result.output} label="Output Payload" />
              </div>
            </section>
          </div>
        </>
      )}
    </>
  );
}
