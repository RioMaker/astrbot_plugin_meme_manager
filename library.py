"""SQLite storage for the original images, previews and per-chat metadata."""

import hashlib
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .media import MemeError, make_preview

PAGE_SIZE = 8
MIB = 1024 * 1024


@dataclass(frozen=True)
class Settings:
    admin_only: bool
    max_items: int
    max_image_bytes: int
    max_total_bytes: int

    @classmethod
    def from_config(cls, config):
        def limit(key, default, maximum):
            try:
                return max(1, min(maximum, int(config.get(key, default))))
            except (ValueError, TypeError, OverflowError):
                return default

        return cls(
            admin_only=config.get("admin_only", False) is True,
            max_items=limit("max_items", 300, 2000),
            max_image_bytes=limit("max_image_mb", 5, 16) * MIB,
            max_total_bytes=limit("max_total_mb", 1024, 10240) * MIB,
        )


@dataclass(frozen=True)
class Actor:
    scope: str
    user: str
    admin: bool


def checked_label(label: str) -> str:
    label = " ".join(label.split())
    if not label or len(label) > 48:
        raise MemeError("请填写名称，可用空格追加标签，合计最多 48 个字符。")
    return label


class Library:
    def __init__(self, path: Path, settings: Settings):
        self.path = path
        self.settings = settings
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS memes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    label TEXT NOT NULL,
                    digest BLOB NOT NULL,
                    preview BLOB NOT NULL,
                    original BLOB NOT NULL,
                    UNIQUE(scope, digest)
                )"""
            )

    @contextmanager
    def _connect(self):
        # A command runs in one worker thread and owns its connection.
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def require_write(self, actor: Actor):
        if self.settings.admin_only and not actor.admin:
            raise MemeError("仅 AstrBot 管理员可以收藏、编辑或删除表情包。")

    def add(self, actor: Actor, label: str, image: bytes) -> str:
        self.require_write(actor)
        label = checked_label(label)
        if len(image) > self.settings.max_image_bytes:
            raise MemeError("图片超过单张大小上限。")
        digest = hashlib.sha256(image).digest()
        preview = make_preview(image)
        with self._connect() as db:
            # Serialize quota checks and insertion, even for concurrent uploads.
            db.execute("BEGIN IMMEDIATE")
            found = db.execute(
                "SELECT id, label FROM memes WHERE scope=? AND digest=?",
                (actor.scope, digest),
            ).fetchone()
            if found:
                return f"这张图已经收藏过了，编号 #{found[0]} {found[1]}。"
            count = db.execute(
                "SELECT count(*) FROM memes WHERE scope=?", (actor.scope,)
            ).fetchone()[0]
            if count >= self.settings.max_items:
                raise MemeError("当前会话的表情包已满，请先删除一些收藏。")
            used = db.execute(
                "SELECT coalesce(sum(length(original)), 0) FROM memes"
            ).fetchone()[0]
            if used + len(image) > self.settings.max_total_bytes:
                raise MemeError("表情包总容量已满，请联系管理员。")
            cursor = db.execute(
                """INSERT INTO memes (scope, owner, label, digest, preview, original)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (actor.scope, actor.user, label, digest, preview, image),
            )
            return f"已收藏 #{cursor.lastrowid} {label}\n发送用 /表情包 发送 {cursor.lastrowid}"

    def browse(self, actor: Actor, keyword: str, page: int):
        filters = (actor.scope, keyword)
        with self._connect() as db:
            db.execute("BEGIN")
            count = db.execute(
                "SELECT count(*) FROM memes WHERE scope=? AND instr(lower(label), lower(?))",
                filters,
            ).fetchone()[0]
            if not count:
                if keyword:
                    raise MemeError("没找到匹配的表情包，试试别的关键词。")
                if self.settings.admin_only and not actor.admin:
                    raise MemeError("还没有收藏，可请 AstrBot 管理员添加图片。")
                raise MemeError(
                    "还没有收藏。回复图片发送 /表情包 收藏 好耶 来添加第一张。"
                )
            pages = (count + PAGE_SIZE - 1) // PAGE_SIZE
            if not 1 <= page <= pages:
                raise MemeError(f"共 {pages} 页，请输入 1 至 {pages} 之间的页码。")
            rows = db.execute(
                """SELECT id, label, preview FROM memes
                   WHERE scope=? AND instr(lower(label), lower(?))
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (*filters, PAGE_SIZE, (page - 1) * PAGE_SIZE),
            ).fetchall()
            return rows, count, pages

    def fetch(
        self, actor: Actor, *, number: int | None = None, keyword: str = ""
    ) -> bytes:
        with self._connect() as db:
            if number is not None:
                row = db.execute(
                    "SELECT original FROM memes WHERE scope=? AND id=?",
                    (actor.scope, number),
                ).fetchone()
            else:
                row = db.execute(
                    """SELECT original FROM memes WHERE id=(
                        SELECT id FROM memes WHERE scope=? AND instr(lower(label), lower(?))
                        ORDER BY random() LIMIT 1
                    )""",
                    (actor.scope, keyword),
                ).fetchone()
            if not row:
                raise MemeError("当前会话中没有匹配的表情包。可用 /表情包 列表 查看。")
            return row[0]

    def change(self, actor: Actor, number: int, *, new_label: str | None) -> str:
        self.require_write(actor)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = (actor.scope, number)
            found = db.execute(
                "SELECT owner, label FROM memes WHERE scope=? AND id=?", key
            ).fetchone()
            if not found:
                raise MemeError("当前会话中没有这个编号。")
            if not actor.admin and found[0] != actor.user:
                raise MemeError("只能编辑或删除自己收藏的表情包。")
            if new_label is None:
                db.execute("DELETE FROM memes WHERE scope=? AND id=?", key)
                return f"已删除 #{number} {found[1]}。"
            label = checked_label(new_label)
            db.execute("UPDATE memes SET label=? WHERE scope=? AND id=?", (label, *key))
            return f"已更新 #{number} {label}。"
