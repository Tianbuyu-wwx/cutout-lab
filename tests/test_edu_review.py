"""Cover repeated museum text without consuming different or missing sections."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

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


def scroll_fixture(root, index, *, offset=0, missed=False, mutation=None, font=None):
    """Two views of a made-up article. Use simple strokes on CI without CJK fonts."""
    page = Image.new("RGB",(2560,1440),"#84c5e9")
    paint = ImageDraw.Draw(page)
    source = [A, B, C]
    evidence = {"学名":[dict(box=[163,1180+offset,560,1215+offset],raw="Test fish")],"科普":[]}
    for i,text in enumerate(source):
        y = 1230+i*49+offset
        if font:
            paint.text((166,y),text,fill="#273845",font=font,anchor="lt")
        else:
            for j in range(len(text)):
                x = 166+j*34
                for k in range(4):
                    h = 29 if k==0 else 8+(j*9+i*3+k)%21
                    paint.rectangle((x+k*7,y,x+k*7+3,y+h),fill="#273845")
        if mutation and mutation[0]==i:
            x = 166+mutation[1]*34
            paint.rectangle((x,y,x+32,y+29),fill="#84c5e9")
        if i==2 and missed:
            continue
        raw = text
        if offset and i==0:
            raw = text.replace("池塘","池")
        if offset and i==2:
            raw = "残行误读"
        evidence["科普"].append(dict(box=[164,y,166+len(text)*34,min(y+33,1371)],raw=raw))
    paint.rectangle((0,1371,2559,1439),fill="#84c5e9")
    path = root / f"scroll{index}.png"
    page.save(path)
    record = dict(id=str(index),源文件路径=str(path),源文件=path.name,原图摘要=sha256(path.read_bytes()).hexdigest(),
                  版式="万象馆图鉴",标签页="万象科普",名称="池鱼",原始标题="池鱼",类别="鱼",编号="031",
                  名称来源="OCR",学名="Test fish",原图尺寸=list(page.size),字段来源=evidence,
                  科普="".join(line["raw"] for line in evidence["科普"]))
    er.record_tail(page, record)
    return record


class ScrollReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.full = scroll_fixture(self.root, 0)
        self.partial = scroll_fixture(self.root, 1, offset=27)

    def test_rows_keep_both_readings_and_exclude_cutoff_in_either_order(self):
        self.assertNotIn("科普末行", self.full)
        self.assertEqual(self.partial["科普末行"],"截断")
        for pages in ([self.full,self.partial],[self.partial,self.full]):
            original = deepcopy(pages)
            result = er.compare_scroll(pages)
            self.assertEqual(result["page"],pages.index(self.full))
            first, second, last = result["rows"]
            self.assertEqual({item["text"] for item in first["variants"]},{A,A.replace("池塘","池")})
            self.assertEqual(second["variants"],[dict(text=B,pages=[0,1])])
            self.assertEqual(last["partial"],[pages.index(self.partial)])
            self.assertEqual(last["variants"],[dict(text=C,pages=[pages.index(self.full)])])
            self.assertNotIn(str(self.root),str(result))
            self.assertEqual(pages,original)

    def test_missing_last_line_can_be_shown_but_never_invented(self):
        missing = scroll_fixture(self.root, 2, missed=True)
        self.assertEqual(missing["科普末行"],"未读")
        self.assertTrue(er.tail_image(missing,[missing]))
        self.assertEqual(missing["科普"],A+B)
        self.assertIsNone(er.compare_scroll([missing,self.partial]))

    def test_extra_variant_is_limited_to_inserted_punctuation(self):
        pages = [self.full,self.partial]
        initial = deepcopy(pages)
        reread = page(A.replace("池塘","鱼塘"), B.replace("，",""), C.replace("竹林","“竹林”"))
        with patch.object(er,"_read_page",return_value=reread):
            a,b,c = er.compare_scroll(pages,punctuation=True)["rows"]
            self.assertEqual([len(s["variants"]) for s in (a,b,c)],[2,1,2])
            self.assertEqual(c["variants"][1],dict(punctuation=True,pages=[0],text=reread[2][0]))
        self.assertEqual(initial,pages)
        with patch.object(er,"_read_page",side_effect=RuntimeError("offline")):
            self.assertEqual(er.compare_scroll(pages,punctuation=True),er.compare_scroll(pages))

    def test_faint_strokes_must_span_multiple_columns(self):
        with Image.open(self.partial["源文件路径"]) as original:
            im=original.convert("RGB")
        p=scroll_fixture(self.root,2,offset=27,missed=True)
        for i,word in enumerate(p["字段来源"]["科普"]):
            word["box"][1]+=5
            word["box"][3]+=5
        page=Image.new("RGB",im.size,"#84c5e9")
        page.paste(im.crop((0,0,2560,1352)),(0,5))
        draw=ImageDraw.Draw(page)
        p.pop("科普末行")
        for n in range(9):
            draw.rectangle((180+100*n,1368,192+100*n,1370),fill="#74b5d9")
            er.record_tail(page,p)
            if n==0:
                self.assertNotIn("科普末行",p)
        self.assertEqual(p["科普末行"],"截断")

    def test_pixel_mismatch_vetoes_even_matching_transcripts(self):
        for pos in ((0,1),(1,14),(2,2)):
            different = scroll_fixture(self.root, 2, mutation=pos)
            self.assertEqual(different["科普"], self.full["科普"])
            self.assertIsNone(er.compare_scroll([different,self.partial]),pos)

    def test_missing_middle_unverified_duplicate_and_damaged_sources(self):
        for change in (dict(原图摘要=""),dict(原图尺寸=[800,600]),dict(标签页="基础信息"),
                       dict(科普=A+C),dict(学名="")):
            self.assertIsNone(er.compare_scroll([self.partial,dict(self.full,**change)]))
        self.assertIsNone(er.compare_scroll([self.partial,self.full,self.full]))
        middle = deepcopy(self.full)
        middle["字段来源"]["科普"].pop(1)
        middle["科普"]=A+C
        self.assertIsNone(er.compare_scroll([self.partial,middle]))
        Path(self.partial["源文件路径"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            er.compare_scroll([self.full,self.partial])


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
