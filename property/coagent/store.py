"""Posts each agent saved through the LINE OA, kept in SQLite.

Every row belongs to one LINE user (``owner``): an agent sees and matches only
the posts they sent. Text is stored already redacted (no phone numbers or LINE
IDs), and redacted again when read, because a post saved by an earlier version
may hold a contact it missed. Rows older than ``keep_days`` are deleted, because
rooms and requests go stale and personal data should not be kept longer than it
is useful (PDPA).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict, replace

from property.coagent.models import Listing, PostKind, Request
from property.coagent.parse import redact

_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_owner_kind ON posts (owner, kind);
"""

Post = Listing | Request


def _hide(post: Post) -> Post:
    """Redact every free-text field."""
    project = redact(post.project) if post.project else post.project
    return replace(post, text=redact(post.text), project=project)


def _dump(post: Post) -> str:
    data = asdict(post)
    del data["source"]
    data["areas"] = sorted(post.areas)
    return json.dumps(data, ensure_ascii=False)


def _load(post_id: int, kind: str, raw: str) -> Post:
    data = json.loads(raw)
    data["areas"] = frozenset(data["areas"])
    source = f"#{post_id}"
    if kind == PostKind.LISTING.value:
        return _hide(Listing(source=source, **data))
    return _hide(Request(source=source, **data))


class Store:
    def __init__(self, path: str, keep_days: int = 60) -> None:
        self.keep_seconds = keep_days * 86_400
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)

    def add(self, owner: str, post: Post, now: float | None = None) -> Post:
        """Save a post and return it with its number (``source`` = ``#<id>``)."""
        kind = PostKind.LISTING if isinstance(post, Listing) else PostKind.REQUEST
        now = time.time() if now is None else now
        post = _hide(post)
        self.purge(now)
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO posts (owner, kind, data, created_at) VALUES (?, ?, ?, ?)",
                (owner, kind.value, _dump(post), now),
            )
        return replace(post, source=f"#{cursor.lastrowid}")

    def purge(self, now: float | None = None) -> int:
        """Delete posts older than ``keep_days``; returns how many went."""
        now = time.time() if now is None else now
        with self._lock, self._db:
            cursor = self._db.execute(
                "DELETE FROM posts WHERE created_at < ?", (now - self.keep_seconds,)
            )
        return cursor.rowcount

    def ping(self) -> None:
        """Raise ``sqlite3.Error`` when the file cannot be read."""
        with self._lock:
            self._db.execute("SELECT 1 FROM posts LIMIT 1").fetchone()

    def _select(self, owner: str, kind: PostKind) -> list[Post]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, kind, data FROM posts WHERE owner = ? AND kind = ? ORDER BY id",
                (owner, kind.value),
            ).fetchall()
        return [_load(row[0], row[1], row[2]) for row in rows]

    def listings(self, owner: str) -> list[Listing]:
        return [
            p for p in self._select(owner, PostKind.LISTING) if isinstance(p, Listing)
        ]

    def requests(self, owner: str) -> list[Request]:
        return [
            p for p in self._select(owner, PostKind.REQUEST) if isinstance(p, Request)
        ]

    def get(self, owner: str, post_id: int) -> Post | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, kind, data FROM posts WHERE owner = ? AND id = ?",
                (owner, post_id),
            ).fetchone()
        return _load(row[0], row[1], row[2]) if row else None

    def delete(self, owner: str, post_id: int) -> bool:
        with self._lock, self._db:
            cursor = self._db.execute(
                "DELETE FROM posts WHERE owner = ? AND id = ?", (owner, post_id)
            )
        return cursor.rowcount > 0

    def forget(self, owner: str) -> int:
        """Delete everything one agent saved; returns how many posts went."""
        with self._lock, self._db:
            cursor = self._db.execute("DELETE FROM posts WHERE owner = ?", (owner,))
        return cursor.rowcount
