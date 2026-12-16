"""Exercise real AstrBot decorators, message components and the command parser offline."""

import base64
import json
import os
import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image as PILImage


@unittest.skipUnless(find_spec("astrbot"), "需安装 AstrBot 才能运行消息测试")
class CommandTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # AstrBot creates its config during import. Keep all test data isolated.
        root = TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        environment = patch.dict(os.environ, ASTRBOT_ROOT=root.name)
        environment.start()
        cls.addClassCleanup(environment.stop)

        from astrbot.core.star.star_handler import star_handlers_registry
        from astrbot_plugin_meme_manager.main import MemeManager

        cls.plugin_class = MemeManager
        (cls.handler,) = star_handlers_registry.get_handlers_by_module_name(
            MemeManager.__module__
        )
        data = BytesIO()
        PILImage.new("RGB", (50, 30), "gold").save(data, "PNG")
        cls.data = data.getvalue()

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, ASTRBOT_ROOT=folder.name)
        environment.start()
        self.addCleanup(environment.stop)
        self.plugin = self.plugin_class(None, {})

    def event(
        self,
        text,
        *parts,
        user="101",
        group="19",
        bot="900",
        platform="onebot",
        admin=False,
    ):
        from astrbot.api.message_components import Plain
        from astrbot.core.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            Group,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.group = Group(group) if group else None
        msg.self_id = bot
        msg.sender = MessageMember(user, "测试")
        msg.message_id = "122"
        msg.message_str = text
        msg.message = [*parts, Plain(text)]
        meta = PlatformMetadata("aiocqhttp", "offline", platform)
        event = AstrMessageEvent(text, msg, meta, f"{user}_{group}")
        event.is_at_or_wake_command = True
        if admin:
            event.role = "admin"
        return event

    async def run_command(self, text, *parts, **kwargs):
        event = self.event(text, *parts, **kwargs)
        for rule in self.handler.event_filters:
            self.assertTrue(rule.filter(event, {}))
        params = event.get_extra("parsed_params")
        results = [r async for r in self.handler.handler(self.plugin, event, **params)]
        self.assertTrue(event.is_stopped())
        self.assertEqual(len(results), 1)
        return results[0].chain

    async def test_alias_help_and_explicit_trigger(self):
        result = await self.run_command("表情包管理")
        self.assertIn("表情包管理", result[0].text)
        event = self.event("我有好多表情包")
        self.assertFalse(all(f.filter(event, {}) for f in self.handler.event_filters))

    async def test_webui_entry(self):
        from html.parser import HTMLParser

        import yaml
        from astrbot.dashboard.services.plugin_page_service import PluginPageService

        root = Path(__file__).resolve().parents[1]
        ids = []

        class PageParser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if element_id := dict(attrs).get("id"):
                    ids.append(element_id)

        PageParser().feed((root / "views/gallery/index.html").read_text("utf8"))
        self.assertIn("upload", ids)
        self.assertEqual(len(ids), len(set(ids)), "页面中的元素标识必须唯一")
        metadata = yaml.safe_load((root / "metadata.yaml").read_text("utf8"))
        translations = json.loads(
            (root / ".astrbot-plugin/i18n/zh-CN.json").read_text("utf8")
        )
        service = PluginPageService(SimpleNamespace(plugin_store_path=root.parent))
        plugin = SimpleNamespace(
            name=metadata["name"],
            reserved=False,
            root_dir_name=root.name,
            views=[
                SimpleNamespace(**spec, description="") for spec in metadata["views"]
            ],
        )
        pages = await service.serialize_plugin_pages(plugin)
        self.assertEqual([p["name"] for p in pages], ["gallery"])
        self.assertEqual(metadata["views"][0]["title"], "表情包管理")
        self.assertEqual(pages[0].get("target", "plugin_page"), "plugin_page")
        self.assertEqual(
            service.get_by_path(translations, pages[0]["i18n_key"] + ".title"),
            "表情包管理",
        )

    async def test_authenticated_dashboard_round_trip(self):
        import httpx
        from astrbot.api.star import Context
        from astrbot.dashboard.api.plugins import _call_plugin_extension
        from starlette.applications import Starlette
        from starlette.routing import Route

        class TestContext:
            registered_web_apis = []
            register_web_api = Context.register_web_api

        context = TestContext()
        plugin = self.plugin_class(context, {})
        await plugin.initialize()
        self.addAsyncCleanup(plugin.terminate)
        self.assertEqual(len(context.registered_web_apis), 6)

        async def handle(request):
            return await _call_plugin_extension(
                request.path_params["path"], request, username
            )

        app = Starlette(routes=[Route("/{path:path}", handle, methods=["GET", "POST"])])
        app.state.core_lifecycle = SimpleNamespace(star_context=context)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test/astrbot_plugin_meme_manager/",
        ) as client:
            username = None
            self.assertEqual((await client.get("index")).status_code, 401)
            username = "admin"
            self.assertEqual(
                (
                    await client.get("index", headers={"Sec-Fetch-Site": "cross-site"})
                ).status_code,
                403,
            )
            index = await client.get("index")
            self.assertEqual(index.headers["cache-control"], "no-store")
            scope = index.json()["scopes"][0]["key"]
            endpoint = f"upload/{scope}/" + "开心".encode().hex()
            reply = await client.post(
                endpoint, files={"file": ("好耶.png", self.data, "image/png")}
            )
            self.assertEqual(reply.json(), {"id": 1, "label": "好耶", "created": True})
            self.assertEqual(
                (
                    await client.post(endpoint, files={"file": ("bad.png", b"bad")})
                ).status_code,
                400,
            )
            self.assertEqual(
                (await client.post("delete", content=b"{}")).status_code, 400
            )
            listing = (await client.post("listing", json={"scope": scope})).json()
            self.assertEqual(listing["items"][0]["category"], "开心")
            preview = (
                await client.post("preview", json={"scope": scope, "id": 1})
            ).json()
            self.assertEqual(base64.b64decode(preview["src"].split(",")[1]), self.data)
            payload = {"scope": scope, "ids": [1], "category": "猫猫"}
            self.assertEqual(
                (await client.post("update", json=payload)).json()["count"], 1
            )
            self.assertEqual(
                (await client.post("delete", json=payload)).status_code, 400
            )
            self.assertEqual(
                (
                    await client.post("delete", json={**payload, "confirmed": True})
                ).json()["count"],
                1,
            )
        await plugin.terminate()
        self.assertFalse(context.registered_web_apis)

    async def test_admin_only_rejects_before_opening_image(self):
        self.plugin = self.plugin_class(None, {"admin_only": True})
        for command in ("表情包", "表情包 收藏 开心", "表情包 列表"):
            result = await self.run_command(command)
            self.assertIn("管理员", result[0].text)

    async def test_reply_with_framework_preprocessing_and_roundtrip(self):
        from astrbot.api.message_components import Image, Reply
        from astrbot.core.pipeline.preprocess_stage.stage import PreProcessStage

        image = Image.fromBytes(self.data)
        reply = Reply(id="60", chain=[image])
        # Mirror the preprocessing AstrBot runs before invoking a plugin.
        await PreProcessStage()._normalize_image_component(
            self.event("表情包 收藏 好耶", reply), image
        )
        self.assertTrue(Path(image.path).is_file())
        result = await self.run_command("表情包 收藏 好耶 开心 庆祝", reply)
        self.assertIn("已收藏 #1", result[0].text)
        Path(image.path).unlink()
        result = await self.run_command("表情包 搜索 庆祝", user="102")
        self.assertIsInstance(result[0], Image)
        self.assertIn("#1  好耶 开心 庆祝", result[1].text)
        for text in (
            "表情包 发送 #1",
            "表情包 发送 1",
            "表情包 随机 好耶",
            "表情包 随机",
        ):
            sent = await self.run_command(text, user="102")
            self.assertEqual(
                base64.b64decode(sent[0].file.removeprefix("base64://")), self.data
            )

    async def test_separate_private_chats_platforms_and_groups(self):
        from astrbot.api.message_components import Image

        await self.run_command("表情包 添加 猫猫", Image.fromBytes(self.data), group="")
        for changes in (
            {"user": "102", "group": ""},
            {"group": "101"},
            {"group": "", "platform": "another"},
            {"group": "", "bot": "901"},
        ):
            result = await self.run_command("表情包 发送 1", **changes)
            self.assertIn("没有匹配", result[0].text)
        result = await self.run_command("表情包 发送 1", group="")
        self.assertIsInstance(result[0], Image)

    async def test_permissions_and_deletion(self):
        from astrbot.api.message_components import Image

        await self.run_command("表情包 收藏 好", Image.fromBytes(self.data))
        other = await self.run_command("表情包 删除 1", user="102")
        self.assertIn("自己收藏", other[0].text)
        changed = await self.run_command("表情包 编辑 1 早安 猫猫")
        self.assertIn("早安 猫猫", changed[0].text)
        for command in ("编辑 1", "删除 1 2", "删除 -1", "删除 0", "删除 " + "1" * 80):
            invalid = await self.run_command(f"表情包 {command}")
            self.assertNotIn("已删除", invalid[0].text)
        removed = await self.run_command("表情包 删除 1", user="102", admin=True)
        self.assertIn("已删除 #1 早安 猫猫", removed[0].text)
        result = await self.run_command("表情包 列表")
        self.assertIn("还没有收藏", result[0].text)

    async def test_invalid_attachments(self):
        from astrbot.api.message_components import Image

        one = Image.fromBytes(self.data)
        for parts in ([], [one, one], [Image.fromBytes(b"not an image")]):
            invalid = await self.run_command("表情包 收藏 测试", *parts)
            self.assertNotIn("已收藏", invalid[0].text)
        self.assertIn("还没有收藏", (await self.run_command("表情包 列表"))[0].text)
