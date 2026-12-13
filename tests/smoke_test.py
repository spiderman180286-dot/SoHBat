"""تست آفلاین کل ربات (بدون اینترنت و بدون توکن واقعی).

اجرا از ریشه پروژه:   python -m tests.smoke_test
یک «تلگرام جعلی» جایگزین شبکه می‌شود و همه سناریوهای ربات را اجرا می‌کند.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from datetime import datetime

DB = os.path.join(tempfile.mkdtemp(), "smoke.db")
os.environ.update(BOT_TOKEN="123456:TESTTOKEN", ADMIN_IDS="1", DATABASE_URL=f"sqlite+aiosqlite:///{DB}",
                  MESSAGE_COOLDOWN="0", INITIAL_LOCKS="", TELEGRAM_PROXY="", BOT_USERNAME="SoHBatChatBot")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.fsm.storage.memory import MemoryStorage  # noqa: E402
from aiogram.types import (Chat, ChatMemberLeft, ChatMemberMember, Message, MessageId,  # noqa: E402
                           User as TgUser)
from sqlalchemy import func, select  # noqa: E402

from bot.handlers import setup_handlers  # noqa: E402
from database.connection import SessionLocal, init_db  # noqa: E402
from database.models import Block, Message as MessageRecord, User  # noqa: E402

BOT_USER = TgUser(id=999, is_bot=True, first_name="SoHBat", username="SoHBatChatBot")


class FakeTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls: list = []
        self.mid = 5000
        self.member_status = "member"

    async def close(self): ...
    async def stream_content(self, *a, **k): raise NotImplementedError

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.calls.append(method)
        if name == "GetMe":
            return BOT_USER
        if name == "GetChatMember":
            u = TgUser(id=method.user_id, is_bot=False, first_name="x")
            return ChatMemberMember(user=u) if self.member_status == "member" else ChatMemberLeft(user=u)
        if name == "CopyMessage":
            return MessageId(message_id=self.mid)
        if name.startswith("Send"):
            self.mid += 1
            chat_id = method.chat_id if isinstance(method.chat_id, int) else 0
            return Message(message_id=self.mid, date=datetime.now(), chat=Chat(id=chat_id, type="private"),
                           text=getattr(method, "text", None))
        return True


fake = FakeTelegram()
bot = Bot(token="123456:TESTTOKEN", session=fake,
          default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
dp = Dispatcher(storage=MemoryStorage())
setup_handlers(dp)

_uid = 0
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, info: str = ""):
    results.append((name, bool(cond)))
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else f"   <-- {info}"))


def _next() -> int:
    global _uid
    _uid += 1
    return _uid


def _from(uid: int, name: str):
    return {"id": uid, "is_bot": False, "first_name": name}


async def say(uid: int, text: str | None = None, name: str = "User", **extra) -> int:
    mid = _next() + 1000
    msg = {"message_id": mid, "date": int(time.time()), "chat": {"id": uid, "type": "private"},
           "from": _from(uid, name)}
    if text is not None:
        msg["text"] = text
        if text.startswith("/"):
            msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    msg.update(extra)
    await dp.feed_raw_update(bot, {"update_id": _next(), "message": msg})
    return mid


async def press(uid: int, data: str, name: str = "User"):
    await dp.feed_raw_update(bot, {"update_id": _next(), "callback_query": {
        "id": str(_next()), "from": _from(uid, name), "chat_instance": "ci", "data": data,
        "message": {"message_id": 9000 + _next(), "date": int(time.time()), "chat": {"id": uid, "type": "private"},
                    "from": {"id": 999, "is_bot": True, "first_name": "SoHBat"}, "text": "old"}}})


def sent(chat: int | None = None, kinds=("SendMessage",)):
    return [c for c in fake.calls if type(c).__name__ in kinds and (chat is None or c.chat_id == chat)]


def texts_to(chat: int) -> list[str]:
    return [(getattr(c, "text", None) or getattr(c, "caption", None) or "") for c in fake.calls
            if type(c).__name__.startswith("Send") and c.chat_id == chat]


def alerts() -> list[str]:
    return [c.text for c in fake.calls if type(c).__name__ == "AnswerCallbackQuery" and c.text]


def last_markup_buttons(chat: int):
    for c in reversed(fake.calls):
        if type(c).__name__.startswith("Send") and c.chat_id == chat and c.reply_markup is not None:
            mk = c.reply_markup
            rows = getattr(mk, "inline_keyboard", None) or getattr(mk, "keyboard", [])
            return [b for row in rows for b in row]
    return []


async def db_user(tg: int) -> User:
    async with SessionLocal() as s:
        return (await s.execute(select(User).where(User.telegram_id == tg))).scalar_one()


async def last_record() -> MessageRecord:
    async with SessionLocal() as s:
        return (await s.execute(select(MessageRecord).order_by(MessageRecord.id.desc()).limit(1))).scalar_one()


async def main():
    await init_db()
    A, B_, C, ADMIN = 100, 200, 300, 1

    print("\n۱) شروع، منوی ثابت و لینک ناشناس")
    await say(A, "/start", "Ya-Sin")
    mk = [c for c in sent(A) if c.reply_markup][-1].reply_markup
    labels = [b.text for row in mk.keyboard for b in row]
    check("کیبورد ثابت ۳ دکمه‌ای", labels == ["🔗 لینک ناشناس من", "💌 ارسال بدون لینک", "⚙️ تنظیمات"], labels)
    fake.calls.clear()
    await say(A, "🔗 لینک ناشناس من", "Ya-Sin")
    t = texts_to(A)
    check("پیام لینک + کارت اشتراک", len(t) == 2 and "لینک ناشناس شما" in t[0] and "سلام • Ya-Sin • هستم" in t[1], t)
    btn = last_markup_buttons(A)
    check("دکمه اشتراک‌گذاری (share url)", btn and btn[0].text == "اشتراک گذاری" and "t.me/share/url" in btn[0].url)
    fake.calls.clear()
    await say(A, "/link", "Ya-Sin")
    check("دستور /link کار می‌کند", len(texts_to(A)) == 2)

    print("\n۲) منوی تنظیمات")
    fake.calls.clear()
    await say(A, "⚙️ تنظیمات", "Ya-Sin")
    t = texts_to(A)[0]
    check("متن تنظیمات + پشتیبانی", "به بخش تنظیمات ربات خوش اومدی" in t and "پشتیبانی" in t, t)
    check("۹ دکمه شیشه‌ای تنظیمات", len(last_markup_buttons(A)) == 9, len(last_markup_buttons(A)))

    print("\n۳) تغییر لینک ناشناس")
    await say(B_, "/start", "Bob")
    await press(A, "st:link", "Ya-Sin")
    await say(A, "ab", "Ya-Sin")
    check("شناسه کوتاه رد می‌شود", any("نامعتبر" in x for x in texts_to(A)))
    await say(B_, "Yasin", "Bob")  # B در حالت عادی است؛ فقط برای ساخت کاربر B
    await press(B_, "st:link", "Bob")
    await say(B_, "bobby", "Bob")
    await press(B_, "st:anon_yes", "Bob")
    check("کاربر B شناسه bobby گرفت", (await db_user(B_)).link_code == "bobby")
    await press(A, "st:link", "Ya-Sin")
    fake.calls.clear()
    await say(A, "BOBBY", "Ya-Sin")
    check("شناسه تکراری (بدون حساسیت به بزرگی حروف)", any("قبلا گرفته شده" in x for x in texts_to(A)), texts_to(A))
    fake.calls.clear()
    await say(A, "Yasin", "Ya-Sin")
    t = texts_to(A)[0]
    check("پیام تأیید + هشدار انقضا", "آیا اطمینان دارید" in t and "منقضی میشود" in t and "start=Yasin" in t, t)
    await press(A, "st:anon_yes", "Ya-Sin")
    check("لینک جدید ذخیره شد", (await db_user(A)).link_code == "Yasin")
    check("پیام موفقیت", any("با موفقیت آپدیت شد" in x for x in [c.text for c in fake.calls if type(c).__name__ == "EditMessageText"]))

    print("\n۴) نام ناشناس")
    await press(A, "st:name_custom", "Ya-Sin")
    await say(A, "Yas", "Ya-Sin")
    u = await db_user(A)
    check("نام سفارشی", u.display_name == "Yas" and u.name_mode == "custom")
    await press(A, "st:name_tg", "Ya-Sin")
    check("بازگشت به نام تلگرام", (await db_user(A)).name_mode == "telegram")

    print("\n۵) متن شروع، بیو و امضا")
    for key, val, field in (("start", "سلام و وقت بخیر", "start_text"), ("bio", "حالتان چطوره", "bio"), ("sig", "خخ", "signature")):
        await press(A, f"f:{key}:menu", "Ya-Sin")
        await press(A, f"f:{key}:set", "Ya-Sin")
        await say(A, val, "Ya-Sin")
        check(f"تنظیم {key}", getattr(await db_user(A), field) == val)
    await press(A, "f:sig:set", "Ya-Sin")
    fake.calls.clear()
    await say(A, "x" * 201, "Ya-Sin")
    check("سقف ۲۰۰ کاراکتر", any("حداکثر 200" in x for x in texts_to(A)), texts_to(A))
    fake.calls.clear()
    await press(A, "f:sig:menu", "Ya-Sin")
    edit = [c for c in fake.calls if type(c).__name__ == "EditMessageText"][-1]
    labels = [b.text for row in edit.reply_markup.inline_keyboard for b in row]
    check("منوی مدیریت امضا (مشاهده/تغییر/حذف/بازگشت)", labels == ["👀 مشاهده امضا", "✏️ تغییر امضا", "✂️ حذف امضا", "⬅️ بازگشت"], labels)
    await press(A, "f:start:view", "Ya-Sin")
    await press(A, "f:bio:del", "Ya-Sin")
    check("حذف بیو", (await db_user(A)).bio == "")
    await press(A, "f:bio:set", "Ya-Sin")
    await say(A, "حالتان چطوره", "Ya-Sin")

    print("\n۶) باز کردن لینک ناشناس + بیو + متن شروع")
    fake.calls.clear()
    await say(B_, "/start Yasin", "Bob")
    t = texts_to(B_)[0]
    check("جمله «در حال ارسال پیام ناشناس به …» + متن شروع", "در حال ارسال پیام ناشناس به « <b>Ya-Sin</b> » هستی:" in t and "سلام و وقت بخیر" in t, t)
    btn = last_markup_buttons(B_)
    check("دکمه بیو", btn and btn[0].callback_data.startswith("bio:"))
    await press(B_, btn[0].callback_data, "Bob")
    check("پاپ‌آپ بیو", "حالتان چطوره" in alerts())
    fake.calls.clear()
    await say(A, "/start Yasin", "Ya-Sin")
    check("لینک خود کاربر", any("لینک خودته" in x for x in texts_to(A)))
    await say(B_, "/start nonexistent99", "Bob")
    check("لینک نامعتبر", any("معتبر نیست" in x for x in texts_to(B_)))

    print("\n۷) ارسال در حالت اعلان /newmsg + اعلان دیده‌شدن")
    await say(B_, "/start Yasin", "Bob")
    fake.calls.clear()
    mid = await say(B_, "سلام ناشناس", "Bob")
    check("اعلان /newmsg برای گیرنده", any("/newmsg" in x for x in texts_to(A)), texts_to(A))
    check("تأیید برای فرستنده", any("پیامت فرستاده شد" in x for x in texts_to(B_)))
    rec = await last_record()
    check("پیام در صف (pending) است", rec.status == "pending" and rec.text == "سلام ناشناس")
    fake.calls.clear()
    await say(A, "/newmsg", "Ya-Sin")
    t = texts_to(A)
    check("پیام با امضا تحویل شد", any("سلام ناشناس" in x and "✍️ خخ" in x for x in t), t)
    seen = [c for c in sent(B_) if "این پیامت رو دید" in (getattr(c, "text", None) or "")]
    check("اعلان «این پیامت رو دید» برای فرستنده (ریپلای به پیام اصلی)", seen and seen[0].reply_parameters.message_id == mid)
    rec = await last_record()
    check("محتوا بعد از تحویل پاک شد", rec.status == "delivered" and rec.text is None)
    fake.calls.clear()
    await say(A, "/newmsg", "Ya-Sin")
    check("بدون پیام جدید", any("پیام جدیدی" in x for x in texts_to(A)))

    print("\n۸) خاموش کردن اعلان دیده‌شدن")
    await press(A, "st:seen_toggle", "Ya-Sin")
    check("پاپ‌آپ غیرفعال‌سازی", any("عدم ارسال اعلان با موفقیت فعال شد" in a for a in alerts()))
    await say(B_, "/start Yasin", "Bob")
    await say(B_, "دومی", "Bob")
    fake.calls.clear()
    await say(A, "/newmsg", "Ya-Sin")
    check("وقتی خاموش است اعلان دیده‌شدن نمی‌رود", not [c for c in sent(B_) if "این پیامت رو دید" in (getattr(c, "text", None) or "")])
    await press(A, "st:seen_toggle", "Ya-Sin")
    check("پاپ‌آپ فعال‌سازی", any("ارسال اعلان با موفقیت فعال شد" in a for a in alerts()))

    print("\n۹) ارسال مستقیم، رسانه‌ها و دکمه «دیدم»")
    await press(A, "st:mode", "Ya-Sin")
    await press(A, "st:mode_toggle", "Ya-Sin")
    check("پاپ‌آپ ارسال مستقیم", any("مستقیم برات ارسال می‌شن" in a for a in alerts()))
    await say(B_, "/start Yasin", "Bob")
    fake.calls.clear()
    mid = await say(B_, None, "Bob", photo=[{"file_id": "PH1", "file_unique_id": "u", "width": 1, "height": 1}], caption="کپشن")
    ph = sent(A, ("SendPhoto",))
    check("عکس مستقیم با کپشن+امضا", ph and "کپشن" in ph[0].caption and "✍️ خخ" in ph[0].caption, [p.caption for p in ph])
    seen_btn = [b for row in ph[0].reply_markup.inline_keyboard for b in row if b.callback_data.startswith("seen:")]
    check("دکمه 👁 دیدم", bool(seen_btn))
    fake.calls.clear()
    await press(A, seen_btn[0].callback_data, "Ya-Sin")
    check("دیدم → اعلان برای فرستنده", any("این پیامت رو دید" in (c.text or "") for c in sent(B_)))
    await say(B_, "/start Yasin", "Bob")
    fake.calls.clear()
    await say(B_, None, "Bob", sticker={"file_id": "ST1", "file_unique_id": "u", "type": "regular", "width": 1, "height": 1, "is_animated": False, "is_video": False})
    check("استیکر + امضای جدا", sent(A, ("SendSticker",)) and any("✍️ خخ" in x for x in texts_to(A)))
    await say(B_, "/start Yasin", "Bob")
    fake.calls.clear()
    await say(B_, None, "Bob", voice={"file_id": "VO1", "file_unique_id": "u", "duration": 1})
    check("ویس", bool(sent(A, ("SendVoice",))))
    await say(B_, "/start Yasin", "Bob")
    fake.calls.clear()
    await say(B_, None, "Bob", video={"file_id": "V", "file_unique_id": "u", "width": 1, "height": 1, "duration": 1})
    check("ویدئو رد می‌شود", any("ویدئو" in x for x in texts_to(B_)) and not sent(A, ("SendVideo",)))
    fake.calls.clear()
    await say(B_, None, "Bob", document={"file_id": "D", "file_unique_id": "u", "mime_type": "application/pdf"})
    check("سند", bool(sent(A, ("SendDocument",))))

    print("\n۱۰) پاسخ ناشناس دوطرفه")
    await say(B_, "/start Yasin", "Bob")
    mid_b = await say(B_, "سوال دارم", "Bob")
    rec = await last_record()
    await press(A, f"reply:{rec.id}", "Ya-Sin")
    fake.calls.clear()
    await say(A, "جواب شما", "Ya-Sin")
    notice = [x for x in texts_to(B_) if "/newmsg" in x]
    check("بوب (حالت اعلان) نوتیف می‌گیرد", bool(notice), texts_to(B_))
    await say(B_, "/newmsg", "Bob")
    got = [c for c in sent(B_) if (c.text or "").startswith("جواب شما")]
    check("پاسخ به‌صورت ریپلای روی پیام اصلی بوب", got and got[0].reply_parameters.message_id == mid_b)

    print("\n۱۱) ویرایش پیام")
    await say(B_, "/start Yasin", "Bob")
    await say(B_, "متن غلط", "Bob")
    rec = await last_record()
    check("حالت direct → delivered", rec.status == "delivered" and rec.content_type == "text")
    await press(B_, f"edit:{rec.id}", "Bob")
    fake.calls.clear()
    await say(B_, "متن درست", "Bob")
    ed = [c for c in fake.calls if type(c).__name__ == "EditMessageText"]
    check("ویرایش در چت گیرنده", ed and ed[0].chat_id == A and "متن درست" in ed[0].text)

    print("\n۱۲) بلاک / آنبلاک / حذف همه بلاک‌ها")
    rec = await last_record()
    await say(B_, "/start Yasin", "Bob")          # جلسه قبل از بلاک باز شده
    await press(A, f"block:{rec.id}", "Ya-Sin")
    async with SessionLocal() as s:
        n = await s.scalar(select(func.count(Block.id)))
    check("بلاک ثبت شد", n == 1)
    fake.calls.clear()
    await say(B_, "هنوز هستم", "Bob")
    check("فرستنده بلاک‌شده پیام نمی‌دهد (وسط جلسه)", any("مسدود کرده" in x for x in texts_to(B_)) and not texts_to(A))
    fake.calls.clear()
    await say(B_, "/start Yasin", "Bob")
    check("فرستنده بلاک‌شده جلسه جدید نمی‌گیرد", any("مسدود کرده" in x for x in texts_to(B_)))
    fake.calls.clear()
    await press(A, "st:unblock", "Ya-Sin")
    check("پیام تعداد بلاک‌ها", any("1 نفر را بلاک کرده اید" in (c.text or "") for c in fake.calls if type(c).__name__ == "EditMessageText"))
    await press(A, "st:unblock_all", "Ya-Sin")
    async with SessionLocal() as s:
        n = await s.scalar(select(func.count(Block.id)))
    check("آنبلاک همه", n == 0)
    await press(A, f"block:{rec.id}", "Ya-Sin")
    await press(A, f"block:{rec.id}", "Ya-Sin")
    async with SessionLocal() as s:
        n = await s.scalar(select(func.count(Block.id)))
    check("دکمه بلاک/آنبلاک تاگل است", n == 0)

    print("\n۱۳) آمار")
    fake.calls.clear()
    await press(A, "st:stats", "Ya-Sin")
    t = [c.text for c in fake.calls if type(c).__name__ == "EditMessageText"][0]
    check("قالب آمار", "پیام های ارسال شده:" in t and "پیام های دریافت شده:" in t and "افراد بلاک شده: 0" in t, t)

    print("\n۱۴) گزارش و پنل مدیر")
    await say(B_, "/start Yasin", "Bob")
    await say(B_, "پیام بد", "Bob")
    rec = await last_record()
    await press(A, f"report:{rec.id}", "Ya-Sin")
    fake.calls.clear()
    await press(A, f"rr:{rec.id}:0", "Ya-Sin")
    adm = sent(ADMIN)
    check("گزارش برای ادمین ارسال شد", adm and "گزارش جدید" in adm[0].text)
    ban_btn = [b for row in adm[0].reply_markup.inline_keyboard for b in row if b.callback_data.startswith("adminban:")][0]
    fake.calls.clear()
    await press(A, f"rr:{rec.id}:0", "Ya-Sin")
    check("گزارش تکراری رد می‌شود", any("قبلاً گزارش" in a for a in alerts()))
    await say(ADMIN, "/admin", "Admin")
    check("پنل مدیر", any("پنل مدیریت" in x for x in texts_to(ADMIN)))
    fake.calls.clear()
    await say(A, "/admin", "Ya-Sin")
    check("کاربر عادی به پنل دسترسی ندارد", not [x for x in texts_to(A) if "پنل مدیریت" in x])
    await press(ADMIN, ban_btn.callback_data, "Admin")
    check("بن فرستنده توسط ادمین", (await db_user(B_)).is_banned)
    fake.calls.clear()
    await say(B_, "/start", "Bob")
    check("کاربر بن‌شده پیام محدودیت می‌گیرد", any("محدود شده" in x for x in texts_to(B_)))
    await say(ADMIN, f"/unban {B_}", "Admin")
    check("آنبن", not (await db_user(B_)).is_banned)

    print("\n۱۵) قفل عضویت اجباری")
    await say(ADMIN, "/lockadd کانال تست | @testchan | https://t.me/testchan", "Admin")
    fake.fake = None
    fake.member_status = "left"
    fake.calls.clear()
    await say(C, "/start Yasin", "Carol")
    gate = [c for c in sent(C) if "عضو شو" in (getattr(c, "text", None) or "")]
    check("پیام قفل با دکمه عضویت/بررسی", gate and len(gate[0].reply_markup.inline_keyboard) == 2)
    fake.calls.clear()
    await press(C, "check_locks", "Carol")
    check("هنوز عضو نیست", any("هنوز عضویت" in a for a in alerts()))
    fake.member_status = "member"
    fake.calls.clear()
    await press(C, "check_locks", "Carol")
    check("بعد از عضویت، لینک ناشناس اولیه ادامه پیدا می‌کند", any("در حال ارسال پیام ناشناس به" in x for x in texts_to(C)), texts_to(C))
    await say(ADMIN, "/admin", "Admin")
    # خاموش کردن قفل
    async with SessionLocal() as s:
        from database.models import Lock
        lock = (await s.execute(select(Lock))).scalars().first()
    await press(ADMIN, f"locktoggle:{lock.id}", "Admin")

    print("\n۱۶) ارسال بدون لینک")
    await say(C, "/cancel", "Carol")
    await say(C, "💌 ارسال بدون لینک", "Carol")
    fake.calls.clear()
    await say(C, "https://t.me/SoHBatChatBot?start=Yasin", "Carol")
    check("لینک کامل پذیرفته شد", any("در حال ارسال پیام ناشناس به" in x for x in texts_to(C)), texts_to(C))
    await say(C, "/cancel", "Carol")
    await say(C, "💌 ارسال بدون لینک", "Carol")
    fake.calls.clear()
    await say(C, "no_such_user", "Carol")
    check("شناسه ناموجود", any("پیدا نشد" in x for x in texts_to(C)))
    await say(C, "⚙️ تنظیمات", "Carol")
    check("دکمه منو در میانه‌ی state کار می‌کند", any("تنظیمات ربات" in x for x in texts_to(C)))

    print("\n۱۷) ایمنی ورودی‌ها")
    fake.calls.clear()
    await say(A, "<b>تست</b> & <script>", "Ya-Sin")
    check("متن دلخواه خارج از جریان خطا نمی‌دهد", bool(texts_to(A)))
    await press(A, "f:start:set", "Ya-Sin")
    await say(A, "<b>bold</b> & <i>", "Ya-Sin")
    await say(B_, "/start Yasin", "Bob")
    check("متن شروع با HTML امن نمایش داده می‌شود", any("&lt;b&gt;bold&lt;/b&gt;" in x for x in texts_to(B_)))

    ok = sum(1 for _, v in results if v)
    print(f"\nنتیجه: {ok}/{len(results)} تست موفق")
    return ok == len(results)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
