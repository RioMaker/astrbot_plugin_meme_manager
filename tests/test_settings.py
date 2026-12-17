import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from astrbot_plugin_meme_manager.ai import MemePicker
from astrbot_plugin_meme_manager.library import MIB, Actor, Library, Settings
from astrbot_plugin_meme_manager.media import MemeError
from astrbot_plugin_meme_manager.settings import SettingsPanel


class Config(dict):
    def __init__(self):
        super().__init__(unrelated="private")
        self.save_config = Mock()


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Config()
        self.lib = Library(
            Path(temp.name) / "test.sqlite3", Settings.from_config(self.config)
        )
        self.panel = SettingsPanel(self.config, self.lib)
        self.base = self.panel.read()["values"]

    def save(self, **changes):
        return self.panel.save({"base": self.base, "values": {**self.base, **changes}})

    def test_schema_and_all_runtime_controls(self):
        schema = json.loads(
            (Path(__file__).parents[1] / "_conf_schema.json").read_text("utf8")
        )
        data = self.panel.read()
        self.assertEqual(set(data["fields"]), set(schema))
        self.assertEqual(self.base, {k: v["default"] for k, v in schema.items()})
        self.assertNotIn("unrelated", data["values"])
        self.assertNotIn(self.config["unrelated"], data["values"].values())
        for key, spec in schema.items():
            for field in ("description", "type", "hint", "default"):
                self.assertEqual(data["fields"][key][field], spec[field])
        changed = self.save(
            ai_enabled=False,
            ai_cooldown_seconds=0,
            global_group_commands=True,
            global_private_ai=True,
            admin_only=True,
            max_items=2000,
            max_image_mb=16,
            max_total_mb=10240,
        )
        self.assertEqual(self.lib.settings.as_config(), changed["values"])
        self.assertEqual(self.lib.settings.max_image_bytes, 16 * MIB)
        self.assertEqual(self.lib.settings.max_total_bytes, 10240 * MIB)
        self.assertEqual(self.config["unrelated"], "private")
        self.config.save_config.assert_called_once_with()
        with self.assertRaises(MemeError):
            self.lib.require_write(Actor("group", "member", False))

    def test_invalid_input_does_not_persist_or_apply(self):
        for key, invalid in {
            "ai_enabled": [0, "true", None],
            "admin_only": [1, {}, []],
            "global_private_ai": ["false", 0],
            "global_group_commands": [1],
            "max_items": [0, 2001, 1.0, True],
            "max_image_mb": [0, 17, "5"],
            "max_total_mb": [0, 10241],
            "ai_cooldown_seconds": [-1, 3601, False],
            "unknown": [True],
        }.items():
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaises(MemeError):
                    self.save(**{key: value})
        for payload in (
            {},
            {"base": self.base, "values": {}},
            {"base": self.base, "values": self.base, "extra": True},
        ):
            with self.assertRaises(MemeError):
                self.panel.save(payload)
        self.config.save_config.assert_not_called()
        self.assertEqual(self.lib.settings.as_config(), self.base)

    def test_disk_failure_recovers_config_and_runtime(self):
        self.config["max_items"] = self.base["max_items"]
        previous = dict(self.config)
        self.config.save_config.side_effect = OSError("confidential file path")
        with self.assertRaisesRegex(MemeError, "保存失败") as error:
            self.save(max_items=40, ai_enabled=False)
        self.assertNotIn("confidential", str(error.exception))
        self.assertEqual(dict(self.config), previous)
        self.assertEqual(self.lib.settings.as_config(), self.base)

    def test_stale_forms_and_concurrent_updates(self):
        self.save()
        self.config.save_config.assert_not_called()

        def submit(limit):
            try:
                self.save(max_items=limit)
                return limit
            except MemeError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = list(filter(None, pool.map(submit, [2, 3])))
        self.assertEqual(winners, [self.lib.settings.max_items])
        self.assertEqual(winners, [self.config["max_items"]])
        self.config.save_config.assert_called_once()
        with self.assertRaisesRegex(MemeError, "其他页面"):
            self.save(admin_only=True)

    def test_live_interval_changes_apply_to_current_cooldown(self):
        picker = MemePicker(self.lib)
        with patch("astrbot_plugin_meme_manager.ai.monotonic", return_value=100):
            picker.finish("group")
        with patch("astrbot_plugin_meme_manager.ai.monotonic", return_value=120):
            self.assertFalse(picker.available("group"))
            self.save(ai_cooldown_seconds=10)
            self.assertTrue(picker.available("group"))
