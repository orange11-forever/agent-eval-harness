import type { CaseStatus, Json, RunMetrics, RunStatus, TraceStep } from "./api";

const integerFormatter = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
export const integer = (value: number) => integerFormatter.format(value);
export const percent = (value: number | null | undefined) =>
  value == null ? "—" : (value * 100).toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + "%";
export function milliseconds(value: number) {
  if (value > 0 && value < 0.01) return "<0.01";
  return value.toLocaleString("zh-CN", { maximumFractionDigits: value < 10 ? 2 : 1 });
}
export const duration = (value: number) => milliseconds(value) + " ms";
export function money(value: number | null) {
  if (value === null) return "—";
  if (value > 0 && value < 0.000001) return "<$0.000001";
  return "$" + value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 6 });
}
const datetimeFormat = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
});
export function dateTime(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : datetimeFormat.format(date);
}
export const printJson = (value: Json) => typeof value === "string" ? value : JSON.stringify(value, null, 2);
export const shortId = (id: string) => id.slice(0, 8);

export const runLabels: Record<RunStatus, string> = {
  queued: "等待中", running: "运行中", completed: "已完成", failed: "运行失败",
};
export const caseLabels: Record<CaseStatus, string> = {
  passed: "通过", failed: "未通过", error: "错误", timeout: "超时",
};
export const stepLabels: Record<TraceStep["kind"], string> = {
  prompt: "输入提示", decision: "公开决策摘要", tool: "工具调用", response: "Agent 回复", error: "错误",
};
export const dimensions = [
  { key: "pass_rate", label: "任务通过率" },
  { key: "tool_accuracy", label: "工具准确率" },
  { key: "trajectory_pass_rate", label: "轨迹通过率" },
  { key: "quality_pass_rate", label: "质量通过率" },
] as const satisfies readonly { key: keyof RunMetrics; label: string }[];
