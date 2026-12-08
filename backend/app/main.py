"""HTTP entry point for running evaluations and inspecting persisted evidence."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query

from backend.app.core.adapters import TargetConfigError, TargetNotFoundError, load_registry
from backend.app.core.dataset import DEFAULT_DATASET, read_dataset
from backend.app.core.metrics import summarize, token_prices
from backend.app.core.runner import Runner
from backend.app.db.database import LEASE_SECONDS, Database
from backend.app.models.trace import (
    CaseResult,
    Comparison,
    GoldenCase,
    Run,
    RunOptions,
    RunSummary,
    TargetSummary,
)

logger = logging.getLogger(__name__)


class Jobs:
    def __init__(self, db: Database, dataset: Path, limit: int, targets_path: Path | str | None = None):
        self.db = db
        self.dataset = dataset
        self.limit = limit
        self.targets_path = targets_path
        self.owner = str(uuid4())
        self.tasks: dict[str, asyncio.Task] = {}
        self.admission = asyncio.Lock()
        self.prices = token_prices()

    async def submit(self, options: RunOptions) -> RunSummary:
        async with self.admission:
            if len(self.tasks) >= self.limit:
                raise HTTPException(429, "All evaluation slots are in use.", headers={"Retry-After": "2"})
            try:
                factory = await asyncio.to_thread(
                    lambda: load_registry(self.targets_path).resolve_factory(options.agent)
                )
            except TargetConfigError as exc:
                raise HTTPException(503, str(exc)) from exc
            except (TargetNotFoundError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
            try:
                cases, digest = await asyncio.to_thread(read_dataset, self.dataset)
            except (OSError, ValueError) as exc:
                logger.exception("Cannot read evaluation dataset")
                raise HTTPException(503, "The configured dataset could not be loaded.") from exc
            run = await self.db.create(self.owner, options, len(cases), digest)
            task = asyncio.create_task(self.execute(run.id, options, cases, factory), name=f"run-{run.id}")
            self.tasks[run.id] = task
            task.add_done_callback(lambda finished: self.retire(run.id, finished))
            return run

    def retire(self, run_id: str, task: asyncio.Task) -> None:
        self.tasks.pop(run_id, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Worker lost run %s", run_id, exc_info=error)

    async def execute(self, run_id: str, options: RunOptions, cases: list[GoldenCase], factory) -> None:
        try:
            await self.db.start(run_id, self.owner)
            order = {case.id: index for index, case in enumerate(cases)}

            async def record(result: CaseResult) -> None:
                await self.db.store_case(run_id, self.owner, order[result.case_id], result)

            results = await Runner(options, agent_factory=factory).run_cases(cases, on_result=record)
            metrics = summarize(results, options.min_pass_rate, cases=cases, judge=options.judge, prices=self.prices)
            await self.db.finish(run_id, self.owner, metrics)
        except asyncio.CancelledError:
            await self.db.fail(self.owner, "Evaluation interrupted during shutdown.", run_id)
            raise
        except Exception:
            logger.exception("Evaluation %s failed", run_id)
            await self.db.fail(self.owner, "Evaluation failed. Consult the server log using the run ID.", run_id)

    async def heartbeat(self) -> None:
        while True:
            await asyncio.sleep(LEASE_SECONDS / 3)
            try:
                live_ids = [run_id for run_id, task in self.tasks.items() if not task.done()]
                await self.db.maintain_leases(self.owner, live_ids)
            except Exception:
                logger.exception("Could not refresh evaluation leases")

    async def stop(self) -> None:
        running = list(self.tasks.values())
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        await self.db.fail(self.owner, "Evaluation interrupted during shutdown.")


def create_app(
    *,
    database_url: str | None = None,
    dataset_path: Path | str | None = None,
    targets_path: Path | str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(database_url or os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/harness.sqlite3"))
        try:
            limit = int(os.getenv("HARNESS_MAX_ACTIVE_RUNS", "4"))
            if not 1 <= limit <= 64:
                raise ValueError("HARNESS_MAX_ACTIVE_RUNS must be between 1 and 64")
            jobs = Jobs(
                db,
                Path(dataset_path or os.getenv("HARNESS_DATASET") or DEFAULT_DATASET),
                limit,
                targets_path=targets_path,
            )
            await db.initialize()
            await db.maintain_leases(jobs.owner)
            app.state.jobs = jobs
            heartbeat = asyncio.create_task(jobs.heartbeat(), name="run-leases")
            try:
                yield
            finally:
                heartbeat.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat
                await jobs.stop()
        finally:
            await db.close()

    app = FastAPI(title="Agent Eval Harness", version="0.1.0", lifespan=lifespan)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        await app.state.jobs.db.ping()
        return {"status": "ok"}

    @app.get("/api/targets", response_model=list[TargetSummary])
    async def list_targets() -> list[TargetSummary]:
        try:
            return await asyncio.to_thread(
                lambda: load_registry(app.state.jobs.targets_path).list_summaries()
            )
        except TargetConfigError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/api/runs", status_code=202, response_model=RunSummary)
    async def start_run(options: RunOptions) -> RunSummary:
        return await app.state.jobs.submit(options)

    @app.get("/api/runs", response_model=list[RunSummary])
    async def list_runs(limit: int = Query(default=50, ge=1, le=500)) -> list[RunSummary]:
        return await app.state.jobs.db.list_runs(limit)

    @app.get("/api/runs/{run_id}", response_model=Run)
    async def get_run(run_id: str) -> Run:
        run = await app.state.jobs.db.get_run(run_id)
        if run is None:
            raise HTTPException(404, "Run not found.")
        return run

    @app.get("/api/runs/{run_id}/cases/{case_id}", response_model=CaseResult)
    async def get_trace(run_id: str, case_id: str) -> CaseResult:
        result = await app.state.jobs.db.get_case(run_id, case_id)
        if result is None:
            raise HTTPException(404, "Case result not found.")
        return result

    @app.get("/api/compare", response_model=Comparison)
    async def compare(baseline: str, candidate: str) -> Comparison:
        db = app.state.jobs.db
        left, right = await asyncio.gather(db.get_summary(baseline), db.get_summary(candidate))
        if left is None or right is None:
            raise HTTPException(404, "Comparison run not found.")
        if left.metrics is None or right.metrics is None:
            raise HTTPException(409, "Both runs must have completed before comparison.")
        left_values = left.metrics.model_dump(exclude={"gate_passed"})
        right_values = right.metrics.model_dump(exclude={"gate_passed"})
        delta = {
            key: right_values[key] - value if value is not None and right_values[key] is not None else None
            for key, value in left_values.items()
        }
        return Comparison(baseline=left, candidate=right, delta=delta)

    return app


app = create_app()
