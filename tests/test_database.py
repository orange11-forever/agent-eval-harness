import asyncio
import os
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, update

from backend.app.core.metrics import summarize
from backend.app.db.database import CaseRow, Database, RunRow, now
from backend.app.models.trace import CaseResult, RunOptions


@pytest.mark.parametrize("driver", ["sqlite", "postgresql"])
def test_concurrent_callbacks_and_worker_recovery(driver, tmp_path):
    if driver == "postgresql":
        url = os.getenv("HARNESS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("HARNESS_TEST_POSTGRES_URL is unset")
    else:
        url = f"sqlite+aiosqlite:///{(tmp_path / 'atomic.db').as_posix()}"

    async def exercise():
        db = Database(url)
        owner = str(uuid4())
        await db.initialize()
        completed = await db.create(owner, RunOptions(), 1, "a" * 64)
        lost = await db.create(owner, RunOptions(), 1, "b" * 64)
        try:
            case = CaseResult(case_id="one", title="One", category="single", status="passed", duration_ms=1)
            await db.start(completed.id, owner)
            with pytest.raises(RuntimeError, match="missing"):
                await db.finish(completed.id, owner, summarize([case], 1))
            await asyncio.gather(*(db.store_case(completed.id, owner, 0, case) for _ in range(3)))
            assert (await db.get_summary(completed.id)).finished_cases == 1
            with pytest.raises(ValueError, match="conflicting"):
                await db.store_case(completed.id, owner, 0, case.model_copy(update={"duration_ms": 2}))
            await db.finish(completed.id, owner, summarize([case], 1))
            assert (await db.get_case(completed.id, "one")) == case
            await db.maintain_leases("another-worker")
            assert (await db.get_summary(lost.id)).status == "queued"
            async with db.sessions.begin() as session:
                await session.execute(update(RunRow).where(RunRow.id == lost.id).values(
                    lease_until=now() - timedelta(seconds=1)
                ))
            await db.maintain_leases(owner, live_ids=[lost.id])
            assert (await db.get_summary(lost.id)).status == "queued"
            async with db.sessions.begin() as session:
                await session.execute(update(RunRow).where(RunRow.id == lost.id).values(
                    lease_until=now() - timedelta(seconds=1)
                ))
            await db.maintain_leases(owner, live_ids=[])
            assert (await db.get_summary(lost.id)).status == "failed"
            assert (await db.get_summary(completed.id)).status == "completed"
        finally:
            async with db.sessions.begin() as session:
                await session.execute(delete(CaseRow).where(CaseRow.run_id == completed.id))
                await session.execute(delete(RunRow).where(RunRow.owner == owner))
            await db.close()

    asyncio.run(exercise())
