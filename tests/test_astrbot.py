"""Exercise real AstrBot decorators, message components and the command parser offline."""

import asyncio
import base64
import json
import os
import unittest
from copy import copy
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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
        handlers = star_handlers_registry.get_handlers_by_module_name(
            MemeManager.__module__
        )
        (cls.handler,) = (h for h in handlers if h.handler_name == "memes")
        (cls.hook,) = (h for h in handlers if h.handler_name == "prepare_memes")
        data = BytesIO()
        PILImage.new("RGB", (50, 30), "gold").save(data, "PNG")
        cls.data = data.getvalue()

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, ASTRBOT_ROOT=folder.name)
        environment.start()
        self.addCleanup(environment.stop)
        self.configs = {}
        self.context = SimpleNamespace(
            get_config=lambda umo: self.configs.get(
                umo, {"provider_settings": {"enable": True}}
            )
        )
        self.plugin = self.plugin_class(self.context, {})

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

    def tools(self):
        from astrbot.core.agent.tool import ToolSet
        from astrbot.core.provider.register import llm_tools
        from astrbot_plugin_meme_manager.ai import TOOL_NAMES

        tools = ToolSet()
        for name in TOOL_NAMES:
            tool = copy(next(t for t in llm_tools.func_list if t.name == name))
            tool.handler = getattr(self.plugin, name)
            tools.add_tool(tool)
        return tools

    async def prepare(self, event, tools=None):
        from astrbot.api.provider import ProviderRequest

        req = ProviderRequest(prompt=event.message_str)
        req.func_tool = self.tools() if tools is None else tools
        event.send = AsyncMock()
        await self.hook.handler(self.plugin, event, req)
        return req

    async def test_ai_requires_an_eligible_chat_and_both_tools(self):
        from astrbot_plugin_meme_manager.gallery import WEB_SCOPE, Gallery, scope_key
        from astrbot_plugin_meme_manager.main import actor_for

        allowed = self.tools()
        event = self.event("好耶")
        gallery = Gallery(self.plugin.library)
        gallery.upload(scope_key(WEB_SCOPE), "开心", "后台", self.data)
        self.assertFalse((await self.prepare(event, allowed)).func_tool)
        self.assertEqual(len(allowed.tools), 2)
        number, _, _ = self.plugin.library.store(actor_for(event), "好耶", self.data)
        for other in (
            self.event("好耶", group=""),
            self.event("好耶", group="2"),
            self.event("好耶", user="900"),
            self.event("好耶", bot="901"),
            self.event("好耶", platform="other"),
        ):
            self.assertFalse((await self.prepare(other, allowed)).func_tool)
        for names in ([], ["another_plugin"]):
            event.plugins_name = names
            self.assertFalse((await self.prepare(event)).func_tool)
        event.plugins_name = ["*"]
        self.assertTrue((await self.prepare(event)).func_tool)
        for index in (0, 1):
            incomplete = self.tools()
            incomplete.tools[index].active = False
            self.assertFalse((await self.prepare(event, incomplete)).func_tool)
            incomplete.remove_tool(incomplete.tools[index].name)
            self.assertFalse((await self.prepare(event, incomplete)).func_tool)
        self.assertNotIn("好耶", await self.plugin.search_chat_memes(event, "好耶"))
        self.plugin = self.plugin_class(self.context, {"ai_enabled": False})
        self.assertFalse((await self.prepare(event, allowed)).func_tool)
        self.assertEqual(
            self.plugin.library.fetch(actor_for(event), number=number), self.data
        )

    async def test_shared_ai_group_only_no_automatic_collection_or_per_group_copies(
        self,
    ):
        from astrbot.api.message_components import Image
        from astrbot_plugin_meme_manager.gallery import Gallery, scope_key
        from astrbot_plugin_meme_manager.library import GLOBAL_SCOPE

        gallery = Gallery(self.plugin.library)
        key = scope_key(GLOBAL_SCOPE)
        gallery.upload(key, "戳一戳", "握拳 加油", self.data)
        gallery.update(
            {
                "scope": key,
                "ids": [1],
                "category": "戳一戳",
                "aiHint": "朋友冲全良时应援",
            }
        )
        for group in ("19", "20"):
            event = self.event(
                "今天冲全良！", Image.fromBytes(b"not collected"), group=group
            )
            self.assertTrue((await self.prepare(event)).func_tool)
            self.assertIn("握拳", await self.plugin.search_chat_memes(event, "全良"))
            await self.plugin.send_chat_meme(event, "1")
            event.send.assert_awaited_once()
            (image,) = event.send.await_args.args[0].chain
            self.assertEqual(
                base64.b64decode(image.file.removeprefix("base64://")), self.data
            )
        self.assertFalse((await self.prepare(self.event("全良", group=""))).func_tool)
        self.assertFalse((await self.prepare(self.event("全良", group="20"))).func_tool)
        self.assertIn("没有匹配", (await self.run_command("表情包 发送 1"))[0].text)
        with self.plugin.library.connect() as db:
            self.assertEqual(
                db.execute("SELECT scope, length(original) FROM memes").fetchall(),
                [(GLOBAL_SCOPE, len(self.data))],
            )
            self.assertEqual(
                db.execute("SELECT scope FROM libraries").fetchall(), [(GLOBAL_SCOPE,)]
            )

    async def test_disabled_ai_chat_blocks_tools_and_commands_even_after_search(self):
        from astrbot.api.message_components import Image
        from astrbot_plugin_meme_manager.gallery import Gallery, scope_key
        from astrbot_plugin_meme_manager.library import GLOBAL_SCOPE

        self.plugin = self.plugin_class(self.context, {"global_group_commands": True})
        Gallery(self.plugin.library).upload(
            scope_key(GLOBAL_SCOPE), "戳一戳", "鼓掌", self.data
        )
        event = self.event("鼓掌")
        await self.prepare(event)
        self.assertIn("鼓掌", await self.plugin.search_chat_memes(event, "鼓掌"))
        self.configs[event.unified_msg_origin] = {
            "provider_settings": {"enable": False}
        }
        await self.plugin.send_chat_meme(event, "1")
        event.send.assert_not_awaited()
        for config in ({"provider_settings": {"enable": False}}, {}, None):
            self.configs[event.unified_msg_origin] = config
            self.assertFalse((await self.prepare(self.event("鼓掌"))).func_tool)
            for action in ("列表", "发送 1", "随机", "收藏 开心"):
                result = await self.run_command(
                    "表情包 " + action, Image.fromBytes(self.data)
                )
                self.assertIn("未开启 AI 聊天", result[0].text)
        self.assertTrue((await self.prepare(self.event("鼓掌", group="20"))).func_tool)
        self.assertIsInstance(
            (await self.run_command("表情包 发送 1", group="20"))[0], Image
        )

    async def test_ai_filter_preserves_other_tools_and_fails_closed(self):
        from astrbot_plugin_meme_manager.main import actor_for

        event = self.event("辛苦了")
        self.plugin.library.add(actor_for(event), "辛苦了", self.data)
        tools = self.tools()
        unrelated = copy(tools.tools[0])
        unrelated.name = "unrelated"
        tools.add_tool(unrelated)
        with patch.object(self.plugin.picker, "has_candidates", side_effect=OSError):
            req = await self.prepare(event, tools)
        self.assertEqual(req.func_tool.tools, [unrelated])
        self.assertEqual(len(tools.tools), 3)
        self.assertNotIn("辛苦了", await self.plugin.search_chat_memes(event, "辛苦了"))
        event.platform_meta.name = "webchat"
        self.assertEqual(
            (await self.prepare(event, tools)).func_tool.tools, [unrelated]
        )
        event.send.assert_not_awaited()

    async def test_ai_via_framework_executor(self):
        from astrbot_plugin_meme_manager.gallery import Gallery, scope_key
        from astrbot_plugin_meme_manager.main import actor_for

        if find_spec("astrbot.core.astr_agent_runtime"):
            from astrbot.core.astr_agent_runtime.tool_executor import (
                FunctionToolExecutor,
            )
        else:
            from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor

        event = self.event("熬了三天，终于通关啦！")
        actor = actor_for(event)
        self.plugin.library.add(actor, "好耶", self.data)
        Gallery(self.plugin.library).update(
            {
                "scope": scope_key(actor.scope),
                "ids": [1],
                "category": "小猫",
                "aiHint": "通关后庆祝",
            }
        )
        second = BytesIO()
        PILImage.new("RGB", (50, 30), "silver").save(second, "PNG")
        self.plugin.library.add(actor, "生日庆祝 开心", second.getvalue())
        req = await self.prepare(event)
        self.assertEqual(req.prompt, event.message_str)
        ctx = SimpleNamespace(
            context=SimpleNamespace(event=event), tool_call_timeout=10
        )

        async def execute(name, **params):
            tool = req.func_tool.get_tool(name)
            self.assertEqual(set(tool.parameters["properties"]), set(params))
            results = [
                r async for r in FunctionToolExecutor.execute(tool, ctx, **params)
            ]
            self.assertEqual(len(results), 1)
            return results[0].content[0].text

        response = await execute("search_chat_memes", query="开心 庆祝")
        self.assertEqual(
            json.loads(response),
            [
                {"id": "2", "label": "生日庆祝 开心", "category": "", "scene": ""},
                {"id": "1", "label": "好耶", "category": "小猫", "scene": "通关后庆祝"},
            ],
        )
        # The chat model can choose the most fitting scene even if it ranked second.
        event.send.assert_not_awaited()
        sent = await execute("send_chat_meme", meme_id="1")
        self.assertIn("已发送", sent)
        event.send.assert_awaited_once()
        (image,) = event.send.await_args.args[0].chain
        self.assertEqual(
            base64.b64decode(image.file.removeprefix("base64://")), self.data
        )
        self.assertFalse(event.is_stopped())

    async def test_ai_search_and_send_are_bound_to_a_single_event(self):
        from astrbot_plugin_meme_manager.main import actor_for

        event = self.event("终于过了")
        self.plugin.library.add(actor_for(event), "好耶 庆祝", self.data)
        other = self.event("我也过了", user="102")
        for e in (event, other):
            await self.prepare(e)
        self.assertEqual(await self.plugin.search_chat_memes(event, "困惑"), "[]")
        await self.plugin.send_chat_meme(event, "1")
        matches = json.loads(await self.plugin.search_chat_memes(event, "开心 庆祝"))
        self.assertEqual(
            matches, [{"id": "1", "label": "好耶 庆祝", "category": "", "scene": ""}]
        )
        self.assertNotIn("好耶", await self.plugin.search_chat_memes(event, "好耶"))
        await self.plugin.send_chat_meme(other, "1")
        await self.plugin.send_chat_meme(event, "2")
        await self.plugin.send_chat_meme(event, "../1")
        event.send.assert_not_awaited()
        other.send.assert_not_awaited()
        event.message_obj.sender.user_id = "202"
        await self.plugin.send_chat_meme(event, "1")
        event.send.assert_not_awaited()
        event.message_obj.sender.user_id = "101"
        event.stop_event()
        await self.plugin.send_chat_meme(event, "1")
        event.send.assert_not_awaited()

    async def test_ai_rechecks_eligibility_before_sending(self):
        from astrbot_plugin_meme_manager.gallery import Gallery, scope_key
        from astrbot_plugin_meme_manager.main import actor_for

        event = self.event("终于过了")
        actor = actor_for(event)
        self.plugin.library.add(actor, "庆祝", self.data)
        gallery = Gallery(self.plugin.library)
        payload = {"scope": scope_key(actor.scope), "ids": [1], "category": ""}
        await self.prepare(event)
        await self.plugin.search_chat_memes(event, "庆祝")
        gallery.update({**payload, "aiAllowed": False})
        await self.plugin.send_chat_meme(event, "1")
        self.assertFalse((await self.prepare(self.event("庆祝"))).func_tool)
        self.assertEqual(self.plugin.library.fetch(actor, number=1), self.data)
        gallery.update({**payload, "aiAllowed": True, "aiHint": "生日庆祝"})
        await self.plugin.send_chat_meme(event, "1")
        await self.plugin.search_chat_memes(event, "生日")
        self.plugin.library.change(actor, 1, new_label=None)
        await self.plugin.send_chat_meme(event, "1")
        event.send.assert_not_awaited()

    async def test_ai_concurrent_calls_and_per_chat_cooldown(self):
        from astrbot_plugin_meme_manager.main import actor_for

        events = [self.event("庆祝", user=u) for u in ("10", "11")]
        self.plugin.library.add(actor_for(events[0]), "庆祝", self.data)
        for e in events:
            await self.prepare(e)
            await self.plugin.search_chat_memes(e, "庆祝")

        async def send(e):
            return await self.plugin.send_chat_meme(e, "1")

        with patch("astrbot_plugin_meme_manager.ai.monotonic", return_value=5):
            await asyncio.gather(send(events[0]), send(events[1]), send(events[0]))
            self.assertEqual(sum(e.send.await_count for e in events), 1)
            self.assertFalse((await self.prepare(self.event("庆祝"))).func_tool)
            private = self.event("庆祝", group="")
            self.plugin.library.add(actor_for(private), "庆祝", self.data)
            self.assertTrue((await self.prepare(private)).func_tool)
        with patch("astrbot_plugin_meme_manager.ai.monotonic", return_value=65):
            self.assertTrue((await self.prepare(self.event("庆祝"))).func_tool)

    async def test_ai_no_retry_on_uncertain_delivery_even_with_zero_cooldown(self):
        from astrbot_plugin_meme_manager.main import actor_for

        self.plugin = self.plugin_class(self.context, {"ai_cooldown_seconds": 0})
        event = self.event("早安", group="")
        self.plugin.library.add(actor_for(event), "早安", self.data)
        await self.prepare(event)
        await self.plugin.search_chat_memes(event, "早安")
        event.send.side_effect = TimeoutError("sensitive adapter message")
        reply = await self.plugin.send_chat_meme(event, "1")
        self.assertNotIn("sensitive", reply)
        await self.plugin.send_chat_meme(event, "1")
        event.send.assert_awaited_once()
        self.assertTrue((await self.prepare(self.event("早安", group=""))).func_tool)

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
        self.assertIn("settingsOpen", ids)
        self.assertIn("settingsDialog", ids)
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
        from astrbot.api import AstrBotConfig
        from astrbot.api.star import Context
        from astrbot.dashboard.api.plugins import _call_plugin_extension
        from starlette.applications import Starlette
        from starlette.routing import Route

        class TestContext:
            registered_web_apis = []
            register_web_api = Context.register_web_api

        context = TestContext()
        schema = json.loads(
            (Path(__file__).parents[1] / "_conf_schema.json").read_text("utf8")
        )
        path = Path(os.environ["ASTRBOT_ROOT"]) / "test_config.json"
        config = AstrBotConfig(config_path=str(path), schema=schema)
        plugin = self.plugin_class(context, config)
        await plugin.initialize()
        self.addAsyncCleanup(plugin.terminate)
        self.assertEqual(len(context.registered_web_apis), 9)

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
            self.assertEqual((await client.get("settings")).status_code, 401)
            self.assertEqual(
                (await client.post("settings/save", json={})).status_code, 401
            )
            username = "admin"
            preferences = await client.get("settings")
            self.assertEqual(preferences.headers["cache-control"], "no-store")
            original = preferences.json()["values"]
            self.assertEqual(
                original, {key: field["default"] for key, field in schema.items()}
            )
            updated = {
                **original,
                "ai_enabled": False,
                "max_items": 99,
                "global_private_ai": True,
                "max_image_mb": 2,
            }
            changes = {"values": updated, "base": original}
            rejected = await client.post(
                "settings/save", json=changes, headers={"Sec-Fetch-Site": "cross-site"}
            )
            self.assertEqual(rejected.status_code, 403)
            self.assertEqual(
                (await client.post("settings/save", json={"values": {}})).status_code,
                400,
            )
            saved = await client.post("settings/save", json=changes)
            self.assertEqual(saved.json(), {"values": updated})
            self.assertEqual(plugin.library.settings.as_config(), updated)
            reloaded = AstrBotConfig(config_path=str(path), schema=schema)
            self.assertEqual(dict(reloaded), updated)
            self.assertEqual(
                (await client.post("settings/save", json=changes)).status_code, 400
            )
            self.assertEqual((await client.get("settings")).json()["values"], updated)
            self.assertEqual((await client.get("index")).json()["maxItems"], 99)
            self.assertFalse((await client.get("index")).json()["aiEnabled"])
            # Edits in the standard form must be visible when settings are reopened.
            config.save_config(original)
            self.assertEqual((await client.get("settings")).json()["values"], original)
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
            target = listing["moveTarget"]
            move = {"scope": scope, "target": target, "ids": [1]}
            self.assertEqual((await client.post("move", json=move)).status_code, 400)
            self.assertEqual(
                (await client.post("move", json={**move, "confirmed": True})).json(),
                {"count": 1},
            )
            shared = (await client.post("listing", json={"scope": target})).json()
            self.assertTrue(shared["shared"])
            self.assertEqual(shared["items"][0]["id"], 1)
            self.assertEqual(
                (
                    await client.post(
                        "move",
                        json={
                            "scope": target,
                            "target": scope,
                            "confirmed": True,
                            "ids": [1],
                        },
                    )
                ).json(),
                {"count": 1},
            )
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
        self.plugin = self.plugin_class(self.context, {"admin_only": True})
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
