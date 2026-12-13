from __future__ import annotations

from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton as B, Message
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from bot import texts
from bot.flows import link_for
from bot.keyboards.menus import back_button, kb, settings_menu
from bot.states.forms import SettingsForm
from config import NAME_LIMIT, TEXT_LIMIT, settings
from database.connection import SessionLocal
from database.models import Block, User
from services.users import code_taken, display_name, get_user_by_tg
from utils.helpers import ANON_ID_RE, extract_code

router = Router(name="settings")


async def _user(s, tg_id: int) -> User:
    return await get_user_by_tg(s, tg_id)


async def show(c: CallbackQuery, text: str, markup=None) -> None:
    try:
        await c.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            await c.message.answer(text, reply_markup=markup)


async def show_settings(event) -> None:
    text = texts.SETTINGS_WELCOME.format(support=escape(settings.support_username))
    if isinstance(event, CallbackQuery):
        await show(event, text, settings_menu())
    else:
        await event.answer(text, reply_markup=settings_menu())


@router.callback_query(F.data == "st:main")
async def cb_main(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await show_settings(c)


# ───────────── تغییر لینک ناشناس ─────────────
@router.callback_query(F.data == "st:link")
async def cb_link(c: CallbackQuery, state: FSMContext, bot: Bot):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
    await state.set_state(SettingsForm.waiting_anon_id)
    await c.answer()
    await show(c, texts.ANON_ID_INTRO.format(code=escape(user.link_code), link=await link_for(bot, user)),
               back_button())


@router.message(SettingsForm.waiting_anon_id)
async def anon_id_input(m: Message, state: FSMContext, bot: Bot):
    code = extract_code(m.text or "")
    if not code or not ANON_ID_RE.match(code):
        await m.answer(texts.ANON_ID_INVALID)
        return
    async with SessionLocal() as s:
        user = await _user(s, m.from_user.id)
        if code == user.link_code:
            await m.answer(texts.ANON_ID_SAME)
            return
        if await code_taken(s, code, exclude_user_id=user.id):
            await m.answer(texts.ANON_ID_TAKEN)
            return
    await state.update_data(new_anon_id=code)
    me = await bot.me()
    await m.answer(texts.ANON_ID_CONFIRM.format(link=f"https://t.me/{me.username}?start={code}"),
                   reply_markup=kb([[B(text="✅ آره تغییر بده", callback_data="st:anon_yes"),
                                     B(text="❌ نه منصرف شدم", callback_data="st:anon_no")]]))


@router.callback_query(F.data == "st:anon_no")
async def anon_no(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await show_settings(c)


@router.callback_query(F.data == "st:anon_yes")
async def anon_yes(c: CallbackQuery, state: FSMContext, bot: Bot):
    code = (await state.get_data()).get("new_anon_id")
    if not code:
        await c.answer("درخواست منقضی شده؛ از تنظیمات دوباره شروع کن.", show_alert=True)
        return
    try:
        async with SessionLocal() as s:
            user = await _user(s, c.from_user.id)
            if await code_taken(s, code, exclude_user_id=user.id):
                await c.answer(texts.ANON_ID_TAKEN, show_alert=True)
                return
            user.link_code = code
            await s.commit()
            link = await link_for(bot, user)
    except IntegrityError:
        await c.answer(texts.ANON_ID_TAKEN, show_alert=True)
        return
    await state.clear()
    await c.answer()
    await show(c, texts.ANON_ID_DONE.format(link=link), back_button())


# ───────────── نام ناشناس ─────────────
@router.callback_query(F.data == "st:name")
async def cb_name(c: CallbackQuery, state: FSMContext):
    await state.clear()
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
    await c.answer()
    await show(c, texts.NAME_INTRO.format(name=escape(display_name(user))), kb([
        [B(text="✏️ نام سفارشی", callback_data="st:name_custom"), B(text="👤 نام تلگرام", callback_data="st:name_tg")],
        [B(text="⬅️ بازگشت", callback_data="st:main")]]))


@router.callback_query(F.data == "st:name_tg")
async def cb_name_tg(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        user.name_mode = "telegram"
        await s.commit()
    await c.answer()
    await show(c, texts.NAME_TG_DONE.format(name=escape(display_name(user))), back_button("st:name"))


@router.callback_query(F.data == "st:name_custom")
async def cb_name_custom(c: CallbackQuery, state: FSMContext):
    await state.set_state(SettingsForm.waiting_name)
    await c.answer()
    await show(c, texts.NAME_ASK, back_button("st:name"))


@router.message(SettingsForm.waiting_name)
async def name_input(m: Message, state: FSMContext):
    name = (m.text or "").strip()
    if not name:
        await m.answer(texts.TEXT_ONLY)
        return
    if len(name) > NAME_LIMIT:
        await m.answer(texts.TEXT_TOO_LONG.format(limit=NAME_LIMIT, n=len(name)))
        return
    async with SessionLocal() as s:
        user = await _user(s, m.from_user.id)
        user.display_name, user.name_mode = name, "custom"
        await s.commit()
    await state.clear()
    await m.answer(texts.NAME_DONE.format(name=escape(name)), reply_markup=back_button())


# ───────────── متن شروع / بیو / امضا ─────────────
def _feature_menu(key: str, has_value: bool):
    f = texts.FEATURES[key]
    if not has_value:
        return f["intro"], kb([[B(text=f["b_set"], callback_data=f"f:{key}:set")],
                               [B(text="⬅️ انصراف", callback_data="st:main")]])
    return f["menu"], kb([
        [B(text=f["b_view"], callback_data=f"f:{key}:view"), B(text=f["b_edit"], callback_data=f"f:{key}:set")],
        [B(text=f["b_del"], callback_data=f"f:{key}:del")],
        [B(text=f["b_back"], callback_data="st:main")]])


@router.callback_query(F.data.regexp(r"^f:(start|bio|sig):(menu|set|view|del)$"))
async def cb_feature(c: CallbackQuery, state: FSMContext):
    _, key, action = c.data.split(":")
    f = texts.FEATURES[key]
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        value = getattr(user, f["field"])
        if action == "del":
            setattr(user, f["field"], "")
            await s.commit()
    await c.answer()
    if action == "menu":
        await state.clear()
        text, markup = _feature_menu(key, bool(value))
        await show(c, text, markup)
    elif action == "set":
        await state.set_state(SettingsForm.waiting_text)
        await state.update_data(feature=key)
        await show(c, f["ask"], back_button(f"f:{key}:menu"))
    elif action == "view":
        await show(c, f["view"].format(value=escape(value)), back_button(f"f:{key}:menu"))
    else:  # del
        await state.clear()
        await show(c, f["deleted"], back_button())


@router.message(SettingsForm.waiting_text)
async def feature_input(m: Message, state: FSMContext):
    key = (await state.get_data()).get("feature")
    f = texts.FEATURES.get(key)
    if f is None:
        await state.clear()
        return
    value = (m.text or "").strip()
    if not value:
        await m.answer(texts.TEXT_ONLY)
        return
    if len(value) > TEXT_LIMIT:
        await m.answer(texts.TEXT_TOO_LONG.format(limit=TEXT_LIMIT, n=len(value)))
        return
    async with SessionLocal() as s:
        user = await _user(s, m.from_user.id)
        setattr(user, f["field"], value)
        await s.commit()
    await state.clear()
    await m.answer(f["ok"], reply_markup=back_button())


# ───────────── اعلان دیده شدن ─────────────
def _seen_markup(on: bool):
    label = "❌ مخفی کردن اعلان مشاهده پیام" if on else "✅ فعال کردن اعلان مشاهده پیام"
    return kb([[B(text=label, callback_data="st:seen_toggle")], [B(text="⬅️ بازگشت", callback_data="st:main")]])


@router.callback_query(F.data == "st:seen")
async def cb_seen(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
    await c.answer()
    await show(c, texts.SEEN_INFO, _seen_markup(user.seen_notice))


@router.callback_query(F.data == "st:seen_toggle")
async def cb_seen_toggle(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        user.seen_notice = not user.seen_notice
        on = user.seen_notice
        await s.commit()
    await c.answer(texts.SEEN_ON_ALERT if on else texts.SEEN_OFF_ALERT, show_alert=True)
    await show(c, texts.SEEN_INFO, _seen_markup(on))


# ───────────── نحوه دریافت پیام‌ها ─────────────
def _mode_view(mode: str):
    if mode == "direct":
        return texts.MODE_DIRECT, kb([[B(text="🔔 تغییر به اعلان /newmsg", callback_data="st:mode_toggle")],
                                      [B(text="⬅️ بازگشت", callback_data="st:main")]])
    return texts.MODE_NOTIFY, kb([[B(text="🔔 تغییر به ارسال مستقیم", callback_data="st:mode_toggle")],
                                  [B(text="⬅️ بازگشت", callback_data="st:main")]])


@router.callback_query(F.data == "st:mode")
async def cb_mode(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
    await c.answer()
    text, markup = _mode_view(user.receive_mode)
    await show(c, text, markup)


@router.callback_query(F.data == "st:mode_toggle")
async def cb_mode_toggle(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        user.receive_mode = "notify" if user.receive_mode == "direct" else "direct"
        mode = user.receive_mode
        await s.commit()
    await c.answer(texts.MODE_TO_DIRECT if mode == "direct" else texts.MODE_TO_NOTIFY, show_alert=True)
    text, markup = _mode_view(mode)
    await show(c, text, markup)


# ───────────── آمار ─────────────
@router.callback_query(F.data == "st:stats")
async def cb_stats(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        blocked = await s.scalar(select(func.count(Block.id)).where(Block.blocker_id == user.id)) or 0
    await c.answer()
    await show(c, texts.STATS.format(sent=user.messages_sent, received=user.messages_received, blocked=blocked),
               back_button())


# ───────────── حذف همه بلاک‌ها ─────────────
@router.callback_query(F.data == "st:unblock")
async def cb_unblock(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        n = await s.scalar(select(func.count(Block.id)).where(Block.blocker_id == user.id)) or 0
    await c.answer()
    if not n:
        await show(c, texts.UNBLOCK_NONE, back_button())
        return
    await show(c, texts.UNBLOCK_ASK.format(n=n), kb([[B(text="🔓 آنبلاک همه", callback_data="st:unblock_all")],
                                                    [B(text="⬅️ بازگشت", callback_data="st:main")]]))


@router.callback_query(F.data == "st:unblock_all")
async def cb_unblock_all(c: CallbackQuery):
    async with SessionLocal() as s:
        user = await _user(s, c.from_user.id)
        await s.execute(delete(Block).where(Block.blocker_id == user.id))
        await s.commit()
    await c.answer()
    await show(c, texts.UNBLOCK_DONE, back_button())
