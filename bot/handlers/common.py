from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select

from bot import texts
from bot.flows import handle_start, send_link_card
from bot.handlers.settings import show_settings
from bot.keyboards.menus import main_reply_keyboard
from bot.states.forms import SendForm
from database.connection import SessionLocal
from services.locks import check_membership
from services.messaging import pull_pending
from services.users import get_user_by_tg

router = Router(name="common")


@router.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject, state: FSMContext, bot: Bot):
    await handle_start(bot, m.chat.id, m.from_user.id, command.args, state)


@router.message(Command("cancel"))
async def cmd_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(texts.CANCELLED, reply_markup=main_reply_keyboard())


async def _link(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    async with SessionLocal() as s:
        user = await get_user_by_tg(s, m.from_user.id)
    await send_link_card(bot, m.chat.id, user)


@router.message(Command("link"))
async def cmd_link(m: Message, state: FSMContext, bot: Bot):
    await _link(m, state, bot)


@router.message(F.text == texts.BTN_LINK)
async def btn_link(m: Message, state: FSMContext, bot: Bot):
    await _link(m, state, bot)


@router.message(F.text == texts.BTN_SEND)
async def btn_send(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await state.set_state(SendForm.waiting_target)
    me = await bot.me()
    await m.answer(texts.SEND_TARGET_ASK.format(bot=me.username))


@router.message(F.text == texts.BTN_SETTINGS)
async def btn_settings(m: Message, state: FSMContext):
    await state.clear()
    await show_settings(m)


async def _pull(bot: Bot, chat_id: int, user_id: int) -> str:
    n = await pull_pending(bot, user_id)
    return texts.PULLED.format(n=n) if n else texts.NO_NEW_MSG


@router.message(Command("newmsg"))
async def cmd_newmsg(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await m.answer(await _pull(bot, m.chat.id, m.from_user.id))


@router.callback_query(F.data == "pull")
async def cb_pull(c: CallbackQuery, bot: Bot):
    await c.answer()
    await bot.send_message(c.from_user.id, await _pull(bot, c.from_user.id, c.from_user.id))


@router.callback_query(F.data == "check_locks")
async def cb_check_locks(c: CallbackQuery, state: FSMContext, bot: Bot):
    if await check_membership(bot, c.from_user.id, use_cache=False):
        await c.answer(texts.GATE_FAIL, show_alert=True)
        return
    await c.answer()
    try:
        await c.message.edit_text(texts.GATE_OK)
    except Exception:
        pass
    payload = (await state.get_data()).get("pending_payload")
    await handle_start(bot, c.from_user.id, c.from_user.id, payload, state)
