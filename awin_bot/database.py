from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from .backup import write_backup
from .categories import MAX_CATEGORIES, Category, parse_settings
from .offers import Offer
from .selection import PostRecord, content_hash

# Each entry upgrades the database by one version. Never change an entry after a release.
_MIGRATIONS = (
    """
    CREATE TABLE accounts (
        guild_id INTEGER PRIMARY KEY,
        publisher_id TEXT NOT NULL,
        publisher_name TEXT NOT NULL,
        synced_at INTEGER,
        last_error TEXT
    );
    CREATE TABLE offers (
        guild_id INTEGER NOT NULL,
        offer_id TEXT NOT NULL,
        data TEXT NOT NULL,
        PRIMARY KEY (guild_id, offer_id)
    );
    """,
    """
    CREATE TABLE categories (
        guild_id INTEGER NOT NULL,
        category_id TEXT NOT NULL,
        settings TEXT NOT NULL,
        channel_id INTEGER,
        enabled INTEGER NOT NULL DEFAULT 0,
        next_run_at INTEGER,
        last_run_at INTEGER,
        last_result TEXT,
        PRIMARY KEY (guild_id, category_id)
    );
    CREATE TABLE posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        category_id TEXT NOT NULL,
        channel_id INTEGER NOT NULL,
        offer_id TEXT NOT NULL,
        advertiser_id TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        title TEXT NOT NULL,
        posted_at INTEGER NOT NULL,
        message_id INTEGER
    );
    CREATE INDEX posts_by_category ON posts (guild_id, category_id, posted_at);
    CREATE INDEX posts_by_channel ON posts (guild_id, channel_id);
    """,
)


@dataclass(frozen=True, slots=True)
class Account:
    """The Awin publisher account of one Discord server and its latest refresh."""

    publisher_id: str
    publisher_name: str
    synced_at: int | None = None
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class CategoryRun:
    """When a category runs next and how its latest run ended."""

    next_run_at: int | None
    last_run_at: int | None
    last_result: str | None


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    title: str
    channel_id: int
    posted_at: int
    # Missing if Discord never confirmed the post.
    message_id: int | None


