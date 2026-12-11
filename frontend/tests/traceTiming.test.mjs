import assert from "node:assert/strict";
import test from "node:test";
import { stepInterval } from "../src/traceTiming.ts";

test("response and tool intervals use their recorded start", () => {
  assert.deepEqual(stepInterval({
    kind: "response", started_ms: 10, elapsed_ms: 52, duration_ms: 40,
  }, 53), [10, 50]);
  assert.deepEqual(stepInterval({
    kind: "tool", started_ms: 10, elapsed_ms: 10, duration_ms: 30,
  }, 53), [10, 40]);
  assert.deepEqual(stepInterval({
    kind: "tool", started_ms: 23, elapsed_ms: 43, duration_ms: 20,
  }, 53), [23, 43]);
});

test("historical responses end at the event and tool spans stay within the case", () => {
  assert.deepEqual(stepInterval({ kind: "response", elapsed_ms: 50, duration_ms: 40 }, 52), [10, 50]);
  assert.deepEqual(stepInterval({ kind: "response", elapsed_ms: 5, duration_ms: 10 }, 52), [0, 5]);
  assert.deepEqual(stepInterval({ kind: "tool", elapsed_ms: 10, duration_ms: 20 }, 52), [10, 30]);
  assert.deepEqual(stepInterval({ kind: "tool", elapsed_ms: 40, duration_ms: 20 }, 52), [40, 52]);
});
