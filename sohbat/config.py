from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


DEFAULT_ROOT_LOCKS = [
    {
        "title": "• Deep Dive •",
        "username": "@DeepDiveBio",
        "url": "https://t.me/DeepDiveBio",
    },
    {
        "title": "پشتیبانی ربات",
        "username": "@Poshtibani2444",
        "url": "https://t.me/Poshtibani2444",
    },
]


@dataclass(frozen=True)
class Settings:
    main_bot_token: str
    token_encryption_key: str
    owner_ids: tuple[int, ...]
    telegram_proxy: str | None
    database_path: Path
    root_locks: tuple[dict[str, str], ...]
    max_bots_per_user: int
    max_active_bots: int
    delete_webhook_on_start: bool


def _parse_ids(value: str) -> tuple[int, ...]:
    values = []
    for part in value.split(","):
        part = part.strip()
        if part:
            try:
                values.append(int(part))
            except ValueError as exc:
                raise ValueError(f"OWNER_IDS contains a non-numeric Telegram user ID: {part!r}") from exc
    return tuple(dict.fromkeys(values))


def _parse_locks(value: str) -> tuple[dict[str, str], ...]:
    if not value.strip():
        return tuple(DEFAULT_ROOT_LOCKS)
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError("ROOT_LOCKS must be a JSON array; see .env.example") from exc
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("ROOT_LOCKS must contain at least one channel")
    locks: list[dict[str, str]] = []
    for item in parsed:
        if not isinstance(item, dict):
            raise ValueError("Each ROOT_LOCKS entry must be an object")
        username = str(item.get("username", "")).strip()
        title = str(item.get("title", username)).strip()
        url = str(item.get("url", "")).strip()
        if not username.startswith("@") or not title or not url.startswith("https://t.me/"):
            raise ValueError(f"Invalid root lock entry: {item!r}")
        locks.append({"title": title, "username": username, "url": url})
    return tuple(locks)


def load_settings() -> Settings:
    load_dotenv()
    token = os.getenv("MAIN_BOT_TOKEN", "").strip()
    key = os.getenv("TOKEN_ENCRYPTION_KEY", "").strip()
    owners = _parse_ids(os.getenv("OWNER_IDS", ""))
    if not token:
        raise ValueError("MAIN_BOT_TOKEN is missing. Copy .env.example to .env and add the main bot token.")
    if not key:
        raise ValueError(
            "TOKEN_ENCRYPTION_KEY is missing. Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )
    proxy = os.getenv("TELEGRAM_PROXY", "").strip() or None
    if proxy and "://" not in proxy:
        if proxy.isdigit():
            proxy = f"socks5://127.0.0.1:{proxy}"
        else:
            proxy = f"socks5://{proxy}"
    raw_db_path = os.getenv("DATABASE_PATH", "data/sohbat.sqlite3").strip()
    db_path = Path(raw_db_path)
    if not db_path.is_absolute():
        db_path = Path.cwd() / db_path
    try:
        max_bots = max(1, int(os.getenv("MAX_BOTS_PER_USER", "3")))
    except ValueError as exc:
        raise ValueError("MAX_BOTS_PER_USER must be a positive integer") from exc
    try:
        max_active_bots = max(1, int(os.getenv("MAX_ACTIVE_CHILD_BOTS", "75")))
    except ValueError as exc:
        raise ValueError("MAX_ACTIVE_CHILD_BOTS must be a positive integer") from exc
    delete_webhook = os.getenv("DELETE_WEBHOOK_ON_START", "false").strip().lower() in {"1", "true", "yes", "on"}
    return Settings(
        main_bot_token=token,
        token_encryption_key=key,
        owner_ids=owners,
        telegram_proxy=proxy,
        database_path=db_path,
        root_locks=_parse_locks(os.getenv("ROOT_LOCKS", "")),
        max_bots_per_user=max_bots,
        max_active_bots=max_active_bots,
        delete_webhook_on_start=delete_webhook,
    )