class Database:
    """SQLite storage. All methods are short and synchronous, so none can interleave."""

    def __init__(self, path: str, *, backup_folder: str | None = None) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode = WAL")
        # A post must be on record before it is sent, also after a power failure.
        self._db.execute("PRAGMA synchronous = FULL")
        self._migrate(path, backup_folder)

    def _migrate(self, path: str, backup_folder: str | None) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(_MIGRATIONS):
            raise RuntimeError("The database belongs to a newer version of the bot.")
        if 0 < version < len(_MIGRATIONS) and backup_folder:
            write_backup(path, Path(backup_folder) / f"awin-before-upgrade-{version}.sqlite")
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            self._db.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def close(self) -> None:
        self._db.close()

    def account(self, guild_id: int) -> Account | None:
        row = self._db.execute(
            "SELECT publisher_id, publisher_name, synced_at, last_error"
            " FROM accounts WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
        return Account(*row) if row else None

    def select_account(self, guild_id: int, publisher_id: str, publisher_name: str) -> None:
        """Select a publisher. Tracking links credit one publisher, so a change drops the offers."""
        with self._transaction() as db:
            current = self.account(guild_id)
            if current and current.publisher_id == publisher_id:
                db.execute(
                    "UPDATE accounts SET publisher_name = ? WHERE guild_id = ?",
                    (publisher_name, guild_id),
                )
                return
            db.execute("DELETE FROM offers WHERE guild_id = ?", (guild_id,))
            db.execute(
                "INSERT OR REPLACE INTO accounts (guild_id, publisher_id, publisher_name)"
                " VALUES (?, ?, ?)",
                (guild_id, publisher_id, publisher_name),
            )

    def record_sync_error(self, guild_id: int, message: str) -> None:
        self._db.execute(
            "UPDATE accounts SET last_error = ? WHERE guild_id = ?", (message, guild_id)
        )

    def offers(self, guild_id: int) -> list[Offer]:
        """Return every stored offer, also expired ones."""
        rows = self._db.execute(
            "SELECT data FROM offers WHERE guild_id = ? ORDER BY offer_id", (guild_id,)
        )
        return [Offer.from_dict(json.loads(row["data"])) for row in rows]

    def replace_offers(self, guild_id: int, offers: Iterable[Offer], *, now: int) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM offers WHERE guild_id = ?", (guild_id,))
            db.executemany(
                "INSERT INTO offers (guild_id, offer_id, data) VALUES (?, ?, ?)",
                [
                    (guild_id, offer.id, json.dumps(offer.to_dict(), ensure_ascii=False))
                    for offer in offers
                ],
            )
            db.execute(
                "UPDATE accounts SET synced_at = ?, last_error = NULL WHERE guild_id = ?",
                (now, guild_id),
            )

    def categories(self, guild_id: int) -> list[Category]:
        rows = self._db.execute(
            "SELECT * FROM categories WHERE guild_id = ? ORDER BY category_id", (guild_id,)
        )
        return [_category(row) for row in rows]

    def category(self, guild_id: int, category_id: str) -> Category | None:
        row = self._db.execute(
            "SELECT * FROM categories WHERE guild_id = ? AND category_id = ?",
            (guild_id, category_id),
        ).fetchone()
        return _category(row) if row else None

    def save_category(self, guild_id: int, category: Category, *, next_run_at: int | None) -> None:
        with self._transaction() as db:
            others = db.execute(
                "SELECT COUNT(*) FROM categories WHERE guild_id = ? AND category_id != ?",
                (guild_id, category.id),
            ).fetchone()[0]
            if others >= MAX_CATEGORIES:
                raise ValueError(f"At most {MAX_CATEGORIES} categories are possible.")
            db.execute(
                "INSERT INTO categories"
                " (guild_id, category_id, settings, channel_id, enabled, next_run_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (guild_id, category_id) DO UPDATE SET settings = excluded.settings,"
                " channel_id = excluded.channel_id, enabled = excluded.enabled,"
                " next_run_at = excluded.next_run_at",
                (
                    guild_id,
                    category.id,
                    json.dumps(category.settings(), ensure_ascii=False),
                    category.channel_id,
                    category.enabled,
                    next_run_at,
                ),
            )

    def delete_category(self, guild_id: int, category_id: str) -> None:
        """Delete a category. Its posts stay, so a new one with this id repeats nothing."""
        self._db.execute(
            "DELETE FROM categories WHERE guild_id = ? AND category_id = ?",
            (guild_id, category_id),
        )

    def due_categories(self, guild_id: int, *, now: int) -> list[str]:
        rows = self._db.execute(
            "SELECT category_id FROM categories"
            " WHERE guild_id = ? AND enabled = 1 AND next_run_at <= ? ORDER BY next_run_at",
            (guild_id, now),
        )
        return [row["category_id"] for row in rows]

    def category_run(self, guild_id: int, category_id: str) -> CategoryRun:
        row = self._db.execute(
            "SELECT next_run_at, last_run_at, last_result FROM categories"
            " WHERE guild_id = ? AND category_id = ?",
            (guild_id, category_id),
        ).fetchone()
        return CategoryRun(*row) if row else CategoryRun(None, None, None)

    def schedule_category(self, guild_id: int, category_id: str, next_run_at: int) -> None:
        self._db.execute(
            "UPDATE categories SET next_run_at = ?"
            " WHERE guild_id = ? AND category_id = ? AND enabled = 1",
            (next_run_at, guild_id, category_id),
        )

    def record_run(self, guild_id: int, category_id: str, result: str, *, now: int) -> None:
        self._db.execute(
            "UPDATE categories SET last_run_at = ?, last_result = ?"
            " WHERE guild_id = ? AND category_id = ?",
            (now, result, guild_id, category_id),
        )

    def posts(self, guild_id: int, category: Category) -> list[PostRecord]:
        """Return the posts of a category and all others in its channel, oldest first."""
        rows = self._db.execute(
            "SELECT category_id, offer_id, advertiser_id, content_hash, posted_at FROM posts"
            " WHERE guild_id = ? AND (category_id = ? OR channel_id = ?) ORDER BY posted_at, id",
            (guild_id, category.id, category.channel_id),
        )
        return [PostRecord(*row) for row in rows]

    def history(self, guild_id: int, category_id: str, *, limit: int) -> list[HistoryEntry]:
        rows = self._db.execute(
            "SELECT title, channel_id, posted_at, message_id FROM posts"
            " WHERE guild_id = ? AND category_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, category_id, limit),
        )
        return [HistoryEntry(*row) for row in rows]

    def reserve_post(self, guild_id: int, category: Category, offer: Offer, *, now: int) -> int:
        """Record a post before it is sent. After a crash the offer is skipped, not repeated."""
        cursor = self._db.execute(
            "INSERT INTO posts (guild_id, category_id, channel_id, offer_id, advertiser_id,"
            " content_hash, title, posted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                guild_id,
                category.id,
                category.channel_id,
                offer.id,
                offer.advertiser_id,
                content_hash(offer),
                offer.title,
                now,
            ),
        )
        return cursor.lastrowid

    def confirm_post(self, post_id: int, message_id: int) -> None:
        self._db.execute("UPDATE posts SET message_id = ? WHERE id = ?", (message_id, post_id))

    def release_post(self, post_id: int) -> None:
        """Forget a post that Discord refused, so the offer may be tried again."""
        self._db.execute("DELETE FROM posts WHERE id = ?", (post_id,))


def _category(row: sqlite3.Row) -> Category:
    return replace(
        parse_settings(json.loads(row["settings"])),
        channel_id=row["channel_id"],
        enabled=bool(row["enabled"]),
    )
