from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._initialize()

    def _initialize(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT '',
                joined_at INTEGER NOT NULL,
                blocked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                is_bootstrap INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS root_locks (
                position INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                username TEXT NOT NULL UNIQUE,
                url TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS banned_users (
                user_id INTEGER PRIMARY KEY,
                created_at INTEGER NOT NULL,
                reason TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS managed_bots (
                bot_id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                bio TEXT NOT NULL DEFAULT '',
                signature TEXT NOT NULL DEFAULT '',
                locks_json TEXT NOT NULL DEFAULT '[]',
                token_cipher TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL,
                sent_count INTEGER NOT NULL DEFAULT 0,
                last_update_id INTEGER NOT NULL DEFAULT 0,
                deleted_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_managed_bots_owner ON managed_bots(owner_id);
            CREATE TABLE IF NOT EXISTS states (
                scope TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                state TEXT NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}',
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(scope, user_id)
            );
            CREATE TABLE IF NOT EXISTS inbox_routes (
                route_id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                owner_message_id INTEGER,
                sender_message_id INTEGER,
                editable INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_routes_created ON inbox_routes(created_at);
            CREATE TABLE IF NOT EXISTS inbox_replies (
                route_id INTEGER NOT NULL,
                owner_message_id INTEGER NOT NULL,
                sender_message_id INTEGER NOT NULL,
                editable_kind TEXT NOT NULL DEFAULT '',
                seen INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(route_id, owner_message_id)
            );
            CREATE TABLE IF NOT EXISTS blocked_senders (
                bot_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(bot_id, owner_id, sender_id)
            );
            CREATE TABLE IF NOT EXISTS blocked_owners (
                bot_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(bot_id, owner_id, sender_id)
            );
            CREATE TABLE IF NOT EXISTS reports (
                report_id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id INTEGER NOT NULL,
                reporter_id INTEGER NOT NULL,
                reported_user_id INTEGER NOT NULL,
                route_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                reported_text TEXT NOT NULL DEFAULT '',
                reported_caption TEXT NOT NULL DEFAULT '',
                media_type TEXT NOT NULL DEFAULT '',
                media_file_id TEXT NOT NULL DEFAULT '',
                media_file_name TEXT NOT NULL DEFAULT '',
                media_mime_type TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS rate_limits (
                bot_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                last_ts INTEGER NOT NULL,
                day_key TEXT NOT NULL,
                day_count INTEGER NOT NULL,
                PRIMARY KEY(bot_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS offsets (
                scope TEXT PRIMARY KEY,
                update_id INTEGER NOT NULL
            );
            """
        )
        bot_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(managed_bots)").fetchall()}
        if "deleted_at" not in bot_columns:
            self.conn.execute("ALTER TABLE managed_bots ADD COLUMN deleted_at INTEGER NOT NULL DEFAULT 0")
        route_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(inbox_routes)").fetchall()}
        for name, declaration in (
            ("sender_message_id", "INTEGER"),
            ("editable", "INTEGER NOT NULL DEFAULT 0"),
            ("editable_kind", "TEXT NOT NULL DEFAULT ''"),
            ("reply_message_id", "INTEGER"),
            ("owner_reply_message_id", "INTEGER"),
            ("owner_seen", "INTEGER NOT NULL DEFAULT 0"),
            ("sender_seen", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in route_columns:
                self.conn.execute(f"ALTER TABLE inbox_routes ADD COLUMN {name} {declaration}")
        reply_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(inbox_replies)").fetchall()}
        if "editable_kind" not in reply_columns:
            self.conn.execute("ALTER TABLE inbox_replies ADD COLUMN editable_kind TEXT NOT NULL DEFAULT ''")
        report_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(reports)").fetchall()}
        for name, declaration in (
            ("reported_text", "TEXT NOT NULL DEFAULT ''"),
            ("reported_caption", "TEXT NOT NULL DEFAULT ''"),
            ("media_type", "TEXT NOT NULL DEFAULT ''"),
            ("media_file_id", "TEXT NOT NULL DEFAULT ''"),
            ("media_file_name", "TEXT NOT NULL DEFAULT ''"),
            ("media_mime_type", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in report_columns:
                self.conn.execute(f"ALTER TABLE reports ADD COLUMN {name} {declaration}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def add_bootstrap_admins(self, user_ids: tuple[int, ...]) -> None:
        with self.conn:
            for user_id in user_ids:
                self.conn.execute(
                    "INSERT INTO admins(user_id, is_bootstrap) VALUES(?, 1) "
                    "ON CONFLICT(user_id) DO UPDATE SET is_bootstrap=1",
                    (user_id,),
                )

    def initialize_root_locks(self, locks: tuple[dict[str, str], ...]) -> None:
        if self.conn.execute("SELECT 1 FROM root_locks LIMIT 1").fetchone():
            return
        self.set_root_locks(list(locks))

    def get_root_locks(self) -> list[dict[str, str]]:
        rows = self.conn.execute(
            "SELECT title, username, url FROM root_locks ORDER BY position"
        ).fetchall()
        return [dict(row) for row in rows]

    def set_root_locks(self, locks: list[dict[str, str]]) -> None:
        if not locks:
            raise ValueError("At least one required root lock must remain configured")
        with self.conn:
            self.conn.execute("DELETE FROM root_locks")
            self.conn.executemany(
                "INSERT INTO root_locks(position, title, username, url) VALUES(?, ?, ?, ?)",
                [
                    (position, lock["title"], lock["username"], lock["url"])
                    for position, lock in enumerate(locks)
                ],
            )

    def is_admin(self, user_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM admins WHERE user_id=?", (user_id,)).fetchone() is not None

    def add_admin(self, user_id: int) -> None:
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO admins(user_id, is_bootstrap) VALUES(?, 0)", (user_id,))

    def remove_admin(self, user_id: int) -> bool:
        with self.conn:
            row = self.conn.execute("SELECT is_bootstrap FROM admins WHERE user_id=?", (user_id,)).fetchone()
            if not row or row["is_bootstrap"]:
                return False
            self.conn.execute("DELETE FROM admins WHERE user_id=?", (user_id,))
            return True

    def register_user(self, user_id: int, first_name: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO users(user_id, first_name, joined_at) VALUES(?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET first_name=excluded.first_name",
                (user_id, first_name[:128], int(time.time())),
            )

    def get_user_first_name(self, user_id: int) -> str:
        row = self.conn.execute("SELECT first_name FROM users WHERE user_id=?", (user_id,)).fetchone()
        return str(row["first_name"] or "") if row else ""

    def user_exists(self, user_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone() is not None

    def ban_user(self, user_id: int, reason: str = "") -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO banned_users(user_id, created_at, reason) VALUES(?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET reason=excluded.reason",
                (user_id, int(time.time()), reason[:300]),
            )

    def unban_user(self, user_id: int) -> bool:
        with self.conn:
            cursor = self.conn.execute("DELETE FROM banned_users WHERE user_id=?", (user_id,))
            return cursor.rowcount > 0

    def count_banned_users(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM banned_users").fetchone()[0])

    def get_banned_users(self, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT b.user_id, b.created_at, b.reason, COALESCE(u.first_name, '') AS first_name "
            "FROM banned_users b LEFT JOIN users u ON u.user_id=b.user_id "
            "ORDER BY b.created_at DESC, b.user_id DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 50)), max(0, int(offset))),
        ).fetchall()
        return [dict(row) for row in rows]

    def is_banned(self, user_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM banned_users WHERE user_id=?", (user_id,)).fetchone() is not None

    def upsert_bot(
        self,
        *,
        bot_id: int,
        owner_id: int,
        username: str,
        name: str,
        token_cipher: str,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO managed_bots(bot_id, owner_id, username, name, token_cipher, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(bot_id) DO UPDATE SET owner_id=excluded.owner_id, username=excluded.username, "
                "name=excluded.name, token_cipher=excluded.token_cipher, deleted_at=0",
                (bot_id, owner_id, username, name[:64], token_cipher, int(time.time())),
            )

    def get_bot(self, bot_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM managed_bots WHERE bot_id=?", (bot_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["locks"] = json.loads(item.pop("locks_json"))
        item["active"] = bool(item["active"])
        return item

    def soft_delete_bot(self, bot_id: int, owner_id: int) -> bool:
        """Stop and hide an owned bot while retaining records for moderation/retention."""
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE managed_bots SET active=0, deleted_at=? "
                "WHERE bot_id=? AND owner_id=? AND deleted_at=0",
                (int(time.time()), bot_id, owner_id),
            )
            return cursor.rowcount > 0

    def get_bots_for_owner(self, owner_id: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM managed_bots WHERE owner_id=? AND deleted_at=0 ORDER BY created_at DESC", (owner_id,)
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["locks"] = json.loads(item.pop("locks_json"))
            item["active"] = bool(item["active"])
            items.append(item)
        return items

    def all_bots(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM managed_bots WHERE deleted_at=0").fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["locks"] = json.loads(item.pop("locks_json"))
            item["active"] = bool(item["active"])
            items.append(item)
        return items

    def owner_bot_count(self, owner_id: int) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM managed_bots WHERE owner_id=? AND deleted_at=0", (owner_id,)
        ).fetchone()[0])

    def active_bot_count(self, owner_id: int) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM managed_bots WHERE owner_id=? AND active=1 AND deleted_at=0", (owner_id,)
        ).fetchone()[0])

    def total_active_bot_count(self) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM managed_bots WHERE active=1 AND deleted_at=0"
        ).fetchone()[0])

    def update_bot_field(self, bot_id: int, field: str, value: Any) -> None:
        allowed = {"name", "bio", "signature", "active", "locks", "sent_count"}
        if field not in allowed:
            raise ValueError(f"Unsupported bot field: {field}")
        if field == "locks":
            value = json.dumps(value, ensure_ascii=False)
            column = "locks_json"
        else:
            column = field
        with self.conn:
            self.conn.execute(f"UPDATE managed_bots SET {column}=? WHERE bot_id=?", (value, bot_id))

    def add_route(self, bot_id: int, sender_id: int, owner_id: int) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO inbox_routes(bot_id, sender_id, owner_id, created_at) VALUES(?, ?, ?, ?)",
                (bot_id, sender_id, owner_id, int(time.time())),
            )
            return int(cur.lastrowid)

    def set_route_message(self, route_id: int, message_id: int) -> None:
        with self.conn:
            self.conn.execute("UPDATE inbox_routes SET owner_message_id=? WHERE route_id=?", (message_id, route_id))

    def set_route_sender_message(self, route_id: int, message_id: int) -> None:
        with self.conn:
            self.conn.execute("UPDATE inbox_routes SET sender_message_id=? WHERE route_id=?", (message_id, route_id))

    def set_route_reply_message(
        self,
        route_id: int,
        message_id: int,
        owner_message_id: int | None = None,
        editable_kind: str = "",
    ) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE inbox_routes SET reply_message_id=?, "
                "owner_reply_message_id=COALESCE(?, owner_reply_message_id), sender_seen=0 WHERE route_id=?",
                (message_id, owner_message_id, route_id),
            )
            if owner_message_id is not None:
                self.conn.execute(
                    "INSERT INTO inbox_replies(route_id, owner_message_id, sender_message_id, editable_kind, seen) "
                    "VALUES(?, ?, ?, ?, 0) ON CONFLICT(route_id, owner_message_id) DO UPDATE SET "
                    "sender_message_id=excluded.sender_message_id, editable_kind=excluded.editable_kind, seen=0",
                    (route_id, owner_message_id, message_id, editable_kind),
                )

    def mark_route_reply_seen(self, route_id: int, owner_message_id: int) -> bool:
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE inbox_replies SET seen=1 WHERE route_id=? AND owner_message_id=? AND seen=0",
                (route_id, owner_message_id),
            )
            if cursor.rowcount:
                self.conn.execute(
                    "UPDATE inbox_routes SET sender_seen=1 WHERE route_id=? AND owner_reply_message_id=?",
                    (route_id, owner_message_id),
                )
            return cursor.rowcount > 0

    def get_route_reply(self, route_id: int, owner_message_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT route_id, owner_message_id, sender_message_id, editable_kind, seen "
            "FROM inbox_replies WHERE route_id=? AND owner_message_id=?",
            (route_id, owner_message_id),
        ).fetchone()
        return dict(row) if row is not None else None

    def reset_route_reply_seen(self, route_id: int, owner_message_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE inbox_replies SET seen=0 WHERE route_id=? AND owner_message_id=?",
                (route_id, owner_message_id),
            )
            self.conn.execute(
                "UPDATE inbox_routes SET sender_seen=0 WHERE route_id=? AND owner_reply_message_id=?",
                (route_id, owner_message_id),
            )

    def mark_route_seen(self, route_id: int, audience: str) -> bool:
        columns = {"owner": "owner_seen", "sender": "sender_seen"}
        column = columns.get(audience)
        if not column:
            raise ValueError("audience must be 'owner' or 'sender'")
        with self.conn:
            cursor = self.conn.execute(
                f"UPDATE inbox_routes SET {column}=1 WHERE route_id=? AND {column}=0",
                (route_id,),
            )
            return cursor.rowcount > 0

    def reset_route_seen(self, route_id: int, audience: str) -> None:
        columns = {"owner": "owner_seen", "sender": "sender_seen"}
        column = columns.get(audience)
        if not column:
            raise ValueError("audience must be 'owner' or 'sender'")
        with self.conn:
            self.conn.execute(f"UPDATE inbox_routes SET {column}=0 WHERE route_id=?", (route_id,))

    def mark_route_editable(self, route_id: int, editable: bool, editable_kind: str = "") -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE inbox_routes SET editable=?, editable_kind=? WHERE route_id=?",
                (int(editable), editable_kind, route_id),
            )

    def recent_inbox_routes(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM inbox_routes WHERE owner_message_id IS NOT NULL ORDER BY route_id DESC LIMIT ?",
            (max(1, min(int(limit), 200)),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_route(self, route_id: int, bot_id: int, owner_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM inbox_routes WHERE route_id=? AND bot_id=? AND owner_id=?",
            (route_id, bot_id, owner_id),
        ).fetchone()
        return dict(row) if row is not None else None

    def get_route_for_sender(self, route_id: int, bot_id: int, sender_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM inbox_routes WHERE route_id=? AND bot_id=? AND sender_id=?",
            (route_id, bot_id, sender_id),
        ).fetchone()
        return dict(row) if row is not None else None

    def block_sender(self, bot_id: int, owner_id: int, sender_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO blocked_senders(bot_id, owner_id, sender_id, created_at) VALUES(?, ?, ?, ?)",
                (bot_id, owner_id, sender_id, int(time.time())),
            )

    def sender_is_blocked(self, bot_id: int, owner_id: int, sender_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM blocked_senders WHERE bot_id=? AND owner_id=? AND sender_id=?",
            (bot_id, owner_id, sender_id),
        ).fetchone() is not None

    def block_owner_for_sender(self, bot_id: int, owner_id: int, sender_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO blocked_owners(bot_id, owner_id, sender_id, created_at) VALUES(?, ?, ?, ?)",
                (bot_id, owner_id, sender_id, int(time.time())),
            )

    def unblock_owner_for_sender(self, bot_id: int, owner_id: int, sender_id: int) -> bool:
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM blocked_owners WHERE bot_id=? AND owner_id=? AND sender_id=?",
                (bot_id, owner_id, sender_id),
            )
            return cursor.rowcount > 0

    def owner_is_blocked_by_sender(self, bot_id: int, owner_id: int, sender_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM blocked_owners WHERE bot_id=? AND owner_id=? AND sender_id=?",
            (bot_id, owner_id, sender_id),
        ).fetchone() is not None

    def clear_blocked_senders(self, bot_id: int, owner_id: int) -> int:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM blocked_senders WHERE bot_id=? AND owner_id=?", (bot_id, owner_id)
            )
            return int(cur.rowcount)

    def blocked_sender_count(self, bot_id: int, owner_id: int) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM blocked_senders WHERE bot_id=? AND owner_id=?", (bot_id, owner_id)
        ).fetchone()[0])

    def add_report(
        self,
        bot_id: int,
        reporter_id: int,
        reported_user_id: int,
        route_id: int,
        reason: str,
        reported_message: dict[str, Any] | None = None,
    ) -> int:
        reported_message = reported_message or {}
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO reports(bot_id, reporter_id, reported_user_id, route_id, reason, created_at, "
                "reported_text, reported_caption, media_type, media_file_id, media_file_name, media_mime_type) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    bot_id,
                    reporter_id,
                    reported_user_id,
                    route_id,
                    reason[:1000],
                    int(time.time()),
                    str(reported_message.get("reported_text", ""))[:4096],
                    str(reported_message.get("reported_caption", ""))[:1024],
                    str(reported_message.get("media_type", ""))[:32],
                    str(reported_message.get("media_file_id", ""))[:1024],
                    str(reported_message.get("media_file_name", ""))[:255],
                    str(reported_message.get("media_mime_type", ""))[:127],
                ),
            )
            return int(cur.lastrowid)

    def get_admin_ids(self) -> list[int]:
        return [int(row[0]) for row in self.conn.execute("SELECT user_id FROM admins").fetchall()]

    def count_reports(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM reports").fetchone()
        return int(row[0]) if row else 0

    def get_reports(self, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        rows = self.conn.execute(
            "SELECT r.*, b.username FROM reports r LEFT JOIN managed_bots b ON b.bot_id=r.bot_id "
            "ORDER BY r.report_id DESC LIMIT ? OFFSET ?", (limit, offset)
        ).fetchall()
        return [dict(row) for row in rows]

    def get_report(self, report_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT r.*, b.username FROM reports r LEFT JOIN managed_bots b ON b.bot_id=r.bot_id "
            "WHERE r.report_id=?",
            (report_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def delete_report(self, report_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM reports WHERE report_id=?", (report_id,))

    def check_rate_limit(self, bot_id: int, user_id: int, cooldown: int = 15, daily_limit: int = 25) -> tuple[bool, int]:
        now = int(time.time())
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.conn:
            row = self.conn.execute(
                "SELECT * FROM rate_limits WHERE bot_id=? AND user_id=?", (bot_id, user_id)
            ).fetchone()
            if row:
                if row["day_key"] == day_key and row["day_count"] >= daily_limit:
                    return False, 0
                wait = cooldown - (now - row["last_ts"])
                if wait > 0:
                    return False, wait
                count = row["day_count"] + 1 if row["day_key"] == day_key else 1
                self.conn.execute(
                    "UPDATE rate_limits SET last_ts=?, day_key=?, day_count=? WHERE bot_id=? AND user_id=?",
                    (now, day_key, count, bot_id, user_id),
                )
            else:
                self.conn.execute(
                    "INSERT INTO rate_limits(bot_id, user_id, last_ts, day_key, day_count) VALUES(?, ?, ?, ?, 1)",
                    (bot_id, user_id, now, day_key),
                )
        return True, 0

    def increment_sent_count(self, bot_id: int) -> None:
        with self.conn:
            self.conn.execute("UPDATE managed_bots SET sent_count=sent_count+1 WHERE bot_id=?", (bot_id,))

    def get_offset(self, scope: str) -> int | None:
        row = self.conn.execute("SELECT update_id FROM offsets WHERE scope=?", (scope,)).fetchone()
        return int(row["update_id"]) if row else None

    def set_offset(self, scope: str, update_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO offsets(scope, update_id) VALUES(?, ?) "
                "ON CONFLICT(scope) DO UPDATE SET update_id=excluded.update_id",
                (scope, update_id),
            )

    def set_state(self, scope: str, user_id: int, state: str, data: dict[str, Any] | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO states(scope, user_id, state, data_json, updated_at) VALUES(?, ?, ?, ?, ?) "
                "ON CONFLICT(scope, user_id) DO UPDATE SET state=excluded.state, "
                "data_json=excluded.data_json, updated_at=excluded.updated_at",
                (scope, user_id, state, json.dumps(data or {}, ensure_ascii=False), int(time.time())),
            )

    def get_state(self, scope: str, user_id: int) -> tuple[str, dict[str, Any]] | None:
        row = self.conn.execute("SELECT state, data_json FROM states WHERE scope=? AND user_id=?", (scope, user_id)).fetchone()
        if not row:
            return None
        return row["state"], json.loads(row["data_json"])

    def clear_state(self, scope: str, user_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM states WHERE scope=? AND user_id=?", (scope, user_id))

    def cleanup_expired(self, retention_days: int = 30) -> None:
        cutoff = int(time.time()) - retention_days * 86400
        with self.conn:
            self.conn.execute("DELETE FROM inbox_routes WHERE created_at < ?", (cutoff,))
            self.conn.execute("DELETE FROM blocked_senders WHERE created_at < ?", (cutoff,))
            self.conn.execute("DELETE FROM blocked_owners WHERE created_at < ?", (cutoff,))
            self.conn.execute("DELETE FROM reports WHERE created_at < ?", (int(time.time()) - 90 * 86400,))
            self.conn.execute("DELETE FROM rate_limits WHERE last_ts < ?", (int(time.time()) - 2 * 86400,))
            self.conn.execute("DELETE FROM states WHERE updated_at < ?", (int(time.time()) - 7 * 86400,))

    def stats(self) -> dict[str, int]:
        return {
            "users": int(self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]),
            "bots": int(self.conn.execute("SELECT COUNT(*) FROM managed_bots WHERE deleted_at=0").fetchone()[0]),
            "active_bots": int(self.conn.execute("SELECT COUNT(*) FROM managed_bots WHERE active=1 AND deleted_at=0").fetchone()[0]),
            "banned": int(self.conn.execute("SELECT COUNT(*) FROM banned_users").fetchone()[0]),
            "messages": int(self.conn.execute("SELECT COALESCE(SUM(sent_count), 0) FROM managed_bots").fetchone()[0]),
        }
