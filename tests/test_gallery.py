import sqlite3
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from astrbot_plugin_meme_manager.gallery import WEB_SCOPE, Gallery, scope_key
from astrbot_plugin_meme_manager.library import Actor, Library, Settings
from astrbot_plugin_meme_manager.media import MemeError, make_preview
from PIL import Image


def picture(color="red", fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", (24, 32), color).save(out, fmt)
    return out.getvalue()


class GalleryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.sqlite3"
        self.settings = Settings.from_config({"admin_only": True})
        self.actor = Actor('["qq", "123", "group", "999"]', "17", True)
        self.key = scope_key(self.actor.scope)
        self.web = scope_key(WEB_SCOPE)

    def gallery(self):
        return Gallery(Library(self.path, self.settings))

    def test_upgrade_preserves_existing_records_and_id(self):
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE memes (id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL, owner TEXT NOT NULL, label TEXT NOT NULL,
                digest BLOB NOT NULL, preview BLOB NOT NULL, original BLOB NOT NULL,
                UNIQUE(scope,digest))""")
            db.execute(
                "INSERT INTO memes VALUES(?,?,?,?,?,?,?)",
                (
                    23,
                    self.actor.scope,
                    "17",
                    "原标签",
                    b"hash",
                    make_preview(picture()),
                    picture(),
                ),
            )
        db.close()
        self.gallery()
        service = self.gallery()
        self.assertIn(self.key, [s["key"] for s in service.index()["scopes"]])
        row = service.listing({"scope": self.key})["items"][0]
        self.assertEqual((row["category"], row["id"], row["label"]), ("", 23, "原标签"))
        self.assertEqual(service.library.fetch(self.actor, number=23), picture())
        with service.library.connect() as db:
            self.assertEqual(db.execute("SELECT owner FROM memes").fetchone()[0], "17")

    def test_categorize_and_search_from_chat(self):
        service = self.gallery()
        service.library.remember(self.actor)
        self.assertEqual(len(service.index()["scopes"]), 2)
        add = service.upload(self.key, "小猫", "打招呼", picture())
        self.assertTrue(add["created"])
        self.assertFalse(service.upload(self.key, "覆盖", "标签", picture())["created"])
        self.assertEqual(
            service.listing({"scope": self.key, "category": "小猫"})["total"], 1
        )
        self.assertEqual(service.library.fetch(self.actor, keyword="小猫"), picture())
        service.update(
            {"scope": self.key, "ids": [1], "category": "早安", "label": "好耶"}
        )
        self.assertEqual(
            service.library.browse(self.actor, "早安", 1)[0][0][1], "好耶 · 早安"
        )
        service.library.change(self.actor, 1, new_label="好")
        self.assertEqual(
            service.listing({"scope": self.key, "keyword": "早安"})["total"], 1
        )

    def test_scope_mismatch_rolls_back_batch(self):
        service = self.gallery()
        service.library.add(self.actor, "群图", picture())
        service.upload(self.web, "猫", "后台", picture("blue"))
        for method in (service.update, service.delete):
            with self.assertRaises(MemeError):
                method(
                    {
                        "scope": self.key,
                        "ids": [1, 2],
                        "category": "不能改",
                        "confirmed": True,
                    }
                )
        self.assertEqual(
            service.listing({"scope": self.key})["items"][0]["category"], ""
        )
        with self.assertRaises(MemeError):
            service.preview({"scope": self.key, "id": 2})
        with self.assertRaises(MemeError):
            service.upload("invented", "", "bad", picture())

    def test_batch_category_and_confirmed_delete(self):
        service = self.gallery()
        for n in range(25):
            service.upload(self.web, "", f"猫猫 {n}", picture(n))
        self.assertEqual(
            len(service.listing({"scope": self.web, "page": 2})["items"]), 1
        )
        payload = {"scope": self.web, "ids": [1, 2], "category": "小狗"}
        service.update(payload)
        self.assertEqual(
            service.listing({"scope": self.web, "category": "小狗"})["total"], 2
        )
        with self.assertRaises(MemeError):
            service.delete(payload)
        self.assertEqual(service.delete({**payload, "confirmed": True})["count"], 2)
        self.assertEqual(service.listing({"scope": self.web, "page": 2})["page"], 1)

    def test_invalid_values(self):
        service = self.gallery()
        service.upload(self.web, "", "猫", picture())
        for ids in ([], [True], [1, 1], [-1], ["1"], [2**70], list(range(1, 26))):
            with self.assertRaises(MemeError):
                service.delete({"scope": self.web, "ids": ids, "confirmed": True})
        for value in (None, 2, "a" * 21, "全部", []):
            with self.assertRaises(MemeError):
                service.update({"scope": self.web, "ids": [1], "category": value})
        self.assertEqual(service.listing({"scope": self.web})["total"], 1)
