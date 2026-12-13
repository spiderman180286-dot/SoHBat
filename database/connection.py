from __future__ import annotations

import logging

from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config import settings
from database.models import Base, Lock

log = logging.getLogger(__name__)

engine = create_async_engine(settings.database_url, echo=False)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


def _add_missing_columns(sync_conn) -> None:
    """مهاجرت سبک: ستون‌های جدید را به جدول‌های قدیمی اضافه می‌کند (بدون پاک شدن دیتا)."""
    insp = inspect(sync_conn)
    quote = sync_conn.dialect.identifier_preparer.quote
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            ddl = f"ALTER TABLE {quote(table.name)} ADD COLUMN {quote(col.name)} {col.type.compile(dialect=sync_conn.dialect)}"
            if col.server_default is not None:
                arg = col.server_default.arg
                ddl += f" DEFAULT {getattr(arg, 'text', arg)}"
                if not col.nullable:
                    ddl += " NOT NULL"
            sync_conn.execute(text(ddl))
            log.info("DB migration: added column %s.%s", table.name, col.name)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)
    async with SessionLocal() as session:
        if (await session.execute(select(Lock.id))).first() is None:
            entries = []
            for item in settings.initial_locks.split(","):
                if "|" not in item:
                    continue
                chat, link = (x.strip() for x in item.split("|", 1))
                if chat and link:
                    entries.append(Lock(title=chat.lstrip("@"), chat_id=chat, invite_link=link, enabled=True))
            if entries:
                session.add_all(entries)
                await session.commit()
