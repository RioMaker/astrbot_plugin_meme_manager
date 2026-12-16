"""表情包管理 · QQ / OneBot command adapter."""

import asyncio
import json
import re
import sqlite3
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Plain, Reply
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.star.filter.command import GreedyStr
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

from .admin import GalleryAPI
from .library import Actor, Library, Settings, checked_label
from .media import MemeError, contact_sheet, read_image

PLUGIN_NAME = "astrbot_plugin_meme_manager"
HELP = """表情包管理
回复图片或随指令附一张图
/表情包 收藏 好耶 开心 庆祝
/表情包 列表 [页码]
/表情包 搜索 开心 [页码]
/表情包 发送 12
/表情包 随机 [关键词]
/表情包 编辑 12 好耶 开心
/表情包 删除 12
本群共享，私聊独立。"""


def actor_for(event: AstrMessageEvent) -> Actor:
    platform, bot = event.get_platform_id(), event.get_self_id()
    user, group = event.get_sender_id(), event.get_group_id()
    private = event.is_private_chat()
    if not platform or not bot or not user or (not private and not group):
        raise MemeError("无法确认当前会话，请在 QQ 群聊或私聊中使用。")
    # AstrBot's unique-session setting can add a sender dimension to a group UMO.
    scope = (
        [platform, bot, "private", user] if private else [platform, bot, "group", group]
    )
    return Actor(json.dumps(scope), user, event.is_admin())


def image_source(event: AstrMessageEvent) -> str:
    chain = event.get_messages()
    images = [part for part in chain if isinstance(part, Image)]
    if not images:
        images = [
            part
            for reply in chain
            if isinstance(reply, Reply)
            for part in reply.chain or []
            if isinstance(part, Image)
        ]
    if len(images) != 1:
        raise MemeError("请附一张图片或回复含单张图片的消息，发送 /表情包 收藏 好耶")
    image = images[0]
    return image.path or image.url or image.file or ""


def positive_number(value: str, kind: str = "编号") -> int:
    if kind == "编号":
        value = value.removeprefix("#")
    if not re.fullmatch("[1-9][0-9]{0,17}", value):
        raise MemeError(f"请填写有效的{kind}，例如 1。")
    return int(value)


class MemeManager(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        settings = Settings.from_config(config)
        self.library = Library(
            StarTools.get_data_dir(PLUGIN_NAME) / "memes.sqlite3", settings
        )
        self.temp_dir = Path(get_astrbot_temp_path())
        self.media_slots = asyncio.Semaphore(2)
        self.gallery = GalleryAPI(context, PLUGIN_NAME, self.library, self.media_slots)

    async def initialize(self):
        self.gallery.register()

    async def terminate(self):
        self.gallery.close()

    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    @filter.command("表情包", alias={"表情包管理"})
    async def memes(self, event: AstrMessageEvent, args: GreedyStr):
        """收藏、浏览和发送当前群聊或私聊的表情包。"""
        event.stop_event()
        try:
            result = await self._handle(event, args.strip())
        except MemeError as exc:
            result = event.plain_result(str(exc))
        except (sqlite3.Error, OSError) as exc:
            logger.error("[表情包管理] 处理指令失败 (%s)", type(exc).__name__)
            result = event.plain_result("暂时无法处理表情包，请稍后重试或联系管理员。")
        yield result

    async def _handle(self, event: AstrMessageEvent, args: str):
        action, _, rest = args.partition(" ")
        actor = actor_for(event)
        if action in {"", "帮助", "help"}:
            await asyncio.to_thread(self.library.remember, actor)
            permissions = (
                "仅 AstrBot 管理员可以收藏、编辑和删除。"
                if self.library.settings.admin_only
                else "收藏者和 AstrBot 管理员可编辑、删除。"
            )
            return event.plain_result(HELP + permissions)
        if action in {"收藏", "添加"}:
            self.library.require_write(actor)
            label = checked_label(rest)
            source = image_source(event)
            async with self.media_slots:
                image = await asyncio.to_thread(
                    read_image,
                    source,
                    self.temp_dir,
                    self.library.settings.max_image_bytes,
                )
                reply = await asyncio.to_thread(self.library.add, actor, label, image)
            return event.plain_result(reply)

        if action in {"列表", "搜索"}:
            keyword, page_text = "", rest
            if action == "搜索":
                keyword, _, page_text = rest.partition(" ")
                if not keyword:
                    raise MemeError("请填写搜索关键词，例如 /表情包 搜索 开心")
            page = positive_number(page_text or "1", "页码")
            async with self.media_slots:
                rows, count, pages = await asyncio.to_thread(
                    self.library.browse, actor, keyword, page
                )
                sheet = await asyncio.to_thread(contact_sheet, rows)
            lines = [f"表情包 · 共 {count} 张 · 第 {page}/{pages} 页"]
            lines.extend(f"#{number}  {label}" for number, label, _ in rows)
            lines.append(f"发送用 /表情包 发送 {rows[0][0]}")
            if page < pages:
                command = f"搜索 {keyword}" if keyword else "列表"
                lines.append(f"下一页 /表情包 {command} {page + 1}")
            return event.chain_result([Image.fromBytes(sheet), Plain("\n".join(lines))])

        if action in {"发送", "随机"}:
            number = positive_number(rest) if action == "发送" else None
            async with self.media_slots:
                image = await asyncio.to_thread(
                    self.library.fetch,
                    actor,
                    number=number,
                    keyword=rest if number is None else "",
                )
                return event.chain_result([Image.fromBytes(image)])

        if action in {"编辑", "删除"}:
            value, _, label = rest.partition(" ")
            number = positive_number(value)
            if action == "删除" and label:
                raise MemeError("每次只能删除一个编号，例如 /表情包 删除 12")
            reply = await asyncio.to_thread(
                self.library.change,
                actor,
                number,
                new_label=label if action == "编辑" else None,
            )
            return event.plain_result(reply)

        raise MemeError("未识别的表情包指令。发送 /表情包 查看用法。")
