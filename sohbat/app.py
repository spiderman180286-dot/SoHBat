from __future__ import annotations

import asyncio
import html
import logging
import random
import re
from contextlib import suppress
from typing import Any
from urllib.parse import quote

import aiohttp
from cryptography.fernet import Fernet, InvalidToken

from .api import TelegramAPI, TelegramAPIError
from .config import Settings
from .store import Store


log = logging.getLogger("sohbat")

MAIN_DESCRIPTION = (
    "صحبت | SoHBat سازندهٔ ربات پیام‌رسان ناشناس شماست. "
    "ربات اختصاصی‌تان را بسازید، لینک شخصی بگیرید و پیام‌ها را بدون نمایش نام فرستنده دریافت کنید."
)
MAIN_SHORT_DESCRIPTION = "ساخت ربات پیام‌رسان ناشناس اختصاصی؛ لینک شخصی، قفل کانال و مدیریت ساده."
CHILD_DESCRIPTION = "ربات پیام‌رسان ناشناس شخصی؛ با لینک اختصاصی برای صاحب ربات پیام بفرست و پاسخ را همین‌جا بگیر."
CHILD_SHORT_DESCRIPTION = "ربات پیام‌رسان ناشناس شخصی | ساخته‌شده با صحبت"
LEGACY_DEFAULT_BIO = "اینجا پیام ناشناس دریافت می‌کنی. لینک اختصاصی‌ات را از داخل ربات ببین."
CAPTIONABLE_MESSAGE_TYPES = ("photo", "video", "animation", "audio", "document", "voice")
PRIVACY_TEXT = (
    "🔐 <b>حریم خصوصی و ناشناس‌بودن</b>\n\n"
    "پیام برای صاحب ربات بدون نام و حساب فرستنده نمایش داده می‌شود. برای این‌که صاحب ربات بتواند پاسخ بدهد، "
    "سرویس شناسهٔ تلگرام و تنظیمات ربات را برای راه‌اندازی و مدیریت نگه می‌دارد. مسیر پاسخ و فهرست مسدودها حداکثر ۳۰ روز، "
    "گزارش‌های ارسال‌شده حداکثر ۹۰ روز باقی می‌مانند. وقتی فرایند گزارش یک پیام شروع شود، متن یا زیرنویس و شناسهٔ رسانه برای تکمیل گزارش موقتاً و حداکثر ۷ روز ذخیره می‌شود؛ "
    "اگر گزارش ثبت شود، این اطلاعات همراه آن حداکثر ۹۰ روز نگه‌داری می‌شود و خود فایل رسانه در پایگاه داده ذخیره نمی‌شود. "
    "دادهٔ محدودسازی پیام حداکثر ۲ روز باقی می‌ماند.\n\n"
    "این ناشناسی در برابر صاحب ربات است؛ تلگرام و گردانندهٔ زیرساخت همچنان ممکن است داده‌های فنی لازم را پردازش کنند. "
    "از ربات برای تهدید، آزار یا انتشار محتوای غیرقانونی استفاده نکنید."
)


