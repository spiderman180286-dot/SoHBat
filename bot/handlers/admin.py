from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton as B, Message
from sqlalchemy import func, select

from bot.keyboards.menus import kb
from config import settings
from database.connection import SessionLocal
from database.models import Lock, Message as MessageRecord, Report, User
from services.locks import clear_cache

router = Router(name="admin")


def is_admin(uid: int) -> bool:
    return uid in settings.admin_ids


@router.message(Command("admin"))
async def panel(m: Message):
    if not is_admin(m.from_user.id):
        return
    async with SessionLocal() as s:
        users = await s.scalar(select(func.count(User.id)))
        pending = await s.scalar(select(func.count(Report.id)).where(Report.status == "pending"))
        msgs = await s.scalar(select(func.count(MessageRecord.id)))
        bans = await s.scalar(select(func.count(User.id)).where(User.is_banned == True))  # noqa: E712
    await m.answer(
        f"🛡️ <b>پنل مدیریت صحبت</b>\n\n👥 کاربران: {users}\n💌 پیام‌های ثبت‌شده: {msgs}\n"
        f"⚠️ گزارش‌های در انتظار: {pending}\n⛔ کاربران مسدود: {bans}",
        reply_markup=kb([[B(text="⚠️ گزارش‌ها", callback_data="admin_reports")],
                         [B(text="🔒 قفل‌های عضویت", callback_data="admin_locks")],
                         [B(text="👥 کاربران", callback_data="admin_users")]]))


async def _set_ban(m: Message, value: bool):
    if not is_admin(m.from_user.id):
        return
    parts = (m.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await m.answer(f"روش استفاده: /{'ban' if value else 'unban'} شناسه_عددی_تلگرام")
        return
    if int(parts[1]) in settings.admin_ids:
        await m.answer("مدیرها رو نمی‌شه مسدود کرد.")
        return
    async with SessionLocal() as s:
        user = (await s.execute(select(User).where(User.telegram_id == int(parts[1])))).scalar_one_or_none()
        if not user:
            await m.answer("کاربر پیدا نشد.")
            return
        user.is_banned = value
        await s.commit()
    await m.answer("حساب کاربر مسدود شد. 🛡️" if value else "محدودیت کاربر برداشته شد.")


@router.message(Command("ban"))
async def ban(m: Message):
    await _set_ban(m, True)


@router.message(Command("unban"))
async def unban(m: Message):
    await _set_ban(m, False)


@router.message(Command("reports"))
async def reports_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    async with SessionLocal() as s:
        rows = (await s.execute(select(Report).where(Report.status == "pending")
                                .order_by(Report.id.desc()).limit(15))).scalars().all()
    if not rows:
        await m.answer("گزارش در انتظار وجود نداره. ✅")
        return
    await m.answer("\n".join(f"گزارش #{r.id} | پیام #{r.message_id} | دلیل: {escape(r.reason)}" for r in rows))


@router.callback_query(F.data == "admin_reports")
async def admin_reports(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        rows = (await s.execute(select(Report).where(Report.status == "pending")
                                .order_by(Report.id.desc()).limit(10))).scalars().all()
    if not rows:
        await c.answer("گزارش بازی وجود نداره.", show_alert=True)
        return
    for r in rows:
        await c.message.answer(
            f"گزارش #{r.id} | پیام #{r.message_id} | {escape(r.reason)}",
            reply_markup=kb([[B(text="⛔ مسدودکردن فرستنده", callback_data=f"adminban:{r.id}"),
                              B(text="بستن گزارش", callback_data=f"reportclose:{r.id}")]]))
    await c.answer()


@router.callback_query(F.data == "admin_locks")
async def admin_locks(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        rows = (await s.execute(select(Lock))).scalars().all()
    if not rows:
        await c.message.answer("قفل عضویتی ثبت نشده.\nبرای افزودن: /lockadd عنوان | @channel | https://t.me/channel")
        await c.answer()
        return
    for x in rows:
        await c.message.answer(
            f"#{x.id} {escape(x.title)} | {'فعال' if x.enabled else 'خاموش'}\n{escape(x.chat_id)} | {escape(x.invite_link)}",
            reply_markup=kb([[B(text="خاموش/روشن", callback_data=f"locktoggle:{x.id}"),
                              B(text="حذف", callback_data=f"lockdel:{x.id}")]]))
    await c.message.answer("برای افزودن قفل: /lockadd عنوان | @channel | https://t.me/channel")
    await c.answer()


@router.message(Command("lockadd"))
async def lockadd(m: Message):
    if not is_admin(m.from_user.id):
        return
    parts = [x.strip() for x in (m.text or "").partition(" ")[2].split("|")]
    if len(parts) != 3 or not all(parts):
        await m.answer("نمونه:\n/lockadd کانال نمونه | @channel | https://t.me/channel")
        return
    title, chat, link = parts
    if not link.startswith("https://t.me/"):
        await m.answer("لینک باید از نوع https://t.me/... باشد.")
        return
    async with SessionLocal() as s:
        s.add(Lock(title=title, chat_id=chat, invite_link=link, enabled=True))
        await s.commit()
    clear_cache()
    await m.answer("قفل عضویت اضافه شد. ربات باید در کانال ادمین باشه تا عضویت رو بررسی کنه. ✅")


@router.callback_query(F.data.startswith("locktoggle:"))
async def locktoggle(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        lock = await s.get(Lock, int(c.data.split(":")[1]))
        if not lock:
            await c.answer("قفل پیدا نشد.")
            return
        lock.enabled = not lock.enabled
        value = lock.enabled
        await s.commit()
    clear_cache()
    await c.answer("قفل فعال شد." if value else "قفل خاموش شد.", show_alert=True)


@router.callback_query(F.data.startswith("lockdel:"))
async def lockdel(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        lock = await s.get(Lock, int(c.data.split(":")[1]))
        if lock:
            await s.delete(lock)
            await s.commit()
    clear_cache()
    await c.answer("قفل حذف شد.")


@router.callback_query(F.data.startswith("reportclose:"))
async def close_report(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        report = await s.get(Report, int(c.data.split(":")[1]))
        if report:
            report.status = "closed"
            await s.commit()
    await c.answer("گزارش بسته شد.", show_alert=True)


@router.callback_query(F.data.startswith("adminban:"))
async def adminban(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        report = await s.get(Report, int(c.data.split(":")[1]))
        rec = await s.get(MessageRecord, report.message_id) if report else None
        sender = await s.get(User, rec.sender_id) if rec else None
        if not sender:
            await c.answer("فرستنده پیدا نشد.", show_alert=True)
            return
        if sender.telegram_id in settings.admin_ids:
            await c.answer("مدیرها رو نمی‌شه مسدود کرد.", show_alert=True)
            return
        sender.is_banned = True
        report.status = "closed"
        await s.commit()
    await c.answer("حساب فرستنده مسدود و گزارش بسته شد.", show_alert=True)


@router.callback_query(F.data == "admin_users")
async def admin_users(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return
    async with SessionLocal() as s:
        rows = (await s.execute(select(User).order_by(User.id.desc()).limit(15))).scalars().all()
    lines = [f"{escape(u.tg_name or u.display_name or '-')} | ID: {u.telegram_id} | {'مسدود' if u.is_banned else 'فعال'}"
             for u in rows]
    await c.message.answer("👥 آخرین کاربران:\n" + "\n".join(lines))
    await c.answer()
