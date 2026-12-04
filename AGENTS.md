# Repository Guidelines

## Project Structure

`backend/app/main.py` exposes the run, comparison, and trace APIs. `models/trace.py` defines the contracts shared with the runner and dashboard. Put execution and scoring logic in `backend/app/core/`, agent adapters in `demo_agent/` or their own package, and storage changes in `backend/app/db/`. Golden cases live in `datasets/golden_cases.jsonl`. The React dashboard and replay views live in `frontend/src/pages/`.

## Development Commands

Run these commands from the repository root with Python 3.11 or newer.

```sh
python -m pip install -e ".[test]"
python -m uvicorn backend.app.main:app --reload
python -m pytest -q --min-pass-rate=0.85 --eval-report=artifacts/gate.json
```

The API uses SQLite by default. In `frontend/`, run `npm ci`, then `npm run dev` to start Vite or `npm run build` to type-check and bundle the dashboard. `docker compose up --build` starts the dashboard, API, and PostgreSQL together.

## Style and Tests

Use four spaces and `snake_case` for Python functions. Use `PascalCase` for Pydantic models and React components. Keep API field names consistent with `frontend/src/api.ts`. Add pytest regressions under `tests/test_*.py`. Give each golden case a stable ID and list expected tool calls in execution order. Use an empty list to assert zero calls. To exercise the blocking path, run `python -m pytest tests/test_golden.py --eval-agent=demo-regression --min-pass-rate=1`.

## Commits and Pull Requests

This workspace started without Git history. Use a short imperative subject such as `Detect repeated tool calls`. In a pull request, identify the affected cases, report the gate result, and include a screenshot for a dashboard change.

## Project Memory

For AI Knowledge Base curriculum, learning plan, or blog work, first read `C:\Users\Lenovo\.remember\ai-knowledge-base\remember.md`. That project lives at `\\wsl.localhost\Ubuntu\home\chr\projects\ai-knowledge-base`. Update its handoff when the user asks to remember progress.
