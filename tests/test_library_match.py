"""Public, deterministic fixtures for abstention and read-only nearest-neighbour search."""
from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import sys
import unittest

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from image_features import extract, unpack
from library_match import group_queries, inspect_references, match, prepare_references


def icon(colour, *, box=(16, 16, 79, 79), half=None, background=(0, 0, 0, 0)):
    im = Image.new("RGBA", (96, 96), background)
    pencil = ImageDraw.Draw(im)
    pencil.rectangle(box, fill=colour)
    if half:
        pencil.rectangle((48, 16, 79, 79), fill=half)
    return im


def item(name, im, **fields):
    return dict(name=name, item_id=name, sample_id="s" + name, feature=extract(im), **fields)


class LibraryMatchTests(unittest.TestCase):
    def test_diagnostics_are_advisory_and_cover_excess_poses(self):
        data = [dict(item("A", icon(c)),sample_id=str(i)) for i,c in
                enumerate(("red","#fe0000","blue","green","yellow","magenta","cyan"))]
        before = copy.deepcopy(data)
        report = inspect_references(data)
        self.assertEqual(data, before)
        self.assertEqual(report["1"]["similar_to"],"0")
        self.assertEqual(sum(v["representative"] for v in report.values()),5)
        self.assertEqual({s for s,v in report.items() if v["selected"]},
                         {r["sample_id"] for r in prepare_references(data).rows})
        self.assertFalse(report["6"]["selected"])

    def test_shared_and_alias_conflicts_outside_display_limit(self):
        data = [dict(item("A", icon(c)),sample_id=str(i)) for i,c in
                enumerate(("red","blue","green","yellow","magenta","cyan"))]
        data.append(item("B",icon("cyan"),aliases=["A"]))
        report = inspect_references(data)
        self.assertIn("多个物品共图",report["5"]["issues"])
        self.assertIn("名称或别名冲突",report["sB"]["issues"])
        self.assertFalse(any(v["representative"] for v in report.values()))

    def setUp(self):
        self.red = icon("#ec2013")
        self.refs = [item("红果", self.red), item("蓝果", icon("blue"))]
        self.ev = {"名称": "红果", "名称来源": "OCR", "版式": "万象馆图鉴"}

    def test_grid_positions_are_not_identity_even_with_verified_title(self):
        self.assertEqual(match(self.red,self.refs,self.ev)["status"],"candidate")
        for label in ("未命名-格图-R02C01","红果","红菓","红果·新"):
            ev=dict(名称=label,版式="独立素材",名称来源="格图位置")
            for proof in ("","红果"):
                result=match(self.red,self.refs,ev,verified_title=proof)
                self.assertEqual(result["status"],"insufficient")
                self.assertIn("格子",result["reason"])
            shared=self.refs+[item("同图不同物",self.red)]
            self.assertEqual(match(self.red,shared,ev)["status"],"ambiguous")

    def test_personal_records_with_exact_title_and_icon_are_not_recommended(self):
        from library_verify import Verifier
        original=match(self.red,self.refs,self.ev)
        self.assertEqual(original["status"],"candidate")
        for key in (dict(收藏栏=True), dict(标签页="收藏纪录"), dict(证据页=[{},dict(收藏栏=True)])):
            row={**self.ev,**key}
            result=match(self.red,self.refs,row,verified_title="红果")
            self.assertEqual(result["status"],"insufficient")
            self.assertEqual(result["candidates"],[])
            self.assertEqual(Verifier.verify(None,row,{},original)["status"],"insufficient")

    def test_reread_never_authenticates_even_an_exact_icon(self):
        from library_verify import Verifier
        original = match(self.red, self.refs, self.ev)
        self.assertEqual(original["status"], "candidate")
        for fields in (dict(名称来源="OCR 字形复读"), dict(字形复读={"读数":"红果"}),
                       dict(证据页=[{}, {"字形复读":True}])):
            evidence = {**self.ev, **fields}
            self.assertEqual(match(self.red, self.refs, evidence, verified_title="红果")["status"],
                             "insufficient")
            self.assertEqual(Verifier.verify(None, evidence, {}, original)["status"], "insufficient")
            self.assertEqual(original["status"], "candidate")

    def test_roundtrip_and_untrusted_cache(self):
        output = io.BytesIO()
        self.red.save(output, format="PNG")
        feat = json.loads(json.dumps(extract(output.getvalue())))
        self.assertEqual(feat, extract(self.red))
        for bad in ({"version": -1}, {"hist": [0] * 512}, {"hist": [float("nan")] * 512},
                    {"patch": "bad!"}):
            with self.subTest(case=next(iter(bad))), self.assertRaises(ValueError):
                unpack({**feat, **bad})

    def test_transparent_rgb_not_evidence(self):
        feat = extract(icon("#ec2013", background=(255, 0, 0, 0)))
        other = extract(self.red)
        self.assertNotEqual(feat["digest"], other["digest"])
        self.assertEqual(feat["hist"], other["hist"])
        self.assertEqual(feat["patch"], other["patch"])

    def test_review_only_no_mutation(self):
        values = self.refs, self.ev
        before = copy.deepcopy(values)
        result = match(self.red, self.refs, self.ev)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["candidates"][0]["item_id"], "红果")
        self.assertEqual(result["ratio"], 0)
        self.assertEqual(result, match(extract(self.red), prepare_references(self.refs), self.ev))
        self.assertEqual(before, values)
        json.dumps(result, allow_nan=False)

    def test_unknown_may_be_nearest_but_not_match(self):
        for query in (icon("yellow"), icon("teal"), icon("gray")):
            result = match(query, self.refs, self.ev)
            self.assertEqual(result["status"], "unknown")
            self.assertGreater(result["candidates"][0]["distance"], .15)

    def test_quality_checks_before_search(self):
        for sample in [Image.new("RGBA", (96, 96)), Image.new("RGB", (96, 96), "gray"),
                       icon("red", box=(0, 15, 55, 81)), icon("red", box=(44, 44, 47, 47)),
                       icon("red", box=(1, 1, 94, 94))]:
            result = match(sample, self.refs, self.ev)
            self.assertEqual(result["status"], "poor")
            self.assertFalse(result["candidates"])

    def test_shared_graphic_and_duplicate_alias(self):
        alt = item("果酱", self.red)
        result = match(self.red, self.refs + [alt], self.ev)
        self.assertEqual(result["status"], "ambiguous")
        self.assertIsNone(result["ratio"])
        self.refs[1]["aliases"] = ["红果"]
        self.assertEqual(match(self.red, self.refs, self.ev)["status"], "ambiguous")

    def test_same_colour_different_pattern_or_shape(self):
        twotone = [item("红果", icon("red", half="blue")), self.refs[1]]
        reverse = icon("blue", half="red")
        result = match(reverse, twotone, self.ev)
        self.assertEqual(result["status"], "conflict")
        self.assertIn("局部花纹或配色不符", result["issues"])
        narrow = icon("#ec2013", box=(38, 16, 58, 79))
        self.assertEqual(match(narrow, self.refs, self.ev)["status"], "conflict")

    def test_multiple_poses_are_one_candidate(self):
        extra = dict(self.refs[0], sample_id="side", feature=extract(icon("#ec2013", box=(18, 19, 75, 78))))
        result = match(self.red, self.refs + [extra], self.ev)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(len(result["candidates"]), 2)
        self.assertEqual(match(self.red, [self.refs[0], extra], self.ev)["status"], "insufficient")

    def test_near_tie_is_not_unique(self):
        # The non-visible pixel differs. Both references have the same colour histogram.
        alt = item("新红果", icon("#ec2013", background=(8, 92, 25, 0)))
        result = match(self.red, self.refs + [alt], self.ev)
        self.assertEqual(result["status"], "ambiguous")
        self.assertIsNone(result["ratio"])

    def test_explicit_evidence_and_conflict(self):
        self.refs[0].update(category="鱼", number="003", latin="Genus minor", size="2.0",
                            version="秋", aliases=["曾用名"])
        valid = dict(self.ev, 名称="曾用名", 类别="鱼", 编号="3", 学名="Genus minor", 尺寸="2.0", version="秋")
        self.assertEqual(match(self.red, self.refs, valid)["status"], "candidate")
        for label in ["类别", "编号", "学名", "尺寸", "名称", "version"]:
            ev = dict(valid, **{label: "不同"})
            self.assertEqual(match(self.red, self.refs, ev)["status"], "conflict")
        self.assertEqual(match(self.red, self.refs, self.ev)["status"], "insufficient")

    def test_never_count_derived_evidence_twice(self):
        for ev in [None, {}, {"名称": "红果"}, dict(self.ev, 名称来源="OCR 字库补全"),
                   dict(self.ev, 名称来源="编号与学名复核"), dict(self.ev, 名称来源="人工"),
                   dict(self.ev, 版式="独立素材"), dict(self.ev, 名称="未命名001"),
                   dict(self.ev, name_suspect=True), dict(self.ev, 疑点=["同编号名称冲突"])]:
            with self.subTest(evidence=ev):
                self.assertEqual(match(self.red, self.refs, ev)["status"], "insufficient")

    def test_untrusted_and_disabled_samples_excluded(self):
        self.refs[0]["trusted"] = False
        self.refs[1]["active"] = False
        self.assertEqual(match(self.red, self.refs, self.ev)["status"], "empty")

    def test_grouping_does_not_assign_identity(self):
        entries = [{"id": str(i), "feature": extract(im)} for i, im in enumerate(
            [self.red, icon("green"), self.red, icon("red", box=(0, 0, 32, 31)), icon("green")])]
        self.assertEqual(group_queries(entries + entries), [["0", "2"], ["1", "4"]])


if __name__ == "__main__":
    unittest.main()
