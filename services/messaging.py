"""هسته ارسال/تحویل پیام ناشناس، صف /newmsg و اعلان «دیده شد»."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import MessageEntity, ReplyParameters
from sqlalchemy import func, select

from bot import texts
from bot.keyboards.menus import pull_button, received_message_menu
from config import settings
from database.connection import SessionLocal
from database.models import Block, Message as MessageRecord, User
from services.users import get_user_by_tg

log = logging.getLogger(__name__)

SUPPORTED = {"text", "photo", "voice", "audio", "sticker", "animation", "document"}
CAPTION_LIMIT = 1024


@dataclass
class Result:
    ok: bool
    error: str = ""
    keep_state: bool = False
    record_id: int = 0
    delivered: bool = False
    can_edit: bool = False


def _ct(m) -> str:
    return getattr(m.content_type, "value", str(m.content_type))


def _dump(entities) -> str | None:
    return json.dumps([e.model_dump(exclude_none=True) for e in entities]) if entities else None


def _load(raw: str | None):
    if not raw:
        return None
    try:
        return [MessageEntity.model_validate(x) for x in json.loads(raw)]
    except Exception:
        return None


def extract_payload(m):
    """-> (content_type, text, entities_json, file_id) یا (None, خطا)"""
    ct = _ct(m)
    if ct in ("video", "video_note"):
        return None, texts.VIDEO_REJECTED
    if ct not in SUPPORTED:
        return None, texts.UNSUPPORTED
    if ct == "document" and (m.document.mime_type or "").startswith("video/"):
        return None, texts.VIDEO_REJECTED
    if ct == "text":
        if len(m.text) > settings.max_message_length:
            return None, texts.TOO_LONG.format(n=settings.max_message_length)
        return ("text", m.text, _dump(m.entities), None), None
    file_id = {
        "photo": lambda: m.photo[-1].file_id, "voice": lambda: m.voice.file_id,
        "audio": lambda: m.audio.file_id, "sticker": lambda: m.sticker.file_id,
        "animation": lambda: m.animation.file_id, "document": lambda: m.document.file_id,
    }[ct]()
    return (ct, m.caption or None, _dump(m.caption_entities), file_id), None


async def _send_content(bot: Bot, chat_id: int, rec: MessageRecord, signature: str, markup, reply_to: int):
    """متن/رسانه را با امضای انتهای پیام می‌فرستد (بدون parse_mode تا کاراکترهای خاص خطا ندهند)."""
    sig_line = f"✍️ {signature}" if signature else ""
    reply = ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None
    ents = _load(rec.entities)
    base = dict(chat_id=chat_id, reply_markup=markup, reply_parameters=reply)
    ct = rec.content_type

    async def go(use_entities: bool):
        e = ents if use_entities else None
        if ct == "text":
            body = rec.text or ""
            if sig_line:
                body += f"\n\n{sig_line}"
            return await bot.send_message(text=body, entities=e, parse_mode=None, **base), True
        caption = rec.text or ""
        inline_sig = bool(sig_line) and ct != "sticker" and len(caption) + len(sig_line) + 2 <= CAPTION_LIMIT
        if inline_sig:
            caption = f"{caption}\n\n{sig_line}" if caption else sig_line
        kw = dict(caption=caption or None, caption_entities=e if rec.text else None, parse_mode=None, **base)
        senders = {"photo": bot.send_photo, "voice": bot.send_voice, "audio": bot.send_audio,
                   "animation": bot.send_animation, "document": bot.send_document}
        if ct == "sticker":
            sent = await bot.send_sticker(sticker=rec.file_id, **base)
        else:
            sent = await senders[ct](**{ct: rec.file_id}, **kw)
        return sent, inline_sig or not sig_line

    try:
        sent, sig_done = await go(True)
    except TelegramAPIError:
        if not ents:
            raise
        sent, sig_done = await go(False)  # entity نامعتبر → بدون فرمت دوباره تلاش کن
    if sig_line and not sig_done:
        try:
            await bot.send_message(chat_id, sig_line, parse_mode=None,
                                   reply_parameters=ReplyParameters(message_id=sent.message_id))
        except TelegramAPIError:
            pass
    return sent


async def build_markup(session, rec: MessageRecord, recipient: User):
    blocked = (await session.execute(select(Block.id).where(
        Block.blocker_id == recipient.id, Block.blocked_id == rec.sender_id))).first() is not None
    show_seen = bool(recipient.seen_notice) and rec.seen_at is None
    return received_message_menu(rec.id, blocked=blocked, show_seen=show_seen)


async def deliver_record(bot: Bot, record_id: int, via_pull: bool = False) -> bool:
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, record_id)
        if rec is None or rec.status != "pending":
            return False
        recipient = await s.get(User, rec.recipient_id)
        markup = received_message_menu(rec.id, blocked=False,
                                       show_seen=bool(recipient.seen_notice) and not via_pull)
        try:
            sent = await _send_content(bot, rec.recipient_telegram_id, rec, recipient.signature, markup, rec.reply_to_id)
        except TelegramAPIError as exc:
            log.warning("delivery of #%s failed: %s", record_id, exc)
            rec.status = "failed"
            rec.text = rec.entities = rec.file_id = None
            await s.commit()
            return False
        rec.status = "delivered"
        rec.delivered_message_id = sent.message_id
        rec.text = rec.entities = rec.file_id = None  # حریم خصوصی: بعد از تحویل محتوا نگه داشته نمی‌شود
        recipient.messages_received += 1
        await s.commit()
        return True


async def _pending_count(s, recipient_id: int) -> int:
    return await s.scalar(select(func.count(MessageRecord.id)).where(
        MessageRecord.recipient_id == recipient_id, MessageRecord.status == "pending")) or 0


async def notify_pending(bot: Bot, record_id: int) -> bool:
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, record_id)
        count = await _pending_count(s, rec.recipient_id)
        chat = rec.recipient_telegram_id
    try:
        await bot.send_message(chat, texts.NEW_MSG_NOTICE.format(n=count), reply_markup=pull_button())
        return True
    except TelegramAPIError as exc:
        log.warning("notice for #%s failed: %s", record_id, exc)
        return False


async def submit_message(bot: Bot, m, sender_tg: int, recipient_id: int, reply_to: int = 0) -> Result:
    payload, error = extract_payload(m)
    if error:
        return Result(False, error, keep_state=True)
    ct, text, entities, file_id = payload
    now = datetime.now(timezone.utc)
    async with SessionLocal() as s:
        sender = await get_user_by_tg(s, sender_tg)
        recipient = await s.get(User, recipient_id)
        if not sender or not recipient or sender.is_banned or recipient.is_banned or sender.id == recipient.id:
            return Result(False, texts.UNAVAILABLE)
        if (await s.execute(select(Block.id).where(
                Block.blocker_id == recipient.id, Block.blocked_id == sender.id))).first():
            return Result(False, texts.BLOCKED_BY_TARGET)
        last = sender.last_message_at
        if last is not None and settings.message_cooldown:
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            if (now - last).total_seconds() < settings.message_cooldown:
                return Result(False, texts.COOLDOWN.format(n=settings.message_cooldown), keep_state=True)
        rec = MessageRecord(sender_id=sender.id, recipient_id=recipient.id, recipient_telegram_id=recipient.telegram_id,
                            content_type=ct, text=text, entities=entities, file_id=file_id, status="pending",
                            from_message_id=m.message_id, reply_to_id=reply_to)
        s.add(rec)
        await s.flush()
        record_id, direct = rec.id, recipient.receive_mode == "direct"
        await s.commit()

    ok = await deliver_record(bot, record_id) if direct else await notify_pending(bot, record_id)
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, record_id)
        if ok:
            sender = await s.get(User, rec.sender_id)
            sender.messages_sent += 1
            sender.last_message_at = now
        else:
            rec.status = "failed"
            rec.text = rec.entities = rec.file_id = None
        await s.commit()
    if not ok:
        return Result(False, texts.SENT_FAIL)
    return Result(True, record_id=record_id, delivered=direct, can_edit=direct and ct == "text")


async def mark_seen(bot: Bot, record_id: int, viewer_tg: int) -> str:
    """-> 'notified' | 'quiet' | 'already' | 'none'"""
    async with SessionLocal() as s:
        rec = await s.get(MessageRecord, record_id)
        if rec is None or rec.recipient_telegram_id != viewer_tg or rec.status != "delivered":
            return "none"
        if rec.seen_at is not None and rec.seen_notified:
            return "already"
        recipient = await s.get(User, rec.recipient_id)
        sender = await s.get(User, rec.sender_id)
        if rec.seen_at is None:
            rec.seen_at = datetime.now(timezone.utc)
        notify = bool(recipient.seen_notice) and not rec.seen_notified
        if notify:
            rec.seen_notified = True
        await s.commit()
        target, reply_id = sender.telegram_id, rec.from_message_id
    if not notify:
        return "quiet"
    try:
        reply = ReplyParameters(message_id=reply_id, allow_sending_without_reply=True) if reply_id else None
        await bot.send_message(target, texts.SEEN_NOTICE, reply_parameters=reply)
    except TelegramAPIError:
        pass
    return "notified"


async def pull_pending(bot: Bot, tg_id: int) -> int:
    async with SessionLocal() as s:
        user = await get_user_by_tg(s, tg_id)
        if user is None:
            return 0
        ids = list((await s.execute(select(MessageRecord.id).where(
            MessageRecord.recipient_id == user.id, MessageRecord.status == "pending")
            .order_by(MessageRecord.id))).scalars())
    delivered = 0
    for rid in ids:
        if await deliver_record(bot, rid, via_pull=True):
            delivered += 1
            await mark_seen(bot, rid, tg_id)
        await asyncio.sleep(0.05)
    return delivered
