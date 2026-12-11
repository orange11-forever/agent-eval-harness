import type { TraceStep } from "./api";

type StepTiming = Pick<TraceStep, "kind" | "elapsed_ms" | "started_ms" | "duration_ms">;

export function stepInterval(step: StepTiming, caseDurationMs: number): [number, number] {
  const { started_ms: start, elapsed_ms: event, duration_ms: duration } = step;
  if (start != null) {
    const end = start + duration;
    return [start, event > start ? Math.min(end, event) : end];
  }

  // Historical responses were recorded on completion. Historical tool spans lacked a start marker.
  if (step.kind === "response") return [Math.max(0, event - duration), event];
  const end = event + duration;
  if (step.kind === "tool" && caseDurationMs >= event) {
    return [event, Math.min(end, caseDurationMs)];
  }
  return [event, end];
}
