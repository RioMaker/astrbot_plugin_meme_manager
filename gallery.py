"""Dashboard operations. Always resolve a selected library before accessing an image."""

import base64
import hashlib
import json
import sqlite3
from io import BytesIO

from PIL import Image

from .library import (
    GLOBAL_SCOPE,
    WEB_SCOPE,
    Actor,
    Library,
    checked_category,
    checked_label,
)
from .media import MemeError

PAGE_SIZE = 24


def scope_key(scope: str) -> str:
    return hashlib.sha256(scope.encode()).hexdigest()


def scope_name(scope: str) -> str:
    if scope == WEB_SCOPE:
        return "管理图库 · 仅后台"
    if scope == GLOBAL_SCOPE:
        return "全局共享图库"
    platform, bot, kind, target = json.loads(scope)
    kind = "群聊" if kind == "group" else "私聊"
    return f"{kind} {target} · {platform} / {bot}"


def data_url(image: bytes, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(image).decode("ascii")


def checked_ids(value) -> list[int]:
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= PAGE_SIZE
        or any(type(i) is not int or not 1 <= i < 2**53 for i in value)
        or len(set(value)) != len(value)
    ):
        raise MemeError("请选择本页中的表情包。")
    return value


def checked_hint(value: str) -> str:
    if not isinstance(value, str) or len(value) > 80 or "\x00" in value:
        raise MemeError("请填写不超过 80 个字符的适用场景。")
    return " ".join(value.split())


