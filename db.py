"""SQLite storage for the confessions bot."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

import aiosqlite

DEFAULT_COLOR = 0x5865F2
DEFAULT_REPLY_COLOR = 0x99AAB5
DEFAULT_FOOTER = "Use /confess or the button below to post anonymously"
OLD_FOOTER = "Type a message in this channel to confess anonymously"

# Every server setting: column name -> SQL definition (also used to upgrade older databases).
CONFIG_COLUMNS: dict[str, str] = {
    "log_channel_id": "INTEGER",
    "review_channel_id": "INTEGER",
    "review_mode": "INTEGER NOT NULL DEFAULT 0",
    "allow_replies": "INTEGER NOT NULL DEFAULT 1",
    "dm_receipts": "INTEGER NOT NULL DEFAULT 1",
    "report_button": "INTEGER NOT NULL DEFAULT 1",
    "cooldown": "INTEGER NOT NULL DEFAULT 60",
    "reply_cooldown": "INTEGER NOT NULL DEFAULT 10",
    "max_length": "INTEGER NOT NULL DEFAULT 2000",
    "embed_color": f"INTEGER NOT NULL DEFAULT {DEFAULT_COLOR}",
    "reply_color": f"INTEGER NOT NULL DEFAULT {DEFAULT_REPLY_COLOR}",
    "confession_title": "TEXT NOT NULL DEFAULT 'Anonymous Confession'",
    "reply_title": "TEXT NOT NULL DEFAULT 'Anonymous Reply'",
    "footer_text": f"TEXT NOT NULL DEFAULT '{DEFAULT_FOOTER}'",
    "blocked_words": "TEXT NOT NULL DEFAULT '[]'",
    "counter": "INTEGER NOT NULL DEFAULT 0",
}
BOOL_FIELDS = ("review_mode", "allow_replies", "dm_receipts", "report_button")
EDITABLE_FIELDS = set(CONFIG_COLUMNS) - {"counter"}

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS guild_config (guild_id INTEGER PRIMARY KEY, "
    + ", ".join(f"{name} {definition}" for name, definition in CONFIG_COLUMNS.items())
    + ");"
    + """
