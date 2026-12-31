"""A correction or a colour match alone must never authorize a library match."""
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import hashlib
import sys
import unittest

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import image_features
import library_match as lm
import library_recheck as rc
import library_verify as lv
import title_evidence as te


def feature(colour):
    image = Image.new("RGBA", (96, 96))
    ImageDraw.Draw(image).ellipse((10, 22, 84, 71), fill=colour)
    return image_features.extract(image)


class OriginalTests(unittest.TestCase):
    def test_missing_one_glyph_needs_two_unprompted_views_and_clear_winner(self):
        cells = [("红", .84, .10, 3), ("鲀", .82, .05, 2)]
        self.assertEqual(rc._decode(cells, {"红"}, ["红", "红"]), rc.Reading("红鲀", "红"))
        self.assertEqual(rc._decode(cells, {"红", "鲀"}, ["红鲀"] * 2), rc.Reading("红鲀", "红鲀"))
        for choices, vocab, fragments in [
            (cells, {"红", "鲀"}, ["红"] * 2), (cells, {"红"}, ["红", "红鱼"]),
            (cells, {"红"}, ["红"]), (cells, set(), ["", ""]),
            (cells * 2, {"红"}, ["红红", "红红"]), (cells, {"红"}, ["红鱼"] * 2),
            ([cells[0], ("鲀", .65, .05, 3)], {"红"}, ["红"] * 2),
            ([cells[0], ("鲀", .8, .001, 3)], {"红"}, ["红"] * 2),
            ([cells[0], ("鲀", .8, .05, 1)], {"红"}, ["红"] * 2),
            ([("红", .8, .003, 3), cells[1]], {"红"}, ["红"] * 2),
        ]:
            with self.subTest(choices=choices, vocab=vocab, fragments=fragments):
                self.assertIsNone(rc._decode(choices, vocab, fragments))

    def test_original_checks_page_identity_and_digest_even_when_cached(self):
        with TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "标题.png"
            Image.new("RGB", (90, 90), "blue").save(path)
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            row = dict(id=te.path_key(path), 源文件=path.name, 源文件路径=str(path), 原图摘要=sha)
            h = dict(sha=sha, glyph={})
            originals = te.Originals([row])
            with patch.object(rc, "_transcribe", return_value=rc.Reading("鱼甲", "鱼甲")) as read:
                self.assertEqual(rc.original(originals, row, h).name, "鱼甲")
                self.assertEqual(rc.original(originals, row, h).name, "鱼甲")
                read.assert_called_once()
                rc.clear_cache()
                read.reset_mock()
                self.assertEqual(rc.original(originals, row, h).name, "鱼甲")
                self.addCleanup(rc.clear_cache)
                self.assertIsNone(rc.original(originals, dict(row, id="old"), h))
                self.assertIsNone(rc.original(originals, dict(row, 原图摘要="x"), h))
                Image.new("RGB", (90, 90), "red").save(path)
                self.assertIsNone(rc.original(originals, row, h))
                read.assert_called_once()


