"""Edit the same AstrBotConfig object as the plugin list's configuration form."""

import json
from pathlib import Path
from threading import Lock

from .library import LIMITS, Library, Settings
from .media import MemeError


class SettingsPanel:
    def __init__(self, config, library: Library):
        self.config = config
        self.library = library
        self.lock = Lock()
        schema = json.loads(
            Path(__file__).with_name("_conf_schema.json").read_text("utf-8-sig")
        )
        self.fields = {}
        for key in library.settings.as_config():
            field = {
                k: schema[key][k] for k in ("type", "description", "hint", "default")
            }
            if key in LIMITS:
                field["min"], field["max"] = LIMITS[key]
            self.fields[key] = field

    def read(self):
        with self.lock:
            return {
                "fields": self.fields,
                "values": Settings.from_config(self.config).as_config(),
            }

    def _validate(self, values):
        if not isinstance(values, dict) or values.keys() != self.fields.keys():
            raise MemeError("设置项目不完整或有未知选项，请重新打开设置。")
        for key, value in values.items():
            field = self.fields[key]
            title = field["description"]
            if key in LIMITS:
                minimum, maximum = LIMITS[key]
                if type(value) is not int or not minimum <= value <= maximum:
                    raise MemeError(f"「{title}」须为 {minimum} 至 {maximum} 的整数。")
            elif type(value) is not bool:
                raise MemeError(f"「{title}」只能选择开启或关闭。")

    def save(self, payload: dict):
        if payload.keys() != {"base", "values"}:
            raise MemeError("设置请求无效，请重新打开设置。")
        values = payload["values"]
        self._validate(values)
        self._validate(payload["base"])
        with self.lock:
            current = Settings.from_config(self.config).as_config()
            if current != payload["base"]:
                raise MemeError("设置已在其他页面更改。请关闭并重新打开设置后再试。")
            if values != current:
                persist = getattr(self.config, "save_config", None)
                if not callable(persist):
                    raise MemeError("当前无法写入插件配置，请重新加载插件。")
                # AstrBot updates its in-memory dict before writing the file.
                old = dict(self.config)
                try:
                    self.config.update(values)
                    persist()
                except (OSError, TypeError, ValueError, RuntimeError) as exc:
                    for key in values:
                        if key in old:
                            self.config[key] = old[key]
                        else:
                            self.config.pop(key, None)
                    raise MemeError(
                        "保存失败，请检查插件配置文件的写入权限后重试。"
                    ) from exc
            self.library.settings = Settings.from_config(self.config)
            return {"values": self.library.settings.as_config()}
