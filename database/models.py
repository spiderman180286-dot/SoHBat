from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, text as sql_text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    # شناسه ناشناس (anon_id) داخل لینک https://t.me/<bot>?start=<link_code>
    link_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)

    # نام ناشناس: name_mode = telegram | custom
    display_name: Mapped[str] = mapped_column(String(64), default="")  # نام سفارشی
    tg_name: Mapped[str] = mapped_column(String(128), default="", server_default=sql_text("''"))
    name_mode: Mapped[str] = mapped_column(String(10), default="telegram", server_default=sql_text("'telegram'"))

    bio: Mapped[str] = mapped_column(String(300), default="")
    signature: Mapped[str] = mapped_column(String(300), default="")
    start_text: Mapped[str] = mapped_column(String(300), default="", server_default=sql_text("''"))

    # اعلان «این پیامت رو دید» برای فرستنده
    seen_notice: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sql_text("TRUE"))
    # notify = اعلان + /newmsg  |  direct = ارسال مستقیم
    receive_mode: Mapped[str] = mapped_column(String(10), default="notify", server_default=sql_text("'notify'"))

    # ستون‌های قدیمی (نسخه‌های قبل) — برای سازگاری با دیتابیس موجود نگه داشته شده‌اند
    read_notice: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_mode: Mapped[str] = mapped_column(String(20), default="all")

    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    messages_sent: Mapped[int] = mapped_column(Integer, default=0)
    messages_received: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sender_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    recipient_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    recipient_telegram_id: Mapped[int] = mapped_column(BigInteger, index=True)
    delivered_message_id: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str] = mapped_column(String(30), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    is_edited: Mapped[bool] = mapped_column(Boolean, default=False)

    # pending = در صف /newmsg | delivered | failed
    status: Mapped[str] = mapped_column(String(12), default="delivered", server_default=sql_text("'delivered'"))
    # محتوا فقط تا لحظه تحویل نگه داشته می‌شود و بعد از تحویل پاک می‌شود
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    entities: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # شناسه پیام اصلی در چت فرستنده (برای ریپلای «این پیامت رو دید» و پاسخ‌ها)
    from_message_id: Mapped[int] = mapped_column(Integer, default=0, server_default=sql_text("0"))
    reply_to_id: Mapped[int] = mapped_column(Integer, default=0, server_default=sql_text("0"))
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seen_notified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("FALSE"))


class Block(Base):
    __tablename__ = "blocks"
    __table_args__ = (UniqueConstraint("blocker_id", "blocked_id", name="uq_block_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    blocker_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    blocked_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporter_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"))
    message_id: Mapped[int] = mapped_column(Integer, ForeignKey("messages.id"))
    reason: Mapped[str] = mapped_column(String(100), default="نامشخص")
    status: Mapped[str] = mapped_column(String(30), default="pending")
    admin_note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Lock(Base):
    __tablename__ = "locks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    chat_id: Mapped[str] = mapped_column(String(100))
    invite_link: Mapped[str] = mapped_column(String(300))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
