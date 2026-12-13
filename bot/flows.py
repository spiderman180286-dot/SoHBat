"""توابع مشترک بین هندلرها (شروع، نمایش لینک، باز کردن جلسه ارسال پیام)."""
from __future__ import annotations

from html import escape
from urllib.parse import quote

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from bot import texts
from bot.keyboards.menus import main_reply_keyboard, share_markup
from bot.states.forms import SendForm
from database.connection import SessionLocal
from database.models import Block, User
from services.users import display_name, get_user_by_code, get_user_by_tg


async def link_for(bot: Bot, user: User) -> str:
    me = await bot.me()
    return f"https://t.me/{me.username}?start={user.link_code}"


async def send_link_card(bot: Bot, chat_id: int, user: User) -> None:
    link = await link_for(bot, user)
    await bot.send_message(chat_id, f"لینک ناشناس شما👇\n\n{link}")
    card_text = f"سلام • {display_name(user)} • هستم 👋\nاز طریق لینک زیر می‌تونی هرچی خواستی ناشناس برام بفرستی 🫣"
    share_url = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(card_text, safe='')}"
    await bot.send_message(chat_id, f"{escape(card_text)}\n\n{link}", reply_markup=share_markup(share_url))


async def open_session(bot: Bot, chat_id: int, sender_tg: int, target: User, state: FSMContext) -> bool:
    """جلسه ارسال پیام ناشناس به target را شروع می‌کند."""
    if target.telegram_id == sender_tg:
        await bot.send_message(chat_id, texts.SELF_LINK)
        return False
    if target.is_banned:
        await bot.send_message(chat_id, texts.UNAVAILABLE)
        return False
    async with SessionLocal() as s:
        me = await get_user_by_tg(s, sender_tg)
        if me and (await s.execute(select(Block.id).where(
                Block.blocker_id == target.id, Block.blocked_id == me.id))).first():
            await bot.send_message(chat_id, texts.BLOCKED_BY_TARGET)
            return False
    await state.set_state(SendForm.waiting_message)
    await state.update_data(target_id=target.id)
    intro = escape(target.start_text) if target.start_text else texts.DEFAULT_START
    text = (f"💌 در حال ارسال پیام ناشناس به « <b>{escape(display_name(target))}</b> » هستی:\n\n"
            f"{intro}\n\n<i>برای انصراف /cancel رو بزن.</i>")
    markup = None
    if target.bio:
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔮 بیو", callback_data=f"bio:{target.id}")]])
    await bot.send_message(chat_id, text, reply_markup=markup)
    return True


async def handle_start(bot: Bot, chat_id: int, user_id: int, payload: str | None, state: FSMContext) -> None:
    await state.clear()
    if payload:
        async with SessionLocal() as s:
            target = await get_user_by_code(s, payload.strip())
        if target is None:
            await bot.send_message(chat_id, texts.INVALID_LINK, reply_markup=main_reply_keyboard())
            return
        await open_session(bot, chat_id, user_id, target, state)
        return
    await bot.send_message(chat_id, texts.WELCOME, reply_markup=main_reply_keyboard())