class RecheckTests(unittest.TestCase):
    def setUp(self):
        self.icon = feature((222, 44, 29))
        self.samples = [
            dict(item_id="a", sample_id="p", name="红鲀", feature=self.icon,
                 number="001", size="2-4", category="鱼"),
            dict(item_id="b", sample_id="q", name="草鱼", feature=feature("blue")),
        ]
        self.row = dict(名称="红鲀", 原始标题="红", 名称来源="OCR 字形复读", 字形复读={"读数": "红鲀"},
                        类别="鱼", 编号="001", 尺寸="2-4", 版式=lv.MUSEUM, 标签页="基础信息",
                        图标="one.png", 源文件="one.png", id="one", 原图摘要="a"*64)
        self.header = dict(title="红", number="001", size="2-4", category="鱼", sha="a"*64, glyph={})

    def check(self, reading=rc.Reading("红鲀", "红"), *, edited=False, ft=None, header=None,
              others=(), **changes):
        row = dict(self.row, **changes)
        index = lm.prepare_references(self.samples)
        ft = ft or self.icon
        verifier = lv.Verifier([row, *others], index, lambda _: None)
        verifier.originals.inspect = lambda p: header or dict(self.header, sha=p.get("原图摘要"))
        start = lm.match(ft, index, row)
        with patch.object(te, "usable", return_value=True), patch.object(te, "contradicts", return_value=False), \
                patch.object(rc, "original", return_value=reading):
            return verifier.verify(row, ft, start, edited)

    def test_recovered_word_requires_new_read_and_unique_metadata(self):
        self.assertEqual(lm.match(self.icon, self.samples, self.row)["status"], "insufficient")
        result = self.check()
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["candidates"][0]["item_id"], "a")
        self.assertTrue(result["spatial_check"])
        self.assertIn("字表", result["reason"])
        for changes in (dict(reading=None), dict(reading=rc.Reading("红鱼", "红")),
                        dict(edited=True), dict(原图摘要=""), dict(身份字段已修订=True),
                        dict(原始标题="红鱼"), dict(类别="昆虫"), dict(尺寸="2-5"),
                        dict(字段冲突={"尺寸": []}), dict(name_suspect=True),
                        dict(疑点=["身份待确认"]), dict(标签页="收藏纪录"),
                        dict(version="old"), dict(变体="春"), dict(名称来源="模板裁图"),
                        dict(处理错误=True), dict(header=dict(self.header, size="2-5"))):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.check(**changes)["status"], "candidate")
        for change in (dict(number=""), dict(size="2-5"), dict(category=""), dict(version="1")):
            before = self.samples[0]
            self.samples[0] = dict(before, **change)
            self.assertNotEqual(self.check()["status"], "candidate")
            self.samples[0] = before

    def test_alias_shorter_name_shared_image_and_tied_neighbours(self):
        other = self.samples[1]
        for change in (dict(name="红"), dict(aliases=["红鲀"]), dict(aliases=["红"]),
                       dict(feature=self.icon), dict(feature=feature((222,44,30)))):
            self.samples[1] = dict(other, **change)
            query = feature((222, 44, 31)) if "feature" in change else self.icon
            with self.subTest(fields=list(change)):
                self.assertNotEqual(self.check(ft=query)["status"], "candidate")
        self.samples.pop()
        self.assertNotEqual(self.check()["status"], "candidate")

    @patch.object(te, "read_characters", return_value="红鱼")
    @patch.object(te, "can_verify_characters", return_value=True)
    def test_unknown_colour_requires_texture_and_source_text(self, _available, _letters):
        # Equal silhouettes with different flat fills cannot support a rescue.
        changed = feature((206, 39, 32))
        self.assertEqual(lm.match(changed, self.samples, self.row)["status"], "unknown")
        self.assertNotEqual(self.check(ft=changed)["status"], "candidate")

        def striped(delta):
            image = Image.new("RGBA", (96, 96))
            draw = ImageDraw.Draw(image)
            draw.rectangle((10, 18, 46, 75), fill=(158+delta, 39+delta, 32+delta))
            draw.rectangle((47, 18, 84, 75), fill=(50+delta, 190+delta, 108+delta))
            return image_features.extract(image)

        self.samples[0]["feature"] = striped(0)
        self.row.update(名称来源="OCR", 名称="红鱼", 原始标题="红鱼")
        self.row.pop("字形复读")
        self.header.update(title="红鱼", glyph={"width": 2.0})
        self.samples[0] = dict(self.samples[0], name="红鱼", category="", size="", number="")
        query = striped(15)
        self.assertEqual(lm.match(query, self.samples, self.row)["status"], "unknown")
        self.assertEqual(self.check(rc.Reading("红鱼", "红鱼"), ft=query)["status"], "candidate")
        for word in ("红鲀", "红", "红纹鱼"):
            self.assertNotEqual(self.check(rc.Reading(word, word), ft=query)["status"], "candidate")
        self.assertNotEqual(self.check(rc.Reading("红鱼", "红"), ft=query)["status"], "candidate")

    def test_short_previews_need_an_extra_full_read(self):
        self.row.update(疑点=["身份待确认"], 原始标题="", 名称复核依据="双字标题核对", 预填前名称="未命名001")
        self.header.update(title="")
        with patch.object(te, "read_characters", return_value="红鲀"):
            ok = self.check()
            self.assertEqual(ok["status"], "candidate")
            self.assertEqual(ok["issues"], ["身份待确认"])
            for changes in (dict(名称复核依据=""), dict(预填前名称="红鱼"), dict(标签页="万象科普"),
                            dict(疑点=["身份待确认", "仅识别到活动标签，请对照原图核实名称"]),
                            dict(others=[dict(self.row, 名称="红鱼")])):
                self.assertNotEqual(self.check(**changes)["status"], "candidate")
        for text in ("", "红鱼"):
            with patch.object(te, "read_characters", return_value=text):
                self.assertNotEqual(self.check()["status"], "candidate")

    def test_same_number_range_requires_unique_latin_from_science_page(self):
        latin = "Lorem ipsum"
        self.samples[0]["latin"] = latin
        self.samples[1].update(category="鱼", number="001", size="2-4")
        self.row.update(学名=latin, 标签页="万象科普")
        self.assertNotEqual(self.check()["status"], "candidate")
        ok = rc.Reading("红鲀", "红", latin)
        self.assertEqual(self.check(ok)["status"], "candidate")
        self.assertNotEqual(self.check(ok, 标签页="基础信息")["status"], "candidate")
        self.assertNotEqual(self.check(ok, 学名初读="Loremipsum")["status"], "candidate")
        self.samples[1]["latin"] = latin
        self.assertNotEqual(self.check(ok)["status"], "candidate")

    def test_untrusted_page_and_duplicate_origin_never_add_support(self):
        a = dict(self.row, 名称="红", 名称来源="OCR")
        b = dict(a, id="two", 源文件="two.png", 原图摘要="b"*64, 标签页="万象科普")
        self.assertEqual(self.check(证据页=[a, b])["status"], "candidate")
        for changes in (dict(名称="红鱼"), dict(原图摘要=a["原图摘要"]), dict(标签页="收藏纪录"),
                        dict(编号="002"), dict(身份字段已修订=True), dict(原始标题="蓝")):
            self.assertNotEqual(self.check(证据页=[a, dict(b, **changes)])["status"], "candidate")
        self.assertNotEqual(self.check(证据页=[b])["status"], "candidate")
        self.assertNotEqual(self.check(证据页=[a,b], 疑点=[lv.NUMBER_FLAG],
                                       others=[dict(self.row, 名称="红鱼")])["status"], "candidate")


if __name__ == "__main__":
    unittest.main()