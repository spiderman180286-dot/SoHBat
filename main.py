import asyncio
import logging
import os
import sys

from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from bot.handlers import setup_handlers
from config import settings
from database.connection import init_db
from services import proxy

from flask import Flask, request, jsonify


async def main() -> None:
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
                        handlers=[logging.FileHandler("logs/sohbat.log", encoding="utf-8"),
                                  logging.StreamHandler()])
    if not settings.bot_token or settings.bot_token == "PASTE_YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("ابتدا BOT_TOKEN را در فایل .env تنظیم کن.")
    await init_db()

    bot, used_proxy = await proxy.connect()   # سایفون/پروکسی را پیدا و تست می‌کند
    me = await bot.get_me()
    logging.info("SoHBat started as @%s | connection=%s", me.username, used_proxy or "direct")
    try:
        await bot.set_my_commands([
            BotCommand(command="start", description="شروع"),
            BotCommand(command="link", description="لینک ناشناس من"),
            BotCommand(command="newmsg", description="دریافت پیام‌های ناشناس جدید"),
            BotCommand(command="cancel", description="لغو عملیات جاری"),
        ])
    except Exception as exc:
        logging.warning("set_my_commands failed: %s", exc)

    dp = Dispatcher(storage=MemoryStorage())
    setup_handlers(dp)
    watcher = asyncio.create_task(proxy.watchdog(bot, used_proxy)) if settings.proxy_watchdog else None
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        if watcher:
            watcher.cancel()
        await bot.session.close()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
