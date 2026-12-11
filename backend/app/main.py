"""HTTP entry point for running evaluations and inspecting persisted evidence."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query

from backend.app.core.adapters import TargetConfigError, TargetNotFoundError, load_registry
from backend.app.core.dataset_catalog import (
    DatasetCatalog,
    DatasetConfigError,
    DatasetNotFoundError,
    DatasetValidationError,
    load_dataset_catalog,
)
from backend.app.core.metrics import summarize, token_prices
from backend.app.core.runner import AgentFactory, Runner
from backend.app.db.database import LEASE_SECONDS, Database
from backend.app.models.trace import (
    CaseResult,
    Comparison,
    DatasetDetail,
    DatasetSummary,
    GoldenCase,
    Run,
    RunHistoryPage,
    RunHistoryStatus,
    RunOptions,
    RunSummary,
    TargetSummary,
)

logger = logging.getLogger(__name__)


class Jobs:
    def __init__(
        self,
        db: Database,
        dataset: Path | None,
        limit: int,
        targets_path: Path | str | None = None,
        datasets_dir: Path | str | None = None,
    ):
        self.db = db
        self.dataset = dataset
        self.limit = limit
        self.targets_path = targets_path
        self.datasets_dir = datasets_dir
        self.owner = str(uuid4())
        self.tasks: dict[str, asyncio.Task] = {}
        self.admission = asyncio.Lock()
        self.prices = token_prices()

    def load_catalog(self) -> DatasetCatalog:
        """Load the active dataset catalog fresh from disk for hot-reload."""
        return load_dataset_catalog(datasets_dir=self.datasets_dir, explicit_file=self.dataset)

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
                resolved_id, cases, digest = await asyncio.to_thread(
                    lambda: self.load_catalog().load_cases(
                        options.dataset,
                        categories=options.categories,
                        tags=options.tags,
                        personas=options.personas,
                        case_ids=options.case_ids,
                    )
                )
            except DatasetConfigError as exc:
                raise HTTPException(503, str(exc)) from exc
            except (DatasetNotFoundError, DatasetValidationError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
            resolved_options = options.model_copy(update={"dataset": resolved_id})
            run = await self.db.create(self.owner, resolved_options, len(cases), digest)
            task = asyncio.create_task(self.execute(run.id, resolved_options, cases, factory), name=f"run-{run.id}")
            self.tasks[run.id] = task
            task.add_done_callback(lambda finished: self.retire(run.id, finished))
            return run

    def retire(self, run_id: str, task: asyncio.Task) -> None:
        self.tasks.pop(run_id, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Worker lost run %s", run_id, exc_info=error)

    async def execute(self, run_id: str, options: RunOptions, cases: list[GoldenCase], factory: AgentFactory) -> None:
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
    datasets_dir: Path | str | None = None,
    targets_path: Path | str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(database_url or os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/harness.sqlite3"))
        try:
            limit = int(os.getenv("HARNESS_MAX_ACTIVE_RUNS", "4"))
            if not 1 <= limit <= 64:
                raise ValueError("HARNESS_MAX_ACTIVE_RUNS must be between 1 and 64")
            explicit_dataset = (
                Path(dataset_path)
                if dataset_path is not None and str(dataset_path).strip()
                else None
            )
            jobs = Jobs(
                db,
                explicit_dataset,
                limit,
                targets_path=targets_path,
                datasets_dir=datasets_dir,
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

    @app.get("/api/datasets", response_model=list[DatasetSummary])
    async def list_datasets() -> list[DatasetSummary]:
        try:
            return await asyncio.to_thread(lambda: app.state.jobs.load_catalog().list_summaries())
        except DatasetConfigError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/datasets/{dataset_id}", response_model=DatasetDetail)
    async def get_dataset(dataset_id: str) -> DatasetDetail:
        try:
            return await asyncio.to_thread(
                lambda: app.state.jobs.load_catalog().get_detail(dataset_id)
            )
        except DatasetConfigError as exc:
            raise HTTPException(503, str(exc)) from exc
        except DatasetNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except DatasetValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/runs", status_code=202, response_model=RunSummary)
    async def start_run(options: RunOptions) -> RunSummary:
        return await app.state.jobs.submit(options)

    @app.get("/api/runs", response_model=list[RunSummary])
    async def list_runs(limit: int = Query(default=50, ge=1, le=500)) -> list[RunSummary]:
        return await app.state.jobs.db.list_runs(limit)

    @app.get("/api/runs/history", response_model=RunHistoryPage)
    async def run_history(
        limit: int = Query(default=15, ge=1, le=500),
        offset: int = Query(default=0, ge=0, le=2**63 - 1),
        q: str = "",
        status: RunHistoryStatus | None = None,
    ) -> RunHistoryPage:
        return await app.state.jobs.db.run_history(limit=limit, offset=offset, query=q, status=status)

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
