"""Pixel-only second pass and its separation from grouped identities."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import title_reread as tr


def cell(ch, score=.85, margin=.11, votes=3):
    return dict(char=ch, score=score, margin=margin, votes=votes)


def page(name="白鱼", word="白小鱼"):
    p = dict(名称=name, 原始标题=name, 编号="001", 类别="鱼", 尺寸="1-2", 名称来源="OCR",
             版式="万象馆图鉴", 原图摘要="0"*64)
    if word:
        p["字形复读"] = dict(初读=name, 读数=word)
    return p


class RereadTests(unittest.TestCase):
    def setUp(self):
        self.scores = np.zeros((4, 0xa000-0x4e00), np.float32)
        self.scores[:, 0] = .9

    def test_single_gaps_and_near_ties(self):
        for index in range(3):
            cells = [cell("白"), cell("鱼")]
            cells.insert(index,cell("小", .83, .03, 2))
            result = tr._select("白鱼", cells, self.scores)
            self.assertEqual(result["字位"][0]["position"], index+1)
            self.assertEqual(result["读数"], "白鱼"[:index]+"小"+"白鱼"[index:])
            for weak in (cell("小", .69), cell("小",votes=1), cell("小",margin=.019)):
                cells[index] = weak
                self.assertIsNone(tr._select("白鱼", cells, self.scores))

    def test_ambiguous_alignment_and_weak_neighbors(self):
        self.assertIsNone(tr._select("白鱼", [cell(x) for x in "白白鱼"], self.scores))
        self.assertIsNone(tr._select("白鱼", [cell("白",.55),cell("小"),cell("鱼")], self.scores))
        self.assertIsNone(tr._select("小白鱼", [cell("白"),cell("鱼")], self.scores))
        self.assertIsNone(tr._select("白鱼", [cell("红"),cell("果")], self.scores))

    def test_substitution_needs_unanimity_and_negative_evidence(self):
        cells = [cell("百"),cell("鱼")]
        self.assertEqual(tr._select("白鱼",cells,self.scores)["字位"][0]["old"], "白")
        self.assertIsNone(tr._select("白鱼",[cell("百",votes=2),cell("鱼")],self.scores))
        self.scores[0,ord("白")-0x4e00] = .84
        self.assertIsNone(tr._select("白鱼",cells,self.scores))

    def test_missing_title_requires_two_clear_cells(self):
        self.assertEqual(tr._select("",[cell("白"),cell("鱼")],self.scores)["读数"], "白鱼")
        self.assertIsNone(tr._select("",[cell("白",votes=2),cell("鱼")],self.scores))
        self.assertIsNone(tr._select("",[cell("小"),cell("白"),cell("鱼")],self.scores))

    def test_ineligible_and_missing_fonts(self):
        p = page(word=None)
        for k, value in (("类别",""), ("尺寸",""), ("编号","11"), ("原图摘要",""),
                         ("名称来源","人工修订"), ("版式","独立素材"), ("处理错误","错误")):
            with patch.object(tr,"_read") as reader:
                self.assertIsNone(tr.inspect(None,{**p,k:value}))
                reader.assert_not_called()
        with patch.object(tr,"_read",side_effect=OSError("missing fonts")):
            self.assertIsNone(tr.inspect(None,p))
        self.assertIsNone(tr.inspect(Image.new("RGB",(1280,720)),p))

    def test_clean_pixels_skip_alphabet_and_reranking(self):
        mask = np.tile(np.eye(20,dtype=np.float32), (1,2))
        with patch.object(tr,"_region",return_value=(mask,2.1,[0,0,40,20])), \
             patch.object(tr,"_primary",return_value=tr.te._vector(mask[:,:20])), \
             patch.object(tr.te,"_alphabet") as full:
            self.assertIsNone(tr.inspect(None,page(word=None)))
            full.assert_not_called()

    def test_group_requires_agreement_and_keeps_original_pages(self):
        row = dict(page(), 证据页=[page(), page()])
        tr.prefill([row])
        self.assertEqual(row["名称"], "白小鱼")
        self.assertEqual(row["名称来源"], tr.METHOD)
        self.assertEqual(row["原始标题"], "白鱼")
        self.assertEqual(row["证据页"], [page(), page()])
        for other in (page(word=None),page(word="白大鱼"),dict(page(),名称来源="人工修订")):
            row = dict(page(),证据页=[page(),other])
            tr.prefill([row])
            self.assertEqual(row["名称"], "白鱼")

    def test_group_does_not_resolve_collisions(self):
        for other in (page("白小鱼",None), page("小鱼"), dict(page("小鱼"),疑点=["同编号名称冲突"])):
            row = page()
            tr.prefill([row,other])
            self.assertEqual(row, page())
        row = page()
        tr.prefill([row], ["白小鱼"])
        self.assertEqual(row, page())
        tr.prefill([row], ["白鱼"])
        self.assertEqual(row, page())
        row = dict(page(), 首次获得文案="获得白鱼")
        tr.prefill([row])
        self.assertEqual(row["名称"], "白鱼")
        for flag in ("科别冲突","身份待确认","同编号版本或变体不同"):
            row = dict(page(),疑点=[flag])
            tr.prefill([row])
            self.assertEqual(row["名称"], "白鱼")

    def test_missing_character_rectangle_is_never_a_font_vote(self):
        empty = np.zeros((2, 2),np.float32)
        usable = np.eye(8, dtype=np.float32)
        tofu = np.array([[1,1,1],[1,0,1],[1,1,1]],np.float32)
        self.addCleanup(tr._template.cache_clear)
        with patch.object(tr,"_placeholder",return_value=tofu), patch.object(tr,"_mask") as draw:
            draw.side_effect = [tofu,usable]
            tr._template.cache_clear()
            np.testing.assert_allclose(tr._template("simhei.ttf","字"),tr._feature(usable))
            self.assertEqual(draw.call_args.args[0],"Dengb.ttf")
            for fallback in (tofu,empty,OSError("font missing")):
                draw.side_effect = [tofu,fallback]
                tr._template.cache_clear()
                self.assertFalse(tr._template("simhei.ttf","字").any())

    def test_blank_requires_both_views_and_never_prefills_or_joins(self):
        mask = np.zeros((36,72),np.float32)
        mask[6:28,5:10] = mask[4:9,43:64] = 1
        mask[17:23,10:26] = mask[10:31,55:63] = 1
        letters = [cell("白"),cell("鱼")]
        scores = np.zeros((0xa000-0x4e00,400),np.float32)
        packed = tr.te.unpack(tr.te._pack_glyph(mask,2.1))
        for c,part in zip("白鱼",np.array_split(packed,2,axis=1)):
            scores[ord(c)-0x4e00]=tr.te._vector(part)
        hint = tr._blank_hint(mask,2.1,letters,scores)
        self.assertTrue(hint["仅供对照"])
        self.assertEqual(hint["读数"],"白鱼")
        row = page("未命名001",None)
        row["字形复读"] = dict(hint,初读=row["名称"])
        tr.prefill([row])
        self.assertEqual(row["名称"],"未命名001")
        for bad in [cell("白",votes=2),cell("白",margin=.018),cell("鱼")]:
            self.assertIsNone(tr._blank_hint(mask,2.1,[bad,letters[1]],scores))
        scores[ord("百")-0x4e00]=scores[ord("白")-0x4e00]
        self.assertIsNone(tr._blank_hint(mask,2.1,letters,scores))
