from __future__ import annotations

import os
import re
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _s(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _i(name: str, default: int, lo: int = 0, hi: int | None = None) -> int:
    try:
        value = int(_s(name, str(default)))
    except ValueError:
        value = default
    value = max(lo, value)
    return min(hi, value) if hi is not None else value


def _b(name: str, default: bool) -> bool:
    return _s(name, "true" if default else "false").lower() in {"1", "true", "yes", "on"}


def _ids(raw: str) -> frozenset[int]:
    return frozenset(int(x) for x in re.split(r"[,\s]+", raw) if x.lstrip("-").isdigit())


def _list(raw: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in raw.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    bot_token: str
    bot_username: str
    database_url: str
    admin_ids: frozenset[int]
    message_cooldown: int
    max_message_length: int
    telegram_proxy: str
    proxy_fallbacks: tuple[str, ...]
    proxy_auto: bool
    proxy_watchdog: bool
    proxy_test_timeout: int
    support_url: str
    initial_locks: str

    @property
    def support_username(self) -> str:
        tail = self.support_url.rstrip("/").rsplit("/", 1)[-1].lstrip("@")
        return f"@{tail}" if tail else ""


# متن شروع / بیو / امضا حداکثر ۲۰۰ کاراکتر (محدودیت پاپ‌آپ تلگرام هم ۲۰۰ است)
TEXT_LIMIT = 200
NAME_LIMIT = 64

settings = Settings(
    bot_token=_s("BOT_TOKEN"),
    bot_username=_s("BOT_USERNAME", "SoHBatChatBot").lstrip("@"),
    database_url=_s("DATABASE_URL", "sqlite+aiosqlite:///./sohbat.db"),
    admin_ids=_ids(_s("ADMIN_IDS")),
    message_cooldown=_i("MESSAGE_COOLDOWN", 3, 0, 600),
    # امضا (تا ۲۰۰ نویسه) به انتهای متن اضافه می‌شود؛ سقف ۴۰۹۶ تلگرام رعایت شود
    max_message_length=_i("MAX_MESSAGE_LENGTH", 3800, 100, 3800),
    # اگر کلید در .env وجود نداشته باشد، پورت پیش‌فرض سایفون استفاده می‌شود؛ مقدار خالی یعنی اتصال مستقیم
    telegram_proxy=os.getenv("TELEGRAM_PROXY", "http://127.0.0.1:59570").strip(),
    proxy_fallbacks=_list(_s("TELEGRAM_PROXY_FALLBACKS")),
    proxy_auto=_b("PROXY_AUTO", True),
    proxy_watchdog=_b("PROXY_WATCHDOG", True),
    proxy_test_timeout=_i("PROXY_TEST_TIMEOUT", 20, 5, 120),
    support_url=_s("SUPPORT_URL", "https://t.me/SoHBatChatBot"),
    initial_locks=_s("INITIAL_LOCKS", "@KaragahGajet1|https://t.me/KaragahGajet1,@Poshtibani2444|https://t.me/Poshtibani2444"),
)
