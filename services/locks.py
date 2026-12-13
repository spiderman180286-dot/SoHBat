from __future__ import annotations

import logging
import time

from sqlalchemy import select

from database.connection import SessionLocal
from database.models import Lock

log = logging.getLogger(__name__)
_OK_TTL = 120
_ok_until: dict[int, float] = {}


def clear_cache() -> None:
    _ok_until.clear()


async def active_locks() -> list[Lock]:
    async with SessionLocal() as s:
        return list((await s.execute(select(Lock).where(Lock.enabled == True))).scalars().all())  # noqa: E712


async def check_membership(bot, user_id: int, use_cache: bool = True) -> list[Lock]:
    if use_cache and _ok_until.get(user_id, 0) > time.monotonic():
        return []
    missing: list[Lock] = []
    for lock in await active_locks():
        try:
            member = await bot.get_chat_member(lock.chat_id, user_id)
            status = getattr(member.status, "value", member.status)
            if status in ("left", "kicked") or (status == "restricted" and not getattr(member, "is_member", True)):
                missing.append(lock)
        except Exception as exc:  # ربات ادمین کانال نیست / کانال اشتباه است
            log.warning("lock check failed for %s: %s", lock.chat_id, exc)
            missing.append(lock)
    if not missing:
        _ok_until[user_id] = time.monotonic() + _OK_TTL
    return missing
