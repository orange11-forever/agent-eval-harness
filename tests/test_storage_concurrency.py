import asyncio

from backend.app.core.dataset import DEFAULT_DATASET
from backend.app.db.database import Database
from backend.app.main import Jobs
from backend.app.models.trace import RunOptions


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
