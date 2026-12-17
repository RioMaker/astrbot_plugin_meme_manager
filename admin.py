"""AstrBot Dashboard bridge endpoints for the gallery."""

import asyncio
import json
import sqlite3

from astrbot.api import logger, web

from .gallery import Gallery
from .media import MemeError
from .settings import SettingsPanel


class GalleryAPI:
    def __init__(self, context, name, library, slots, config):
        self.context = context
        self.name = name
        self.gallery = Gallery(library)
        self.settings = SettingsPanel(config, library)
        self.slots = slots
        self.handlers = []
        self.closed = False

    def register(self):
        for endpoint, method, action in (
            ("index", "GET", self.gallery.index),
            ("settings", "GET", self.settings.read),
            ("settings/save", "POST", self.settings.save),
            ("listing", "POST", self.gallery.listing),
            ("preview", "POST", self.gallery.preview),
            ("upload/<scope>/<category>", "POST", self.gallery.upload),
            ("update", "POST", self.gallery.update),
            ("move", "POST", self.gallery.move),
            ("delete", "POST", self.gallery.delete),
        ):
            handler = self._guard(action, method)
            self.context.register_web_api(
                f"/{self.name}/{endpoint}", handler, [method], "表情包管理"
            )
            self.handlers.append(handler)

    def close(self):
        self.closed = True
        routes = getattr(self.context, "registered_web_apis", None)
        if isinstance(routes, list):
            routes[:] = [route for route in routes if route[1] not in self.handlers]

    def _guard(self, action, method):
        async def handler(**params):
            request = web.request
            if self.closed:
                return web.error_response("请刷新管理页面。", status_code=503)
            if not request.username:
                return web.error_response(
                    "请先登录 AstrBot 管理面板。", status_code=401
                )
            if request.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
                return web.error_response("请从管理面板中操作。", status_code=403)
            try:
                async with self.slots:
                    if method == "GET":
                        result = await asyncio.to_thread(action)
                    elif action == self.gallery.upload:
                        result = await self._upload(**params)
                    else:
                        if (request.content_type or "").split(";", 1)[
                            0
                        ] != "application/json":
                            raise MemeError("请求格式应为 JSON。")
                        raw = await request.body()
                        if len(raw) > 8192:
                            raise MemeError("请求过大。")
                        try:
                            payload = json.loads(raw)
                        except (ValueError, RecursionError) as exc:
                            raise MemeError("请求数据无效。") from exc
                        if not isinstance(payload, dict):
                            raise MemeError("请求数据无效。")
                        result = await asyncio.to_thread(action, payload)
                return web.json_response(result, headers={"Cache-Control": "no-store"})
            except MemeError as exc:
                return web.error_response(str(exc))
            except (sqlite3.Error, OSError) as exc:
                logger.error("[表情包管理] 页面操作失败 (%s)", type(exc).__name__)
                return web.error_response(
                    "图库暂时不可用，请稍后重试。", status_code=500
                )

        return handler

    async def _upload(self, scope: str, category: str):
        # Bridge.upload only takes a file. The category is a single UTF-8 hex path segment.
        if len(category) > 160:
            raise MemeError("分类过长。")
        try:
            name = "" if category == "-" else bytes.fromhex(category).decode("utf-8")
        except ValueError as exc:
            raise MemeError("分类编码无效。") from exc
        files = await web.request.files()
        file = files.get("file")
        if not isinstance(file, web.PluginUploadFile):
            raise MemeError("请选择要上传的图片。")
        limit = self.gallery.library.settings.max_image_bytes
        if file.content_length and file.content_length > limit:
            raise MemeError("图片超过单张大小上限。")
        data = await file.read(limit + 1)
        # Only use the supplied name as a caption, never as a filesystem path.
        label = (
            (file.filename or "").replace("\\", "/").split("/")[-1].rsplit(".", 1)[0]
        )
        return await asyncio.to_thread(self.gallery.upload, scope, name, label, data)