class SoHBatApp:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = Store(settings.database_path)
        self.store.add_bootstrap_admins(settings.owner_ids)
        self.store.initialize_root_locks(settings.root_locks)
        try:
            self.cipher = Fernet(settings.token_encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY must be a valid Fernet key") from exc
        self.session: aiohttp.ClientSession | None = None
        self.main_api: TelegramAPI | None = None
        self.main_me: dict[str, Any] = {}
        self.child_tasks: dict[int, asyncio.Task[None]] = {}
        self.child_restart_guard: set[int] = set()
        self.root_lock_alert_at: dict[str, float] = {}

    @property
    def api(self) -> TelegramAPI:
        assert self.main_api is not None
        return self.main_api

    @property
    def root_locks(self) -> list[dict[str, str]]:
        return self.store.get_root_locks()

    async def start(self) -> None:
        connector = None
        if self.settings.telegram_proxy:
            from aiohttp_socks import ProxyConnector

            connector = ProxyConnector.from_url(self.settings.telegram_proxy)
            log.info("Telegram proxy enabled")
        timeout = aiohttp.ClientTimeout(total=70, connect=20, sock_read=65)
        self.session = aiohttp.ClientSession(connector=connector, timeout=timeout)
        self.main_api = TelegramAPI(self.settings.main_bot_token, self.session)
        self.main_me = await self.api.get_me()
        username = self.main_me.get("username", "")
        if not username:
            raise RuntimeError("The main bot does not have a public username. Set one with @BotFather first.")
        if not self.settings.owner_ids:
            log.warning("OWNER_IDS is empty; use /id, set the numeric ID in .env, then restart to enable admin commands")
        try:
            await self.api.call("setMySettings", can_manage_bots=True)
            log.info("Bot Management Mode enabled for the main bot")
        except TelegramAPIError as exc:
            log.error("Could not enable Bot Management Mode through the Bot API: %s", exc.description)
            log.error("Enable Bot Management Mode for the main bot in the @BotFather Mini App")
        if self.settings.delete_webhook_on_start:
            await self.api.call("deleteWebhook", drop_pending_updates=False)
            log.warning("Main bot webhook removed because DELETE_WEBHOOK_ON_START=true")
        public_commands = [
            {"command": "start", "description": "شروع و نمایش منو"},
            {"command": "privacy", "description": "حریم خصوصی"},
        ]
        for scope in ({"type": "default"}, {"type": "all_private_chats"}):
            try:
                await self.api.call("setMyCommands", commands=public_commands, scope=scope)
            except TelegramAPIError as exc:
                log.warning("Could not set public bot commands for scope %s: %s", scope["type"], exc.description)
        try:
            await self.api.call("setMyDescription", description=MAIN_DESCRIPTION)
            await self.api.call("setMyShortDescription", short_description=MAIN_SHORT_DESCRIPTION)
        except TelegramAPIError as exc:
            log.warning("Could not update main bot profile: %s", exc.description)
        for owner_id in self.settings.owner_ids:
            try:
                await self.api.call(
                    "setMyCommands",
                    commands=[
                        {"command": "start", "description": "شروع و نمایش منو"},
                        {"command": "privacy", "description": "حریم خصوصی"},
                        {"command": "admin", "description": "مدیریت سرویس"},
                    ],
                    scope={"type": "chat", "chat_id": owner_id},
                )
            except TelegramAPIError as exc:
                log.warning("Could not set owner-only commands for %s: %s", owner_id, exc.description)
        await self._check_root_channels()
        self.store.cleanup_expired()
        active_started = 0
        bot_rows = self.store.all_bots()
        for row in bot_rows:
            if row.get("bio") == LEGACY_DEFAULT_BIO:
                self.store.update_bot_field(row["bot_id"], "bio", "")
                row["bio"] = ""
        await self._sync_child_public_profiles(bot_rows)
        await self._cleanup_recent_owner_inbox_markup()
        for row in bot_rows:
            if row["active"] and active_started < self.settings.max_active_bots:
                self._start_child_task(row["bot_id"], row["token_cipher"])
                active_started += 1
            elif row["active"]:
                self.store.update_bot_field(row["bot_id"], "active", 0)
                log.warning("Managed bot %s paused because MAX_ACTIVE_CHILD_BOTS is lower than the active bot count", row["bot_id"])
        log.info("SoHBat is ready as @%s", username)

    async def close(self) -> None:
        for task in list(self.child_tasks.values()):
            task.cancel()
        if self.child_tasks:
            await asyncio.gather(*self.child_tasks.values(), return_exceptions=True)
        if self.session:
            await self.session.close()
        self.store.close()

    async def run(self) -> None:
        maintenance: asyncio.Task[None] | None = None
        try:
            await self.start()
            maintenance = asyncio.create_task(self.maintenance_loop(), name="sohbat-maintenance")
            await self.poll_main()
        finally:
            if maintenance:
                maintenance.cancel()
                with suppress(asyncio.CancelledError):
                    await maintenance
            await self.close()

    async def maintenance_loop(self) -> None:
        while True:
            await asyncio.sleep(6 * 60 * 60)
            self.store.cleanup_expired()

    async def _root_lock_statuses(self) -> list[tuple[dict[str, str], bool, str]]:
        statuses: list[tuple[dict[str, str], bool, str]] = []
        bot_id = self.main_me["id"]
        for lock in self.root_locks:
            try:
                member = await self.api.call("getChatMember", chat_id=lock["username"], user_id=bot_id)
            except TelegramAPIError as exc:
                statuses.append((lock, False, exc.description))
                continue
            status = str(member.get("status", "unknown"))
            if status in {"administrator", "creator"}:
                statuses.append((lock, True, status))
            else:
                statuses.append((lock, False, f"وضعیت فعلی ربات اصلی: {status}"))
        return statuses

    async def _report_root_lock_problem(self, lock: dict[str, str], reason: str) -> None:
        key = lock["username"].lower()
        now = asyncio.get_running_loop().time()
        last_alert = self.root_lock_alert_at.get(key)
        if last_alert is not None and now - last_alert < 1800:
            return
        self.root_lock_alert_at[key] = now
        admin_ids = self.store.get_admin_ids()
        if not admin_ids:
            log.error("Root lock %s is unavailable, and no service admins are configured", lock["username"])
            return
        text = (
            "⚠️ <b>مشکل در بررسی خودکار قفل اصلی</b>\n\n"
            f"کانال: {html.escape(lock['title'])} ({html.escape(lock['username'])})\n"
            f"پاسخ تلگرام: <code>{html.escape(reason[:300])}</code>\n\n"
            "فقط ربات اصلی «صحبت» باید در این کانال ادمین باشد. لازم نیست ربات‌های زیرمجموعه را اضافه کنید. "
            "برای دیدن وضعیت همهٔ کانال‌ها، در همین ربات /admin locks را بزنید."
        )
        for admin_id in admin_ids:
            await self.send_main(admin_id, text)

    async def _check_root_channels(self) -> None:
        for lock, is_admin, detail in await self._root_lock_statuses():
            if is_admin:
                log.info("Main bot can check membership in required channel %s", lock["username"])
                continue
            log.error("Main bot cannot check required channel %s: %s", lock["username"], detail)
            await self._report_root_lock_problem(lock, detail)

    async def show_root_lock_panel(self, chat_id: int, message_id: int | None = None) -> None:
        statuses = await self._root_lock_statuses()
        lines = [
            "<b>مدیریت کانال‌های اجباری صحبت</b>",
            "این کانال‌ها برای کاربران همهٔ ربات‌های زیرمجموعه اجباری‌اند.",
        ]
        rows: list[list[dict[str, str]]] = []
        for lock, is_admin, detail in statuses:
            status = "✅ ربات اصلی دسترسی بررسی دارد" if is_admin else f"⚠️ {html.escape(detail[:120])}"
            lines.append(
                f"\n<b>{html.escape(lock['title'])}</b> ({html.escape(lock['username'])})\n{status}"
            )
            if len(statuses) > 1:
                rows.append([{
                    "text": f"🗑 حذف {lock['title'][:28]}",
                    "callback_data": f"rlock:del:{lock['username'].lstrip('@')}",
                }])
        lines.append(
            "\nبرای افزودن کانال، اول ربات اصلی صحبت را در آن ادمین کن. تغییرها در همین برنامه ذخیره می‌شوند."
        )
        rows.append([{"text": "➕ افزودن کانال اجباری", "callback_data": "rlock:add"}])
        rows.append([{"text": "🔄 بررسی دوباره", "callback_data": "rlock:refresh"}])
        rows.append([{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}])
        markup = self.inline(rows)
        text = "\n".join(lines)
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    def _start_child_task(self, bot_id: int, token_cipher: str) -> None:
        existing = self.child_tasks.get(bot_id)
        if existing and not existing.done():
            return
        self.child_tasks[bot_id] = asyncio.create_task(self.poll_child(bot_id, token_cipher), name=f"child-{bot_id}")

    async def _sync_child_public_profiles(self, rows: list[dict[str, Any]]) -> None:
        semaphore = asyncio.Semaphore(8)

        async def sync_one(row: dict[str, Any]) -> None:
            async with semaphore:
                try:
                    child_api = self.child_api(row)
                    await child_api.call("setMyDescription", description=CHILD_DESCRIPTION)
                    await child_api.call("setMyShortDescription", short_description=CHILD_SHORT_DESCRIPTION)
                except (TelegramAPIError, InvalidToken, ValueError, UnicodeDecodeError) as exc:
                    log.info("Could not update public description for child bot %s: %s", row.get("bot_id"), exc)

        if rows:
            await asyncio.gather(*(sync_one(row) for row in rows))

    async def _restart_child_task(self, bot_id: int, token_cipher: str) -> None:
        old = self.child_tasks.get(bot_id)
        if old and not old.done():
            old.cancel()
            with suppress(asyncio.CancelledError):
                await old
        self.child_tasks.pop(bot_id, None)
        self._start_child_task(bot_id, token_cipher)

    async def poll_main(self) -> None:
        offset = self.store.get_offset("main")
        allowed = ["message", "callback_query", "managed_bot"]
        while True:
            try:
                params: dict[str, Any] = {"timeout": 50, "allowed_updates": allowed}
                if offset is not None:
                    params["offset"] = offset
                updates = await self.api.call("getUpdates", **params)
                for update in updates:
                    await self.handle_main_update(update)
                    offset = int(update["update_id"]) + 1
                    self.store.set_offset("main", offset)
            except asyncio.CancelledError:
                raise
            except TelegramAPIError as exc:
                log.error("Main polling error: %s", exc.description)
                await asyncio.sleep(3)
            except Exception:
                log.exception("Unexpected main polling error")
                await asyncio.sleep(2)

    async def poll_child(self, bot_id: int, token_cipher: str) -> None:
        try:
            token = self.cipher.decrypt(token_cipher.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeDecodeError):
            log.error("Cannot decrypt managed bot token for bot ID %s; check TOKEN_ENCRYPTION_KEY", bot_id)
            return
        assert self.session is not None
        child_api = TelegramAPI(token, self.session)
        scope = f"child:{bot_id}"
        offset = self.store.get_offset(scope)
        while True:
            current = self.store.get_bot(bot_id)
            if not current or not current["active"]:
                return
            try:
                params: dict[str, Any] = {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
                if offset is not None:
                    params["offset"] = offset
                updates = await child_api.call("getUpdates", **params)
                for update in updates:
                    await self.handle_child_update(bot_id, child_api, update)
                    offset = int(update["update_id"]) + 1
                    self.store.set_offset(scope, offset)
            except asyncio.CancelledError:
                raise
            except TelegramAPIError as exc:
                log.error("Polling error for managed bot %s: %s", bot_id, exc.description)
                await asyncio.sleep(5)
            except Exception:
                log.exception("Unexpected polling error for managed bot %s", bot_id)
                await asyncio.sleep(2)

    async def handle_main_update(self, update: dict[str, Any]) -> None:
        try:
            if "managed_bot" in update:
                await self.on_managed_bot(update["managed_bot"])
            elif "message" in update:
                message = update["message"]
                if message.get("managed_bot_created"):
                    await self.on_managed_bot({"user": message.get("from", {}), "bot": message["managed_bot_created"].get("bot", {})})
                else:
                    await self.on_main_message(message)
            elif "callback_query" in update:
                await self.on_main_callback(update["callback_query"])
        except Exception:
            log.exception("Could not process main update %s", update.get("update_id"))

    async def handle_child_update(self, bot_id: int, child_api: TelegramAPI, update: dict[str, Any]) -> None:
        try:
            if "message" in update:
                await self.on_child_message(bot_id, child_api, update["message"])
            elif "callback_query" in update:
                await self.on_child_callback(bot_id, child_api, update["callback_query"])
        except Exception:
            log.exception("Could not process update for child bot %s", bot_id)

    async def send_main(self, chat_id: int, text: str, markup: dict[str, Any] | None = None) -> dict[str, Any] | None:
        params: dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if markup:
            params["reply_markup"] = markup
        try:
            return await self.api.call("sendMessage", **params)
        except TelegramAPIError as exc:
            log.warning("Could not send main message: %s", exc.description)
            return None

    async def send_child(self, child_api: TelegramAPI, chat_id: int, text: str, markup: dict[str, Any] | None = None) -> dict[str, Any] | None:
        params: dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if markup:
            params["reply_markup"] = markup
        try:
            return await child_api.call("sendMessage", **params)
        except TelegramAPIError as exc:
            log.info("Could not send child message: %s", exc.description)
            return None

    async def edit_main(self, chat_id: int, message_id: int, text: str, markup: dict[str, Any] | None = None) -> None:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if markup:
            params["reply_markup"] = markup
        else:
            params["reply_markup"] = {"inline_keyboard": []}
        try:
            await self.api.call("editMessageText", **params)
        except TelegramAPIError:
            await self.send_main(chat_id, text, markup)

    async def answer_callback(self, api: TelegramAPI, callback_id: str, text: str | None = None, alert: bool = False) -> None:
        params: dict[str, Any] = {"callback_query_id": callback_id, "show_alert": alert}
        if text:
            params["text"] = text[:180]
        with suppress(TelegramAPIError):
            await api.call("answerCallbackQuery", **params)

    def inline(self, rows: list[list[dict[str, str]]]) -> dict[str, Any]:
        return {"inline_keyboard": rows}

    @staticmethod
    def reported_message_snapshot(message: dict[str, Any]) -> dict[str, str]:
        def clean(value: Any, limit: int) -> str:
            raw = str(value or "")
            return "".join(char for char in raw if char in "\n\r\t" or ord(char) >= 32)[:limit]

        snapshot = {
            "reported_text": clean(message.get("text"), 4096),
            "reported_caption": clean(message.get("caption"), 1024),
            "media_type": "",
            "media_file_id": "",
            "media_file_name": "",
            "media_mime_type": "",
        }
        media: dict[str, Any] | None = None
        media_type = ""
        photos = message.get("photo")
        if isinstance(photos, list) and photos:
            choices = [item for item in photos if isinstance(item, dict)]
            if choices:
                media = max(
                    choices,
                    key=lambda item: (
                        int(item.get("width", 0) or 0) * int(item.get("height", 0) or 0),
                        int(item.get("file_size", 0) or 0),
                    ),
                )
                media_type = "photo"
        if media is None:
            for kind in ("video", "animation", "audio", "document", "voice", "video_note", "sticker"):
                item = message.get(kind)
                if isinstance(item, dict) and item.get("file_id"):
                    media, media_type = item, kind
                    break
        if media and media.get("file_id"):
            names = {
                "photo": "reported-photo.jpg",
                "video": "reported-video.mp4",
                "animation": "reported-animation.mp4",
                "audio": "reported-audio.mp3",
                "document": "reported-file.bin",
                "voice": "reported-voice.ogg",
                "video_note": "reported-video-note.mp4",
                "sticker": "reported-sticker.webp",
            }
            original_name = clean(media.get("file_name"), 255)
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", original_name).strip("._")
            snapshot["media_type"] = media_type
            snapshot["media_file_id"] = clean(media.get("file_id"), 1024)
            snapshot["media_file_name"] = safe_name[:255] or names.get(media_type, "reported-file.bin")
            snapshot["media_mime_type"] = clean(media.get("mime_type"), 127)
        return snapshot

    @staticmethod
    def reported_message_preview(report: dict[str, Any], limit: int = 100) -> str:
        content = str(report.get("reported_text") or report.get("reported_caption") or "").strip()
        if content:
            content = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", content)
            return html.escape(content[:limit], quote=False) + ("…" if len(content) > limit else "")
        if report.get("media_file_id"):
            labels = {
                "photo": "عکس",
                "video": "ویدئو",
                "animation": "گیف",
                "audio": "فایل صوتی",
                "document": "فایل",
                "voice": "پیام صوتی",
                "video_note": "ویدئوی گرد",
                "sticker": "استیکر",
            }
            return f"{labels.get(str(report.get('media_type') or ''), 'رسانه')} (برای دیدن، دکمهٔ نمایش رسانه را بزن)"
        return "محتوای این گزارش در نسخهٔ قبلی ثبت نشده است."

    def bio_button(self, bot_id: int) -> list[dict[str, str]]:
        return [{"text": "📝 بیوی ربات", "callback_data": f"bio:{bot_id}"}]

    def owner_inbox_markup(self, route_id: int) -> dict[str, Any]:
        return self.inline([
            [
                {"text": "↩️ پاسخ", "callback_data": f"r:{route_id}"},
                {"text": "🚫 مسدودکردن", "callback_data": f"b:{route_id}"},
                {"text": "⚠️ گزارش", "callback_data": f"report:{route_id}"},
            ],
            [{"text": "👁‍🗨 دیدم", "callback_data": f"seen:owner:{route_id}"}],
        ])

    def sender_reply_markup(
        self,
        bot_id: int,
        route_id: int,
        owner_reply_message_id: int | None = None,
    ) -> dict[str, Any]:
        reply_callback = f"sr:{route_id}"
        block_callback = f"sblock:{route_id}"
        report_callback = f"sreport:{route_id}"
        seen_callback = f"seen:sender:{route_id}"
        if owner_reply_message_id:
            reply_callback += f":{owner_reply_message_id}"
            block_callback += f":{owner_reply_message_id}"
            report_callback += f":{owner_reply_message_id}"
            seen_callback += f":{owner_reply_message_id}"
        return self.inline([
            [{"text": "↩️ پاسخ ناشناس", "callback_data": reply_callback}],
            [
                {"text": "🚫 مسدودکردن", "callback_data": block_callback},
                {"text": "⚠️ گزارش", "callback_data": report_callback},
            ],
            [{"text": "👁‍🗨 دیدم", "callback_data": seen_callback}],
            self.bio_button(bot_id),
            [{"text": f"ساخت ربات خودت · @{self.main_me['username']}", "url": f"https://t.me/{self.main_me['username']}"}],
        ])

    async def _send_automatic_seen_receipt(
        self,
        child_api: TelegramAPI,
        route: dict[str, Any],
        audience: str,
        owner_reply_message_id: int | None = None,
    ) -> bool:
        if audience == "owner":
            target_id = int(route.get("sender_id") or 0)
            reply_to_message_id = int(route.get("sender_message_id") or 0)
        elif audience == "sender":
            target_id = int(route.get("owner_id") or 0)
            reply_to_message_id = int(
                owner_reply_message_id or route.get("owner_reply_message_id") or 0
            )
        else:
            raise ValueError("audience must be 'owner' or 'sender'")
        if not target_id or not reply_to_message_id:
            return False
        route_id = int(route["route_id"])
        marked = (
            self.store.mark_route_seen(route_id, "owner")
            if audience == "owner"
            else self.store.mark_route_reply_seen(route_id, reply_to_message_id)
        )
        if not marked:
            return False
        try:
            await child_api.call(
                "sendMessage",
                chat_id=target_id,
                text="این پیامت رو دید 👁‍🗨",
                reply_parameters={
                    "message_id": reply_to_message_id,
                    "allow_sending_without_reply": True,
                },
            )
        except Exception as exc:
            if audience == "owner":
                self.store.reset_route_seen(route_id, "owner")
            else:
                self.store.reset_route_reply_seen(route_id, reply_to_message_id)
            log.info("Could not send automatic seen receipt for route %s: %s", route_id, exc)
            return False
        return True

    async def _cleanup_recent_owner_inbox_markup(self) -> None:
        for route in self.store.recent_inbox_routes(50):
            bot = self.store.get_bot(int(route["bot_id"]))
            if not bot:
                continue
            try:
                await self.child_api(bot).call(
                    "editMessageReplyMarkup",
                    chat_id=int(route["owner_id"]),
                    message_id=int(route["owner_message_id"]),
                    reply_markup=self.owner_inbox_markup(int(route["route_id"])),
                )
            except Exception as exc:
                log.debug("Could not refresh old inbox controls for route %s: %s", route["route_id"], exc)
            if route.get("reply_message_id"):
                try:
                    await self.child_api(bot).call(
                        "editMessageReplyMarkup",
                        chat_id=int(route["sender_id"]),
                        message_id=int(route["reply_message_id"]),
                        reply_markup=self.sender_reply_markup(
                            int(route["bot_id"]),
                            int(route["route_id"]),
                            int(route["owner_reply_message_id"])
                            if route.get("owner_reply_message_id")
                            else None,
                        ),
                    )
                except Exception as exc:
                    log.debug("Could not refresh old sender controls for route %s: %s", route["route_id"], exc)

    @staticmethod
    def utf16_length(value: str) -> int:
        return len(value.encode("utf-16-le")) // 2

    @classmethod
    def add_signature(
        cls,
        value: str,
        entities: list[dict[str, Any]] | None,
        signature: str,
        limit: int,
    ) -> tuple[str, list[dict[str, Any]]] | None:
        signature = signature.strip()
        if not signature:
            return value, list(entities or [])
        separator = "\n\n" if value else ""
        label_prefix = f"{separator}✍ "
        available = limit - cls.utf16_length(value + label_prefix)
        if available < 1:
            return None
        if cls.utf16_length(signature) > available:
            if available == 1:
                signature = "…"
            else:
                kept: list[str] = []
                used = 0
                for character in signature:
                    units = cls.utf16_length(character)
                    if used + units > available - 1:
                        break
                    kept.append(character)
                    used += units
                signature = "".join(kept) + "…"
        suffix = label_prefix + signature
        signed = value + suffix
        result_entities = [dict(entity) for entity in (entities or [])]
        result_entities.append({
            "type": "italic",
            "offset": cls.utf16_length(value + separator),
            "length": cls.utf16_length(f"✍ {signature}"),
        })
        return signed, result_entities

    def main_home_markup(self) -> dict[str, Any]:
        return self.inline([
            [{"text": "✨ ساخت ربات ناشناس", "callback_data": "create"}],
            [{"text": "🤖 ربات‌های من", "callback_data": "mybots"}],
            [
                {"text": "راهنما", "callback_data": "help"},
                {"text": "حریم خصوصی", "callback_data": "privacy"},
            ],
        ])

    def main_home_text(self, first_name: str = "") -> str:
        greeting = f"سلام {html.escape(first_name)} 👋\n\n" if first_name else "سلام 👋\n\n"
        return (
            greeting
            + "من <b>صحبت | SoHBat</b> هستم؛ از این‌جا ربات پیام‌رسان ناشناس خودت را می‌سازی.\n\n"
            + "هر سازنده، ربات جداگانه با نام و لینک خودش می‌گیرد. پیام‌ها از راه لینک شخصی می‌رسند و صاحب ربات می‌تواند بی‌آن‌که نام فرستنده را ببیند جواب بدهد.\n\n"
            + "برای شروع، «ساخت ربات ناشناس» را بزن."
        )

    async def membership(self, api: TelegramAPI, user_id: int, locks: tuple[dict[str, str], ...] | list[dict[str, str]]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        missing: list[dict[str, str]] = []
        unknown: list[dict[str, str]] = []
        for lock in locks:
            try:
                member = await api.call("getChatMember", chat_id=lock["username"], user_id=user_id)
                status = member.get("status")
                is_member = status in {"creator", "administrator", "member"} or (
                    status == "restricted" and bool(member.get("is_member"))
                )
                if not is_member:
                    missing.append(lock)
            except TelegramAPIError as exc:
                log.warning("Membership check failed for %s: %s", lock.get("username"), exc.description)
                unknown.append(lock)
                if api is self.main_api:
                    await self._report_root_lock_problem(lock, exc.description)
        return missing, unknown

    def gate_markup(self, locks: list[dict[str, str]], callback_data: str) -> dict[str, Any]:
        rows = [[{"text": f"عضویت در {lock['title']}", "url": lock["url"]}] for lock in locks]
        rows.append([{"text": "✅ عضو شدم، بررسی کن", "callback_data": callback_data}])
        return self.inline(rows)

    async def require_main_membership(self, user_id: int, chat_id: int, after: dict[str, Any] | None = None) -> bool:
        if self.store.is_admin(user_id):
            return True
        missing, unknown = await self.membership(self.api, user_id, self.root_locks)
        if unknown:
            await self.send_main(
                chat_id,
                "فعلاً نتونستم عضویت کانال‌های لازم رو بررسی کنم. لطفاً کمی بعد دوباره بزن؛ اگر ادامه داشت، به پشتیبانی پیام بده.",
            )
            return False
        if missing:
            self.store.set_state("main", user_id, "main_gate", after or {})
            await self.send_main(
                chat_id,
                "برای استفاده از صحبت، اول عضو کانال‌های زیر شو و بعد «بررسی کن» رو بزن. عضویت فقط یک‌بار بررسی می‌شه.",
                self.gate_markup(missing, "verify"),
            )
            return False
        return True

    async def on_main_message(self, message: dict[str, Any]) -> None:
        user = message.get("from", {})
        if not user or message.get("chat", {}).get("type") != "private":
            return
        user_id = int(user["id"])
        chat_id = int(message["chat"]["id"])
        text = str(message.get("text", "")).strip()
        self.store.register_user(user_id, str(user.get("first_name", "")))
        command = text.split(maxsplit=1)[0].split("@")[0].lower() if text else ""
        if command == "/admin":
            await self.admin_command(user_id, chat_id, text)
            return
        if self.store.is_banned(user_id):
            await self.send_main(chat_id, "دسترسی این حساب به سرویس غیرفعال شده. برای پیگیری با پشتیبانی تماس بگیر.")
            return
        if command == "/privacy":
            await self.send_main(chat_id, PRIVACY_TEXT)
            return
        if command == "/id":
            if self.settings.owner_ids and not self.store.is_admin(user_id):
                return
            await self.send_main(chat_id, f"شناسهٔ عددی تلگرام شما: <code>{user_id}</code>\nاین عدد را در OWNER_IDS بگذار؛ Bot API IP کاربر را در اختیار ربات نمی‌گذارد.")
            return
        if command == "/start":
            payload = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
            if payload.startswith("manage_"):
                try:
                    bot_id = int(payload.split("_", 1)[1])
                except ValueError:
                    bot_id = 0
                if not await self.require_main_membership(user_id, chat_id, {"action": "manage", "bot_id": bot_id}):
                    return
                await self.show_manage_panel(user_id, chat_id, bot_id)
                return
            if not await self.require_main_membership(user_id, chat_id, {"action": "home"}):
                return
            await self.send_main(chat_id, self.main_home_text(str(user.get("first_name", ""))), self.main_home_markup())
            return
        state = self.store.get_state("main", user_id)
        if state and state[0] == "admin_user_lookup" and self.store.is_admin(user_id):
            await self.handle_main_state(user_id, chat_id, text, state[0], state[1], message)
            return
        if not await self.require_main_membership(user_id, chat_id):
            return
        if text.startswith("/") and command == "/cancel":
            self.store.clear_state("main", user_id)
            await self.send_main(chat_id, "باشه، لغو شد.", self.main_home_markup())
            return
        state = self.store.get_state("main", user_id)
        if state:
            await self.handle_main_state(user_id, chat_id, text, state[0], state[1], message)
        else:
            await self.send_main(chat_id, self.main_home_text(str(user.get("first_name", ""))), self.main_home_markup())

    async def on_main_callback(self, query: dict[str, Any]) -> None:
        callback_id = str(query["id"])
        user_id = int(query.get("from", {}).get("id", 0))
        message = query.get("message") or {}
        chat_id = int((message.get("chat") or {}).get("id", user_id))
        message_id = int(message.get("message_id", 0))
        data = str(query.get("data", ""))
        if self.store.is_banned(user_id):
            await self.answer_callback(self.api, callback_id, "دسترسی این حساب غیرفعال شده.", True)
            return
        if data == "privacy":
            await self.answer_callback(self.api, callback_id)
            await self.edit_main(chat_id, message_id, PRIVACY_TEXT, self.inline([[{"text": "بازگشت", "callback_data": "home"}]]))
            return
        if data == "help":
            await self.answer_callback(self.api, callback_id)
            await self.edit_main(chat_id, message_id, self.help_text(), self.inline([[{"text": "بازگشت", "callback_data": "home"}]]))
            return
        if data == "verify":
            state = self.store.get_state("main", user_id)
            after = state[1] if state and state[0] == "main_gate" else {"action": "home"}
            if not await self.require_main_membership(user_id, chat_id, after):
                await self.answer_callback(self.api, callback_id, "هنوز عضویت کامل نیست یا بررسی ممکن نشد.", True)
                return
            self.store.clear_state("main", user_id)
            await self.answer_callback(self.api, callback_id, "عضویت تأیید شد ✅")
            if after.get("action") == "manage":
                await self.show_manage_panel(user_id, chat_id, int(after.get("bot_id", 0)), message_id)
            else:
                await self.edit_main(chat_id, message_id, self.main_home_text(), self.main_home_markup())
            return
        if data.startswith("rlock:"):
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این بخش فقط برای ادمین سرویس است.", True)
                return
            if data == "rlock:add":
                if len(self.root_locks) >= 20:
                    await self.answer_callback(self.api, callback_id, "حداکثر ۲۰ کانال اجباری می‌شود داشت.", True)
                    return
                self.store.set_state("main", user_id, "add_root_lock")
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(
                    chat_id,
                    message_id,
                    "آیدی عمومی کانال را بفرست؛ مثلاً @MyChannel. قبلش ربات اصلی صحبت را در همان کانال ادمین کن. لینک خصوصی قابل بررسی نیست. برای لغو /cancel بزن.",
                )
            elif data == "rlock:refresh":
                await self.answer_callback(self.api, callback_id)
                await self.show_root_lock_panel(chat_id, message_id)
            elif data.startswith("rlock:del:"):
                username = "@" + data.removeprefix("rlock:del:")
                locks = self.root_locks
                if len(locks) <= 1:
                    await self.answer_callback(self.api, callback_id, "حداقل یک کانال اجباری باید باقی بماند.", True)
                    return
                remaining = [lock for lock in locks if lock["username"].lower() != username.lower()]
                if len(remaining) == len(locks):
                    await self.answer_callback(self.api, callback_id, "این کانال در فهرست نیست.", True)
                    return
                self.store.set_root_locks(remaining)
                await self.answer_callback(self.api, callback_id, "کانال از فهرست اجباری حذف شد.")
                await self.show_root_lock_panel(chat_id, message_id)
            else:
                await self.answer_callback(self.api, callback_id, "این گزینه معتبر نیست.", True)
            return
        if data.startswith("adm:"):
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این بخش فقط برای ادمین سرویس است.", True)
                return
            if data == "adm:home":
                state = self.store.get_state("main", user_id)
                if state and state[0] == "admin_user_lookup":
                    self.store.clear_state("main", user_id)
                await self.answer_callback(self.api, callback_id)
                await self.show_admin_panel(chat_id, message_id)
            elif data == "adm:stats":
                await self.answer_callback(self.api, callback_id)
                await self.show_admin_stats(chat_id, message_id)
            elif data == "adm:locks":
                await self.answer_callback(self.api, callback_id)
                await self.show_root_lock_panel(chat_id, message_id)
            elif data == "adm:bots":
                await self.answer_callback(self.api, callback_id)
                await self.show_admin_bots(chat_id, message_id)
            elif data == "adm:reports":
                await self.answer_callback(self.api, callback_id)
                await self.show_admin_reports(chat_id, message_id)
            elif data.startswith("adm:bans:"):
                try:
                    page = max(0, int(data.rsplit(":", 1)[1]))
                except ValueError:
                    page = 0
                await self.answer_callback(self.api, callback_id)
                await self.show_admin_bans(chat_id, page, message_id)
            elif data == "adm:user":
                self.store.set_state("main", user_id, "admin_user_lookup")
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(
                    chat_id,
                    message_id,
                    "شناسهٔ عددی کاربر رو بفرست تا وضعیتش رو ببینی و از همین‌جا مسدود یا آزادش کنی. برای لغو /cancel رو بزن.",
                    self.inline([[{"text": "لغو و بازگشت", "callback_data": "adm:home"}]]),
                )
            elif data.startswith("adm:ban:") or data.startswith("adm:unban:"):
                action, raw_target = data.split(":", 2)[1:]
                try:
                    target_id = int(raw_target)
                except ValueError:
                    await self.answer_callback(self.api, callback_id, "شناسهٔ کاربر معتبر نیست.", True)
                    return
                if not 1 <= target_id <= 2**63 - 1:
                    await self.answer_callback(self.api, callback_id, "شناسهٔ کاربر معتبر نیست.", True)
                    return
                if action == "ban":
                    if not self._ban_service_user(user_id, target_id, "Admin panel"):
                        await self.answer_callback(self.api, callback_id, "خودت یا حساب ادمین را نمی‌شود مسدود کرد.", True)
                        return
                    await self.answer_callback(self.api, callback_id, "حساب در صحبت مسدود شد.")
                else:
                    removed = self.store.unban_user(target_id)
                    await self.answer_callback(
                        self.api,
                        callback_id,
                        "مسدودی این حساب در صحبت برداشته شد." if removed else "این حساب در فهرست مسدودی صحبت نبود.",
                    )
                await self.show_admin_user(chat_id, target_id, message_id)
            else:
                await self.answer_callback(self.api, callback_id, "این گزینهٔ پنل معتبر نیست.", True)
            return
        if not await self.require_main_membership(user_id, chat_id):
            await self.answer_callback(self.api, callback_id, "اول عضویت کانال‌های لازم را کامل کن.", True)
            return
        if data == "home":
            await self.answer_callback(self.api, callback_id)
            await self.edit_main(chat_id, message_id, self.main_home_text(), self.main_home_markup())
        elif data == "create":
            if self.store.owner_bot_count(user_id) >= self.settings.max_bots_per_user:
                await self.answer_callback(self.api, callback_id, "به سقف تعداد ربات‌ها رسیدی.", True)
                return
            self.store.set_state("main", user_id, "create_name")
            await self.answer_callback(self.api, callback_id)
            await self.edit_main(
                chat_id,
                message_id,
                "اسم دلخواه رباتت رو بفرست؛ بعدش تلگرام صفحهٔ ساخت ربات رو باز می‌کنه و خودت نام کاربریش رو انتخاب می‌کنی.\n\nبرای لغو بنویس /cancel",
            )
        elif data == "mybots":
            await self.answer_callback(self.api, callback_id)
            await self.show_my_bots(user_id, chat_id, message_id)
        elif data.startswith("share:"):
            bot_id = int(data.split(":", 1)[1])
            row = self._owned_bot(user_id, bot_id)
            if row:
                link = f"https://t.me/{row['username']}?start=to_{row['owner_id']}"
                await self.answer_callback(self.api, callback_id)
                await self.send_main(chat_id, f"لینک پیام ناشناس رباتت:\n<code>{html.escape(link)}</code>", self.inline([[{"text": "بازگشت به مدیریت", "callback_data": f"m:{bot_id}"}]]))
            else:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
        elif data.startswith("m:"):
            await self.answer_callback(self.api, callback_id)
            await self.show_manage_panel(user_id, chat_id, int(data.split(":", 1)[1]), message_id)
        elif data.startswith("mn:"):
            bot_id = int(data.split(":", 1)[1])
            if self._owned_bot(user_id, bot_id):
                self.store.set_state("main", user_id, "edit_name", {"bot_id": bot_id})
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(chat_id, message_id, "اسم نمایشی جدید ربات رو بفرست (حداکثر ۶۴ نویسه). برای لغو /cancel")
            else:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
        elif data.startswith("mb:"):
            bot_id = int(data.split(":", 1)[1])
            if self._owned_bot(user_id, bot_id):
                self.store.set_state("main", user_id, "edit_bio", {"bot_id": bot_id})
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(chat_id, message_id, "بیویی که می‌خوای با دکمهٔ «بیوی ربات» دیده بشه بفرست (حداکثر ۵۱۲ نویسه). این متن قبل از Start نمایش داده نمی‌شه. برای پاک‌کردن /clear و برای لغو /cancel رو بفرست.")
            else:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
        elif data.startswith("cs:"):
            await self.answer_callback(self.api, callback_id)
            await self.show_child_settings(user_id, chat_id, int(data.split(":", 1)[1]), message_id)
        elif data.startswith("ub:"):
            bot_id = int(data.split(":", 1)[1])
            if not self._owned_bot(user_id, bot_id):
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
                return
            count = self.store.blocked_sender_count(bot_id, user_id)
            if count == 0:
                await self.answer_callback(self.api, callback_id, "فهرست مسدودها خالیه.", True)
                return
            await self.answer_callback(self.api, callback_id)
            await self.edit_main(chat_id, message_id, f"{count} حساب در فهرست مسدودهای این ربات هست. همه را آزاد کنم؟", self.inline([
                [{"text": "بله، رفع مسدودی همه", "callback_data": f"uby:{bot_id}"}],
                [{"text": "لغو", "callback_data": f"cs:{bot_id}"}],
            ]))
        elif data.startswith("uby:"):
            bot_id = int(data.split(":", 1)[1])
            if not self._owned_bot(user_id, bot_id):
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
                return
            count = self.store.clear_blocked_senders(bot_id, user_id)
            await self.answer_callback(self.api, callback_id, f"رفع مسدودی {count} حساب انجام شد.")
            await self.show_child_settings(user_id, chat_id, bot_id, message_id)
        elif data.startswith("rptview:"):
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این دکمه فقط برای ادمین است.", True)
                return
            try:
                report_id = int(data.split(":", 1)[1])
            except ValueError:
                await self.answer_callback(self.api, callback_id, "گزارش پیدا نشد.", True)
                return
            report = self.store.get_report(report_id)
            if not report:
                await self.answer_callback(self.api, callback_id, "این گزارش دیگر وجود ندارد.", True)
                return
            await self.answer_callback(self.api, callback_id, "دارم محتوای گزارش را می‌فرستم…")
            await self.send_report_content_to_admin(chat_id, report)
        elif data.startswith("rptpage:"):
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این دکمه فقط برای ادمین است.", True)
                return
            try:
                page = max(0, int(data.split(":", 1)[1]))
            except ValueError:
                await self.answer_callback(self.api, callback_id, "شمارهٔ صفحه معتبر نیست.", True)
                return
            await self.answer_callback(self.api, callback_id)
            await self.show_admin_reports(chat_id, message_id, page)
        elif data.startswith("rptban:") or data.startswith("rptunban:"):
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این دکمه فقط برای ادمین است.", True)
                return
            try:
                parts = data.split(":")
                report_id = int(parts[1])
                page = max(0, int(parts[2])) if len(parts) > 2 else 0
            except ValueError:
                await self.answer_callback(self.api, callback_id, "گزارش پیدا نشد.", True)
                return
            report = self.store.get_report(report_id)
            if not report:
                await self.answer_callback(self.api, callback_id, "این گزارش دیگر وجود ندارد.", True)
                return
            reported_user_id = int(report["reported_user_id"])
            if self.store.is_admin(reported_user_id):
                await self.answer_callback(self.api, callback_id, "حساب ادمین از پنل گزارش‌ها مسدود نمی‌شود.", True)
                return
            if data.startswith("rptban:"):
                self._ban_service_user(user_id, reported_user_id, f"Report #{report_id}")
                await self.answer_callback(self.api, callback_id, "حساب گزارش‌شده در همهٔ ربات‌ها مسدود شد.")
            else:
                removed = self.store.unban_user(reported_user_id)
                await self.answer_callback(
                    self.api,
                    callback_id,
                    "مسدودی حساب در صحبت برداشته شد." if removed else "این حساب در فهرست مسدودی صحبت نبود.",
                )
            await self.show_admin_reports(chat_id, message_id, page)
        elif data.startswith("rptdel:"):
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این دکمه فقط برای ادمین است.", True)
                return
            try:
                parts = data.split(":")
                report_id = int(parts[1])
                page = max(0, int(parts[2])) if len(parts) > 2 else 0
            except ValueError:
                await self.answer_callback(self.api, callback_id, "گزارش پیدا نشد.", True)
                return
            self.store.delete_report(report_id)
            await self.answer_callback(self.api, callback_id, "گزارش بسته شد.")
            await self.show_admin_reports(chat_id, message_id, page)
        elif data == "adminreports":
            if not self.store.is_admin(user_id):
                await self.answer_callback(self.api, callback_id, "این بخش فقط برای ادمین است.", True)
                return
            await self.answer_callback(self.api, callback_id)
            await self.show_admin_reports(chat_id, message_id)
        elif data.startswith("ms:"):
            bot_id = int(data.split(":", 1)[1])
            if self._owned_bot(user_id, bot_id):
                self.store.set_state("main", user_id, "edit_signature", {"bot_id": bot_id})
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(chat_id, message_id, "امضایی که زیر پاسخ‌های صاحب ربات بیاد بفرست (حداکثر ۱۶۰ نویسه). برای پاک‌کردن /clear و برای لغو /cancel")
            else:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
        elif data.startswith("ml:"):
            await self.answer_callback(self.api, callback_id)
            await self.show_locks(user_id, chat_id, int(data.split(":", 1)[1]), message_id)
        elif data.startswith("ma:"):
            bot_id = int(data.split(":", 1)[1])
            if self._owned_bot(user_id, bot_id):
                self.store.set_state("main", user_id, "add_lock", {"bot_id": bot_id})
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(chat_id, message_id, "آیدی عمومی کانالت رو بفرست؛ مثلاً @MyChannel. قبلش رباتت رو در همان کانال ادمین کن (بدون دسترسی ارسال پست هم کافیه). لینک خصوصی قابل بررسی نیست. برای لغو /cancel")
            else:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
        elif data.startswith("dl:"):
            parts = data.split(":")
            bot_id = int(parts[1])
            index = int(parts[2])
            row = self._owned_bot(user_id, bot_id)
            if row and 0 <= index < len(row["locks"]):
                locks = row["locks"]
                locks.pop(index)
                self.store.update_bot_field(bot_id, "locks", locks)
                await self.answer_callback(self.api, callback_id, "قفل اختیاری برداشته شد.")
                await self.show_locks(user_id, chat_id, bot_id, message_id)
            else:
                await self.answer_callback(self.api, callback_id, "گزینه پیدا نشد.", True)
        elif data.startswith("on:"):
            bot_id = int(data.split(":", 1)[1])
            row = self._owned_bot(user_id, bot_id)
            if row:
                new_active = not row["active"]
                if new_active and self.store.active_bot_count(user_id) >= self.settings.max_bots_per_user:
                    await self.answer_callback(self.api, callback_id, f"حداکثر {self.settings.max_bots_per_user} ربات می‌تونن هم‌زمان فعال باشن.", True)
                    return
                if new_active and self.store.total_active_bot_count() >= self.settings.max_active_bots:
                    await self.answer_callback(self.api, callback_id, "ظرفیت فعال ربات‌ها فعلاً پره؛ کمی بعد دوباره امتحان کن.", True)
                    return
                self.store.update_bot_field(bot_id, "active", int(new_active))
                await self.answer_callback(self.api, callback_id, "ربات فعال شد." if new_active else "ربات موقتاً متوقف شد.")
                if new_active:
                    self._start_child_task(bot_id, row["token_cipher"])
                else:
                    task = self.child_tasks.get(bot_id)
                    if task and not task.done():
                        task.cancel()
                await self.show_manage_panel(user_id, chat_id, bot_id, message_id)
            else:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست.", True)
        elif data.startswith("delbot:"):
            parts = data.split(":")
            if len(parts) != 3 or parts[1] not in {"ask", "cancel", "confirm"}:
                await self.answer_callback(self.api, callback_id, "این گزینه معتبر نیست.", True)
                return
            action = parts[1]
            try:
                bot_id = int(parts[2])
            except ValueError:
                await self.answer_callback(self.api, callback_id, "شناسهٔ ربات معتبر نیست.", True)
                return
            row = self._owned_bot(user_id, bot_id)
            if not row:
                await self.answer_callback(self.api, callback_id, "این ربات برای حساب شما نیست یا قبلاً از فهرست خارج شده.", True)
                return
            if action == "ask":
                await self.answer_callback(self.api, callback_id)
                await self.edit_main(
                    chat_id,
                    message_id,
                    f"<b>حذف @{html.escape(row['username'])} از صحبت؟</b>\n\n"
                    "با تأیید، ربات متوقف و از فهرست مدیریتت برداشته می‌شه. سوابق و گزارش‌های قبلی پاک نمی‌شن و ادمین صحبت می‌تونه گزارش‌های قبلی رو بررسی کنه.\n\n"
                    "حساب خود ربات در تلگرام حذف نمی‌شه؛ برای حذف آن باید از BotFather اقدام کنی.",
                    self.inline([
                        [{"text": "🗑 بله، حذف از صحبت", "callback_data": f"delbot:confirm:{bot_id}"}],
                        [{"text": "لغو", "callback_data": f"delbot:cancel:{bot_id}"}],
                    ]),
                )
                return
            if action == "cancel":
                await self.answer_callback(self.api, callback_id, "حذف لغو شد.")
                await self.show_manage_panel(user_id, chat_id, bot_id, message_id)
                return

            await self.answer_callback(self.api, callback_id, "دارم ربات را از فهرست صحبت برمی‌دارم…")
            task = self.child_tasks.pop(bot_id, None)
            if task and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            try:
                removed = self.store.soft_delete_bot(bot_id, user_id)
            except Exception:
                log.exception("Could not remove managed bot %s", bot_id)
                if row["active"]:
                    self._start_child_task(bot_id, row["token_cipher"])
                await self.edit_main(
                    chat_id,
                    message_id,
                    "حذف انجام نشد و ربات در فهرست باقی ماند. کمی بعد دوباره تلاش کن.",
                    self.inline([[{"text": "بازگشت", "callback_data": f"m:{bot_id}"}]]),
                )
                return
            if not removed:
                await self.edit_main(chat_id, message_id, "این ربات قبلاً از فهرست خارج شده یا دیگر به حساب شما تعلق ندارد.", self.main_home_markup())
                return
            await self.edit_main(
                chat_id,
                message_id,
                f"ربات @{html.escape(row['username'])} متوقف شد و از فهرست مدیریتت برداشته شد. سوابق قبلی پاک نشده‌اند؛ خود ربات تلگرام هم در BotFather باقی می‌ماند.",
                self.inline([[{"text": "بازگشت به ربات‌های من", "callback_data": "mybots"}]]),
            )
        else:
            await self.answer_callback(self.api, callback_id, "این دکمه دیگر معتبر نیست.", True)

    def help_text(self) -> str:
        return (
            "<b>راهنمای صحبت</b>\n\n"
            "۱) اسم رباتت رو انتخاب کن و دکمهٔ ساخت در تلگرام رو بزن.\n"
            "۲) در صفحهٔ تلگرام، نام کاربری دلخواهت که به bot ختم می‌شه انتخاب کن.\n"
            "۳) ربات جدیدت رو باز کن و Start بزن تا لینک شخصی‌ات آماده بشه.\n"
            "۴) لینکت رو هرجا خواستی منتشر کن؛ مخاطب از راه همون لینک پیام می‌فرسته.\n\n"
            "اسم، بیو، امضا و کانال‌های قفل ربات رو از بخش «ربات‌های من» تنظیم می‌کنی. قفل‌های اصلی صحبت همیشه برای ربات‌های زیرمجموعه اجباری‌اند.\n\n"
            "برای بررسی عضویت کانال شخصی، ربات خودت رو در کانالت ادمین کن. هیچ دسترسی انتشار پست لازم نیست.\n\n"
            "هر ربات مستقل است و لینک و نام کاربری خودش را دارد."
        )

    async def handle_main_state(
        self,
        user_id: int,
        chat_id: int,
        text: str,
        state: str,
        data: dict[str, Any],
        message: dict[str, Any],
    ) -> None:
        if state == "create_name":
            name = text.strip()
            if not name or len(name) > 64 or "\n" in name:
                await self.send_main(chat_id, "اسم باید بین ۱ تا ۶۴ نویسه باشه. دوباره بفرست؛ برای لغو /cancel")
                return
            suggested_username = f"sohbat{random.randint(100000, 999999)}bot"
            request_id = random.randint(1, 2_147_483_647)
            self.store.set_state("main", user_id, "await_managed_bot", {"request_id": request_id})
            await self.send_main(
                chat_id,
                "عالیه! دکمهٔ تلگرام رو بزن تا ربات جداگانه‌ات ساخته بشه. اسم پیشنهادی رو می‌بینی و می‌تونی نام کاربریش رو هم عوض کنی.\n\n"
                "بعد از ساخت، همین‌جا پیام تأیید میاد؛ بعد ربات تازه‌ات رو باز کن و Start بزن.",
                {
                    "keyboard": [[{
                        "text": "🤖 ساخت ربات در تلگرام",
                        "request_managed_bot": {
                            "request_id": request_id,
                            "suggested_name": name,
                            "suggested_username": suggested_username,
                        },
                    }]],
                    "resize_keyboard": True,
                    "one_time_keyboard": True,
                    "input_field_placeholder": "برای ساخت ربات، دکمه را بزن",
                },
            )
            return
        if state == "await_managed_bot":
            await self.send_main(chat_id, "دکمهٔ «ساخت ربات در تلگرام» رو بزن تا ادامه بدیم؛ برای لغو /cancel")
            return
        if state == "admin_user_lookup":
            if not self.store.is_admin(user_id):
                self.store.clear_state("main", user_id)
                await self.send_main(chat_id, "این بخش فقط برای ادمین سرویس است.")
                return
            raw_id = text.strip()
            if not raw_id.isdecimal() or not 1 <= len(raw_id) <= 20:
                await self.send_main(chat_id, "شناسه باید یک عدد مثبت باشه؛ دوباره بفرست یا /cancel بزن.")
                return
            target_id = int(raw_id)
            if target_id <= 0 or target_id > 2**63 - 1:
                await self.send_main(chat_id, "این شناسه معتبر نیست؛ یک شناسهٔ تلگرام مثبت بفرست.")
                return
            self.store.clear_state("main", user_id)
            await self.show_admin_user(chat_id, target_id)
            return
        if state == "edit_photo":
            # Clear a pending state left by an older version of the manager.
            self.store.clear_state("main", user_id)
            await self.send_main(
                chat_id,
                "تغییر عکس از پنل ربات‌ها برداشته شده؛ عکس رباتت رو از ابزارهای خود تلگرام مدیریت کن.",
                self.main_home_markup(),
            )
            return
        if state in {"edit_name", "edit_bio", "edit_signature"}:
            bot_id = int(data.get("bot_id", 0))
            row = self._owned_bot(user_id, bot_id)
            if not row:
                self.store.clear_state("main", user_id)
                await self.send_main(chat_id, "ربات پیدا نشد یا به این حساب تعلق نداره.", self.main_home_markup())
                return
            value = "" if text.strip().lower() == "/clear" else text.strip()
            assert self.session is not None
            child_api = self.child_api(row)
            try:
                if state == "edit_name":
                    if not value or len(value) > 64:
                        await self.send_main(chat_id, "اسم باید بین ۱ تا ۶۴ نویسه باشه؛ دوباره بفرست یا /cancel بزن.")
                        return
                    await child_api.call("setMyName", name=value)
                    self.store.update_bot_field(bot_id, "name", value)
                    reply = "اسم نمایشی ربات به‌روز شد ✅"
                elif state == "edit_bio":
                    if len(value) > 512:
                        await self.send_main(chat_id, "بیو حداکثر ۵۱۲ نویسه است؛ کوتاه‌تر بفرست یا /cancel بزن.")
                        return
                    self.store.update_bot_field(bot_id, "bio", value)
                    reply = "بیو ذخیره شد ✅ کاربران می‌تونن با دکمهٔ «بیوی ربات» ببیننش." if value else "بیو پاک شد ✅"
                else:
                    if len(value) > 160:
                        await self.send_main(chat_id, "امضا حداکثر ۱۶۰ نویسه است؛ کوتاه‌تر بفرست یا /cancel بزن.")
                        return
                    self.store.update_bot_field(bot_id, "signature", value)
                    reply = "امضای پیام‌ها ذخیره شد ✅" if value else "امضا پاک شد ✅"
            except TelegramAPIError as exc:
                log.warning("Could not update profile for managed bot %s: %s", bot_id, exc.description)
                await self.send_main(chat_id, f"تلگرام فعلاً تغییر رو نپذیرفت: {html.escape(exc.description[:200])}")
                return
            self.store.clear_state("main", user_id)
            if state == "edit_bio":
                markup = self.inline([
                    [{"text": "✏️ ویرایش بیو", "callback_data": f"mb:{bot_id}"}],
                    [{"text": "✍️ ویرایش امضا", "callback_data": f"ms:{bot_id}"}],
                    [{"text": "بازگشت به مدیریت", "callback_data": f"m:{bot_id}"}],
                ])
            elif state == "edit_signature":
                markup = self.inline([
                    [{"text": "✍️ ویرایش امضا", "callback_data": f"ms:{bot_id}"}],
                    [{"text": "📝 ویرایش بیو", "callback_data": f"mb:{bot_id}"}],
                    [{"text": "بازگشت به مدیریت", "callback_data": f"m:{bot_id}"}],
                ])
            else:
                markup = self.inline([[{"text": "بازگشت به مدیریت", "callback_data": f"m:{bot_id}"}]])
            await self.send_main(chat_id, reply, markup)
            return
        if state == "add_root_lock":
            if not self.store.is_admin(user_id):
                self.store.clear_state("main", user_id)
                await self.send_main(chat_id, "این بخش فقط برای ادمین سرویس است.")
                return
            if len(self.root_locks) >= 20:
                self.store.clear_state("main", user_id)
                await self.send_main(chat_id, "حداکثر ۲۰ کانال اجباری می‌شود داشت.")
                return
            match = re.fullmatch(r"(?:https://t\.me/)?@?([A-Za-z][A-Za-z0-9_]{4,31})/?", text.strip())
            if not match:
                await self.send_main(chat_id, "آیدی کانال عمومی را مثل @MyChannel بفرست. لینک خصوصی پشتیبانی نمی‌شود؛ برای لغو /cancel بزن.")
                return
            requested_username = "@" + match.group(1)
            if any(lock["username"].lower() == requested_username.lower() for lock in self.root_locks):
                await self.send_main(chat_id, "این کانال از قبل در فهرست قفل‌های اجباری هست.")
                return
            try:
                chat = await self.api.call("getChat", chat_id=requested_username)
                if chat.get("type") not in {"channel", "supergroup"} or not chat.get("username"):
                    await self.send_main(chat_id, "این آیدی به یک کانال یا گروه عمومی قابل بررسی تعلق ندارد. آیدی دیگری بفرست یا /cancel بزن.")
                    return
                member = await self.api.call(
                    "getChatMember", chat_id=chat["id"], user_id=self.main_me["id"]
                )
                if member.get("status") not in {"administrator", "creator"}:
                    await self.send_main(chat_id, "ربات اصلی صحبت هنوز در این کانال ادمین نیست. اول از تنظیمات کانال ادمینش کن و دوباره آیدی را بفرست.")
                    return
            except TelegramAPIError as exc:
                await self.send_main(chat_id, f"نتونستم کانال رو بررسی کنم: {html.escape(exc.description[:180])}\n\nمطمئن شو آیدی عمومی درسته و ربات اصلی صحبت در کانال ادمینه.")
                return
            username = "@" + str(chat["username"])
            if any(lock["username"].lower() == username.lower() for lock in self.root_locks):
                await self.send_main(chat_id, "این کانال از قبل در فهرست قفل‌های اجباری هست.")
                return
            lock = {
                "title": str(chat.get("title") or username)[:60],
                "username": username,
                "url": f"https://t.me/{chat['username']}",
            }
            self.store.set_root_locks(self.root_locks + [lock])
            self.store.clear_state("main", user_id)
            await self.send_main(chat_id, f"قفل اجباری «{html.escape(lock['title'])}» اضافه شد ✅")
            await self.show_root_lock_panel(chat_id)
            return
        if state == "add_lock":
            bot_id = int(data.get("bot_id", 0))
            row = self._owned_bot(user_id, bot_id)
            if not row:
                self.store.clear_state("main", user_id)
                await self.send_main(chat_id, "ربات پیدا نشد یا به این حساب تعلق نداره.")
                return
            if len(row["locks"]) >= 10:
                await self.send_main(chat_id, "برای هر ربات حداکثر ۱۰ قفل شخصی می‌شه گذاشت.")
                return
            username = text.strip()
            match = re.fullmatch(r"(?:https://t\.me/)?@?([A-Za-z][A-Za-z0-9_]{4,31})/?", username)
            if not match:
                await self.send_main(chat_id, "فقط کانال عمومی قابل بررسیه. آیدی مثل @MyChannel بفرست؛ لینک خصوصی یا دعوت پشتیبانی نمی‌شه.")
                return
            username = "@" + match.group(1)
            if any(lock.get("username", "").lower() == username.lower() for lock in row["locks"]):
                await self.send_main(chat_id, "این کانال از قبل در فهرست قفل‌هاست.")
                return
            assert self.session is not None
            child_api = self.child_api(row)
            try:
                chat = await child_api.call("getChat", chat_id=username)
                if not chat.get("username"):
                    raise TelegramAPIError("getChat", "Channel must have a public username")
                member = await child_api.call("getChatMember", chat_id=chat["id"], user_id=bot_id)
                if member.get("status") not in {"administrator", "creator"}:
                    await self.send_main(chat_id, "هنوز رباتت ادمین این کانال نیست. اول از تنظیمات کانال، ربات رو ادمین کن و دوباره همین آیدی رو بفرست.")
                    return
            except TelegramAPIError as exc:
                await self.send_main(chat_id, f"نتونستم کانال رو بررسی کنم: {html.escape(exc.description[:180])}\n\nمطمئن شو آیدی عمومی درسته و رباتت در کانال ادمینه.")
                return
            lock = {
                "title": str(chat.get("title", username))[:60],
                "username": username,
                "url": f"https://t.me/{chat['username']}",
            }
            locks = row["locks"] + [lock]
            self.store.update_bot_field(bot_id, "locks", locks)
            self.store.clear_state("main", user_id)
            await self.send_main(chat_id, f"قفل «{html.escape(lock['title'])}» اضافه شد ✅", self.inline([[{"text": "مدیریت قفل‌ها", "callback_data": f"ml:{bot_id}"}]]))
            return
        self.store.clear_state("main", user_id)
        await self.send_main(chat_id, "درخواست قبلی منقضی شده. از منو دوباره انتخاب کن.", self.main_home_markup())

    def child_api(self, row: dict[str, Any]) -> TelegramAPI:
        assert self.session is not None
        token = self.cipher.decrypt(row["token_cipher"].encode("ascii")).decode("utf-8")
        return TelegramAPI(token, self.session)

    def _owned_bot(self, owner_id: int, bot_id: int) -> dict[str, Any] | None:
        row = self.store.get_bot(bot_id)
        return row if row and row["owner_id"] == owner_id and not row.get("deleted_at") else None

    async def show_my_bots(self, user_id: int, chat_id: int, message_id: int | None = None) -> None:
        bots = self.store.get_bots_for_owner(user_id)
        rows = [[{"text": f"@{bot['username']}" + (" · متوقف" if not bot["active"] else ""), "callback_data": f"m:{bot['bot_id']}"}] for bot in bots]
        rows.append([{"text": "✨ ساخت ربات جدید", "callback_data": "create"}])
        rows.append([{"text": "بازگشت", "callback_data": "home"}])
        text = "هنوز رباتی نساختی. از دکمهٔ پایین شروع کن." if not bots else "رباتت رو برای مدیریت انتخاب کن:"
        if message_id:
            await self.edit_main(chat_id, message_id, text, self.inline(rows))
        else:
            await self.send_main(chat_id, text, self.inline(rows))

    async def show_manage_panel(self, user_id: int, chat_id: int, bot_id: int, message_id: int | None = None) -> None:
        row = self._owned_bot(user_id, bot_id)
        if not row:
            text = "این ربات پیدا نشد یا به حساب شما تعلق نداره."
            if message_id:
                await self.edit_main(chat_id, message_id, text, self.main_home_markup())
            else:
                await self.send_main(chat_id, text, self.main_home_markup())
            return
        link = f"https://t.me/{row['username']}?start=to_{row['owner_id']}"
        state = "فعال ✅" if row["active"] else "متوقف ⏸"
        text = (
            f"<b>مدیریت @{html.escape(row['username'])}</b>\n"
            f"وضعیت: {state}\n"
            f"نام: {html.escape(row['name'] or '—')}\n"
            f"پیام‌های دریافتی: {row['sent_count']}\n\n"
            "از دکمه‌ها برای تغییر نام، بیو، امضا یا قفل کانال‌ها استفاده کن.\n"
            "برای ساخت ربات ناشناس خودت: @" + html.escape(self.main_me.get("username", ""))
        )
        rows = [
            [
                {"text": "✏️ نام", "callback_data": f"mn:{bot_id}"},
                {"text": "📝 بیو", "callback_data": f"mb:{bot_id}"},
            ],
            [
                {"text": "🖊 امضا", "callback_data": f"ms:{bot_id}"},
                {"text": "🔒 قفل‌ها", "callback_data": f"ml:{bot_id}"},
            ],
            [{"text": "🔗 دیدن لینک شخصی", "callback_data": f"share:{bot_id}"}],
            [{"text": "📊 آمار و فهرست مسدودها", "callback_data": f"cs:{bot_id}"}],
            [{"text": "توقف ربات" if row["active"] else "فعال‌کردن ربات", "callback_data": f"on:{bot_id}"}],
            [{"text": "🗑 حذف ربات از صحبت", "callback_data": f"delbot:ask:{bot_id}"}],
            [{"text": "بازگشت به ربات‌های من", "callback_data": "mybots"}],
        ]
        markup = self.inline(rows)
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    async def show_locks(self, user_id: int, chat_id: int, bot_id: int, message_id: int | None = None) -> None:
        row = self._owned_bot(user_id, bot_id)
        if not row:
            await self.send_main(chat_id, "ربات پیدا نشد.")
            return
        lines = ["<b>قفل‌های عضویت</b>", "این کانال‌ها برای کاربران رباتت اجباری‌اند:"]
        for lock in self.root_locks:
            lines.append(f"• {html.escape(lock['title'])} ({html.escape(lock['username'])}) — اجباری")
        lines.append("\nقفل‌های شخصی تو:")
        rows: list[list[dict[str, str]]] = []
        if row["locks"]:
            for index, lock in enumerate(row["locks"]):
                lines.append(f"• {html.escape(lock['title'])} ({html.escape(lock['username'])})")
                rows.append([{"text": f"حذف {lock['title'][:30]}", "callback_data": f"dl:{bot_id}:{index}"}])
        else:
            lines.append("هنوز قفلی اضافه نکردی.")
        rows.append([{"text": "➕ افزودن کانال شخصی", "callback_data": f"ma:{bot_id}"}])
        rows.append([{"text": "بازگشت به مدیریت", "callback_data": f"m:{bot_id}"}])
        markup = self.inline(rows)
        if message_id:
            await self.edit_main(chat_id, message_id, "\n".join(lines), markup)
        else:
            await self.send_main(chat_id, "\n".join(lines), markup)

    async def show_child_settings(self, user_id: int, chat_id: int, bot_id: int, message_id: int | None = None) -> None:
        row = self._owned_bot(user_id, bot_id)
        if not row:
            await self.send_main(chat_id, "این ربات پیدا نشد یا به حساب شما تعلق نداره.")
            return
        blocked = self.store.blocked_sender_count(bot_id, user_id)
        text = (
            f"<b>آمار @{html.escape(row['username'])}</b>\n\n"
            f"پیام‌های دریافت‌شده: {row['sent_count']}\n"
            f"فرستنده‌های مسدود: {blocked}\n"
            f"وضعیت: {'فعال' if row['active'] else 'متوقف'}"
        )
        markup = self.inline([
            [{"text": f"🔓 رفع مسدودی همه ({blocked})", "callback_data": f"ub:{bot_id}"}],
            [{"text": "بازگشت به مدیریت", "callback_data": f"m:{bot_id}"}],
        ])
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    async def admin_command(self, user_id: int, chat_id: int, text: str) -> None:
        if not self.store.is_admin(user_id):
            return
        parts = text.split(maxsplit=2)
        subcommand = parts[1].lower() if len(parts) > 1 else "help"
        if subcommand in {"help", "راهنما"}:
            state = self.store.get_state("main", user_id)
            if state and state[0] == "admin_user_lookup":
                self.store.clear_state("main", user_id)
            await self.show_admin_panel(chat_id)
            return
        if subcommand == "locks":
            await self.show_root_lock_panel(chat_id)
            return
        if subcommand == "bots":
            await self.show_admin_bots(chat_id)
            return
        if subcommand == "stats":
            await self.show_admin_stats(chat_id)
            return
        if subcommand == "reports":
            await self.show_admin_reports(chat_id)
            return
        if subcommand in {"bans", "blocked"}:
            await self.show_admin_bans(chat_id)
            return
        if subcommand == "user":
            if len(parts) < 3:
                self.store.set_state("main", user_id, "admin_user_lookup")
                await self.send_main(chat_id, "شناسهٔ عددی کاربر رو بفرست تا وضعیتش رو ببینی و از همین‌جا مسدود یا آزادش کنی. برای لغو /cancel")
                return
            try:
                target_id = int(parts[2].split()[0])
            except (ValueError, IndexError):
                await self.send_main(chat_id, "شناسه باید عددی باشه؛ از کاربر بخواه /start بزنه تا شناسه‌اش را بفرسته.")
                return
            if not 1 <= target_id <= 2**63 - 1:
                await self.send_main(chat_id, "شناسه باید عدد مثبت و معتبر باشه.")
                return
            await self.show_admin_user(chat_id, target_id)
            return
        if subcommand not in {"ban", "unban", "addadmin", "deladmin"} or len(parts) < 3:
            if subcommand in {"ban", "unban"} and len(parts) < 3:
                self.store.set_state("main", user_id, "admin_user_lookup")
                await self.send_main(chat_id, "شناسهٔ عددی حساب رو بفرست تا وضعیتش رو ببینی و دکمهٔ مسدودسازی یا رفع مسدودی رو بزنی. برای لغو /cancel")
                return
            await self.send_main(chat_id, "دستور کامل نیست. /admin help رو ببین.")
            return
        try:
            target_id = int(parts[2].split()[0])
        except (ValueError, IndexError):
            await self.send_main(chat_id, "شناسه باید عددی باشه؛ می‌تونی از کاربر بخوای /start بزنه تا شناسه‌اش را بهت بده.")
            return
        if not 1 <= target_id <= 2**63 - 1:
            await self.send_main(chat_id, "شناسه باید عدد مثبت و معتبر باشه.")
            return
        if subcommand == "ban":
            reason = parts[2][len(str(target_id)):].strip()
            if not self._ban_service_user(user_id, target_id, reason):
                await self.send_main(chat_id, "ادمین‌ها یا خودت را نمی‌تونی از این دستور مسدود کنی.")
                return
            await self.show_admin_user(chat_id, target_id, notice=f"حساب <code>{target_id}</code> در صحبت مسدود شد.")
        elif subcommand == "unban":
            removed = self.store.unban_user(target_id)
            notice = (
                f"مسدودی حساب <code>{target_id}</code> در صحبت برداشته شد."
                if removed else f"حساب <code>{target_id}</code> در فهرست مسدودی صحبت نبود."
            )
            await self.show_admin_user(chat_id, target_id, notice=notice)
        elif subcommand == "addadmin":
            self.store.add_admin(target_id)
            await self.send_main(chat_id, f"شناسهٔ <code>{target_id}</code> به ادمین‌ها اضافه شد.")
        else:
            removed = self.store.remove_admin(target_id)
            await self.send_main(chat_id, "دسترسی ادمین حذف شد." if removed else "این شناسه ادمین اصلی است یا در فهرست نیست؛ ادمین اصلی از OWNER_IDS مدیریت می‌شود.")

    async def show_admin_panel(self, chat_id: int, message_id: int | None = None) -> None:
        blocked_count = self.store.count_banned_users()
        text = (
            "<b>پنل ادمین صحبت</b>\n\n"
            "برای بازکردن بخش‌ها دکمه‌ها رو بزن؛ لازم نیست دستورها رو دستی کامل کنی.\n"
            f"حساب‌های مسدود در صحبت: {blocked_count}\n\n"
            "برای مدیریت ادمین‌های اضافه هم می‌تونی از /admin addadmin و /admin deladmin استفاده کنی.\n\n"
            "این مسدودی‌ها فقط دسترسی داخل صحبت رو کنترل می‌کنن. اگر هنگام ساخت ربات، خود تلگرام خطای "
            "<code>CREATE_BOT_BLOCKED</code> نشان می‌ده، رفع مسدودی در این پنل محدودیت تلگرام رو پاک نمی‌کنه."
        )
        markup = self.inline([
            [
                {"text": "📊 آمار", "callback_data": "adm:stats"},
                {"text": "🔒 قفل‌ها", "callback_data": "adm:locks"},
            ],
            [
                {"text": "🤖 ربات‌ها", "callback_data": "adm:bots"},
                {"text": "🧾 گزارش‌ها", "callback_data": "adm:reports"},
            ],
            [
                {"text": f"🚫 مسدودها ({blocked_count})", "callback_data": "adm:bans:0"},
                {"text": "🔍 مدیریت شناسه", "callback_data": "adm:user"},
            ],
        ])
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    async def show_admin_stats(self, chat_id: int, message_id: int | None = None) -> None:
        stats = self.store.stats()
        text = (
            "<b>آمار صحبت</b>\n"
            f"کاربران شروع‌کرده: {stats['users']}\n"
            f"ربات‌ها: {stats['bots']} (فعال: {stats['active_bots']})\n"
            f"پیام‌های ارسال‌شده: {stats['messages']}\n"
            f"حساب‌های مسدود: {stats['banned']}"
        )
        markup = self.inline([[{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}]])
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    def _ban_service_user(self, admin_id: int, target_id: int, reason: str = "") -> bool:
        if not 1 <= target_id <= 2**63 - 1 or target_id == admin_id or self.store.is_admin(target_id):
            return False
        self.store.ban_user(target_id, reason)
        for managed in self.store.get_bots_for_owner(target_id):
            self.store.update_bot_field(managed["bot_id"], "active", 0)
            task = self.child_tasks.get(managed["bot_id"])
            if task and not task.done():
                task.cancel()
        return True

    async def show_admin_bans(self, chat_id: int, page: int = 0, message_id: int | None = None) -> None:
        page_size = 8
        total = self.store.count_banned_users()
        page_count = max(1, (total + page_size - 1) // page_size)
        page = min(max(0, page), page_count - 1)
        banned_users = self.store.get_banned_users(page_size, page * page_size)
        text = f"<b>حساب‌های مسدود در صحبت</b>\nتعداد: {total} · صفحهٔ {page + 1}/{page_count}"
        rows: list[list[dict[str, str]]] = []
        for item in banned_users:
            target_id = int(item["user_id"])
            first_name = "".join(
                char for char in str(item.get("first_name") or "")
                if ord(char) >= 32 and char not in "\r\n"
            ).strip()[:20]
            label = f"🔓 {first_name + ' · ' if first_name else ''}{target_id}"
            rows.append([{"text": label[:64], "callback_data": f"adm:unban:{target_id}"}])
        if page > 0 or page + 1 < page_count:
            navigation: list[dict[str, str]] = []
            if page > 0:
                navigation.append({"text": "⬅️ قبلی", "callback_data": f"adm:bans:{page - 1}"})
            if page + 1 < page_count:
                navigation.append({"text": "بعدی ➡️", "callback_data": f"adm:bans:{page + 1}"})
            rows.append(navigation)
        if not banned_users:
            text += "\n\nهیچ حسابی در فهرست مسدودی صحبت نیست."
        rows.extend([
            [{"text": "🔍 مدیریت یک شناسه", "callback_data": "adm:user"}],
            [{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}],
        ])
        markup = self.inline(rows)
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    async def show_admin_user(
        self,
        chat_id: int,
        target_id: int,
        message_id: int | None = None,
        notice: str | None = None,
    ) -> None:
        if not 1 <= target_id <= 2**63 - 1:
            await self.send_main(chat_id, "شناسهٔ کاربر معتبر نیست.")
            return
        first_name = self.store.get_user_first_name(target_id)
        bots = self.store.get_bots_for_owner(target_id)
        active_bots = sum(bool(bot["active"]) for bot in bots)
        is_banned = self.store.is_banned(target_id)
        is_admin = self.store.is_admin(target_id)
        lines = [
            "<b>مدیریت دسترسی حساب</b>",
            f"نام: {html.escape(first_name or 'در صحبت ثبت نشده')}",
            f"شناسه: <code>{target_id}</code>",
            f"دسترسی در صحبت: {'🚫 مسدود' if is_banned else '✅ آزاد'}",
            f"ربات‌های ثبت‌شده: {len(bots)} (فعال: {active_bots})",
        ]
        if notice:
            lines.insert(1, notice)
        if bots and active_bots < len(bots):
            lines.append("یک یا چند ربات این حساب متوقف‌اند؛ صاحب حساب می‌تواند از بخش «ربات‌های من» هرکدام را دوباره فعال کند.")
        lines.append("\nاین کنترل فقط برای مسدودی داخل صحبت است؛ محدودیت ساخت ربات در خود تلگرام از اینجا تغییر نمی‌کند.")
        rows: list[list[dict[str, str]]] = []
        if is_banned:
            rows.append([{"text": "🔓 رفع مسدودی در صحبت", "callback_data": f"adm:unban:{target_id}"}])
        elif not is_admin and target_id != 0:
            rows.append([{"text": "🚫 مسدودکردن در صحبت", "callback_data": f"adm:ban:{target_id}"}])
        rows.extend([
            [{"text": "📋 فهرست مسدودها", "callback_data": "adm:bans:0"}],
            [{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}],
        ])
        text = "\n".join(lines)
        markup = self.inline(rows)
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    async def show_admin_bots(self, chat_id: int, message_id: int | None = None) -> None:
        bots = self.store.all_bots()
        if not bots:
            text = "هنوز هیچ ربات زیرمجموعه‌ای ساخته نشده."
            markup = self.inline([[{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}]])
            if message_id:
                await self.edit_main(chat_id, message_id, text, markup)
            else:
                await self.send_main(chat_id, text, markup)
            return

        entries: list[str] = []
        for index, bot in enumerate(bots, start=1):
            name = str(bot.get("name") or "بدون نام").strip()[:64] or "بدون نام"
            username = str(bot.get("username") or "").strip().lstrip("@")[:32]
            username_text = f"@{html.escape(username)}" if username else "ثبت نشده"
            bot_id = html.escape(str(bot.get("bot_id") or "نامشخص"))
            owner_id = html.escape(str(bot.get("owner_id") or "نامشخص"))
            status = "فعال" if bot.get("active") else "متوقف"
            entries.append(
                f"\n\n<b>{index}. {html.escape(name, quote=False)}</b> · {status}\n"
                f"یوزرنیم: {username_text}\n"
                f"شناسهٔ ربات: <code>{bot_id}</code> · سازنده: <code>{owner_id}</code>"
            )

        # Keep each message comfortably below Telegram's 4096-character limit.
        page_limit = 3500
        groups: list[list[str]] = []
        current: list[str] = []
        current_length = 0
        for entry in entries:
            if current and current_length + len(entry) > page_limit:
                groups.append(current)
                current = []
                current_length = 0
            current.append(entry)
            current_length += len(entry)
        if current:
            groups.append(current)

        for page_number, group in enumerate(groups, start=1):
            header = f"<b>ربات‌های زیرمجموعه · {len(bots)} ربات · صفحهٔ {page_number}/{len(groups)}</b>"
            markup = self.inline([[{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}]])
            if message_id and page_number == 1:
                await self.edit_main(chat_id, message_id, header + "".join(group), markup)
            else:
                await self.send_main(chat_id, header + "".join(group), markup)

    async def show_admin_reports(
        self,
        chat_id: int,
        message_id: int | None = None,
        page: int = 0,
    ) -> None:
        page_size = 5
        total_reports = self.store.count_reports()
        total_pages = max(1, (total_reports + page_size - 1) // page_size)
        page = max(0, min(int(page), total_pages - 1))
        reports = self.store.get_reports(page_size, page * page_size)
        if not reports:
            text = "گزارشی برای بررسی وجود نداره."
            markup = self.inline([[{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}]])
        else:
            rows: list[list[dict[str, str]]] = []
            parts = [f"<b>گزارش‌ها · صفحهٔ {page + 1}/{total_pages} · {total_reports} مورد</b>"]
            for report in reports:
                report_id = int(report["report_id"])
                reported_user_id = int(report["reported_user_id"])
                parts.append(
                    f"\n#{report_id} · @{html.escape(str(report.get('username') or report['bot_id']))}\n"
                    f"گزارش‌دهنده: <code>{report['reporter_id']}</code> · حساب گزارش‌شده: <code>{report['reported_user_id']}</code>\n"
                    f"پیام: {self.reported_message_preview(report, 100)}\n"
                    f"دلیل: {html.escape(report['reason'][:80], quote=False)}"
                )
                actions: list[dict[str, str]] = []
                if report.get("reported_text") or report.get("reported_caption") or report.get("media_file_id"):
                    label = "👁 نمایش پیام/رسانه" if report.get("media_file_id") else "👁 نمایش پیام کامل"
                    actions.append({"text": label, "callback_data": f"rptview:{report_id}"})
                if not self.store.is_admin(reported_user_id):
                    if self.store.is_banned(reported_user_id):
                        actions.append({"text": "🔓 رفع مسدودی", "callback_data": f"rptunban:{report_id}:{page}"})
                    else:
                        actions.append({"text": "🚫 مسدودسازی", "callback_data": f"rptban:{report_id}:{page}"})
                if actions:
                    rows.append(actions)
                rows.append([{"text": f"بستن گزارش #{report_id}", "callback_data": f"rptdel:{report_id}:{page}"}])
            if total_pages > 1:
                navigation: list[dict[str, str]] = []
                if page > 0:
                    navigation.append({"text": "⬅️ قبلی", "callback_data": f"rptpage:{page - 1}"})
                if page + 1 < total_pages:
                    navigation.append({"text": "بعدی ➡️", "callback_data": f"rptpage:{page + 1}"})
                rows.append(navigation)
            rows.append([{"text": "↩️ بازگشت به پنل ادمین", "callback_data": "adm:home"}])
            text = "\n".join(parts)
            markup = self.inline(rows)
        if message_id:
            await self.edit_main(chat_id, message_id, text, markup)
        else:
            await self.send_main(chat_id, text, markup)

    async def send_report_content_to_admin(self, chat_id: int, report: dict[str, Any]) -> None:
        report_id = int(report["report_id"])
        media_type = str(report.get("media_type") or "")
        media_file_id = str(report.get("media_file_id") or "")
        text_content = str(report.get("reported_text") or report.get("reported_caption") or "")
        header = (
            f"<b>پیام گزارش #{report_id}</b> · حساب گزارش‌شده: "
            f"<code>{report['reported_user_id']}</code>\n"
            f"ربات: @{html.escape(str(report.get('username') or report['bot_id']))}"
        )
        if text_content:
            chunks = [text_content[index:index + 700] for index in range(0, len(text_content), 700)]
            for index, chunk in enumerate(chunks):
                prefix = header + "\n\n" if index == 0 else f"<b>ادامهٔ پیام گزارش #{report_id}</b>\n\n"
                await self.send_main(chat_id, prefix + html.escape(chunk, quote=False))
        elif media_file_id:
            await self.send_main(chat_id, header)
        elif not text_content:
            await self.send_main(chat_id, "محتوای این گزارش از قبل از به‌روزرسانی ثبت نشده و قابل بازیابی نیست.")
            return
        if not media_file_id:
            return

        methods = {
            "photo": ("sendPhoto", "photo", "reported-photo.jpg", "image/jpeg"),
            "video": ("sendVideo", "video", "reported-video.mp4", "video/mp4"),
            "animation": ("sendAnimation", "animation", "reported-animation.mp4", "video/mp4"),
            "audio": ("sendAudio", "audio", "reported-audio.mp3", "audio/mpeg"),
            "document": ("sendDocument", "document", "reported-file.bin", "application/octet-stream"),
            "voice": ("sendVoice", "voice", "reported-voice.ogg", "audio/ogg"),
            "video_note": ("sendVideoNote", "video_note", "reported-video-note.mp4", "video/mp4"),
            "sticker": ("sendSticker", "sticker", "reported-sticker.webp", "image/webp"),
        }
        method_info = methods.get(media_type)
        bot = self.store.get_bot(int(report["bot_id"]))
        if not method_info or not bot:
            await self.send_main(chat_id, "رسانهٔ این گزارش در دسترس نیست یا ربات مبدأ حذف شده است.")
            return
        method, file_field, fallback_name, fallback_mime = method_info
        try:
            child_api = self.child_api(bot)
            file_info = await child_api.call("getFile", file_id=media_file_id)
            file_path = str((file_info or {}).get("file_path") or "")
            if not file_path:
                raise ValueError("Telegram returned no file path")
            content = await child_api.download_file(file_path)
            expected_size = int((file_info or {}).get("file_size") or 0)
            if expected_size and len(content) != expected_size:
                raise ValueError("Telegram file size does not match the downloaded content")
            file_name = str(report.get("media_file_name") or fallback_name)
            content_type = str(report.get("media_mime_type") or fallback_mime)
            if media_type == "sticker":
                suffix = "." + file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ".webp"
                sticker_types = {
                    ".webp": "image/webp",
                    ".tgs": "application/x-tgsticker",
                    ".webm": "video/webm",
                }
                if suffix in sticker_types:
                    file_name = f"reported-sticker{suffix}"
                    content_type = sticker_types[suffix]
            if not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", content_type):
                content_type = fallback_mime
            await self.api.call_multipart(
                method,
                {"chat_id": str(chat_id)},
                file_field,
                file_name,
                content,
                content_type,
            )
        except Exception as exc:
            log.exception("Could not relay media for report %s", report_id)
            detail = exc.description if isinstance(exc, TelegramAPIError) else "دریافت یا ارسال فایل ناموفق بود"
            await self.send_main(
                chat_id,
                f"رسانهٔ گزارش #{report_id} قابل نمایش نبود: {html.escape(str(detail)[:180])}. "
                "متن و دلیل گزارش همچنان در پنل گزارش‌ها موجود است.",
            )

    async def submit_report(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        owner_id: int,
        chat_id: int,
        message: dict[str, Any],
        state_data: dict[str, Any],
    ) -> None:
        reason = str(message.get("text", "")).strip()
        if not reason or len(reason) > 1000:
            await self.send_child(child_api, chat_id, "دلیل گزارش رو به‌صورت متن کوتاه (حداکثر ۱۰۰۰ نویسه) بفرست؛ برای لغو /cancel")
            return
        route = self.store.get_route(int(state_data.get("route_id", 0)), bot["bot_id"], owner_id)
        if not route:
            self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
            await self.send_child(child_api, chat_id, "پیوند پیام منقضی شده؛ گزارش فرستاده نشد.")
            return
        report_id = self.store.add_report(
            bot["bot_id"], owner_id, int(route["sender_id"]), int(route["route_id"]), reason,
            state_data.get("reported_message"),
        )
        self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
        await self.send_child(child_api, chat_id, "گزارشت به تیم صحبت فرستاده شد ✅")
        reported_message = state_data.get("reported_message") or {}
        preview = self.reported_message_preview(reported_message)
        for admin_id in self.store.get_admin_ids():
            await self.send_main(
                admin_id,
                f"<b>گزارش تازه #{report_id}</b>\n"
                f"ربات: @{html.escape(bot['username'])}\n"
                f"صاحب ربات: <code>{owner_id}</code>\n"
                f"حساب گزارش‌شده: <code>{route['sender_id']}</code>\n"
                f"پیام: {preview}\n"
                f"دلیل: {html.escape(reason[:150], quote=False)}",
                self.inline([
                    [{"text": "دیدن گزارش‌ها", "callback_data": "adminreports"}],
                    *([[{"text": "👁 نمایش پیام/رسانه", "callback_data": f"rptview:{report_id}"}]] if (reported_message.get("reported_text") or reported_message.get("reported_caption") or reported_message.get("media_file_id")) else []),
                ]),
            )

    async def submit_sender_report(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        sender_id: int,
        chat_id: int,
        message: dict[str, Any],
        state_data: dict[str, Any],
    ) -> None:
        reason = str(message.get("text", "")).strip()
        if not reason or len(reason) > 1000:
            await self.send_child(child_api, chat_id, "دلیل گزارش رو کوتاه و متنی بنویس (حداکثر ۱۰۰۰ نویسه)؛ برای لغو /cancel")
            return
        route = self.store.get_route_for_sender(int(state_data.get("route_id", 0)), bot["bot_id"], sender_id)
        if not route:
            self.store.clear_state(f"child:{bot['bot_id']}", sender_id)
            await self.send_child(child_api, chat_id, "پیوند پاسخ پیدا نشد؛ گزارش ثبت نشد.")
            return
        report_id = self.store.add_report(
            bot["bot_id"], sender_id, int(route["owner_id"]), int(route["route_id"]), reason,
            state_data.get("reported_message"),
        )
        self.store.clear_state(f"child:{bot['bot_id']}", sender_id)
        await self.send_child(child_api, chat_id, "گزارشت به تیم صحبت فرستاده شد ✅")
        reported_message = state_data.get("reported_message") or {}
        preview = self.reported_message_preview(reported_message)
        for admin_id in self.store.get_admin_ids():
            await self.send_main(
                admin_id,
                f"<b>گزارش تازه #{report_id}</b>\n"
                f"ربات: @{html.escape(bot['username'])}\n"
                f"گزارش‌دهنده: <code>{sender_id}</code>\n"
                f"حساب گزارش‌شده: <code>{route['owner_id']}</code>\n"
                f"پیام: {preview}\n"
                f"دلیل: {html.escape(reason[:150], quote=False)}",
                self.inline([
                    [{"text": "دیدن گزارش‌ها", "callback_data": "adminreports"}],
                    *([[{"text": "👁 نمایش پیام/رسانه", "callback_data": f"rptview:{report_id}"}]] if (reported_message.get("reported_text") or reported_message.get("reported_caption") or reported_message.get("media_file_id")) else []),
                ]),
            )

    async def on_managed_bot(self, event: dict[str, Any]) -> None:
        owner = event.get("user") or {}
        bot = event.get("bot") or {}
        owner_id = int(owner.get("id", 0))
        bot_id = int(bot.get("id", 0))
        if not owner_id or not bot_id:
            log.warning("Received an incomplete managed_bot update")
            return
        if not self.store.user_exists(owner_id):
            log.info("Ignoring managed bot %s from a user who has not started SoHBat", bot_id)
            return
        self.store.register_user(
            owner_id,
            str(owner.get("first_name") or self.store.get_user_first_name(owner_id)),
        )
        try:
            token = await self.api.call("getManagedBotToken", user_id=bot_id)
        except TelegramAPIError as exc:
            log.error("Cannot obtain managed bot token for %s: %s", bot_id, exc.description)
            await self.send_main(
                owner_id,
                "تلگرام هنوز دسترسی مدیریت این ربات رو نداد. مطمئن شو Bot Management Mode برای صحبت در @BotFather فعاله، بعد از لینک ساخت دوباره تلاش کن.",
            )
            return
        assert self.session is not None
        new_api = TelegramAPI(str(token), self.session)
        try:
            me = await new_api.get_me()
        except TelegramAPIError as exc:
            log.error("Managed bot token validation failed for bot %s: %s", bot_id, exc.description)
            await self.send_main(owner_id, "تلگرام نتونست ربات تازه‌ات رو آماده کنه. لطفاً به پشتیبانی پیام بده.")
            return
        old = self.store.get_bot(bot_id)
        old_token = None
        if old:
            with suppress(InvalidToken, ValueError, UnicodeDecodeError):
                old_token = self.cipher.decrypt(old["token_cipher"].encode("ascii")).decode("utf-8")
            if old["owner_id"] == owner_id and old_token == str(token):
                self.store.clear_state("main", owner_id)
                return
        is_new = old is None
        owner_has_capacity = self.store.owner_bot_count(owner_id) < self.settings.max_bots_per_user or not is_new
        global_has_capacity = self.store.total_active_bot_count() < self.settings.max_active_bots or not is_new
        within_limit = owner_has_capacity and global_has_capacity
        token_cipher = self.cipher.encrypt(str(token).encode("utf-8")).decode("ascii")
        self.store.upsert_bot(
            bot_id=bot_id,
            owner_id=owner_id,
            username=str(me.get("username") or bot.get("username") or ""),
            name=str(me.get("first_name") or bot.get("first_name") or ""),
            token_cipher=token_cipher,
        )
        if is_new:
            self.store.update_bot_field(bot_id, "active", int(within_limit and not self.store.is_banned(owner_id)))
            if within_limit and not self.store.is_banned(owner_id):
                with suppress(TelegramAPIError):
                    await new_api.call("setMyDescription", description=CHILD_DESCRIPTION)
                    await new_api.call(
                        "setMyShortDescription",
                        short_description=CHILD_SHORT_DESCRIPTION,
                    )
                    await new_api.call(
                        "setMyCommands",
                        commands=[
                            {"command": "start", "description": "شروع و دیدن لینک شخصی"},
                            {"command": "privacy", "description": "حریم خصوصی"},
                        ],
                    )
        current = self.store.get_bot(bot_id)
        if not current:
            return
        if self.store.is_banned(owner_id):
            self.store.update_bot_field(bot_id, "active", 0)
            await self.send_main(owner_id, "حساب شما برای استفاده از سازنده مسدود است؛ این ربات در صحبت فعال نشد.")
            return
        if not within_limit:
            self.store.update_bot_field(bot_id, "active", 0)
            if not owner_has_capacity:
                limit_note = f"به سقف {self.settings.max_bots_per_user} ربات برای هر حساب رسیدی."
            else:
                limit_note = "ظرفیت فعال‌سازی ربات‌ها فعلاً پره. بعداً دوباره از پنل فعالش کن."
            await self.send_main(
                owner_id,
                f"ربات @{html.escape(current['username'])} ساخته شد، اما فعلاً متوقفه چون {limit_note}",
            )
            return
        if current["active"]:
            if old_token and old_token != str(token):
                await self._restart_child_task(bot_id, token_cipher)
            else:
                self._start_child_task(bot_id, token_cipher)
        child_link = f"https://t.me/{current['username']}"
        text = (
            ("رباتت ساخته شد و آمادهٔ تنظیمه 🎉" if is_new else "دسترسی رباتت به‌روز شد ✅")
            + f"\n\nنام: <b>{html.escape(current['name'])}</b>\nنام کاربری: @{html.escape(current['username'])}\n\n"
            + "حالا ربات جدیدت رو باز کن و Start بزن. از بخش «ربات‌های من» در صحبت می‌تونی اسم، بیو، امضا و قفل کانال‌ها رو تغییر بدی.\n\n"
            + "برای ساخت ربات ناشناس خودت: @" + html.escape(self.main_me["username"])
        )
        await self.send_main(owner_id, text, self.inline([[{"text": "بازکردن ربات جدید", "url": child_link}], [{"text": "مدیریت ربات", "url": f"https://t.me/{self.main_me['username']}?start=manage_{bot_id}"}]]))

    async def _child_membership(
        self, bot: dict[str, Any], child_api: TelegramAPI, user_id: int
    ) -> tuple[
        list[dict[str, str]],
        list[dict[str, str]],
        list[dict[str, str]],
        list[dict[str, str]],
    ]:
        root_missing, root_unknown = await self.membership(self.api, user_id, self.root_locks)
        if user_id == bot["owner_id"]:
            return root_missing, root_unknown, [], []
        custom_missing, custom_unknown = await self.membership(child_api, user_id, bot["locks"])
        return root_missing, root_unknown, custom_missing, custom_unknown

    async def _gate_child_user(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        user_id: int,
        chat_id: int,
        pending_start: str = "",
    ) -> bool:
        root_missing, root_unknown, custom_missing, custom_unknown = await self._child_membership(
            bot, child_api, user_id
        )
        if root_unknown:
            await self.send_child(
                child_api,
                chat_id,
                "فعلاً تلگرام به سرویس اجازهٔ بررسی عضویت کانال‌های اصلی رو نمی‌ده. خطا خودکار برای بررسی ثبت شده؛ لازم نیست تنظیمات ربات اختصاصی‌ات رو تغییر بدی. کمی بعد دوباره امتحان کن.",
            )
            return False
        if custom_unknown:
            await self.send_child(
                child_api,
                chat_id,
                "فعلاً بررسی یکی از قفل‌های شخصی این ربات ممکن نیست. صاحب همین ربات باید آیدی کانال و دسترسی ادمین رباتش رو در کانال شخصی بررسی کنه.",
            )
            return False
        missing = root_missing + custom_missing
        if missing:
            self.store.set_state(f"child:{bot['bot_id']}", user_id, "pending_gate", {"payload": pending_start})
            await self.send_child(
                child_api,
                chat_id,
                "برای استفاده از این ربات، عضو کانال‌های زیر شو و بعد «بررسی عضویت» رو بزن:",
                self.gate_markup(missing, f"g:{bot['bot_id']}"),
            )
            return False
        return True

    async def on_child_message(self, bot_id: int, child_api: TelegramAPI, message: dict[str, Any]) -> None:
        bot = self.store.get_bot(bot_id)
        if not bot:
            return
        user = message.get("from", {})
        chat = message.get("chat", {})
        if not user or chat.get("type") != "private":
            return
        user_id = int(user["id"])
        chat_id = int(chat["id"])
        text = str(message.get("text", "")).strip()
        command = text.split(maxsplit=1)[0].split("@")[0].lower() if text else ""
        is_owner = user_id == bot["owner_id"]
        if command == "/privacy":
            await self.send_child(child_api, chat_id, PRIVACY_TEXT, self.inline([[{"text": f"ساخت ربات خودت · @{self.main_me['username']}", "url": f"https://t.me/{self.main_me['username']}"}]]))
            return
        if self.store.is_banned(user_id):
            await self.send_child(child_api, chat_id, "این حساب فعلاً امکان استفاده از ربات رو نداره.")
            return
        payload = text.split(maxsplit=1)[1].strip() if command == "/start" and len(text.split(maxsplit=1)) > 1 else ""
        if not await self._gate_child_user(bot, child_api, user_id, chat_id, payload if command == "/start" else ""):
            return
        if not bot["active"] and not is_owner:
            await self.send_child(child_api, chat_id, "صاحب این ربات موقتاً دریافت پیام رو متوقف کرده.")
            return
        scope = f"child:{bot_id}"
        state_data = self.store.get_state(scope, user_id)
        if command == "/start":
            self.store.clear_state(scope, user_id)
            await self.show_child_landing(bot, child_api, user_id, chat_id, payload)
            return
        if command == "/cancel":
            self.store.clear_state(scope, user_id)
            await self.send_child(child_api, chat_id, "لغو شد. برای شروع دوباره لینک رو باز کن.")
            return
        if is_owner and state_data and state_data[0] == "reply":
            await self.deliver_owner_reply(bot, child_api, user_id, chat_id, message, state_data[1])
            return
        if is_owner and state_data and state_data[0] == "edit_owner_reply":
            await self.edit_owner_reply_message(bot, child_api, user_id, chat_id, message, state_data[1])
            return
        if is_owner and state_data and state_data[0] == "report_reason":
            await self.submit_report(bot, child_api, user_id, chat_id, message, state_data[1])
            return
        if not is_owner and state_data and state_data[0] == "report_owner_reason":
            await self.submit_sender_report(bot, child_api, user_id, chat_id, message, state_data[1])
            return
        if not is_owner and state_data and state_data[0] == "compose":
            await self.deliver_anonymous_message(bot, child_api, user_id, chat_id, message, state_data[1])
            return
        if not is_owner and state_data and state_data[0] == "edit_sent":
            await self.edit_sent_message(bot, child_api, user_id, chat_id, message, state_data[1])
            return
        if is_owner:
            await self.send_child(
                child_api,
                chat_id,
                "برای دیدن لینک و تنظیمات ربات /start رو بزن؛ برای پاسخ هم دکمهٔ «پاسخ» زیر پیام‌های دریافتی رو انتخاب کن.",
            )
            return
        await self.send_child(
            child_api,
            chat_id,
            "برای فرستادن پیام، دکمهٔ «ارسال پیام ناشناس» رو بزن تا پیامت رو بنویسی.",
        )

    async def show_child_landing(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        user_id: int,
        chat_id: int,
        payload: str,
    ) -> None:
        expected = f"to_{bot['owner_id']}"
        if user_id == bot["owner_id"]:
            if payload == expected:
                await self.send_child(
                    child_api,
                    chat_id,
                    "داری به خودت پیام می‌دی؟ 😁\nاشکالی نداره، فقط امیدوارم از تنهایی نباشه :)",
                    self.inline([
                        [{"text": "⚙️ مدیریت ربات", "url": f"https://t.me/{self.main_me['username']}?start=manage_{bot['bot_id']}"}],
                        [{"text": "حریم خصوصی", "callback_data": "privacy"}],
                    ]),
                )
                return
            await self.show_child_owner_dashboard(bot, child_api, chat_id)
            return
        recipient_name = self.store.get_user_first_name(bot["owner_id"]) or bot["name"] or bot["username"]
        title = html.escape(recipient_name)
        await self.send_child(
            child_api,
            chat_id,
            f"در حال ارسال پیام ناشناس به «<b>{title}</b>» هستی :)\n\n"
            "می‌تونی هر حرف، نظر یا انتقادی که توی دلت هست رو راحت بگی؛ "
            "پیامت کاملاً ناشناس به دستش می‌رسه و اسم و حسابت براش نمایش داده نمی‌شه.",
            self.inline([
                [{"text": "✉️ ارسال پیام ناشناس", "callback_data": f"c:{bot['owner_id']}"}],
                self.bio_button(bot["bot_id"]),
                [{"text": "حریم خصوصی", "callback_data": "privacy"}],
                [{"text": f"ساخت ربات خودت · @{self.main_me['username']}", "url": f"https://t.me/{self.main_me['username']}"}],
            ]),
        )

    async def show_child_owner_dashboard(self, bot: dict[str, Any], child_api: TelegramAPI, chat_id: int) -> None:
        link = f"https://t.me/{bot['username']}?start=to_{bot['owner_id']}"
        share_url = "https://t.me/share/url?url=" + quote(link, safe="") + "&text=" + quote("اینجا می‌تونی ناشناس برام پیام بذاری:", safe="")
        status = "آمادهٔ دریافت پیام ✅" if bot["active"] else "فعلاً متوقفه ⏸"
        await self.send_child(
            child_api,
            chat_id,
            f"<b>ربات اختصاصی تو آماده‌ست 🎉</b>\n\n{status}\n\n"
            f"این لینک رو برای دیگران بفرست تا پیام ناشناس دریافت کنی:\n<code>{html.escape(link)}</code>\n\n"
            f"ساخت ربات ناشناس خودت: @{html.escape(self.main_me['username'])}",
            self.inline([
                [{"text": "🔗 اشتراک‌گذاری لینک", "url": share_url}],
                [{"text": "⚙️ تنظیمات ربات", "url": f"https://t.me/{self.main_me['username']}?start=manage_{bot['bot_id']}"}],
                [{"text": "حریم خصوصی", "callback_data": "privacy"}],
            ]),
        )

    async def on_child_callback(self, bot_id: int, child_api: TelegramAPI, query: dict[str, Any]) -> None:
        callback_id = str(query["id"])
        user_id = int(query.get("from", {}).get("id", 0))
        message = query.get("message") or {}
        chat_id = int((message.get("chat") or {}).get("id", user_id))
        message_id = int(message.get("message_id", 0))
        data = str(query.get("data", ""))
        bot = self.store.get_bot(bot_id)
        if not bot:
            await self.answer_callback(child_api, callback_id, "این ربات دیگر فعال نیست.", True)
            return
        if self.store.is_banned(user_id) and not self.store.is_admin(user_id):
            await self.answer_callback(child_api, callback_id, "این حساب فعلاً امکان استفاده از ربات رو نداره.", True)
            return
        if data.startswith("bio:"):
            if data != f"bio:{bot_id}":
                await self.answer_callback(child_api, callback_id, "این دکمه برای ربات دیگری است.", True)
                return
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این بخش برای مخاطب‌های رباته.", True)
                return
            title = html.escape(bot["name"] or bot["username"] or "این ربات")
            bio = html.escape(bot["bio"] or "هنوز بیویی برای این ربات نوشته نشده.")
            await self.answer_callback(child_api, callback_id)
            await self.send_child(
                child_api,
                chat_id,
                f"<b>📝 بیوی {title}</b>\n\n{bio}",
                self.inline([[{"text": "↩️ برگشت", "callback_data": f"biohome:{bot_id}"}]]),
            )
            return
        if data.startswith("biohome:"):
            if data != f"biohome:{bot_id}":
                await self.answer_callback(child_api, callback_id, "این دکمه برای ربات دیگری است.", True)
                return
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "بیو فقط برای مخاطب‌های ربات نمایش داده می‌شه.", True)
                return
            await self.answer_callback(child_api, callback_id)
            if await self._gate_child_user(bot, child_api, user_id, chat_id, f"to_{bot['owner_id']}"):
                await self.show_child_landing(bot, child_api, user_id, chat_id, f"to_{bot['owner_id']}")
            return
        if data == "privacy":
            await self.answer_callback(child_api, callback_id)
            await self.send_child(child_api, chat_id, PRIVACY_TEXT, self.inline([[{"text": f"ساخت ربات خودت · @{self.main_me['username']}", "url": f"https://t.me/{self.main_me['username']}"}]]))
            return
        if data.startswith("g:"):
            if data != f"g:{bot_id}":
                await self.answer_callback(child_api, callback_id, "این دکمه برای ربات دیگری است.", True)
                return
            state = self.store.get_state(f"child:{bot_id}", user_id)
            pending = state[1].get("payload", "") if state and state[0] == "pending_gate" else ""
            root_missing, root_unknown, custom_missing, custom_unknown = await self._child_membership(
                bot, child_api, user_id
            )
            if root_unknown:
                await self.answer_callback(child_api, callback_id, "بررسی قفل‌های اصلی صحبت ممکن نشد.", True)
                await self.send_child(
                    child_api,
                    chat_id,
                    "تلگرام فعلاً اجازهٔ بررسی عضویت کانال‌های اصلی رو نمی‌ده. خطا خودکار برای بررسی ثبت شده؛ لازم نیست تنظیمات ربات اختصاصی‌ات رو تغییر بدی. کمی بعد دوباره امتحان کن.",
                )
                return
            if custom_unknown:
                await self.answer_callback(child_api, callback_id, "بررسی قفل شخصی ممکن نشد.", True)
                await self.send_child(
                    child_api,
                    chat_id,
                    "صاحب ربات باید آیدی کانال شخصی و دسترسی ادمین رباتش رو در اون کانال بررسی کنه.",
                )
                return
            missing = root_missing + custom_missing
            if missing:
                await self.answer_callback(child_api, callback_id, "هنوز در همهٔ کانال‌ها عضو نیستی.", True)
                await self.send_child(child_api, chat_id, "هنوز عضویت کامل نشده:", self.gate_markup(missing, f"g:{bot_id}"))
                return
            self.store.clear_state(f"child:{bot_id}", user_id)
            await self.answer_callback(child_api, callback_id, "عضویت تأیید شد ✅")
            await self.show_child_landing(bot, child_api, user_id, chat_id, pending)
            return
        if data.startswith("c:"):
            if data != f"c:{bot['owner_id']}":
                await self.answer_callback(child_api, callback_id, "این دکمه نامعتبر است.", True)
                return
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این دکمه برای فرستنده‌هاست.", True)
                return
            if not await self._gate_child_user(bot, child_api, user_id, chat_id, f"to_{bot['owner_id']}"):
                await self.answer_callback(child_api, callback_id, "اول عضویت کانال‌های لازم رو کامل کن.", True)
                return
            if not bot["active"]:
                await self.answer_callback(child_api, callback_id, "صاحب ربات دریافت پیام را متوقف کرده.", True)
                return
            if self.store.sender_is_blocked(bot_id, bot["owner_id"], user_id):
                await self.answer_callback(child_api, callback_id, "صاحب ربات دریافت پیام از این حساب را بسته.", True)
                return
            if self.store.owner_is_blocked_by_sender(bot_id, bot["owner_id"], user_id):
                await self.answer_callback(child_api, callback_id, "این ربات را مسدود کرده‌ای؛ برای ادامه، اول مسدودی را از یکی از پیام‌هایش بردار.", True)
                return
            self.store.set_state(f"child:{bot_id}", user_id, "compose", {"owner_id": bot["owner_id"]})
            await self.answer_callback(child_api, callback_id)
            await self.send_child(child_api, chat_id, "پیامت رو بفرست؛ می‌تونی متن، عکس، ویدئو، صدا یا فایل بفرستی. فقط یک پیام در هر بار ارسال می‌شه. برای لغو /cancel")
            return
        if data.startswith("seen:"):
            try:
                parts = data.split(":", 3)
                audience = parts[1]
                route_id = int(parts[2])
                owner_reply_message_id = int(parts[3]) if len(parts) > 3 else None
            except (IndexError, ValueError):
                await self.answer_callback(child_api, callback_id, "این رسید معتبر نیست.", True)
                return
            if audience == "owner" and user_id == bot["owner_id"]:
                route = self.store.get_route(route_id, bot_id, bot["owner_id"])
            elif audience == "sender" and user_id != bot["owner_id"]:
                route = self.store.get_route_for_sender(route_id, bot_id, user_id)
            else:
                await self.answer_callback(child_api, callback_id, "این دکمه برای گیرندهٔ پیام است.", True)
                return
            if not route:
                await self.answer_callback(child_api, callback_id, "این رسید به پیام معتبری وصل نیست.", True)
                return
            if audience == "owner":
                expected_message_id = route.get("owner_message_id")
            else:
                source_id = owner_reply_message_id or route.get("owner_reply_message_id")
                reply = self.store.get_route_reply(route_id, int(source_id)) if source_id else None
                expected_message_id = (
                    reply.get("sender_message_id")
                    if reply
                    else route.get("reply_message_id") if owner_reply_message_id is None else None
                )
            if int(expected_message_id or 0) != message_id:
                await self.answer_callback(child_api, callback_id, "این دکمه به پیام تازه‌ای وصل نیست.", True)
                return
            sent = await self._send_automatic_seen_receipt(
                child_api, route, audience, owner_reply_message_id
            )
            await self.answer_callback(
                child_api,
                callback_id,
                "رسید مشاهده فرستاده شد." if sent else "این رسید قبلاً فرستاده شده یا پیام مربوط به نسخهٔ قدیمی است.",
            )
            return
        if data.startswith("sr:"):
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این دکمه برای مخاطب رباته.", True)
                return
            try:
                parts = data.split(":", 2)
                route_id = int(parts[1])
                owner_reply_message_id = int(parts[2]) if len(parts) > 2 else None
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route_for_sender(route_id, bot_id, user_id)
            if not route:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد یا پیوندش منقضی شده.", True)
                return
            await self._send_automatic_seen_receipt(
                child_api, route, "sender", owner_reply_message_id
            )
            if self.store.sender_is_blocked(bot_id, bot["owner_id"], user_id):
                await self.answer_callback(child_api, callback_id, "صاحب ربات دریافت پیام از این حساب را بسته.", True)
                return
            if self.store.owner_is_blocked_by_sender(bot_id, bot["owner_id"], user_id):
                await self.answer_callback(child_api, callback_id, "این ربات را مسدود کرده‌ای؛ اول مسدودی را بردار.", True)
                return
            if not bot["active"]:
                await self.answer_callback(child_api, callback_id, "صاحب ربات فعلاً دریافت پیام را متوقف کرده.", True)
                return
            self.store.set_state(f"child:{bot_id}", user_id, "compose", {"owner_id": bot["owner_id"], "reply_to_route_id": route_id})
            await self.answer_callback(child_api, callback_id)
            await self.send_child(child_api, chat_id, "پاسخت رو بنویس؛ همچنان ناشناس به صاحب ربات می‌رسه. برای لغو /cancel")
            return
        if data.startswith("sblock:") or data.startswith("sunblock:"):
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این دکمه برای مخاطب رباته.", True)
                return
            try:
                parts = data.split(":", 2)
                route_id = int(parts[1])
                owner_reply_message_id = int(parts[2]) if data.startswith("sblock:") and len(parts) > 2 else None
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route_for_sender(route_id, bot_id, user_id)
            if not route:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد یا پیوندش منقضی شده.", True)
                return
            if data.startswith("sunblock:"):
                removed = self.store.unblock_owner_for_sender(bot_id, bot["owner_id"], user_id)
                await self.answer_callback(child_api, callback_id, "مسدودی برداشته شد." if removed else "این ربات مسدود نبود.")
                await self.send_child(
                    child_api,
                    chat_id,
                    "اگر خواستی دوباره پیام بفرستی، از دکمهٔ زیر استفاده کن.",
                    self.inline([[{"text": "✉️ ارسال پیام ناشناس", "callback_data": f"c:{bot['owner_id']}"}]]),
                )
            else:
                await self._send_automatic_seen_receipt(
                    child_api, route, "sender", owner_reply_message_id
                )
                self.store.block_owner_for_sender(bot_id, bot["owner_id"], user_id)
                self.store.clear_state(f"child:{bot_id}", user_id)
                await self.answer_callback(child_api, callback_id, "این ربات برایت مسدود شد.")
                await self.send_child(
                    child_api,
                    chat_id,
                    "دیگه پاسخ تازه‌ای از این ربات دریافت نمی‌کنی. هر وقت خواستی می‌تونی مسدودی رو برداری.",
                    self.inline([[{"text": "🔓 برداشتن مسدودی", "callback_data": f"sunblock:{route_id}"}]]),
                )
            return
        if data.startswith("sreport:"):
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "گزارش برای صاحب ربات در دسترس نیست.", True)
                return
            try:
                parts = data.split(":", 2)
                route_id = int(parts[1])
                owner_reply_message_id = int(parts[2]) if len(parts) > 2 else None
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route_for_sender(route_id, bot_id, user_id)
            if not route:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد یا پیوندش منقضی شده.", True)
                return
            await self._send_automatic_seen_receipt(
                child_api, route, "sender", owner_reply_message_id
            )
            self.store.set_state(
                f"child:{bot_id}",
                user_id,
                "report_owner_reason",
                {"route_id": route_id, "reported_message": self.reported_message_snapshot(message)},
            )
            await self.answer_callback(child_api, callback_id)
            await self.send_child(child_api, chat_id, "دلیل گزارش پاسخ صاحب ربات رو کوتاه بنویس؛ تیم صحبت بررسی می‌کنه. برای لغو /cancel")
            return
        if data.startswith("again:") or data.startswith("ed:"):
            if user_id == bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این دکمه برای فرستنده است.", True)
                return
            try:
                route_id = int(data.split(":", 1)[1])
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route_for_sender(route_id, bot_id, user_id)
            if not route:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد یا پیوندش منقضی شده.", True)
                return
            if self.store.sender_is_blocked(bot_id, bot["owner_id"], user_id):
                await self.answer_callback(child_api, callback_id, "صاحب ربات دریافت پیام از این حساب را بسته.", True)
                return
            if self.store.owner_is_blocked_by_sender(bot_id, bot["owner_id"], user_id):
                await self.answer_callback(child_api, callback_id, "این ربات را مسدود کرده‌ای؛ اول مسدودی را بردار.", True)
                return
            self.store.clear_state(f"child:{bot_id}", user_id)
            if data.startswith("ed:"):
                if not route.get("editable") or not route.get("owner_message_id"):
                    await self.answer_callback(child_api, callback_id, "فقط پیام متنی را می‌شه ویرایش کرد.", True)
                    return
                self.store.set_state(f"child:{bot_id}", user_id, "edit_sent", {"route_id": route_id})
                await self.answer_callback(child_api, callback_id)
                await self.send_child(child_api, chat_id, "متن تازه رو بفرست تا پیام قبلی به‌روز بشه. برای لغو /cancel")
            else:
                self.store.set_state(f"child:{bot_id}", user_id, "compose", {"owner_id": bot["owner_id"]})
                await self.answer_callback(child_api, callback_id)
                await self.send_child(child_api, chat_id, "پیام دیگه‌ای بفرست؛ متن، عکس، ویدئو، صدا یا فایل. برای لغو /cancel")
            return
        if data.startswith("edr:"):
            if user_id != bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این دکمه برای صاحب رباته.", True)
                return
            try:
                _, route_text, owner_reply_text = data.split(":", 2)
                route_id = int(route_text)
                owner_reply_message_id = int(owner_reply_text)
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route(route_id, bot_id, bot["owner_id"])
            reply = self.store.get_route_reply(route_id, owner_reply_message_id)
            if not route or not reply or reply.get("editable_kind") not in {"text", "caption"}:
                await self.answer_callback(child_api, callback_id, "این پیام دیگه قابل ویرایش نیست.", True)
                return
            self.store.set_state(
                f"child:{bot_id}",
                user_id,
                "edit_owner_reply",
                {
                    "route_id": route_id,
                    "owner_reply_message_id": owner_reply_message_id,
                    "editable_kind": reply["editable_kind"],
                },
            )
            await self.answer_callback(child_api, callback_id)
            await self.send_child(child_api, chat_id, "متن تازهٔ پاسخت رو بفرست تا پیام قبلی به‌روز بشه. برای لغو /cancel")
            return
        if data.startswith("r:") or data.startswith("b:"):
            if user_id != bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "این دکمه برای صاحب رباته.", True)
                return
            try:
                route_id = int(data.split(":", 1)[1])
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route(route_id, bot_id, bot["owner_id"])
            if not route:
                await self.answer_callback(child_api, callback_id, "این پیوند پاسخ منقضی شده.", True)
                return
            await self._send_automatic_seen_receipt(child_api, route, "owner")
            if not await self._gate_child_user(bot, child_api, user_id, chat_id):
                await self.answer_callback(child_api, callback_id, "عضویت در کانال‌های لازم را بررسی کن.", True)
                return
            if data.startswith("r:"):
                if self.store.owner_is_blocked_by_sender(bot_id, bot["owner_id"], int(route["sender_id"])):
                    await self.answer_callback(child_api, callback_id, "این مخاطب پاسخ‌های ربات را مسدود کرده.", True)
                    return
                self.store.set_state(f"child:{bot_id}", user_id, "reply", {"route_id": route_id})
                await self.answer_callback(child_api, callback_id)
                await self.send_child(child_api, chat_id, "پاسخت رو بفرست؛ فقط برای همین فرستنده فرستاده می‌شه. برای لغو /cancel")
            else:
                self.store.block_sender(bot_id, bot["owner_id"], route["sender_id"])
                self.store.clear_state(f"child:{bot_id}", user_id)
                await self.answer_callback(child_api, callback_id, "این فرستنده مسدود شد.")
                await self.send_child(child_api, chat_id, "دیگه از این حساب برای این ربات پیامی دریافت نمی‌کنی.")
            return
        if data.startswith("report:"):
            if user_id != bot["owner_id"]:
                await self.answer_callback(child_api, callback_id, "گزارش فقط برای صاحب رباته.", True)
                return
            try:
                route_id = int(data.split(":", 1)[1])
            except ValueError:
                await self.answer_callback(child_api, callback_id, "پیام پیدا نشد.", True)
                return
            route = self.store.get_route(route_id, bot_id, bot["owner_id"])
            if not route:
                await self.answer_callback(child_api, callback_id, "این پیوند منقضی شده.", True)
                return
            await self._send_automatic_seen_receipt(child_api, route, "owner")
            self.store.set_state(
                f"child:{bot_id}",
                user_id,
                "report_reason",
                {"route_id": route_id, "reported_message": self.reported_message_snapshot(message)},
            )
            await self.answer_callback(child_api, callback_id)
            await self.send_child(child_api, chat_id, "دلیل گزارش رو کوتاه بنویس؛ تیم صحبت بررسیش می‌کنه. برای لغو /cancel")
            return
        await self.answer_callback(child_api, callback_id, "این دکمه معتبر نیست.", True)

    async def deliver_anonymous_message(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        sender_id: int,
        chat_id: int,
        message: dict[str, Any],
        state_data: dict[str, Any],
    ) -> None:
        bot_id = bot["bot_id"]
        owner_id = int(state_data.get("owner_id", bot["owner_id"]))
        if not bot["active"] and sender_id != bot["owner_id"]:
            self.store.clear_state(f"child:{bot_id}", sender_id)
            await self.send_child(child_api, chat_id, "صاحب ربات دریافت پیام رو موقتاً متوقف کرده.")
            return
        if (
            owner_id != bot["owner_id"]
            or self.store.sender_is_blocked(bot_id, owner_id, sender_id)
            or self.store.owner_is_blocked_by_sender(bot_id, owner_id, sender_id)
        ):
            self.store.clear_state(f"child:{bot_id}", sender_id)
            await self.send_child(child_api, chat_id, "این صندوق پیام در دسترس نیست.")
            return
        allowed, wait = self.store.check_rate_limit(bot_id, sender_id)
        if not allowed:
            if wait:
                await self.send_child(child_api, chat_id, f"برای جلوگیری از مزاحمت، {wait} ثانیه صبر کن و دوباره امتحان کن.")
            else:
                await self.send_child(child_api, chat_id, "سقف ۲۵ پیام در روز برای این ربات پر شده. فردا دوباره امتحان کن.")
            return
        route_id = self.store.add_route(bot_id, sender_id, owner_id)
        self.store.set_route_sender_message(route_id, int(message["message_id"]))
        editable_kind = (
            "text"
            if "text" in message
            else "caption"
            if "caption" in message and any(kind in message for kind in CAPTIONABLE_MESSAGE_TYPES)
            else ""
        )
        editable = bool(editable_kind)
        self.store.mark_route_editable(route_id, editable, editable_kind)
        keyboard = self.owner_inbox_markup(route_id)
        try:
            copied = await child_api.call(
                "copyMessage",
                chat_id=owner_id,
                from_chat_id=sender_id,
                message_id=message["message_id"],
                reply_markup=keyboard,
            )
        except TelegramAPIError as exc:
            log.info("Could not copy anonymous message for bot %s: %s", bot_id, exc.description)
            self.store.clear_state(f"child:{bot_id}", sender_id)
            await self.send_child(child_api, chat_id, "پیامت نرسید. شاید صاحب ربات هنوز رباتش رو Start نکرده یا این نوع پیام پشتیبانی نمی‌شه؛ کمی بعد دوباره تلاش کن.")
            return
        self.store.set_route_message(route_id, int(copied["message_id"]))
        self.store.increment_sent_count(bot_id)
        self.store.clear_state(f"child:{bot_id}", sender_id)
        success_buttons = [{"text": "💌 ارسال یک پیام دیگر", "callback_data": f"again:{route_id}"}]
        if editable:
            success_buttons.append({"text": "✏️ ویرایش پیام قبلی", "callback_data": f"ed:{route_id}"})
        await self.send_child(
            child_api,
            chat_id,
            "پاسخت ناشناس ارسال شد! 💌",
            self.inline([success_buttons]),
        )

    async def deliver_owner_reply(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        owner_id: int,
        chat_id: int,
        message: dict[str, Any],
        state_data: dict[str, Any],
    ) -> None:
        route = self.store.get_route(int(state_data.get("route_id", 0)), bot["bot_id"], owner_id)
        if not route:
            self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
            await self.send_child(child_api, chat_id, "پیوند پاسخ منقضی شده؛ برای پاسخ، از پیام تازه‌ای در صندوق استفاده کن.")
            return
        recipient_id = int(route["sender_id"])
        if self.store.owner_is_blocked_by_sender(bot["bot_id"], owner_id, recipient_id):
            self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
            await self.send_child(child_api, chat_id, "این مخاطب پاسخ‌های این ربات رو مسدود کرده؛ پاسخت ارسال نشد.")
            return
        owner_reply_message_id = int(message["message_id"])
        reply_edit_kind = (
            "text"
            if "text" in message
            else "caption"
            if "caption" in message and any(kind in message for kind in CAPTIONABLE_MESSAGE_TYPES)
            else ""
        )
        reply_markup = self.sender_reply_markup(
            bot["bot_id"], int(route["route_id"]), owner_reply_message_id
        )
        sent_message: dict[str, Any] | None = None
        try:
            if "text" in message:
                original_text = str(message.get("text", ""))
                signed = self.add_signature(
                    original_text,
                    message.get("entities"),
                    str(bot.get("signature") or ""),
                    4096,
                )
                if bot.get("signature") and signed:
                    sent_message = await child_api.call(
                        "sendMessage",
                        chat_id=recipient_id,
                        text=signed[0],
                        entities=signed[1],
                        reply_markup=reply_markup,
                        disable_web_page_preview=True,
                    )
                else:
                    sent_message = await child_api.call(
                        "copyMessage",
                        chat_id=recipient_id,
                        from_chat_id=owner_id,
                        message_id=message["message_id"],
                        reply_markup=reply_markup,
                    )
            else:
                message_types = [kind for kind in CAPTIONABLE_MESSAGE_TYPES if kind in message]
                caption = str(message.get("caption") or "")
                caption_entities = message.get("caption_entities")
                signed_caption = (
                    self.add_signature(caption, caption_entities, str(bot.get("signature") or ""), 1024)
                    if bot.get("signature") and message_types
                    else None
                )
                copy_params: dict[str, Any] = {
                    "chat_id": recipient_id,
                    "from_chat_id": owner_id,
                    "message_id": message["message_id"],
                    "reply_markup": reply_markup,
                }
                if signed_caption:
                    copy_params["caption"] = signed_caption[0]
                    copy_params["caption_entities"] = signed_caption[1]
                sent_message = await child_api.call("copyMessage", **copy_params)
        except TelegramAPIError as exc:
            log.info("Could not deliver reply for bot %s: %s", bot["bot_id"], exc.description)
            await self.send_child(child_api, chat_id, "پاسخ ارسال نشد؛ ممکنه فرستنده ربات رو مسدود کرده باشه.")
            return
        if sent_message and sent_message.get("message_id"):
            self.store.set_route_reply_message(
                int(route["route_id"]),
                int(sent_message["message_id"]),
                owner_reply_message_id,
                reply_edit_kind,
            )
        self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
        success_buttons = [{"text": "💌 ارسال یک پیام دیگر", "callback_data": f"r:{route['route_id']}"}]
        if reply_edit_kind and sent_message and sent_message.get("message_id"):
            success_buttons.append({
                "text": "✏️ ویرایش پیام قبلی",
                "callback_data": f"edr:{route['route_id']}:{owner_reply_message_id}",
            })
        await self.send_child(
            child_api,
            chat_id,
            "پاسخت ناشناس ارسال شد! 💌",
            self.inline([success_buttons]),
        )

    async def edit_owner_reply_message(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        owner_id: int,
        chat_id: int,
        message: dict[str, Any],
        state_data: dict[str, Any],
    ) -> None:
        route_id = int(state_data.get("route_id", 0))
        owner_reply_message_id = int(state_data.get("owner_reply_message_id", 0))
        route = self.store.get_route(route_id, bot["bot_id"], owner_id)
        reply = self.store.get_route_reply(route_id, owner_reply_message_id)
        if not route or not reply:
            self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
            await self.send_child(child_api, chat_id, "این پیام دیگه قابل ویرایش نیست.")
            return
        edit_kind = str(state_data.get("editable_kind") or reply.get("editable_kind") or "")
        if edit_kind not in {"text", "caption"}:
            self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
            await self.send_child(child_api, chat_id, "این نوع پیام قابل ویرایش نیست.")
            return
        new_text = str(message.get("text", "")).strip()
        limit = 3800 if edit_kind == "text" else 1000
        if not new_text or self.utf16_length(new_text) > limit:
            await self.send_child(child_api, chat_id, f"متن باید بین ۱ تا {limit} نویسه باشه؛ دوباره بفرست یا /cancel بزن.")
            return
        signed = self.add_signature(
            new_text,
            message.get("entities"),
            str(bot.get("signature") or ""),
            4096 if edit_kind == "text" else 1024,
        )
        if not signed:
            await self.send_child(child_api, chat_id, "متن برای ویرایش خیلی طولانیه؛ کوتاه‌ترش کن.")
            return
        try:
            edit_params: dict[str, Any] = {
                "chat_id": int(route["sender_id"]),
                "message_id": int(reply["sender_message_id"]),
                "reply_markup": self.sender_reply_markup(
                    int(bot["bot_id"]), route_id, owner_reply_message_id
                ),
            }
            if edit_kind == "text":
                edit_params.update(
                    text=signed[0],
                    entities=signed[1],
                    disable_web_page_preview=True,
                )
                await child_api.call("editMessageText", **edit_params)
            else:
                edit_params.update(caption=signed[0], caption_entities=signed[1])
                await child_api.call("editMessageCaption", **edit_params)
        except TelegramAPIError as exc:
            log.info("Could not edit delivered owner reply for route %s: %s", route_id, exc.description)
            await self.send_child(child_api, chat_id, "ویرایش انجام نشد؛ شاید پیام حذف شده یا از مهلت ویرایش تلگرام گذشته باشه.")
            return
        self.store.reset_route_reply_seen(route_id, owner_reply_message_id)
        self.store.clear_state(f"child:{bot['bot_id']}", owner_id)
        await self.send_child(child_api, chat_id, "پیام قبلی ویرایش شد ✅")

    async def edit_sent_message(
        self,
        bot: dict[str, Any],
        child_api: TelegramAPI,
        sender_id: int,
        chat_id: int,
        message: dict[str, Any],
        state_data: dict[str, Any],
    ) -> None:
        route = self.store.get_route_for_sender(int(state_data.get("route_id", 0)), bot["bot_id"], sender_id)
        editable_kind = (
            str(route.get("editable_kind") or "")
            if route
            else ""
        )
        if route and not editable_kind and route.get("editable"):
            editable_kind = "text"
        new_text = str(message.get("text", "")).strip()
        if not route or editable_kind not in {"text", "caption"} or not route.get("owner_message_id"):
            self.store.clear_state(f"child:{bot['bot_id']}", sender_id)
            await self.send_child(child_api, chat_id, "این پیام دیگه قابل ویرایش نیست.")
            return
        if self.store.sender_is_blocked(bot["bot_id"], bot["owner_id"], sender_id):
            self.store.clear_state(f"child:{bot['bot_id']}", sender_id)
            await self.send_child(child_api, chat_id, "صاحب ربات دریافت پیام از این حساب رو بسته.")
            return
        if self.store.owner_is_blocked_by_sender(bot["bot_id"], bot["owner_id"], sender_id):
            self.store.clear_state(f"child:{bot['bot_id']}", sender_id)
            await self.send_child(child_api, chat_id, "این ربات رو مسدود کرده‌ای؛ اول مسدودی رو بردار.")
            return
        limit = 3800 if editable_kind == "text" else 1000
        if not new_text or self.utf16_length(new_text) > limit:
            await self.send_child(child_api, chat_id, f"متن باید بین ۱ تا {limit} نویسه باشه؛ دوباره بفرست یا /cancel بزن.")
            return
        markup = self.owner_inbox_markup(int(route["route_id"]))
        try:
            edit_params: dict[str, Any] = {
                "chat_id": bot["owner_id"],
                "message_id": route["owner_message_id"],
                "reply_markup": markup,
            }
            if editable_kind == "text":
                edit_params.update(
                    text=new_text,
                    entities=message.get("entities") or [],
                    disable_web_page_preview=True,
                )
                await child_api.call("editMessageText", **edit_params)
            else:
                edit_params.update(
                    caption=new_text,
                    caption_entities=message.get("entities") or [],
                )
                await child_api.call("editMessageCaption", **edit_params)
        except TelegramAPIError as exc:
            log.info("Could not edit delivered anonymous message: %s", exc.description)
            await self.send_child(child_api, chat_id, "ویرایش انجام نشد؛ شاید صاحب ربات پیام رو پاک کرده باشه.")
            return
        self.store.clear_state(f"child:{bot['bot_id']}", sender_id)
        self.store.reset_route_seen(int(route["route_id"]), "owner")
        await self.send_child(child_api, chat_id, "پیام قبلی به‌روز شد ✅")

