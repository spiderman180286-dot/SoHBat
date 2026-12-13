from __future__ import annotations

from aiogram.types import (InlineKeyboardButton as B, InlineKeyboardMarkup, KeyboardButton,
                           ReplyKeyboardMarkup)

from bot import texts


def kb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=texts.BTN_LINK)],
                  [KeyboardButton(text=texts.BTN_SEND), KeyboardButton(text=texts.BTN_SETTINGS)]],
        resize_keyboard=True, is_persistent=True)


def back_button(cb: str = "st:main", label: str = "⬅️ بازگشت") -> InlineKeyboardMarkup:
    return kb([[B(text=label, callback_data=cb)]])


def settings_menu() -> InlineKeyboardMarkup:
    return kb([
        [B(text="🔗 تغییر لینک ناشناس", callback_data="st:link"), B(text="🗣️ نام ناشناس من", callback_data="st:name")],
        [B(text="📝 متن شروع ربات", callback_data="f:start:menu"), B(text="🔮 بیو ناشناس", callback_data="f:bio:menu")],
        [B(text="👁️ اعلان_دیده شدن", callback_data="st:seen"), B(text="📩 نحوه دریافت پیام‌ها", callback_data="st:mode")],
        [B(text="📊 آمار", callback_data="st:stats"), B(text="✍️ امضای پیام‌ها", callback_data="f:sig:menu")],
        [B(text="🔓 حذف همه بلاک‌ها", callback_data="st:unblock")],
    ])


def share_markup(share_url: str) -> InlineKeyboardMarkup:
    return kb([[B(text="اشتراک گذاری", url=share_url)]])


def received_message_menu(rid: int, blocked: bool = False, show_seen: bool = False) -> InlineKeyboardMarkup:
    rows = [[B(text="↩️ پاسخ ناشناس", callback_data=f"reply:{rid}")],
            [B(text="🔓 آنبلاک" if blocked else "🚫 بلاک", callback_data=f"block:{rid}"),
             B(text="⚠️ گزارش", callback_data=f"report:{rid}")]]
    if show_seen:
        rows.append([B(text="👁 دیدم", callback_data=f"seen:{rid}")])
    return kb(rows)


def sender_message_menu(rid: int, can_edit: bool, allow_again: bool) -> InlineKeyboardMarkup | None:
    row = []
    if allow_again:
        row.append(B(text="✉️ ارسال پیام دیگر", callback_data=f"again:{rid}"))
    if can_edit:
        row.append(B(text="✏️ ویرایش", callback_data=f"edit:{rid}"))
    return kb([row]) if row else None


def pull_button() -> InlineKeyboardMarkup:
    return kb([[B(text="📥 دریافت پیام‌ها", callback_data="pull")]])
