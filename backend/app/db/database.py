"""Transactional run storage with one async session per operation."""
import asyncio
from collections.abc import Collection
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, event, func, select, true, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, aliased, mapped_column
from sqlalchemy.pool import StaticPool

from backend.app.models.trace import (
    CaseResult, CaseSummary, Run, RunHistoryPage, RunHistoryStatus, RunMetrics, RunOptions, RunSummary,
)

LEASE_SECONDS = 90


def now() -> datetime:
    return datetime.now(UTC)


def deadline() -> datetime:
    return now() + timedelta(seconds=LEASE_SECONDS)


class Base(DeclarativeBase):
    pass


class RunRow(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(12), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    options: Mapped[dict] = mapped_column(JSON)
    dataset_sha256: Mapped[str] = mapped_column(String(64))
    total_cases: Mapped[int] = mapped_column(Integer)
    finished_cases: Mapped[int] = mapped_column(Integer, default=0)
    metrics: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    error: Mapped[str | None] = mapped_column(String(512))


class CaseRow(Base):
    __tablename__ = "case_results"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    summary: Mapped[dict] = mapped_column(JSON)
    detail: Mapped[dict] = mapped_column(JSON)


def utc(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt and dt.tzinfo is None else dt


def summary(row: RunRow) -> RunSummary:
    return RunSummary(
        id=row.id, version=row.options["version"], agent=row.options["agent"],
        min_pass_rate=row.options["min_pass_rate"],
        dataset=row.options.get("dataset"),
        is_subset=any(bool(row.options.get(key)) for key in ("categories", "tags", "personas", "case_ids")),
        status=row.status,
        created_at=utc(row.created_at), completed_at=utc(row.completed_at),
        total_cases=row.total_cases, finished_cases=row.finished_cases,
        dataset_sha256=row.dataset_sha256, metrics=row.metrics, error=row.error,
    )


class Database:
    def __init__(self, url: str):
        parsed = make_url(url)
        if parsed.drivername == "sqlite+aiosqlite" and parsed.database not in {None, "", ":memory:"}:
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        # A SQLite memory database lives on one connection, including its transaction state.
        self._access = asyncio.Lock() if isinstance(self.engine.pool, StaticPool) else nullcontext()
        if parsed.get_backend_name() == "sqlite":
            @event.listens_for(self.engine.sync_engine, "connect")
            def configure_sqlite(connection, _):
                cursor = connection.cursor()
                try:
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.execute("PRAGMA busy_timeout=10000")
                finally:
                    cursor.close()

    async def initialize(self) -> None:
        async with self._access, self.engine.begin() as conn:
            if self.engine.dialect.name == "sqlite":
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
            elif self.engine.dialect.name == "postgresql":
                # Serialize the schema-existence check and DDL across starting API workers.
                await conn.exec_driver_sql("SELECT pg_advisory_xact_lock(1749399319)")
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> None:
        async with self._access, self.engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")

    async def create(self, owner: str, options: RunOptions, count: int, digest: str) -> RunSummary:
        row = RunRow(
            id=str(uuid4()), owner=owner, status="queued", created_at=now(), lease_until=deadline(),
            total_cases=count, finished_cases=0, dataset_sha256=digest, options=options.model_dump(mode="json"),
        )
        async with self._access, self.sessions.begin() as session:
            session.add(row)
        return summary(row)

    def owned(self, run_id: str, owner: str):
        return update(RunRow).where(RunRow.id == run_id, RunRow.owner == owner)

    async def start(self, run_id: str, owner: str) -> None:
        async with self._access, self.sessions.begin() as session:
            changed = await session.execute(self.owned(run_id, owner).where(
                RunRow.status == "queued"
            ).values(status="running", lease_until=deadline()))
            if changed.rowcount != 1:
                raise RuntimeError("run is no longer queued")

    async def store_case(self, run_id: str, owner: str, ordinal: int, result: CaseResult) -> None:
        data = result.model_dump(mode="json")
        detail = {key: data.pop(key) for key in ("steps", "output", "scores")}
        async with self._access, self.sessions.begin() as session:
            # Take the run's write lock before checking for an earlier callback.
            change = self.owned(run_id, owner).where(RunRow.status == "running")
            locked = await session.execute(change.values(lease_until=deadline()))
            if locked.rowcount != 1:
                raise RuntimeError("run is no longer active")
            existing = await session.get(CaseRow, (run_id, result.case_id))
            if existing is not None:
                # Historical traces may omit optional fields now present in serialized results.
                if CaseResult.model_validate(existing.summary | existing.detail) != result:
                    raise ValueError("conflicting result for the same case")
                return
            session.add(CaseRow(run_id=run_id, case_id=result.case_id, ordinal=ordinal, summary=data, detail=detail))
            await session.execute(change.values(finished_cases=RunRow.finished_cases + 1))

    async def finish(self, run_id: str, owner: str, metrics: RunMetrics) -> None:
        async with self._access, self.sessions.begin() as session:
            changed = await session.execute(self.owned(run_id, owner).where(
                RunRow.status == "running", RunRow.finished_cases == RunRow.total_cases,
                RunRow.total_cases == metrics.total_cases,
            ).values(status="completed", completed_at=now(), metrics=metrics.model_dump()))
            if changed.rowcount != 1:
                raise RuntimeError("run cannot complete with missing results")

    async def fail(self, owner: str, reason: str, run_id: str | None = None) -> None:
        query = update(RunRow).where(RunRow.owner == owner, RunRow.status.in_(("queued", "running")))
        if run_id is not None:
            query = query.where(RunRow.id == run_id)
        async with self._access, self.sessions.begin() as session:
            await session.execute(query.values(status="failed", completed_at=now(), error=reason[:512]))

    async def maintain_leases(self, owner: str, live_ids: Collection[str] = ()) -> None:
        async with self._access, self.sessions.begin() as session:
            active = update(RunRow).where(RunRow.status.in_(("queued", "running")))
            if live_ids:
                await session.execute(active.where(
                    RunRow.owner == owner, RunRow.id.in_(live_ids)
                ).values(lease_until=deadline()))
            await session.execute(active.where(RunRow.lease_until < now()).values(
                status="failed", completed_at=now(), error="Evaluation worker stopped before the run completed."
            ))

    async def list_runs(self, limit: int) -> list[RunSummary]:
        async with self._access, self.sessions() as session:
            rows = await session.scalars(select(RunRow).order_by(RunRow.created_at.desc(), RunRow.id).limit(limit))
            return [summary(row) for row in rows]

    async def run_history(
        self, *, limit: int, offset: int, query: str, status: RunHistoryStatus | None,
    ) -> RunHistoryPage:
        filters = []
        if status == "active":
            filters.append(RunRow.status.in_(("queued", "running")))
        elif status is not None:
            filters.append(RunRow.status == status)
        ordered = select(RunRow).where(*filters).order_by(RunRow.created_at.desc(), RunRow.id)
        if term := query.strip().lower():
            # Decode the original JSON in Python: SQL text extraction can reject or truncate NUL,
            # and database collation can change Unicode case matching.
            matches = 0
            items: list[RunSummary] = []
            async with self._access, self.sessions() as session:
                stream = await session.stream_scalars(ordered.execution_options(yield_per=128))
                async for row in stream:
                    options = row.options
                    fields = (row.id, options["version"], options["agent"], options.get("dataset") or "")
                    if any(term in field.lower() for field in fields):
                        if offset <= matches < offset + limit:
                            items.append(summary(row))
                        matches += 1
            return RunHistoryPage(total=matches, items=items)

        total = select(func.count().label("total")).select_from(RunRow).where(*filters).subquery()
        page = aliased(RunRow, ordered.offset(offset).limit(limit).subquery())
        # A single statement keeps the count and rows on the same snapshot, including an empty last page.
        statement = select(total.c.total, page).select_from(total).outerjoin(page, true()).order_by(
            page.created_at.desc(), page.id
        )
        async with self._access, self.sessions() as session:
            rows = (await session.execute(statement)).all()
            return RunHistoryPage(total=rows[0][0], items=[summary(row) for _, row in rows if row is not None])

    async def get_summary(self, run_id: str) -> RunSummary | None:
        async with self._access, self.sessions() as session:
            row = await session.get(RunRow, run_id)
            return summary(row) if row else None

    async def get_run(self, run_id: str) -> Run | None:
        async with self._access, self.sessions() as session:
            query = select(RunRow, CaseRow.summary).outerjoin(
                CaseRow, CaseRow.run_id == RunRow.id
            ).where(RunRow.id == run_id).order_by(CaseRow.ordinal)
            rows = (await session.execute(query)).all()
            if not rows:
                return None
            run = rows[0][0]
            return Run(**summary(run).model_dump(), options=run.options,
                       cases=[CaseSummary.model_validate(case) for _, case in rows if case is not None])

    async def get_case(self, run_id: str, case_id: str) -> CaseResult | None:
        async with self._access, self.sessions() as session:
            row = await session.get(CaseRow, (run_id, case_id))
            return CaseResult.model_validate(row.summary | row.detail) if row else None
