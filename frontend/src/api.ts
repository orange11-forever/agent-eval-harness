import { useEffect, useState } from "react";

export type RunStatus = "queued" | "running" | "completed" | "failed";
export type CaseStatus = "passed" | "failed" | "error" | "timeout";
export type Agent = string;
export type TargetKind = "builtin" | "python" | "http" | "openai_chat";
export type Persona = "normal" | "ambiguous" | "boundary";
export type Json = null | string | number | boolean | Json[] | { [key: string]: Json };

export interface DatasetCasePreview {
  id: string;
  title: string;
  category: string;
  persona: Persona;
  tags: string[];
  turns: string[];
  expected_tools: string[];
  expected_case_tools?: string[] | null;
  expected_turn_tools?: Record<string, string[]>;
  has_output_schema: boolean;
  has_answer_pattern: boolean;
  per_turn_count: number;
  rubric_keys: string[];
  reference: string;
}

export interface DatasetSummary {
  id: string;
  title: string;
  description: string;
  is_default: boolean;
  valid: boolean;
  error: string | null;
  case_count: number;
  categories: string[];
  tags: string[];
  personas: Persona[];
  sha256: string | null;
}

export interface DatasetDetail extends DatasetSummary {
  cases: DatasetCasePreview[];
}

export interface RunPreset {
  dataset?: string;
  categories?: string[];
  tags?: string[];
  personas?: Persona[];
  case_ids?: string[];
}

export interface TargetSummary {
  id: string;
  kind: TargetKind;
  title: string;
  description: string;
  model: string | null;
  configured: boolean;
  status_hint: string;
}

export interface RunMetrics {
  total_cases: number;
  passed_cases: number;
  pass_rate: number;
  gate_passed: boolean;
  mean_latency_ms: number | null;
  p95_latency_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number | null;
  tool_accuracy: number | null;
  trajectory_pass_rate: number | null;
  quality_pass_rate: number | null;
}

export interface RunSummary {
  id: string;
  version: string;
  agent: string;
  status: RunStatus;
  created_at: string;
  completed_at: string | null;
  total_cases: number;
  finished_cases: number;
  min_pass_rate: number;
  dataset_sha256: string;
  dataset?: string | null;
  is_subset?: boolean;
  metrics: RunMetrics | null;
  error: string | null;
}

export interface CaseSummary {
  case_id: string;
  title: string;
  category: string;
  status: CaseStatus;
  duration_ms: number;
  attempts: number;
  input_tokens: number;
  output_tokens: number;
  error: string | null;
}

export interface RunHistoryPage {
  items: RunSummary[];
  total: number;
}

export interface RunOptions {
  version: string;
  agent: string;
  concurrency: number;
  timeout_s: number;
  timeout_breaker_threshold: number;
  retries: number;
  min_pass_rate: number;
  judge: "off" | "llm";
  dataset?: string | null;
  categories?: string[];
  tags?: string[];
  personas?: Persona[];
  case_ids?: string[];
}

export interface Run extends RunSummary {
  cases: CaseSummary[];
  options?: RunOptions;
}

export interface TraceStep {
  index: number;
  kind: "prompt" | "decision" | "tool" | "response" | "error";
  actor: string;
  content: string;
  turn?: number | null;
  content_format?: "text" | "json";
  elapsed_ms: number;
  started_ms?: number | null;
  duration_ms: number;
  attempt: number;
  input_tokens: number;
  output_tokens: number;
  token_source: "reported" | "estimated" | "none";
  tool: { name: string; arguments: Json; result: Json; error: string | null } | null;
}

export interface CaseResult extends CaseSummary {
  output: Json;
  steps: TraceStep[];
  scores: { name: string; dimension: "quality" | "trajectory"; score: number; passed: boolean; reason: string }[];
}

export interface Comparison {
  baseline: RunSummary;
  candidate: RunSummary;
  delta: Partial<Record<keyof RunMetrics, number | null>>;
}

export interface RunForm {
  version: string;
  agent: Agent;
  min_pass_rate: number;
  judge: "off" | "llm";
  concurrency?: number;
  timeout_s?: number;
  retries?: number;
  dataset?: string | null;
  categories?: string[];
  tags?: string[];
  personas?: Persona[];
  case_ids?: string[];
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch("/api" + path, {
    ...init,
    headers: { Accept: "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const reason = typeof detail === "string"
      ? detail
      : Array.isArray(detail) ? detail.map((item: { msg?: string }) => item.msg).filter(Boolean).join(" / ") : "";
    throw new Error(reason || ("服务返回 HTTP " + response.status));
  }
  return response.json() as Promise<T>;
}

export const isActive = (run: RunSummary) => run.status === "queued" || run.status === "running";
export const hasActive = (runs: RunSummary[]) => runs.some(isActive);
export const isMeasured = (run: RunSummary): run is RunSummary & { metrics: RunMetrics } =>
  run.status === "completed" && run.metrics !== null;

interface ResourceState<T> {
  path: string | null;
  data: T | null;
  error: string | null;
  loading: boolean;
}

export function useResource<T>(path: string | null, pollWhen?: (data: T) => boolean, revision = 0) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<ResourceState<T>>({ path: null, data: null, error: null, loading: true });
  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let retryPoll = false;
    setState(previous => ({
      path, data: previous.path === path ? previous.data : null, error: null, loading: true,
    }));
    async function load() {
      try {
        const data = await request<T>(path!, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setState({ path, data, error: null, loading: false });
        retryPoll = pollWhen?.(data) ?? false;
        if (retryPoll) timer = setTimeout(load, 1500);
      } catch (cause) {
        if (controller.signal.aborted) return;
        const message = cause instanceof Error ? cause.message : String(cause);
        setState(previous => ({ ...previous, path, loading: false, error: message }));
        if (retryPoll) timer = setTimeout(load, 3500);
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, pollWhen, revision, attempt]);
  const current = state.path === path ? state : { data: null, error: null, loading: path !== null };
  return { ...current, retry: () => setAttempt(value => value + 1) };
}

export const apiRun = (id: string) => "/runs/" + encodeURIComponent(id);
export const apiCase = (runId: string, caseId: string) => apiRun(runId) + "/cases/" + encodeURIComponent(caseId);
export const apiDataset = (id: string) => "/datasets/" + encodeURIComponent(id);
export const datasetHref = (id: string) => "#/datasets/" + encodeURIComponent(id);
export const runHref = (id: string) => "#" + apiRun(id);
export const issuesHref = (id: string) => runHref(id) + "?status=issues";
export const caseHref = (runId: string, caseId: string) => "#" + apiCase(runId, caseId);
export const compareHref = (baseline: string, candidate: string) =>
  "#/compare?" + new URLSearchParams({ baseline, candidate }).toString();

export function useRoute() {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const change = () => setHash(window.location.hash);
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  const [pathname, query = ""] = (hash.slice(1) || "/").split("?");
  const parts = pathname.split("/").filter(Boolean).map(part => {
    try { return decodeURIComponent(part); } catch { return part; }
  });
  return { pathname, parts, query: new URLSearchParams(query) };
}
