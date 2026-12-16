import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from astrbot_plugin_meme_manager.library import Actor, Library, Settings
from astrbot_plugin_meme_manager.media import (
    MemeError,
    contact_sheet,
    make_preview,
    read_image,
)
from PIL import Image


def picture(color=0, fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", (24, 32), color).save(out, fmt)
    return out.getvalue()


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memes.sqlite3"
        self.settings = Settings.from_config({})
        self.library = Library(self.path, self.settings)
        self.me = Actor("group1", "alice", False)
        self.other = Actor("group1", "bob", False)
        self.admin = Actor("group1", "admin", True)
        self.elsewhere = Actor("group2", "admin", True)

    def test_persistent_and_deduplicated(self):
        data = picture()
        self.library.add(self.me, "好耶 开心", data)
        reopened = Library(self.path, self.settings)
        self.assertIn("已经收藏", reopened.add(self.other, "改掉", data))
        rows, count, pages = reopened.browse(self.other, "开心", 1)
        self.assertEqual((rows[0][:2], count, pages), ((1, "好耶 开心"), 1, 1))
        self.assertEqual(reopened.fetch(self.other, number=1), data)
        with self.assertRaises(MemeError):
            reopened.change(self.other, 1, new_label=None)

    def test_even_admin_cannot_cross_scopes(self):
        self.library.add(self.me, "群一", picture())
        with self.assertRaises(MemeError):
            self.library.browse(self.elsewhere, "", 1)
        with self.assertRaises(MemeError):
            self.library.fetch(self.elsewhere, number=1)
        with self.assertRaises(MemeError):
            self.library.fetch(self.elsewhere, keyword="")
        with self.assertRaises(MemeError):
            self.library.change(self.elsewhere, 1, new_label=None)
        self.library.add(self.elsewhere, "群二", picture())
        self.assertEqual(self.library.browse(self.me, "", 1)[1], 1)

    def test_edit_and_delete_permissions(self):
        self.library.add(self.me, "好耶", picture())
        with self.assertRaises(MemeError):
            self.library.change(self.other, 1, new_label="坏了")
        self.library.change(self.me, 1, new_label="开心  Happy")
        self.assertEqual(self.library.fetch(self.other, keyword="HAPPY"), picture())
        self.library.change(self.admin, 1, new_label=None)
        with self.assertRaises(MemeError):
            self.library.fetch(self.me, number=1)
        self.assertIn("#2", self.library.add(self.me, "新图", picture()))

    def test_admin_only_allows_read(self):
        library = Library(self.path, replace(self.settings, admin_only=True))
        with self.assertRaises(MemeError):
            library.add(self.me, "开心", picture())
        library.add(self.admin, "开心", picture())
        self.assertEqual(library.fetch(self.me, number=1), picture())
        with self.assertRaises(MemeError):
            library.change(self.me, 1, new_label=None)

    def test_pagination_and_preview_sheet(self):
        for i in range(10):
            self.library.add(self.me, f"猫猫 {i}", picture(i))
        rows, count, pages = self.library.browse(self.other, "猫", 2)
        self.assertEqual([r[0] for r in rows], [2, 1])
        self.assertEqual((count, pages), (10, 2))
        with Image.open(BytesIO(contact_sheet(rows))) as sheet:
            self.assertEqual(sheet.format, "JPEG")
            self.assertGreater(sheet.width, sheet.height)
        for page in (0, 3):
            with self.assertRaises(MemeError):
                self.library.browse(self.other, "", page)
        with self.assertRaises(MemeError):
            self.library.browse(self.other, "%", 1)

    def test_concurrent_adds_enforce_quota(self):
        library = Library(self.path, replace(self.settings, max_items=1))

        def collect(index):
            try:
                return library.add(self.me, "图", picture(index))
            except MemeError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(collect, range(4)))
        self.assertEqual(sum("已满" in s for s in replies), 3)
        self.assertEqual(library.browse(self.me, "", 1)[1], 1)
        library.add(self.elsewhere, "另一群", picture())

    def test_total_capacity_recovers_after_delete(self):
        data = picture()
        library = Library(self.path, replace(self.settings, max_total_bytes=len(data)))
        library.add(self.me, "好", data)
        self.assertIn("已经收藏", library.add(self.me, "好", data))
        with self.assertRaisesRegex(MemeError, "总容量"):
            library.add(self.elsewhere, "满", data)
        library.change(self.me, 1, new_label=None)
        library.add(self.elsewhere, "好", data)

    def test_limits_and_invalid_content(self):
        library = Library(self.path, replace(self.settings, max_image_bytes=10))
        with self.assertRaisesRegex(MemeError, "大小"):
            library.add(self.me, "太大", picture())
        for label in (" ", "x" * 49):
            with self.assertRaises(MemeError):
                self.library.add(self.me, label, picture())
        for data in (b"", b"invalid", picture()[:27], b"<svg/>"):
            with self.assertRaises(MemeError):
                self.library.add(self.me, "损坏", data)
        with self.assertRaises(MemeError):
            self.library.fetch(self.me)

    def test_preserves_original_animation(self):
        out = BytesIO()
        frames = [Image.new("RGB", (16, 20), color) for color in ("red", "blue")]
        frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], duration=80)
        self.library.add(self.me, "动图", out.getvalue())
        original = self.library.fetch(self.other, number=1)
        self.assertEqual(original, out.getvalue())
        with Image.open(BytesIO(original)) as gif:
            self.assertEqual(gif.n_frames, 2)

    def test_file_sources_and_byte_limits(self):
        root = self.path.parent / "temp"
        root.mkdir()
        image = root / "media_image_42"
        image.write_bytes(b"xxx")
        self.assertEqual(read_image(str(image), root, 3), b"xxx")
        self.assertEqual(read_image("base64://eHh4", root, 3), b"xxx")
        for source in (
            str(self.path),
            str(root / ".." / self.path.name),
            str(root),
            str(root / "missing"),
            "https://example.org/image",
            "file:///other",
            "base64://%",
            "base64://eHh4",
            str(image),
        ):
            with self.subTest(source=source), self.assertRaises(MemeError):
                read_image(source, root, 2)

    def test_supported_image_formats(self):
        for fmt in ("PNG", "JPEG", "GIF", "WEBP"):
            with self.subTest(fmt=fmt):
                with Image.open(BytesIO(make_preview(picture(fmt=fmt)))) as image:
                    self.assertEqual(image.size, (160, 160))

    def test_schema_defaults(self):
        schema = Path(__file__).resolve().parents[1] / "_conf_schema.json"
        config = {
            k: v["default"] for k, v in json.loads(schema.read_text("utf-8")).items()
        }
        self.assertEqual(Settings.from_config(config), self.settings)
        self.assertEqual(Settings.from_config({"max_items": -5}).max_items, 1)
        self.assertEqual(Settings.from_config({"max_items": "n/a"}), self.settings)
