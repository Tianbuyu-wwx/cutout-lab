"""Cover repeated museum text without consuming different or missing sections."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import edu_review as er

A = "清晨开始落雨，池塘附近的泥地上留下了一串脚印。"
B = "到了傍晚，水位逐渐上涨，脚印重新被河水淹没。"
C = "第二天清晨，阳光从竹林之间照在了河面上。"


def page(*lines, top=.4, width=.36):
    return [(text, [], (width, top + .02*i)) for i, text in enumerate(lines)]


def group():
    sources = [dict(类别="鱼", 编号="031", 名称="池鱼", 尺寸="小", 版本="甲",
                    科普=body, 标签页="万象科普", 学名="Test fish", 原图摘要=str(i)*64)
               for i, body in enumerate((A+B, A+B+C))]
    return dict(证据页=sources, 科普接缝=[dict(状态="未连接", 页=1, 位置=len(A+B)+1)],
                科普=A+B+"\n"+A+B+C, 疑点=["科普接缝待核"], 名称="池鱼", 编号="031")


class OverlapTests(unittest.TestCase):
    def test_extra_reading_is_optional_and_rejects_a_dissenting_crop(self):
        from PIL import Image
        image = Image.new("RGB",(1000,600))
        text = "清晨开始落雨泥地上留下了一串脚印"
        more = text.replace("泥地","湿泥地")
        lines = [dict(field="科普",text=text,left=10,right=950,top=500,h=38)]
        reading = dict(科普=text,_lines=lines)
        with patch.object(er.ocr_desc,"get_ocr") as ocr:
            def run(vote):
                ocr.return_value.text_recognizer.return_value=([(more,.93),(more,.92),vote],0)
                return er.extra_reading(image,reading)
            self.assertEqual(run((more,.87)),dict(at=text.index("泥"),char="湿"))
            for vote in [(text,.97),(more,.70),(more.replace("湿","干"),.94)]:
                self.assertIsNone(run(vote))
            self.assertIsNone(er.extra_reading(image,dict(reading,科普=more)))
        self.assertEqual(reading["科普"],text)

    def test_missing_char_requires_two_strong_equal_unambiguous_readings(self):
        original = "潮水漫过平坦的沙地晚它们喜欢在浅水中游动"
        proposed = original.replace("晚", "傍晚")
        self.assertEqual(er.missing_character(original, [(proposed, .91), (proposed, .96)]),
                         (original.index("晚"), "傍"))
        for other in (original, original.replace("晚", "磅晚"), proposed+"啊"):
            self.assertIsNone(er.missing_character(original, [(proposed, .96), (other, .95)]))
        self.assertIsNone(er.missing_character(original, [(proposed, .89), (proposed, .95)]))
        for other in (original.replace("晚","晚晚"), "鱼"+original, original+"鱼",
                      original.replace("晚","3晚"),original.replace("晚","晚啊啊"),original.replace("晚","春")):
            self.assertIsNone(er.missing_character(original, [(other,.99)]*2))

    def test_longest_covering_page_in_either_order(self):
        short, full = page(A, B), page(A, B, C, top=.45)
        for ordered in ((short, full), (full, short), (short, full, full)):
            self.assertEqual(er._consensus(ordered), [A, B, C])

    def test_never_consume_different_content_or_missing_middle(self):
        for changed in (page(A, C), page(B, C), page(B, A), page(A, B[:-2]+"了。"),
                        page(A, B, C+"补记"), page(A, B, width=.29), page(A), [], None):
            with self.subTest(changed=changed):
                self.assertIsNone(er._consensus([page(A, B, C), changed]))
        off_grid = page(A, B)
        off_grid[1] = (B, [], (.36, .44))
        self.assertIsNone(er._consensus([page(A, B), off_grid]))

    def test_avoid_ambiguous_or_short_repetitions(self):
        for pair in ([page(A, B), page(A, B, A, B)], [page(A, A)]*2,
                     [page("短句", "第二行")]*2, [page(A, B)]*6):
            self.assertIsNone(er._consensus(pair))

    def test_missing_character_needs_same_position_and_one_strong_vote(self):
        def candidate(word, strong, pos=4):
            lines = page(A, B)
            lines[0][1].append((pos, word, strong))
            return lines
        first = candidate("又", True)
        self.assertEqual(er._consensus([first, candidate("又", False)])[0], A[:4]+"又"+A[4:])
        for pair in ([candidate("又", False)]*2, [first, candidate("又", True, 5)],
                     [first, candidate("也", True)], [first, page(A, B)]):
            self.assertEqual(er._consensus(pair), [A, B])

    def test_repeated_ocr_must_agree_but_cannot_rewrite_numbers_or_words(self):
        def both(value):
            return [(value, .96)]*2
        self.assertEqual(er._line_read(A[:-1], both(A)), A)
        for pair in ([(A, .96), (A, .81)], [(A, .96), (A[:-1]+"！", .95)],
                     both(A+"“"), both(A.replace("泥地", "草地"))):
            self.assertEqual(er._line_read(A[:-1], pair), A[:-1])
        corrected = A.replace("一串", "两串")
        self.assertEqual(er._line_read(A, both(corrected)), A)
        self.assertEqual(er._line_read(A, both(corrected), {corrected}), corrected)
        self.assertEqual(er._line_read(A+"23", both(A+"28"), {A+"28"}), A+"23")
        self.assertEqual(er._line_read(B, both(B.replace("傍晚", ""))), B)

    def test_no_gaps_on_unsupported_or_empty_crops(self):
        blank = np.zeros((16, 512), dtype=np.float32)
        self.assertIsNone(er._ink(np.zeros((20, 100, 3), dtype=np.uint8)))
        for text, width in ((A, 1280), (A, 1024), (A+"x", 1280), ("过短", 1280)):
            self.assertEqual(er._gaps(text, blank, width), [])

    def test_prefill_preserves_all_raw_evidence_and_stops_on_second_run(self):
        row = group()
        original = deepcopy(row)
        with patch.object(er, "_read_page", side_effect=[page(A, B), page(A, B, C)]) as read:
            er.prefill([row])
            er.prefill([row])
            self.assertEqual(read.call_count, 2)
        self.assertEqual(row["科普"], A+B+C)
        self.assertEqual(row["描述"], row["科普"])
        self.assertEqual(row["科普复核"]["初读"], original.pop("科普"))
        self.assertEqual(row["科普复核"]["来源"], [{"页":0,"行数":2},{"页":1,"行数":3}])
        for key, value in original.items():
            self.assertEqual(row[key], value)

    def test_reject_same_source_or_mixed_identity_before_reading(self):
        for key, value in (("类别","虫"), ("尺寸","大"), ("原图摘要","0"*64),
                           ("版本","乙"), ("变体","变种"), ("学名","Test fishes"),
                           ("标签页","基础信息"), ("身份字段已修订",True), ("编号","032"),
                           ("处理错误","失败"), ("名称","河鱼"), ("科普","")):
            row = group()
            row["证据页"][1][key] = value
            with self.subTest(key=key), patch.object(er, "_read_page") as read:
                self.assertIsNone(er.inspect(row))
                read.assert_not_called()

    def test_unavailable_source_or_backend_never_overwrites_text(self):
        for func in (patch.object(er.field_evidence, "read_bytes", side_effect=ValueError("changed")),
                     patch.object(er, "_read_page", side_effect=RuntimeError("offline"))):
            row = group()
            with func:
                er.prefill([row])
            self.assertEqual(row, group())
