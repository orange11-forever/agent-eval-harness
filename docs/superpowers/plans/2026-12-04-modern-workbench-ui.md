# Modern Workbench UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redesign the Agent Eval Harness frontend into a restrained, modern engineering workbench (Linear / Vercel / LangSmith aesthetic) with neutral zinc Light/Dark themes, slim left sidebar navigation, horizontal dimension bars, DevTools-style waterfall trace replay with JSON syntax highlighting, and a slide-over new-run drawer supporting `custom` agent and advanced options.

**Architecture:** Replace the dark-teal topbar + dual-surface card layout with a single CSS-variable design token system (`html[data-theme="light" | "dark"]`), a 232px left sidebar + 48px sticky utility header in `main.tsx`, modular `theme.ts` and `jsonView.tsx` helpers, theme-reactive ECharts `TrendChart` + pure CSS `DimensionBars` in `charts.tsx`, and upgraded `ui.tsx` and 4 page components while keeping every backend API endpoint and hash route 100% compatible.

**Tech Stack:** React 18, TypeScript 5.9, Vite 7, ECharts 5, Lucide React, CSS Custom Properties + Tailwind base.

**Spec:** [2026-12-04-modern-workbench-ui-design.md](file:///E:/agent-eval-harness/docs/superpowers/specs/2026-12-04-modern-workbench-ui-design.md)

## Global Constraints

- Keep all existing `/api/*` paths, payloads, and hash routes (`#/`, `#/runs`, `#/runs/:id`, `#/runs/:id/cases/:caseId`, `#/compare`) backward compatible.
- Zero new npm dependencies; use React 18, Lucide React, ECharts 5, and CSS variables already installed.
- Preserve accessibility (focus-visible outlines, keyboard navigation, ARIA roles/labels, reduced-motion support, and expandable data tables for charts).
- Pass `npm run build` (`tsc --noEmit && vite build`) with zero TypeScript or bundler errors.

## Review Focus

- **Theme flash on initial dark-mode load:** inline script in `frontend/index.html` sets `data-theme` synchronously before React mounts, reading `localStorage` with `prefers-color-scheme` fallback.
- **ECharts theme sync:** switching Light/Dark updates chart grid, axis, line, and tooltip colors immediately without leaking chart instances.
- **Trace replay keyboard shortcut isolation:** `ArrowUp`/`ArrowDown`/`Space` in `TraceReplay.tsx` ignore events when focus is inside `input`, `textarea`, `select`, or `[contenteditable]`, or when a drawer is open.
- **Empty / zero-duration waterfall bars:** steps with `duration_ms === 0` or total attempt duration `0` still render a crisp minimum marker without `NaN` or division-by-zero widths.
- **Optional `run.options` backward compatibility:** `Run.options` typed as optional in `api.ts` so older or partial payloads never crash `RunPage`.

---

### Task 1: Theme Engine, API Contract Sync & JSON Syntax Viewer

**Files:**
- Modify: `frontend/index.html`
- Modify: `frontend/src/api.ts`
- Create: `frontend/src/theme.ts`
- Create: `frontend/src/jsonView.tsx`

**Interfaces:**
- Produces (`theme.ts`): `Theme = "light" | "dark"`, `useTheme(): { theme: Theme; toggle: () => void }`
- Produces (`jsonView.tsx`): `JsonCode({ value, label, error, copyable }: { value: Json; label?: string; error?: boolean; copyable?: boolean })`
- Produces (`api.ts`): `Agent = "demo" | "demo-regression" | "custom"`, `RunOptions`, `Run.options?: RunOptions`, `RunForm` with optional `concurrency`, `timeout_s`, `retries`

- [ ] **Step 1:** Update `frontend/index.html` with synchronous `data-theme` bootstrap script and neutral theme-color meta.
- [ ] **Step 2:** Create `frontend/src/theme.ts` managing `light`/`dark` state, `localStorage("eval-harness-theme")`, `document.documentElement.dataset.theme`, and a custom event so ECharts components react immediately.
- [ ] **Step 3:** Update `frontend/src/api.ts` to add `"custom"` to `Agent`, define `RunOptions`, attach `options?: RunOptions` to `Run`, and extend `RunForm` with optional `concurrency`, `timeout_s`, `retries`.
- [ ] **Step 4:** Create `frontend/src/jsonView.tsx` implementing a zero-dependency JSON syntax highlighter (keys, strings, numbers, booleans, null) plus a Copy button with 1.5s "已复制" feedback.

---

### Task 2: Neutral Dual-Theme Design Token Stylesheet (`styles.css`)

**Files:**
- Modify: `frontend/src/styles.css`

**Interfaces:**
- Produces: Complete Zinc Light/Dark CSS custom properties, sidebar + sticky topbar shell layout, compact KPI strip, horizontal dimension bars, waterfall trace timeline, inspector + JSON token colors, slide-over drawer, segmented controls, badges, and responsive breakpoints (`<= 1040px`, `<= 840px`, `<= 600px`).

- [ ] **Step 1:** Rewrite `frontend/src/styles.css` with Light (`:root`) and Dark (`[data-theme="dark"]`) tokens, crisp 1px hairline borders, neutral monochrome buttons, subtle transitions, and mobile drawer/grid responsiveness.

---

### Task 3: Theme-Reactive TrendChart & Horizontal DimensionBars (`charts.tsx`)

**Files:**
- Modify: `frontend/src/charts.tsx`

**Interfaces:**
- Consumes: `useTheme` from `./theme`, `dimensions`, `duration`, `integer`, `percent`, `shortId` from `./format`
- Produces: `TrendChart({ runs }: { runs: Measured[] })`, `DimensionBars({ candidate, baseline }: { candidate: Measured; baseline?: Measured })`

- [ ] **Step 1:** Refactor `TrendChart` to read Light/Dark palette from `useTheme()` with monochrome/indigo primary series and dashed threshold/secondary series on the unified `--surface` panel (removing the dark-teal card clash and unused `RadarChart` / `RadarComponent` imports to shrink bundle size!).
- [ ] **Step 2:** Replace `RadarPanel` with `DimensionBars` rendering clean horizontal progress bars with exact percentages (and dual baseline/candidate bars with signed percentage-point delta badges when `baseline` is provided).

---

### Task 4: Shared UI Primitives & NewRunDrawer (`ui.tsx`)

**Files:**
- Modify: `frontend/src/ui.tsx`

**Interfaces:**
- Consumes: `api.ts`, `format.ts`
- Produces: `Empty`, `ErrorPanel`, `Loading`, `FirstRun`, `RunBadge`, `CaseBadge`, `GateBadge`, `RunSelect`, `MetricStrip`, `ProgressLine`, `RunTable`, `CaseTable`, `NewRunDrawer` (re-exported as `StartDialog` alias if needed)

- [ ] **Step 1:** Refactor `MetricStrip`, `RunTable` (with inline mini pass-rate progress bar), `CaseTable`, compact status badges, and restrained `FirstRun` empty state (removing the dark hero & 3-step pipeline).
- [ ] **Step 2:** Implement `NewRunDrawer` as a smooth right-hand slide-over panel with `demo` / `demo-regression` / `custom` selection, version name, pass rate threshold, LLM Judge toggle switch, collapsible advanced options (`concurrency`, `timeout_s`, `retries`), `Esc` & backdrop close.

---

### Task 5: App Shell & All 4 Pages (`main.tsx`, `Dashboard.tsx`, `Runs.tsx`, `Comparison.tsx`, `TraceReplay.tsx`)

**Files:**
- Modify: `frontend/src/main.tsx`
- Modify: `frontend/src/pages/Dashboard.tsx`
- Modify: `frontend/src/pages/Runs.tsx`
- Modify: `frontend/src/pages/Comparison.tsx`
- Modify: `frontend/src/pages/TraceReplay.tsx`

**Interfaces:**
- Consumes: `api.ts`, `theme.ts`, `jsonView.tsx`, `charts.tsx`, `ui.tsx`, `format.ts`

- [ ] **Step 1:** Rebuild `main.tsx` into the 232px left sidebar (brand, `+ 新建评测` with `N` shortcut, main nav, Recent Runs quick list, API status + theme toggle) + 48px sticky top utility bar + mobile drawer toggle.
- [ ] **Step 2:** Update `Dashboard.tsx` to use the compact KPI strip, `TrendChart`, `DimensionBars`, and recent runs table without redundant hero titles.
- [ ] **Step 3:** Update `Runs.tsx` with segmented status filter pills on `RunsPage`, and display `run.options` + quick "与上次对比" action on `RunPage`.
- [ ] **Step 4:** Update `Comparison.tsx` to pair the clean metric diff table with dual-bar `DimensionBars` and concise semantic delta styling.
- [ ] **Step 5:** Upgrade `TraceReplay.tsx` with a Waterfall timeline (proportional latency bars per step), keyboard step navigation (`↑`/`↓` + `Space`), and `JsonCode` syntax-highlighted Inspector & Final Output with copy buttons.

---

### Task 6: Verification & Live Dev Check

**Files:**
- Verify: `frontend/`

- [ ] **Step 1:** Run `npm --prefix frontend run build` (`tsc --noEmit && vite build`) and confirm exit code 0 with zero warnings/errors.
- [ ] **Step 2:** Confirm the running Vite dev server (`task-107`) has zero HMR/compilation errors.