class Gallery:
    def __init__(self, library: Library):
        self.library = library

    def _scopes(self) -> dict[str, str]:
        with self.library.connect() as db:
            scopes = db.execute("SELECT scope FROM libraries ORDER BY scope").fetchall()
        return {
            scope_key(s): s
            for s in [WEB_SCOPE, GLOBAL_SCOPE, *(row[0] for row in scopes)]
        }

    def _actor(self, key: str) -> Actor:
        if not isinstance(key, str) or not (scope := self._scopes().get(key)):
            raise MemeError("图库不存在，请刷新后重新选择。")
        # These operations are only exposed through the authenticated Dashboard.
        return Actor(scope, "dashboard", True)

    def index(self):
        settings = self.library.settings
        return {
            "scopes": [
                {"key": key, "name": scope_name(scope)}
                for key, scope in self._scopes().items()
            ],
            "maxBytes": settings.max_image_bytes,
            "maxItems": settings.max_items,
            "maxTotal": settings.max_total_bytes,
            "aiEnabled": settings.ai_enabled,
            "globalPrivateAI": settings.global_private_ai,
            "globalGroupCommands": settings.global_group_commands,
        }

    def listing(self, payload: dict):
        scope = self._actor(payload.get("scope")).scope
        category = payload.get("category")
        keyword = payload.get("keyword", "")
        page = payload.get("page", 1)
        if type(page) is not int or page < 1:
            raise MemeError("页码无效。")
        if not isinstance(keyword, str) or len(keyword) > 64:
            raise MemeError("搜索词不能超过 64 个字符。")
        clause = "scope=? AND instr(lower(label || ' ' || category || ' ' || ai_hint), lower(?))"
        args = [scope, keyword.strip()]
        if category is not None:
            clause += " AND category=?"
            args.append(checked_category(category))
        with self.library.connect() as db:
            db.execute("BEGIN")
            groups = db.execute(
                "SELECT category, count(*) FROM memes WHERE scope=? GROUP BY category ORDER BY category",
                (scope,),
            ).fetchall()
            total = db.execute(
                "SELECT count(*) FROM memes WHERE " + clause, args
            ).fetchone()[0]
            used = db.execute(
                "SELECT coalesce(sum(length(original)),0) FROM memes"
            ).fetchone()[0]
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(page, pages)
            rows = db.execute(
                "SELECT id, label, category, preview, length(original), ai_allowed, ai_hint FROM memes WHERE "
                + clause
                + " ORDER BY id DESC LIMIT ? OFFSET ?",
                (*args, PAGE_SIZE, (page - 1) * PAGE_SIZE),
            ).fetchall()
        return {
            "chat": scope not in (WEB_SCOPE, GLOBAL_SCOPE),
            "shared": scope == GLOBAL_SCOPE,
            "moveTarget": {
                WEB_SCOPE: scope_key(GLOBAL_SCOPE),
                GLOBAL_SCOPE: scope_key(WEB_SCOPE),
            }.get(scope),
            "categories": [{"name": name, "count": n} for name, n in groups],
            "items": [
                {
                    "id": number,
                    "label": label,
                    "category": category,
                    "thumbnail": data_url(preview, "image/jpeg"),
                    "size": size,
                    "aiAllowed": bool(allowed),
                    "aiHint": hint,
                }
                for number, label, category, preview, size, allowed, hint in rows
            ],
            "total": total,
            "page": page,
            "pages": pages,
            "used": used,
        }

    def preview(self, payload: dict):
        actor = self._actor(payload.get("scope"))
        (number,) = checked_ids([payload.get("id")])
        data = self.library.fetch(actor, number=number, include_shared=False)
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "GIF", "WEBP")) as image:
            return {
                "src": data_url(data, Image.MIME[image.format]),
                "format": image.format,
                "width": image.width,
                "height": image.height,
            }

    def upload(self, scope: str, category: str, label: str, data: bytes):
        actor = self._actor(scope)
        number, name, created = self.library.store(actor, label, data, category)
        return {"id": number, "label": name, "created": created}

    def update(self, payload: dict):
        return self._change(payload, delete=False)

    def move(self, payload: dict):
        """Move dashboard assets in place. Chat collections cannot be published."""
        source = self._actor(payload.get("scope")).scope
        target = self._actor(payload.get("target")).scope
        if payload.get("confirmed") is not True or {source, target} != {
            WEB_SCOPE,
            GLOBAL_SCOPE,
        }:
            raise MemeError("请确认在管理图库和全局共享图库之间移动图片。")
        ids = checked_ids(payload.get("ids"))
        condition = "scope=? AND id IN (" + ",".join("?" for _ in ids) + ")"
        with self.library.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute(
                "SELECT count(*) FROM memes WHERE scope=?", (target,)
            ).fetchone()[0]
            if count + len(ids) > self.library.settings.max_items:
                raise MemeError("目标图库剩余容量不足，未移动图片。")
            try:
                changed = db.execute(
                    "UPDATE memes SET scope=? WHERE " + condition,
                    (target, source, *ids),
                ).rowcount
            except sqlite3.IntegrityError as exc:
                raise MemeError("目标图库已有相同图片，未移动本批图片。") from exc
            if changed != len(ids):
                raise MemeError("选中的图片已变化，请刷新后重试。")
            db.execute("INSERT OR IGNORE INTO libraries VALUES (?)", (target,))
        return {"count": changed}

    def delete(self, payload: dict):
        if payload.get("confirmed") is not True:
            raise MemeError("请先确认要删除的表情包。")
        return self._change(payload, delete=True)

    def _change(self, payload: dict, *, delete: bool):
        scope = self._actor(payload.get("scope")).scope
        ids = checked_ids(payload.get("ids"))
        condition = "scope=? AND id IN (" + ",".join("?" for _ in ids) + ")"
        args = (scope, *ids)
        with self.library.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute(
                "SELECT count(*) FROM memes WHERE " + condition, args
            ).fetchone()[0]
            if count != len(ids):
                raise MemeError("选中的图片不在当前图库或已被删除，请刷新后重试。")
            if delete:
                db.execute("DELETE FROM memes WHERE " + condition, args)
            else:
                category = checked_category(payload.get("category"))
                assignments = ["category=?"]
                values = [category]
                if "label" in payload:
                    if len(ids) != 1:
                        raise MemeError("只能单独修改一张图片的名称。")
                    assignments.append("label=?")
                    values.append(checked_label(payload["label"]))
                if "aiHint" in payload or "aiAllowed" in payload:
                    if scope == WEB_SCOPE or len(ids) != 1:
                        raise MemeError("请在共享、群聊或私聊图库中单独设置一张图片。")
                    if "aiHint" in payload:
                        assignments.append("ai_hint=?")
                        values.append(checked_hint(payload["aiHint"]))
                    if "aiAllowed" in payload:
                        if type(payload["aiAllowed"]) is not bool:
                            raise MemeError("请选择是否允许 AI 使用。")
                        assignments.append("ai_allowed=?")
                        values.append(payload["aiAllowed"])
                db.execute(
                    "UPDATE memes SET "
                    + ", ".join(assignments)
                    + " WHERE "
                    + condition,
                    (*values, *args),
                )
        return {"count": count}
