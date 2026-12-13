from aiogram import Dispatcher

from bot.handlers import admin, common, messages, reports, settings
from bot.middlewares import AccessMiddleware


def setup_handlers(dp: Dispatcher) -> None:
    mw = AccessMiddleware()
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    # ترتیب مهم است: دستورها و دکمه‌های منو قبل از handlerهای state اجرا شوند؛ fallback آخر است
    for router in (common.router, admin.router, reports.router, settings.router, messages.router):
        dp.include_router(router)
