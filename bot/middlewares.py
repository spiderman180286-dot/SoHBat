from __future__ import annotations

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import texts
from config import settings
from services.locks import check_membership
from services.users import ensure_user


class AccessMiddleware(BaseMiddleware):
    """ثبت کاربر، بررسی بن و قفل عضویت اجباری قبل از هر هندلر."""

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return await handler(event, data)
        chat = event.chat if isinstance(event, Message) else (event.message.chat if getattr(event, "message", None) else None)
        if chat is not None and chat.type != "private":
            return None
        bot = data["bot"]
        db_user = await ensure_user(user)
        data["db_user"] = db_user
        if user.id in settings.admin_ids:
            return await handler(event, data)

        if db_user.is_banned:
            if isinstance(event, CallbackQuery):
                await event.answer(texts.BANNED, show_alert=True)
            else:
                await bot.send_message(user.id, texts.BANNED)
            return None

        if isinstance(event, CallbackQuery) and event.data == "check_locks":
            return await handler(event, data)
        missing = await check_membership(bot, user.id)
        if not missing:
            return await handler(event, data)

        state = data.get("state")
        if isinstance(event, Message) and state is not None and (event.text or "").startswith("/start"):
            parts = event.text.split(maxsplit=1)
            await state.update_data(pending_payload=parts[1] if len(parts) == 2 else None)
        rows = [[InlineKeyboardButton(text=f"عضویت در {x.title}", url=x.invite_link)] for x in missing]
        rows.append([InlineKeyboardButton(text="✅ بررسی عضویت", callback_data="check_locks")])
        await bot.send_message(user.id, texts.GATE, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        if isinstance(event, CallbackQuery):
            await event.answer()
        return None
