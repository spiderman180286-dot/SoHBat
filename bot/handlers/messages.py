from __future__ import annotations

from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.flows import open_session
from bot.keyboards.menus import main_reply_keyboard, sender_message_menu
from bot.states.forms import EditForm, ReplyForm, SendForm
from config import settings
from database.connection import SessionLocal
from database.models import Message as MessageRecord, User
from services.messaging import _load, build_markup, mark_seen, submit_message
from services.users import get_user_by_code, get_user_by_tg
from utils.helpers import extract_code

router = Router(name="messages")


async def _confirm(m: Message, result, allow_again: bool, reply_label: str | None = None):
    text = reply_label or (texts.SENT_OK_DIRECT if result.delivered else texts.SENT_OK_NOTIFY)
    await m.reply(text, reply_markup=sender_message_menu(result.record_id, result.can_edit, allow_again))


# ───────────── ارسال بدون لینک ─────────────
@router.message(SendForm.waiting_target)
async def target_input(m: Message, state: FSMContext, bot: Bot):
    code = extract_code(m.text or "")
    if not code:
        await m.answer(texts.SEND_TARGET_INVALID)
        return
    async with SessionLocal() as s:
        target = await get_user_by_code(s, code)
    if target is None:
        await m.answer(texts.SEND_TARGET_NOTFOUND)
        return
    await open_session(bot, m.chat.id, m.from_user.id, target, state)


# ───────────── ارسال پیام ناشناس ─────────────
@router.message(SendForm.waiting_message)
async def send_input(m: Message, state: FSMContext, bot: Bot):
    target_id = (await state.get_data()).get("target_id")
    if not target_id:
        await state.clear()
        await m.answer(texts.INVALID_LINK)
        return
    result = await submit_message(bot, m, m.from_user.id, target_id)
    if not result.ok:
        await m.answer(result.error)
        if not result.keep_state:
            await state.clear()
        return
    await state.clear()
    await _confirm(m, result, allow_again=True)


@router.callback_query(F.data.startswith("again:"))
async def cb_again(c: CallbackQuery, state: FSMContext, bot: Bot):
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, int(c.data.split(":")[1]))
        me = await get_user_by_tg(s, c.from_user.id)
        target = await s.get(User, rec.recipient_id) if rec and me and rec.sender_id == me.id else None
    if target is None:
        await c.answer(texts.UNAVAILABLE, show_alert=True)
        return
    await c.answer()
    await open_session(bot, c.from_user.id, c.from_user.id, target, state)


@router.callback_query(F.data.startswith("bio:"))
async def cb_bio(c: CallbackQuery):
    async with SessionLocal() as s:
        target = await s.get(User, int(c.data.split(":")[1]))
    await c.answer((target.bio if target and target.bio else "—")[:200], show_alert=True)


# ───────────── پاسخ ناشناس ─────────────
@router.callback_query(F.data.startswith("reply:"))
async def cb_reply(c: CallbackQuery, state: FSMContext, bot: Bot):
    rid = int(c.data.split(":")[1])
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, rid)
    if not rec or rec.recipient_telegram_id != c.from_user.id or rec.status != "delivered":
        await c.answer("این پیام در دسترس نیست.", show_alert=True)
        return
    await mark_seen(bot, rid, c.from_user.id)
    await state.set_state(ReplyForm.waiting_message)
    await state.update_data(reply_rid=rid)
    await c.answer()
    await c.message.answer("پاسخت رو بفرست؛ به‌صورت ناشناس برای فرستنده ارسال می‌شه. ✍️\nبرای لغو /cancel")


