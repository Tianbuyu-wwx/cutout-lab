"""Offline, isolated tests for library approvals, conflicts and portability."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from library import Library, StaleRevision
from library_import import flag_conflicts, preview


def icon(color="orange"):
    image = Image.new("RGBA", (96, 96))
    ImageDraw.Draw(image).ellipse((12, 20, 84, 76), color)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


class LibraryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="素材库 旧版 ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "旧版" / "library.sqlite3"
        self.lib = Library(self.path)
        self.first = self.lib.snapshot()["revision"]
        self.zip = self.root / "迁移 🐟.zip"

    def change(self, op, **data):
        return self.lib.apply(op, data, self.lib.snapshot()["revision"])

    def test_intake_is_unapproved_and_images_are_snapshots(self):
        src = self.root / "图标"
        src.mkdir()
        first = icon()
        (src / "屏幕截图 123.png").write_bytes(first)
        (src / "names.csv").write_text("文件名,名称,类别,编号\n屏幕截图 123.png,甲,鱼,003\n", encoding="utf-8-sig")
        rows = preview(src)
        self.assertEqual([(r["name"], r["category"], r["number"]) for r in rows], [("甲", "鱼", "003")])
        self.assertEqual(self.lib.references(), [])
        (src / "屏幕截图 123.png").write_bytes(icon("red"))
        result = self.lib.apply("new", rows[0], self.first)
        self.assertEqual(Library(self.path).png(result["sample_id"]), first)
        self.assertEqual(self.lib.references()[0]["feature"]["digest"], rows[0]["digest"])
        self.assertNotIn(str(self.root), str(self.lib.snapshot()))

    def test_atomic_batch_rejects_bad_images_and_partial_commands(self):
        for color in ("transparent", "opaque", "garbage"):
            if color == "garbage":
                bad = b"broken"
            else:
                output = BytesIO()
                Image.new("RGBA", (64, 64), "white" if color == "opaque" else (0, 0, 0, 0)).save(output, "PNG")
                bad = output.getvalue()
            src = self.root / f"{color}.png"
            src.write_bytes(bad)
            candidate = preview(src)[0]
            self.assertTrue(candidate["invalid"])
            self.assertFalse(candidate["png"])
            with self.assertRaises(ValueError):
                self.lib.apply_many([("new", dict(name="有效", png=icon())),
                                     ("new", dict(name="拒收", png=bad))], self.first)
            self.assertEqual(self.lib.snapshot()["revision"], self.first)
            self.assertEqual(self.lib.references(), [])
            self.assertFalse(self.lib.snapshot()["history"])

    def test_cross_directory_conflicts_alias_and_shared_image(self):
        for sub, name, color in [("1", "甲", "orange"), ("2", "甲", "blue"), ("3", "乙", "orange")]:
            (self.root / sub).mkdir()
            (self.root / sub / (name+".png")).write_bytes(icon(color))
        rows = preview(self.root)
        self.assertIn("同名异图", rows[0]["issues"])
        self.assertIn("同图异名", rows[0]["issues"])
        one = self.change("new", **rows[0])
        other = self.change("new", **rows[2])
        self.assertNotEqual(one["item_id"], other["item_id"])
        current = self.lib.snapshot()["items"]
        self.assertTrue(all(it["samples"][0]["shared"] for it in current))
        flag_conflicts(rows, current)
        self.assertIn("库内已有同名物品", rows[1]["issues"])
        self.change("alias", item_id=one["item_id"], alias="别名")
        self.assertEqual(len(self.lib.references()), 2)
        self.assertEqual(self.lib.references()[0]["aliases"], ["别名"])
        with self.assertRaises(ValueError):
            self.change("sample", item_id=one["item_id"], png=icon())

    def test_sample_approval_toggle_edit_undo_and_batch_undo(self):
        added = self.lib.apply_many([("new", dict(name="甲")), ("new", dict(name="乙"))], self.first)
        iid = added["results"][0]["item_id"]
        self.assertFalse(self.lib.references())
        sid = self.change("sample", item_id=iid, png=icon(), source={"batch_id":"3","page":"p"})["sample_id"]
        self.change("edit", item_id=iid, name="新甲", category="鱼", aliases=["旧", "旧"])
        self.assertEqual(self.lib.references()[0]["aliases"], ["旧"])
        self.change("toggle", sample_id=sid, active=False)
        self.assertFalse(self.lib.references())
        self.change("undo")
        self.assertEqual(self.lib.references()[0]["name"], "新甲")
        self.change("undo")
        self.assertEqual(self.lib.references()[0]["name"], "甲")
        self.change("undo")
        self.assertFalse(self.lib.references())
        self.change("undo")
        self.assertFalse(self.lib.snapshot()["items"])
        self.assertFalse(self.lib.snapshot()["can_undo"])
        with self.assertRaises(ValueError):
            self.change("undo")
        with self.assertRaises(StaleRevision):
            self.lib.apply("new", {"name":"丙"}, self.first)

    def test_concurrent_windows_only_one_acceptance(self):
        def accept(name):
            try:
                Library(self.path).apply("new", dict(name=name, png=icon()), self.first)
                return True
            except StaleRevision:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(accept, ["甲", "乙"])), 1)
        self.assertEqual(len(self.lib.references()), 1)

    def test_corrupt_feature_rebuilt_from_png_stale_version_never_reused(self):
        sample = self.change("new", name="甲", png=icon())
        expected = self.lib.references()
        conn = sqlite3.connect(self.path)
        try:
            conn.execute("UPDATE image SET feature='{}'")
            conn.commit()
            self.assertEqual(self.lib.references(), expected)
            conn.execute("UPDATE image SET png=?,feature='{}'", (icon("blue"),))
            conn.commit()
            with self.assertRaises(ValueError):
                self.lib.references()
            with self.assertRaises(ValueError):
                self.lib.png(sample["sample_id"])
        finally:
            conn.close()

    def test_backup_new_directory_restore_previous_and_stop_undo(self):
        # Upgrade moves the program. Windows DPAPI follows the Windows account.
        first = self.change("new", name="甲", png=icon(), category="鱼", aliases=["小甲"])
        second = self.change("sample", item_id=first["item_id"], png=icon("blue"))
        self.change("toggle", sample_id=second["sample_id"], active=False)
        old = self.lib.snapshot()
        self.lib.backup(self.zip)
        candidates = preview(self.zip)
        self.assertEqual(len(candidates), 1)
        dest = self.path.parent / "新库.sqlite3" if sys.platform != "win32" else self.root / "新版" / "library.sqlite3"
        new = Library(dest)
        revised = new.apply("new", dict(name="乙", png=icon("black")), new.snapshot()["revision"])
        report = new.restore(self.zip, revised["revision"])
        self.assertEqual(new.snapshot()["items"], old["items"])
        self.assertNotEqual(new.snapshot()["revision"], old["revision"])
        self.assertFalse(new.snapshot()["can_undo"])
        self.assertEqual(new.png(first["sample_id"]), icon())
        self.assertEqual(new.references(), self.lib.references())
        self.assertEqual(len(new.references()), 1)
        with self.assertRaises(StaleRevision):
            new.restore(report["backup"], revised["revision"])
        new.restore(report["backup"], report["revision"])
        self.assertEqual(new.references()[0]["name"], "乙")

    def test_unverified_foreign_and_modified_archives_can_never_restore(self):
        self.change("new", name="甲", png=icon())
        previous = self.lib.snapshot()
        self.lib.backup(self.zip)
        for variant in ["foreign", "metadata", "image"]:
            with zipfile.ZipFile(self.zip) as z:
                files = {k:z.read(k) for k in z.namelist()}
            if variant == "metadata":
                files["library.json"] = files["library.json"].replace("甲".encode(), "乙".encode())
            elif variant == "image":
                files[next(k for k in files if k.endswith(".png"))] = icon("blue")
            else:
                files.pop("local.seal")
            output = self.root / (variant+".zip")
            with zipfile.ZipFile(output, "w") as z:
                for key, value in files.items():
                    z.writestr(key, value)
            if variant == "foreign":
                self.assertEqual(preview(output)[0]["name"], "甲")
            with self.assertRaises(ValueError):
                self.lib.restore(output, previous["revision"])
            self.assertEqual(previous, self.lib.snapshot())

    def test_restore_transaction_rolls_back_on_interrupted_rebuild(self):
        self.change("new", name="甲", png=icon())
        self.lib.backup(self.zip)
        self.change("new", name="乙", png=icon("blue"))
        previous = self.lib.snapshot()
        with patch("library._feature", side_effect=RuntimeError("cancel")):
            with self.assertRaises(RuntimeError):
                self.lib.restore(self.zip, previous["revision"])
        self.assertEqual(previous, self.lib.snapshot())
        self.assertEqual(len(self.lib.references()), 2)

    def test_old_bundle_only_admits_main_png_and_never_follows_paths(self):
        raw = {"details":[{"名称":"甲", "图标":"a.png", "编号":"007", "源文件路径":"C:/private/a",
                           "证据页":[{"图标":"b.png"}]}, {"名称":"已删", "图标":"b.png", "deleted":True}]}
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("_raw.json", json.dumps(raw))
            z.writestr("icons/a.png", icon())
            z.writestr("icons/b.png", icon("red"))
        rows = preview(self.zip)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["number"], "007")
        self.assertNotIn("private", str(rows[0]["source"]))
        self.assertFalse(self.lib.references())
        with zipfile.ZipFile(self.zip, "a") as z:
            z.writestr("icons/../bad.png", icon("red"))
        with self.assertRaises(ValueError):
            preview(self.zip)


if __name__ == "__main__":
    unittest.main()
