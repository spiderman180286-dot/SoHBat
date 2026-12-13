"""پیدا کردن و تست پروکسی تلگرام (مثلاً سایفون) + نگهبان اتصال."""
from __future__ import annotations

import asyncio
import logging
import os
import sys

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode

from config import settings

log = logging.getLogger(__name__)


def normalize(value: str) -> str:
    value = value.strip()
    return value if "://" in value else f"http://{value}"


def system_proxies() -> list[str]:
    found: list[str] = []
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        if os.getenv(var):
            found.append(normalize(os.environ[var]))
    if sys.platform == "win32":  # سایفون معمولاً پروکسی سیستم ویندوز را تنظیم می‌کند
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if enabled and server:
                if "=" in server:
                    parts = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
                    for scheme in ("https", "http"):
                        if scheme in parts:
                            found.append(f"http://{parts[scheme]}")
                    if "socks" in parts:
                        found.append(f"socks5://{parts['socks']}")
                else:
                    found.append(normalize(server))
        except OSError:
            pass
    return found


def candidates() -> list[str | None]:
    """ترتیب تلاش: پروکسی .env ← فال‌بک‌ها ← پروکسی سیستم ← اتصال مستقیم. None یعنی مستقیم."""
    ordered: list[str | None] = [normalize(settings.telegram_proxy) if settings.telegram_proxy else None]
    if settings.proxy_auto:
        ordered += [normalize(p) for p in settings.proxy_fallbacks]
        ordered += system_proxies()
        ordered.append(None)
    unique: list[str | None] = []
    for item in ordered:
        if item not in unique:
            unique.append(item)
    return unique


def make_bot(proxy: str | None) -> Bot:
    session = AiohttpSession(proxy=proxy, timeout=60) if proxy else AiohttpSession(timeout=60)
    return Bot(token=settings.bot_token, session=session,
               default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))


async def probe(proxy: str | None) -> Bot | None:
    bot = make_bot(proxy)
    try:
        await asyncio.wait_for(bot.get_me(), settings.proxy_test_timeout)
        return bot
    except Exception as exc:
        log.warning("Telegram unreachable via %s: %s", proxy or "direct", exc.__class__.__name__)
        await bot.session.close()
        return None


async def connect() -> tuple[Bot, str | None]:
    for proxy in candidates():
        log.info("Trying Telegram via %s ...", proxy or "direct connection")
        bot = await probe(proxy)
        if bot:
            return bot, proxy
    raise RuntimeError(
        "اتصال به تلگرام برقرار نشد. سایفون را روشن کن و پورت HTTP آن را در TELEGRAM_PROXY بگذار "
        "(یا TELEGRAM_PROXY_FALLBACKS را پر کن)."
    )


async def watchdog(bot: Bot, current: str | None, interval: int = 45) -> None:
    """اگر سایفون ری‌استارت شد و پورت عوض شد، خودکار پروکسی جدید را پیدا می‌کند."""
    failures = 0
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.wait_for(bot.get_me(), 20)
            failures = 0
            continue
        except Exception:
            failures += 1
            log.warning("Telegram health check failed (%s/3)", failures)
        if failures < 3:
            continue
        failures = 0
        for proxy in candidates():
            new_bot = await probe(proxy)
            if new_bot:
                old = bot.session
                bot.session = new_bot.session
                current = proxy
                try:
                    await old.close()
                except Exception:
                    pass
                log.info("Switched Telegram connection to %s", proxy or "direct")
                break
