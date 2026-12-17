"""SQLite storage for the original images, previews and per-chat metadata."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .media import MemeError, make_preview

PAGE_SIZE = 8
MIB = 1024 * 1024
WEB_SCOPE = "dashboard"
GLOBAL_SCOPE = "global"
LIMITS = {
    "ai_cooldown_seconds": (0, 3600),
    "max_items": (1, 2000),
    "max_image_mb": (1, 16),
    "max_total_mb": (1, 10240),
}


@dataclass(frozen=True)
class Settings:
    admin_only: bool
    max_items: int
    max_image_bytes: int
    max_total_bytes: int
    ai_enabled: bool = True
    ai_cooldown_seconds: int = 60
    global_private_ai: bool = False
    global_group_commands: bool = False

    @classmethod
    def from_config(cls, config):
        def limit(key, default):
            minimum, maximum = LIMITS[key]
            try:
                return max(minimum, min(maximum, int(config.get(key, default))))
            except (ValueError, TypeError, OverflowError):
                return default

        return cls(
            admin_only=config.get("admin_only", False) is True,
            max_items=limit("max_items", 300),
            max_image_bytes=limit("max_image_mb", 5) * MIB,
            max_total_bytes=limit("max_total_mb", 1024) * MIB,
            ai_enabled=config.get("ai_enabled", True) is True,
            ai_cooldown_seconds=limit("ai_cooldown_seconds", 60),
            global_private_ai=config.get("global_private_ai") is True,
            global_group_commands=config.get("global_group_commands") is True,
        )

    def as_config(self) -> dict[str, bool | int]:
        """Only expose the editable plugin keys, in the units used by AstrBot."""
        return {
            "ai_enabled": self.ai_enabled,
            "ai_cooldown_seconds": self.ai_cooldown_seconds,
            "global_private_ai": self.global_private_ai,
            "global_group_commands": self.global_group_commands,
            "admin_only": self.admin_only,
            "max_items": self.max_items,
            "max_image_mb": self.max_image_bytes // MIB,
            "max_total_mb": self.max_total_bytes // MIB,
        }


@dataclass(frozen=True)
class Actor:
    scope: str
    user: str
    admin: bool


def checked_label(label: str) -> str:
    if not isinstance(label, str):
        raise MemeError("请填写表情包名称。")
    label = " ".join(label.split())
    if not label or len(label) > 48:
        raise MemeError("请填写名称，可用空格追加标签，合计最多 48 个字符。")
    return label


def checked_category(value: str) -> str:
    if not isinstance(value, str):
        raise MemeError("请填写有效的分类。")
    name = " ".join(value.split())
    if len(name) > 20 or name == "全部" or "\x00" in name:
        raise MemeError("分类最多 20 个字符，不能命名为「全部」。")
    return "" if name == "未分类" else name


class Library:
    def __init__(self, path: Path, settings: Settings):
        self.path = path
        self.settings = settings
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """CREATE TABLE IF NOT EXISTS memes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    label TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    digest BLOB NOT NULL,
                    preview BLOB NOT NULL,
                    original BLOB NOT NULL,
                    UNIQUE(scope, digest)
                )"""
            )
            # Keep all existing IDs, image bytes, labels and owners when upgrading.
            columns = {row[1] for row in db.execute("PRAGMA table_info(memes)")}
            if "category" not in columns:
                db.execute(
                    "ALTER TABLE memes ADD COLUMN category TEXT NOT NULL DEFAULT ''"
                )
            if "ai_allowed" not in columns:
                db.execute(
                    "ALTER TABLE memes ADD COLUMN ai_allowed INTEGER NOT NULL DEFAULT 1"
                )
            if "ai_hint" not in columns:
                db.execute(
                    "ALTER TABLE memes ADD COLUMN ai_hint TEXT NOT NULL DEFAULT ''"
                )
            db.execute(
                "CREATE INDEX IF NOT EXISTS memes_ai ON memes(scope) WHERE ai_allowed=1"
            )
            db.execute("CREATE TABLE IF NOT EXISTS libraries (scope TEXT PRIMARY KEY)")
            db.execute(
                "INSERT OR IGNORE INTO libraries SELECT DISTINCT scope FROM memes"
            )

    @contextmanager
    def connect(self):
        # A command runs in one worker thread and owns its connection.
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def remember(self, actor: Actor):
        """Keep a chat selectable even before the first upload or after deleting the last image."""
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO libraries VALUES (?)", (actor.scope,))

    def require_write(self, actor: Actor):
        if self.settings.admin_only and not actor.admin:
            raise MemeError("仅 AstrBot 管理员可以收藏、编辑或删除表情包。")
        if actor.scope in (GLOBAL_SCOPE, WEB_SCOPE) and not actor.admin:
            raise MemeError("请在管理面板中维护此图库。")

    def read_scopes(self, scope: str, *, ai: bool) -> tuple[str | None, str | None]:
        """Read shared rows in place. Only actual chat scopes can inherit them."""
        if scope in (WEB_SCOPE, GLOBAL_SCOPE):
            return (None, None) if ai else (scope, None)
        try:
            parts = json.loads(scope)
        except (ValueError, TypeError):
            return scope, None
        if (
            not isinstance(parts, list)
            or len(parts) != 4
            or not all(isinstance(item, str) and item for item in parts)
        ):
            return scope, None
        shared = (
            parts[2] == "group" and (ai or self.settings.global_group_commands)
        ) or (parts[2] == "private" and ai and self.settings.global_private_ai)
        return scope, GLOBAL_SCOPE if shared else None

    def add(self, actor: Actor, label: str, image: bytes) -> str:
        number, label, created = self.store(actor, label, image)
        if not created:
            return f"这张图已经收藏过了，编号 #{number} {label}。"
        return f"已收藏 #{number} {label}\n发送用 /表情包 发送 {number}"

    def store(
        self, actor: Actor, label: str, image: bytes, category: str = ""
    ) -> tuple[int, str, bool]:
        self.require_write(actor)
        label = checked_label(label)
        category = checked_category(category)
        if len(image) > self.settings.max_image_bytes:
            raise MemeError("图片超过单张大小上限。")
        digest = hashlib.sha256(image).digest()
        preview = make_preview(image)
        with self.connect() as db:
            # Serialize quota checks and insertion, even for concurrent uploads.
            db.execute("BEGIN IMMEDIATE")
            found = db.execute(
                "SELECT id, label FROM memes WHERE scope=? AND digest=?",
                (actor.scope, digest),
            ).fetchone()
            if found:
                return found[0], found[1], False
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
            db.execute("INSERT OR IGNORE INTO libraries VALUES (?)", (actor.scope,))
            cursor = db.execute(
                """INSERT INTO memes (scope, owner, label, category, digest, preview, original)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (actor.scope, actor.user, label, category, digest, preview, image),
            )
            return cursor.lastrowid, label, True

    def browse(self, actor: Actor, keyword: str, page: int):
        filters = (*self.read_scopes(actor.scope, ai=False), keyword)
        with self.connect() as db:
            db.execute("BEGIN")
            count = db.execute(
                "SELECT count(*) FROM memes WHERE scope IN (?,?) AND instr(lower(label || ' ' || category), lower(?))",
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
                """SELECT id, label || CASE WHEN category='' THEN '' ELSE ' · ' || category END, preview
                   FROM memes WHERE scope IN (?,?) AND instr(lower(label || ' ' || category), lower(?))
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (*filters, PAGE_SIZE, (page - 1) * PAGE_SIZE),
            ).fetchall()
            return rows, count, pages

    def fetch(
        self,
        actor: Actor,
        *,
        number: int | None = None,
        keyword: str = "",
        include_shared: bool = True,
    ) -> bytes:
        scopes = (
            self.read_scopes(actor.scope, ai=False)
            if include_shared
            else (actor.scope, None)
        )
        with self.connect() as db:
            if number is not None:
                row = db.execute(
                    "SELECT original FROM memes WHERE scope IN (?,?) AND id=?",
                    (*scopes, number),
                ).fetchone()
            else:
                row = db.execute(
                    """SELECT original FROM memes WHERE id=(
                        SELECT id FROM memes WHERE scope IN (?,?) AND instr(lower(label || ' ' || category), lower(?))
                        ORDER BY random() LIMIT 1
                    )""",
                    (*scopes, keyword),
                ).fetchone()
            if not row:
                raise MemeError("当前会话中没有匹配的表情包。可用 /表情包 列表 查看。")
            return row[0]

    def change(self, actor: Actor, number: int, *, new_label: str | None) -> str:
        self.require_write(actor)
        with self.connect() as db:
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
