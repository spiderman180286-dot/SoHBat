from __future__ import annotations

import secrets

from sqlalchemy import func, select

from database.connection import SessionLocal
from database.models import User
from utils.helpers import ANON_ID_RE  # noqa: F401  (re-export)


def display_name(user: User) -> str:
    if user.name_mode == "custom" and user.display_name:
        return user.display_name
    return user.tg_name or user.display_name or "کاربر"


async def get_user_by_tg(session, tg_id: int) -> User | None:
    return (await session.execute(select(User).where(User.telegram_id == tg_id))).scalar_one_or_none()


async def get_user_by_code(session, code: str) -> User | None:
    return (await session.execute(
        select(User).where(func.lower(User.link_code) == code.lower())
    )).scalar_one_or_none()


async def code_taken(session, code: str, exclude_user_id: int | None = None) -> bool:
    query = select(User.id).where(func.lower(User.link_code) == code.lower())
    if exclude_user_id is not None:
        query = query.where(User.id != exclude_user_id)
    return (await session.execute(query)).first() is not None


async def ensure_user(tg) -> User:
    name = (tg.full_name or "کاربر")[:64]
    async with SessionLocal() as s:
        user = await get_user_by_tg(s, tg.id)
        if user is None:
            code = secrets.token_hex(6)
            while await code_taken(s, code):
                code = secrets.token_hex(6)
            user = User(telegram_id=tg.id, link_code=code, tg_name=name)
            s.add(user)
        elif user.tg_name != name:
            user.tg_name = name
        await s.commit()
        await s.refresh(user)
        return user