@router.message(ReplyForm.waiting_message)
async def reply_input(m: Message, state: FSMContext, bot: Bot):
    rid = (await state.get_data()).get("reply_rid")
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, rid) if rid else None
    if not rec or rec.recipient_telegram_id != m.from_user.id:
        await state.clear()
        await m.answer("این پیام در دسترس نیست.")
        return
    result = await submit_message(bot, m, m.from_user.id, rec.sender_id, reply_to=rec.from_message_id)
    if not result.ok:
        await m.answer(result.error)
        if not result.keep_state:
            await state.clear()
        return
    await state.clear()
    await _confirm(m, result, allow_again=False,
                   reply_label="پاسخت ناشناس ارسال شد! 💌" if result.delivered else texts.SENT_OK_NOTIFY)


# ───────────── دیدم ─────────────
@router.callback_query(F.data.startswith("seen:"))
async def cb_seen(c: CallbackQuery, bot: Bot):
    rid = int(c.data.split(":")[1])
    outcome = await mark_seen(bot, rid, c.from_user.id)
    if outcome == "none":
        await c.answer("این پیام در دسترس نیست.", show_alert=True)
        return
    await c.answer(texts.SEEN_BUTTON_DONE if outcome == "notified" else texts.SEEN_BUTTON_QUIET)
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, rid)
        recipient = await s.get(User, rec.recipient_id)
        markup = await build_markup(s, rec, recipient)
    try:
        await c.message.edit_reply_markup(reply_markup=markup)
    except TelegramBadRequest:
        pass


# ───────────── ویرایش پیام ارسال‌شده (فقط متن) ─────────────
@router.callback_query(F.data.startswith("edit:"))
async def cb_edit(c: CallbackQuery, state: FSMContext):
    rid = int(c.data.split(":")[1])
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, rid)
        me = await get_user_by_tg(s, c.from_user.id)
    if not rec or not me or rec.sender_id != me.id:
        await c.answer("فقط فرستنده می‌تونه پیام خودش رو ویرایش کنه.", show_alert=True)
        return
    if rec.status != "delivered" or rec.content_type != "text":
        await c.answer("ویرایش فقط برای پیام متنیِ تحویل‌شده ممکنه.", show_alert=True)
        return
    await state.set_state(EditForm.waiting_text)
    await state.update_data(edit_rid=rid)
    await c.answer()
    await c.message.answer("متن جدید پیام رو بفرست. پیام قبلی در صورت موفقیت جایگزین می‌شه. /cancel برای لغو")


@router.message(EditForm.waiting_text)
async def edit_input(m: Message, state: FSMContext, bot: Bot):
    if not m.text:
        await m.answer("ویرایش فقط برای پیام متنیه. متن جدید رو بفرست.")
        return
    if len(m.text) > settings.max_message_length:
        await m.answer(texts.TOO_LONG.format(n=settings.max_message_length))
        return
    rid = (await state.get_data()).get("edit_rid")
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, rid) if rid else None
        me = await get_user_by_tg(s, m.from_user.id)
        if not rec or not me or rec.sender_id != me.id or rec.status != "delivered":
            await state.clear()
            await m.answer("این پیام برای ویرایش در دسترس نیست.")
            return
        recipient = await s.get(User, rec.recipient_id)
        body = m.text + (f"\n\n✍️ {recipient.signature}" if recipient.signature else "")
        try:
            await bot.edit_message_text(body, chat_id=rec.recipient_telegram_id, message_id=rec.delivered_message_id,
                                        entities=m.entities, parse_mode=None,
                                        reply_markup=await build_markup(s, rec, recipient))
        except TelegramAPIError:
            await state.clear()
            await m.answer("تلگرام اجازه ویرایش این پیام رو نداد.")
            return
        rec.is_edited = True
        await s.commit()
    await state.clear()
    await m.answer("پیامت ویرایش شد. ✨")


# ───────────── هر چیز دیگر ─────────────
@router.message()
async def fallback(m: Message):
    await m.answer("برای ارسال پیام ناشناس، لینک اختصاصی یکی از کاربران صحبت رو باز کن یا از منو «💌 ارسال بدون لینک» رو بزن. 💌",
                   reply_markup=main_reply_keyboard())
