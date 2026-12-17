import sqlite3
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from astrbot_plugin_meme_manager.ai import MemePicker, keywords
from astrbot_plugin_meme_manager.gallery import WEB_SCOPE, Gallery, scope_key
from astrbot_plugin_meme_manager.library import GLOBAL_SCOPE, Actor, Library, Settings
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
        self.shared = scope_key(GLOBAL_SCOPE)

    def gallery(self):
        return Gallery(Library(self.path, self.settings))

    def test_shared_rows_keep_ids_bytes_and_revoke_immediately(self):
        service = self.gallery()
        picker = MemePicker(service.library)
        service.upload(self.web, "戳一戳", "鼓掌", picture())
        service.upload(self.web, "戳一戳", "后台", picture("blue"))
        self.assertFalse(picker.has_candidates(self.actor.scope))
        move = {"scope": self.web, "target": self.shared, "ids": [1], "confirmed": True}
        self.assertEqual(service.move(move), {"count": 1})
        service.update(
            {
                "scope": self.shared,
                "ids": [1],
                "category": "戳一戳",
                "aiHint": "夸夸努力的朋友",
            }
        )
        self.assertEqual(service.listing({"scope": self.web})["total"], 1)
        view = service.listing({"scope": self.shared, "keyword": "夸夸"})
        self.assertTrue(view["shared"])
        self.assertEqual(view["items"][0]["id"], 1)
        self.assertEqual(view["used"], len(picture()) + len(picture("blue")))
        for chat in [self.actor.scope, '["another","321","group","888"]']:
            self.assertTrue(picker.has_candidates(chat))
            (candidate,) = picker.search(chat, "夸夸")
            self.assertEqual(picker.original(chat, candidate), picture())
            self.assertFalse(picker.search(chat, "后台"))
        for other in [
            WEB_SCOPE,
            GLOBAL_SCOPE,
            '["qq","123","private","999"]',
            '["group"]',
            "group",
        ]:
            self.assertFalse(picker.has_candidates(other))
            self.assertFalse(picker.search(other, "夸夸"))
            with self.assertRaises(MemeError):
                picker.original(other, candidate)
        service.update(
            {"scope": self.shared, "ids": [1], "category": "戳一戳", "aiAllowed": False}
        )
        self.assertFalse(picker.has_candidates(self.actor.scope))
        with self.assertRaises(MemeError):
            picker.original(self.actor.scope, candidate)
        service.update(
            {"scope": self.shared, "ids": [1], "category": "戳一戳", "aiAllowed": True}
        )
        service.move({**move, "scope": self.shared, "target": self.web})
        with self.assertRaises(MemeError):
            picker.original(self.actor.scope, candidate)
        self.assertEqual(service.listing({"scope": self.web})["total"], 2)

    def test_shared_read_permissions_are_independent_and_never_grant_write(self):
        service = self.gallery()
        service.upload(self.shared, "问好", "嗨", picture())
        service.library.remember(self.actor)
        private = Actor('["qq","123","private","999"]', "17", True)
        for actor in (self.actor, private):
            with self.assertRaises(MemeError):
                service.library.fetch(actor, number=1)
        self.settings = replace(self.settings, global_group_commands=True)
        service = self.gallery()
        self.assertEqual(service.library.browse(self.actor, "嗨", 1)[1], 1)
        self.assertEqual(service.library.fetch(self.actor, number=1), picture())
        self.assertEqual(service.library.fetch(self.actor, keyword="问好"), picture())
        self.assertFalse(MemePicker(service.library).has_candidates(private.scope))
        with self.assertRaises(MemeError):
            service.preview({"scope": self.key, "id": 1})
        with self.assertRaises(MemeError):
            service.library.fetch(private, number=1)
        for label in (None, "改图"):
            with self.assertRaises(MemeError):
                service.library.change(self.actor, 1, new_label=label)
        self.settings = replace(
            self.settings, global_group_commands=False, global_private_ai=True
        )
        service = self.gallery()
        self.assertTrue(MemePicker(service.library).has_candidates(private.scope))
        with self.assertRaises(MemeError):
            service.library.fetch(private, number=1)
        with self.assertRaises(MemeError):
            service.library.fetch(self.actor, number=1)

    def test_shared_move_checks_boundaries_quota_duplicates_and_rolls_back(self):
        service = self.gallery()
        service.upload(self.web, "", "01", picture())
        service.upload(self.web, "", "02", picture("blue"))
        service.upload(self.shared, "", "03", picture("blue"))
        service.library.add(self.actor, "群聊", picture("green"))
        move = {
            "scope": self.web,
            "target": self.shared,
            "ids": [1, 2],
            "confirmed": True,
        }
        for patch in (
            {},
            {"confirmed": False},
            {"ids": [1, 4]},
            {"scope": self.key, "ids": [4]},
            {"target": self.key, "ids": [1]},
            {"target": self.web},
        ):
            with self.assertRaises(MemeError):
                service.move({**move, **patch})
        self.settings = replace(self.settings, max_items=1)
        with self.assertRaisesRegex(MemeError, "容量"):
            self.gallery().move({**move, "ids": [1]})
        self.assertEqual(service.listing({"scope": self.web})["total"], 2)
        self.assertEqual(service.listing({"scope": self.shared})["total"], 1)
        self.assertEqual(service.listing({"scope": self.key})["total"], 1)

    def test_same_image_in_group_and_shared_is_suggested_once_local_first(self):
        service = self.gallery()
        service.library.add(self.actor, "开心 本群", picture())
        service.upload(self.shared, "", "开心 全局", picture())
        service.upload(self.shared, "", "开心 共享", picture("blue"))
        candidates = MemePicker(service.library).search(self.actor.scope, "开心")
        self.assertEqual([c.label for c in candidates], ["开心 本群", "开心 共享"])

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
        self.assertEqual((row["aiAllowed"], row["aiHint"]), (True, ""))
        picker = MemePicker(service.library)
        (selected,) = picker.search(self.actor.scope, "原标签")
        self.assertEqual(picker.original(self.actor.scope, selected), picture())
        self.assertEqual(service.library.fetch(self.actor, number=23), picture())
        with service.library.connect() as db:
            self.assertEqual(db.execute("SELECT owner FROM memes").fetchone()[0], "17")

    def test_categorize_and_search_from_chat(self):
        service = self.gallery()
        service.library.remember(self.actor)
        self.assertEqual(len(service.index()["scopes"]), 3)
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

    def test_ai_metadata_roundtrip_and_batch_preserves_preferences(self):
        service = self.gallery()
        service.library.add(self.actor, "猫猫", picture())
        service.library.add(self.actor, "小狗", picture("green"))
        payload = {"scope": self.key, "ids": [1], "category": "心情"}
        service.update(
            {**payload, "label": "猫", "aiHint": " 比赛\n  通关 ", "aiAllowed": False}
        )
        service.update({**payload, "ids": [1, 2], "category": "庆祝"})
        service = self.gallery()
        view = service.listing({"scope": self.key, "keyword": "通关"})
        self.assertTrue(view["chat"])
        self.assertFalse(service.listing({"scope": self.web})["chat"])
        (item,) = view["items"]
        self.assertEqual(
            (item["aiAllowed"], item["aiHint"], item["category"]),
            (False, "比赛 通关", "庆祝"),
        )
        picker = MemePicker(service.library)
        self.assertEqual(picker.search(self.actor.scope, "通关"), [])
        self.assertEqual(
            [m.label for m in picker.search(self.actor.scope, "庆祝")], ["小狗"]
        )
        self.assertEqual(service.library.fetch(self.actor, number=1), picture())
        for invalid in (
            {"aiHint": "1" * 81},
            {"aiHint": False},
            {"aiAllowed": 1},
            {"aiAllowed": "false"},
            {"aiHint": "test", "ids": [1, 2]},
        ):
            with self.assertRaises(MemeError):
                service.update({**payload, **invalid})
        self.assertFalse(
            service.listing({"scope": self.key, "keyword": "通关"})["items"][0][
                "aiAllowed"
            ]
        )

    def test_ai_shortlist_ranks_matches_limits_data_and_never_falls_back_to_random(
        self,
    ):
        service = self.gallery()
        service.library.add(self.actor, "好耶 Happy", picture())
        service.upload(self.web, "好耶", "Happy 后台", picture())
        for n in range(8):
            service.upload(self.key, "好耶", "猫" + str(n), picture(n))
        picker = MemePicker(service.library)
        found = picker.search(self.actor.scope, "好耶，HAPPY 好耶")
        self.assertEqual(len(found), 6)
        self.assertEqual(found[0].label, "好耶 Happy")
        self.assertFalse(any("后台" in item.label for item in found))
        self.assertEqual(picker.search(self.actor.scope, "再见"), [])
        self.assertEqual(picker.search(self.actor.scope, "%_"), [])
        self.assertEqual(picker.search("other", "好耶"), [])
        for bad in (None, True, "", "、 ,", "1 2 3 4 5 6", "a" * 101):
            with self.assertRaises(MemeError):
                keywords(bad)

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
