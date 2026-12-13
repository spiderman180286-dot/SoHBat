from __future__ import annotations

from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton as B, InlineKeyboardMarkup

from bot.keyboards.menus import kb
from config import settings
from database.connection import SessionLocal
from database.models import Block, Message as MessageRecord, Report, User
from services.messaging import build_markup, mark_seen
from services.users import get_user_by_tg

router = Router(name="reports")
REASONS = ["توهین و آزار", "تهدید", "محتوای نامناسب", "اسپم و تبلیغات", "سایر"]


@router.callback_query(F.data.startswith("report:"))
async def cb_report(c: CallbackQuery):
    rid = int(c.data.split(":")[1])
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, rid)
    if not rec or rec.recipient_telegram_id != c.from_user.id or rec.status != "delivered":
        await c.answer("این پیام برای گزارش در دسترس نیست.", show_alert=True)
        return
    rows = [[B(text=r, callback_data=f"rr:{rid}:{i}")] for i, r in enumerate(REASONS)]
    rows.append([B(text="انصراف", callback_data="rr:x:0")])
    await c.answer()
    await c.message.answer("دلیل گزارش رو انتخاب کن. گزارش برای بررسی مدیر ارسال می‌شه. 🛡️", reply_markup=kb(rows))


@router.callback_query(F.data.startswith("rr:"))
async def cb_reason(c: CallbackQuery, bot: Bot):
    _, rid_raw, idx_raw = c.data.split(":")
    if rid_raw == "x":
        await c.answer()
        await c.message.edit_text("گزارش لغو شد.")
        return
    rid, reason = int(rid_raw), REASONS[int(idx_raw)]
    async with SessionLocal() as s:
        reporter = await get_user_by_tg(s, c.from_user.id)
        rec = await s.get(MessageRecord, rid)
        if not reporter or not rec or rec.recipient_telegram_id != c.from_user.id or rec.status != "delivered":
            await c.answer("گزارش ثبت نشد؛ پیام در دسترس نیست.", show_alert=True)
            return
        from sqlalchemy import select
        if (await s.execute(select(Report.id).where(Report.reporter_id == reporter.id, Report.message_id == rec.id))).first():
            await c.answer("این پیام رو قبلاً گزارش کردی.", show_alert=True)
            return
        report = Report(reporter_id=reporter.id, message_id=rec.id, reason=reason)
        s.add(report)
        await s.commit()
        report_id, chat, mid = report.id, rec.recipient_telegram_id, rec.delivered_message_id
    for admin in settings.admin_ids:
        try:
            await bot.send_message(
                admin, f"⚠️ <b>گزارش جدید #{report_id}</b>\nپیام: #{rid}\nدلیل: {escape(reason)}",
                reply_markup=kb([[B(text="⛔ مسدودکردن فرستنده", callback_data=f"adminban:{report_id}")],
                                 [B(text="✅ بستن گزارش", callback_data=f"reportclose:{report_id}")]]))
            await bot.copy_message(admin, chat, mid)
        except TelegramAPIError:
            pass
    await c.answer()
    await c.message.edit_text("گزارشت ثبت شد. ممنون که به امن‌تر شدن صحبت کمک می‌کنی. ❤️")


@router.callback_query(F.data.startswith("block:"))
async def cb_block(c: CallbackQuery, bot: Bot):
    from sqlalchemy import select
    rid = int(c.data.split(":")[1])
    async with SessionLocal() as s:
        me = await get_user_by_tg(s, c.from_user.id)
        rec = await s.get(MessageRecord, rid)
        if not me or not rec or rec.recipient_telegram_id != c.from_user.id:
            await c.answer("این پیام در دسترس نیست.", show_alert=True)
            return
        existing = (await s.execute(select(Block).where(
            Block.blocker_id == me.id, Block.blocked_id == rec.sender_id))).scalar_one_or_none()
        if existing:
            await s.delete(existing)
            alert = "این فرستنده از بلاک خارج شد. 🔓"
        else:
            s.add(Block(blocker_id=me.id, blocked_id=rec.sender_id))
            alert = "این فرستنده بلاک شد و دیگه نمی‌تونه برات پیام بفرسته. 🛡️"
        await s.commit()
        markup = await build_markup(s, rec, me)
    await c.answer(alert, show_alert=True)
    try:
        await c.message.edit_reply_markup(reply_markup=markup)
    except TelegramBadRequest:
        pass