CREATE TABLE IF NOT EXISTS confession_channels (
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS confessions (
    guild_id          INTEGER NOT NULL,
    number            INTEGER NOT NULL,
    kind              TEXT    NOT NULL DEFAULT 'confession',  -- older versions also stored replies here
    parent_number     INTEGER,
    author_id         INTEGER NOT NULL,
    channel_id        INTEGER,
    message_id        INTEGER,
    review_message_id INTEGER,
    content           TEXT,
    image_name        TEXT,
    status            TEXT    NOT NULL,                       -- pending | posted | denied | deleted
    created_at        REAL    NOT NULL,
    PRIMARY KEY (guild_id, number)
);
CREATE INDEX IF NOT EXISTS idx_confessions_message ON confessions(message_id);
CREATE INDEX IF NOT EXISTS idx_confessions_review  ON confessions(review_message_id);

-- Replies are numbered per confession (Reply 1, 2, 3 ...) and never use up a confession number.
CREATE TABLE IF NOT EXISTS replies (
    guild_id          INTEGER NOT NULL,
    confession_number INTEGER NOT NULL,
    reply_number      INTEGER NOT NULL,
    author_id         INTEGER NOT NULL,
    thread_id         INTEGER,
    message_id        INTEGER,
    reply_to          INTEGER,               -- reply number this one answers, if any
    content           TEXT,
    image_name        TEXT,
    status            TEXT NOT NULL,          -- posted | deleted
    created_at        REAL NOT NULL,
    PRIMARY KEY (guild_id, confession_number, reply_number)
);
CREATE INDEX IF NOT EXISTS idx_replies_message ON replies(message_id);

CREATE TABLE IF NOT EXISTS bans (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    reason     TEXT,
    banned_by  INTEGER,
    created_at REAL NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""
)

CONFESSION_FIELDS = {"channel_id", "message_id", "review_message_id", "status"}
REPLY_FIELDS = {"message_id", "status", "thread_id"}


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self.conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        # Upgrade databases created by older versions of the bot.
        async with self.conn.execute("PRAGMA table_info(guild_config)") as cur:
            existing = {row[1] for row in await cur.fetchall()}
        for name, definition in CONFIG_COLUMNS.items():
            if name not in existing:
                await self.conn.execute(f"ALTER TABLE guild_config ADD COLUMN {name} {definition}")
        # The previous version's default footer talked about typing in the channel; update it.
        await self.conn.execute("UPDATE guild_config SET footer_text = ? WHERE footer_text = ?",
                                (DEFAULT_FOOTER, OLD_FOOTER))
        await self.conn.commit()

    async def close(self) -> None:
        if self.conn is not None:
            await self.conn.close()
            self.conn = None

    # ---------- server settings ----------
    async def get_config(self, guild_id: int) -> dict[str, Any]:
        await self.conn.execute("INSERT OR IGNORE INTO guild_config (guild_id) VALUES (?)", (guild_id,))
        await self.conn.commit()
        async with self.conn.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)) as cur:
            cfg = dict(await cur.fetchone())
        cfg["blocked_words"] = json.loads(cfg["blocked_words"] or "[]")
        for key in BOOL_FIELDS:
            cfg[key] = bool(cfg[key])
        return cfg

    async def update_config(self, guild_id: int, **fields: Any) -> None:
        bad = set(fields) - EDITABLE_FIELDS
        if bad:
            raise ValueError(f"Unknown settings: {bad}")
        if not fields:
            return
        await self.get_config(guild_id)
        if "blocked_words" in fields:
            fields["blocked_words"] = json.dumps(sorted({w for w in fields["blocked_words"] if w}))
        for key in BOOL_FIELDS:
            if key in fields:
                fields[key] = int(bool(fields[key]))
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.conn.execute(f"UPDATE guild_config SET {sets} WHERE guild_id = ?", (*fields.values(), guild_id))
        await self.conn.commit()

    async def reset_config(self, guild_id: int, *, clear_bans: bool = False) -> None:
        """Put every setting back to its default. Confession numbering and history are kept."""
        async with self._lock:
            cfg = await self.get_config(guild_id)
            await self.conn.execute("DELETE FROM guild_config WHERE guild_id = ?", (guild_id,))
            await self.conn.execute("INSERT INTO guild_config (guild_id, counter) VALUES (?, ?)",
                                    (guild_id, cfg["counter"]))
            await self.conn.execute("DELETE FROM confession_channels WHERE guild_id = ?", (guild_id,))
            if clear_bans:
                await self.conn.execute("DELETE FROM bans WHERE guild_id = ?", (guild_id,))
            await self.conn.commit()

    async def next_number(self, guild_id: int) -> int:
        async with self._lock:
            await self.get_config(guild_id)
            await self.conn.execute("UPDATE guild_config SET counter = counter + 1 WHERE guild_id = ?", (guild_id,))
            await self.conn.commit()
            async with self.conn.execute("SELECT counter FROM guild_config WHERE guild_id = ?", (guild_id,)) as cur:
                return (await cur.fetchone())[0]

    # ---------- confession channels ----------
    async def add_channel(self, guild_id: int, channel_id: int) -> None:
        await self.conn.execute("INSERT OR IGNORE INTO confession_channels VALUES (?, ?)", (guild_id, channel_id))
        await self.conn.commit()

    async def remove_channel(self, guild_id: int, channel_id: int) -> bool:
        cur = await self.conn.execute(
            "DELETE FROM confession_channels WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))
        await self.conn.commit()
        return cur.rowcount > 0

    async def set_channels(self, guild_id: int, channel_ids: list[int]) -> None:
        await self.conn.execute("DELETE FROM confession_channels WHERE guild_id = ?", (guild_id,))
        await self.conn.executemany("INSERT OR IGNORE INTO confession_channels VALUES (?, ?)",
                                    [(guild_id, c) for c in channel_ids])
        await self.conn.commit()

    async def list_channels(self, guild_id: int) -> list[int]:
        async with self.conn.execute(
                "SELECT channel_id FROM confession_channels WHERE guild_id = ?", (guild_id,)) as cur:
            return [r[0] for r in await cur.fetchall()]

    # ---------- confessions ----------
    async def create_confession(self, *, guild_id: int, number: int, author_id: int, channel_id: int,
                                content: str, image_name: Optional[str] = None, status: str = "pending") -> dict[str, Any]:
        await self.conn.execute(
            """INSERT INTO confessions (guild_id, number, kind, author_id, channel_id, content, image_name,
                                        status, created_at)
               VALUES (?, ?, 'confession', ?, ?, ?, ?, ?, ?)""",
            (guild_id, number, author_id, channel_id, content, image_name, status, time.time()))
        await self.conn.commit()
        return await self.get_confession(guild_id, number)

    async def get_confession(self, guild_id: int, number: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
                "SELECT * FROM confessions WHERE guild_id = ? AND number = ?", (guild_id, number)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_by_message(self, guild_id: int, message_id: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
                "SELECT * FROM confessions WHERE guild_id = ? AND message_id = ?", (guild_id, message_id)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_by_review_message(self, guild_id: int, message_id: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
                "SELECT * FROM confessions WHERE guild_id = ? AND review_message_id = ?", (guild_id, message_id)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def update_confession(self, guild_id: int, number: int, **fields: Any) -> None:
        bad = set(fields) - CONFESSION_FIELDS
        if bad:
            raise ValueError(f"Unknown confession fields: {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.conn.execute(
            f"UPDATE confessions SET {sets} WHERE guild_id = ? AND number = ?", (*fields.values(), guild_id, number))
        await self.conn.commit()

    # ---------- replies ----------
    async def create_reply(self, *, guild_id: int, confession_number: int, author_id: int, thread_id: int,
                           reply_to: Optional[int], content: str) -> dict[str, Any]:
        async with self._lock:
            async with self.conn.execute(
                    "SELECT COALESCE(MAX(reply_number), 0) + 1 FROM replies "
                    "WHERE guild_id = ? AND confession_number = ?", (guild_id, confession_number)) as cur:
                number = (await cur.fetchone())[0]
            image_name = None
            await self.conn.execute(
                """INSERT INTO replies (guild_id, confession_number, reply_number, author_id, thread_id, reply_to,
                                        content, image_name, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
                (guild_id, confession_number, number, author_id, thread_id, reply_to, content, image_name,
                 time.time()))
            await self.conn.commit()
        return await self.get_reply(guild_id, confession_number, number)

    async def get_reply(self, guild_id: int, confession_number: int, reply_number: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
                "SELECT * FROM replies WHERE guild_id = ? AND confession_number = ? AND reply_number = ?",
                (guild_id, confession_number, reply_number)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_reply_by_message(self, guild_id: int, message_id: int) -> Optional[dict[str, Any]]:
        async with self.conn.execute(
                "SELECT * FROM replies WHERE guild_id = ? AND message_id = ?", (guild_id, message_id)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def update_reply(self, guild_id: int, confession_number: int, reply_number: int, **fields: Any) -> None:
        bad = set(fields) - REPLY_FIELDS
        if bad:
            raise ValueError(f"Unknown reply fields: {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.conn.execute(
            f"UPDATE replies SET {sets} WHERE guild_id = ? AND confession_number = ? AND reply_number = ?",
            (*fields.values(), guild_id, confession_number, reply_number))
        await self.conn.commit()

    # ---------- bans ----------
    async def add_ban(self, guild_id: int, user_id: int, reason: Optional[str], banned_by: int) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO bans VALUES (?, ?, ?, ?, ?)", (guild_id, user_id, reason, banned_by, time.time()))
        await self.conn.commit()

    async def remove_ban(self, guild_id: int, user_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM bans WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        await self.conn.commit()
        return cur.rowcount > 0

    async def is_banned(self, guild_id: int, user_id: int) -> bool:
        async with self.conn.execute(
                "SELECT 1 FROM bans WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cur:
            return await cur.fetchone() is not None

    async def list_bans(self, guild_id: int) -> list[dict[str, Any]]:
        async with self.conn.execute(
                "SELECT * FROM bans WHERE guild_id = ? ORDER BY created_at DESC", (guild_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def count_bans(self, guild_id: int) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM bans WHERE guild_id = ?", (guild_id,)) as cur:
            return (await cur.fetchone())[0]
