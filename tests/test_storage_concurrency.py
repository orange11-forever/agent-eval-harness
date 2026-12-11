import asyncio

from backend.app.core.dataset import DEFAULT_DATASET
from backend.app.db.database import CaseRow, Database
from backend.app.main import Jobs
from backend.app.models.trace import CaseResult, RunOptions, TrajectoryStep


def test_redelivering_a_stored_legacy_trace_is_idempotent():
    async def exercise():
        store = Database("sqlite+aiosqlite:///:memory:")
        try:
            await store.initialize()
            run = await store.create("worker", RunOptions(), 1, "a" * 64)
            await store.start(run.id, "worker")
            result = CaseResult(
                case_id="old", title="Legacy", category="history", duration_ms=10, status="passed",
                steps=[TrajectoryStep(index=0, kind="response", elapsed_ms=9, duration_ms=8)],
            )
            await store.store_case(run.id, "worker", 0, result)
            async with store.sessions.begin() as session:
                row = await session.get(CaseRow, (run.id, "old"))
                old_step = row.detail["steps"][0].copy()
                old_step.pop("started_ms", None)
                row.detail = {**row.detail, "steps": [old_step]}
            read_back = await store.get_case(run.id, "old")
            assert read_back == result
            await store.store_case(run.id, "worker", 0, read_back)
            assert (await store.get_summary(run.id)).finished_cases == 1
        finally:
            await store.close()

    asyncio.run(exercise())


def test_single_connection_memory_store_exposes_consistent_progress():
    async def exercise():
        store = Database("sqlite+aiosqlite:///:memory:")
        try:
            await store.initialize()
            jobs = Jobs(store, DEFAULT_DATASET, 4)
            runs = await asyncio.gather(*(jobs.submit(RunOptions()) for _ in range(4)))
            workers = tuple(jobs.tasks.values())
            while any(not task.done() for task in workers):
                details = await asyncio.gather(*(store.get_run(run.id) for run in runs))
                assert all(r.finished_cases == len(r.cases) for r in details)
                await store.ping()
            await asyncio.gather(*workers)
            details = await asyncio.gather(*(store.get_run(run.id) for run in runs))
            assert all(r.status == "completed" and r.finished_cases == len(r.cases) == r.total_cases for r in details)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_file_sqlite_workers_can_initialize_the_same_empty_database(tmp_path):
    async def exercise():
        url = f"sqlite+aiosqlite:///{(tmp_path / 'shared.db').as_posix()}"
        stores = [Database(url) for _ in range(8)]
        try:
            await asyncio.gather(*(store.initialize() for store in stores))
            assert await stores[0].list_runs(1) == []
        finally:
            await asyncio.gather(*(store.close() for store in stores))

    asyncio.run(exercise())
