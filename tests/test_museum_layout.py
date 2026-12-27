"""Synthetic window offsets, OCR label noise and identity vetoes."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_match
import ocr_museum as om
import field_evidence as fe
from journal import join_pages


def screen():
    img = Image.new("RGB",(1280,720),"#c4e0ef")
    for x in range(90,1191,5):
        ImageDraw.Draw(img).rectangle((x,594,x+1,595),fill="#494845")
    return img


def field_lines(title):
    return [dict(text=title,left=85,top=601,right=935,h=17)]


class ShiftedTable(unittest.TestCase):
    def test_corrected_note_preserves_primary_icon_identity_and_evidence(self):
        from pipeline import remember_primary
        original = dict.fromkeys(om.INFO_FIELDS, "")
        restored = dict.fromkeys(om.INFO_FIELDS, "甲")
        restored["简介"] = "来自表格的简介"
        for note, primary in [("", "two"), ("已有简介", "one")]:
            with patch.object(om, "_info_columns", return_value=(dict(original, 简介=note), [])), \
                    patch.object(om, "_realign_info", return_value=(restored.copy(), [])):
                fields, _ = om.parse_info(screen())
            common = dict(类别="鱼", 编号="012", 名称="测试", 尺寸="2-5")
            first = dict(common, **fields, 标签页="基础信息", 图标="one.png", id="one")
            second = dict(common, 标签页="万象科普", 科普="另一页正文", 图标="two.png", id="two")
            primaries = {}
            remember_primary(primaries, first)
            self.assertEqual(bool(primaries), bool(note))
            rows = [first,second]
            self.assertEqual(join_pages(rows, lambda a,b:a+b), 1)
            result = rows[0]
            self.assertEqual(result["id"], primary)
            self.assertEqual(result["图标"], primary+".png")
            self.assertEqual(result["简介"], restored["简介"])
            self.assertEqual(result["来源标识"], ["one","two"])
            self.assertEqual(bool(result["证据页"][0].get("简介补读")), not note)

    def test_rule_locates_vertical_offset(self):
        img = screen()
        anchor = om._table_anchor(img)
        self.assertAlmostEqual(anchor[1],594,delta=1)
        self.assertAlmostEqual(anchor[2],.5,delta=.01)
        box = om._table_box(om.TPL["info_cols"][0],anchor,img.size)
        self.assertAlmostEqual(box[1],594,delta=1)
        self.assertIsNone(om._table_anchor(Image.new("RGB",img.size)))
        self.assertIsNone(om._table_anchor(img.crop((0,0,500,300))))

    def test_smooth_panel_does_not_retry(self):
        img = Image.new("RGB",(1280,720))
        fields = dict(zip(om.INFO_FIELDS,["地区","出没地","","夜晚",""]))
        with patch.object(om,"_info_columns",return_value=(fields,[])) as reader:
            data,_ = om.parse_info(img)
            reader.assert_called_once()
            self.assertEqual(data["地区"],"")
            self.assertEqual(data["出没时间"],"夜晚")

    def test_valid_table_not_replaced_by_retry(self):
        fields = dict(zip(om.INFO_FIELDS,["甲","山地","全年","夜晚","任意天气"]))
        with patch.object(om,"_info_columns",return_value=(fields,[])), patch.object(om,"_realign_info") as retry:
            self.assertEqual(om.parse_info(screen())[0],fields)
            retry.assert_not_called()

    def test_full_headers_in_short_text_do_not_displace_correct_columns(self):
        headers = "".join(om.INFO_FIELDS)
        info = dict(zip(om.INFO_FIELDS, ["甲","湖泊","全年","全天","任意天气"]))
        with patch("capture_watch.analyze",return_value="待核"), \
                patch.object(om,"parse_title",return_value=(dict(名称="测试",编号="099"),[])), \
                patch.object(om,"parse_edu",return_value=(dict(学名="",科普=headers),field_lines(headers))), \
                patch.object(om,"_info_columns",return_value=(info,[])), patch.object(om,"_realign_info") as retry:
            self.assertEqual(om.parse(screen())["出没时间"], "全天")
            retry.assert_not_called()

    def test_missing_cell_requires_two_matching_reads_and_an_intact_region(self):
        image = Image.new("RGB", (1280,720), "white")
        draw = ImageDraw.Draw(image)
        label = dict(text="出没时间", left=770, top=562, h=20)
        with patch.object(om,"get_ocr") as engine:
            read = engine.return_value.text_recognizer
            self.assertIsNone(om._missing_cell(image,label,"出没时间"))
            for x in (771,789):
                draw.rectangle((x,592,x+15,607), fill="black")
            self.assertIsNone(om._missing_cell(image,label,"地区"))
            read.assert_not_called()
            for values in ([("全天",.9),("白天",.9)], [("全天",.8),("全天",.2)],
                           [("地区",.9)]*2, [("天",.9)]*2, []):
                read.return_value = (values,0)
                self.assertIsNone(om._missing_cell(image,label,"出没时间"))
            read.return_value = ([("全天",.9)]*2,0)
            cell = om._missing_cell(image,label,"出没时间")
            self.assertEqual(cell["text"],"全天")
            self.assertEqual(fe.annotate([cell],image.size)["字段来源"]["出没时间"][0]["box"],
                             [771,592,805,608])

    def test_sun_needs_central_disc_and_eight_separate_rays(self):
        image = Image.new("RGB",(1280,720),"white")
        draw = ImageDraw.Draw(image)
        label = dict(text="出没时间", left=770, top=562, h=20)
        draw.ellipse((778,595,790,607), fill="black")
        for x,y in [(784,591),(784,611),(774,601),(794,601),(777,594),(791,608),(777,608)]:
            draw.rectangle((x-1,y-1,x+1,y+1), fill="black")
        self.assertIsNone(om._missing_cell(image,label,"出没时间"))
        draw.rectangle((790,593,792,595), fill="black")
        self.assertEqual(om._missing_cell(image,label,"出没时间")["text"], "白天")

    def test_needs_real_column_headers_and_values(self):
        fields = dict(zip(om.INFO_FIELDS,["甲","山地","全年","夜晚","任意天气"]))
        labels = [field_lines(x)[0] for x in om.INFO_FIELDS]
        img = screen()
        for data,lines in ((fields,labels[:2]),(dict(fields,地区="地区"),labels),
                           (dict(fields,地区="",出没地="",活跃季节=""),labels)):
            with patch.object(om,"_info_columns",return_value=(data,lines)):
                self.assertIsNone(om._realign_info(img))
        labels.append(dict(field_lines("山地")[0],field="出没地"))
        with patch.object(om,"_info_columns",return_value=(fields,labels)):
            _,lines = om._realign_info(img)
        box = fe.annotate(lines,img.size)["字段来源"]["出没地"][0]
        self.assertIn("表格重定位",box["kind"])
        self.assertEqual(box["box"],[85,601,935,618])

    def test_header_in_long_text_is_not_encyclopedia_prose(self):
        edu = dict(学名="",科普="文字"*40)
        lines = field_lines("".join(om.INFO_FIELDS))
        info = dict.fromkeys(om.INFO_FIELDS,"甲")
        with patch("capture_watch.analyze",return_value="待核"), \
             patch.object(om,"parse_title",return_value=(dict(名称="测试",编号="099"),[])), \
             patch.object(om,"parse_edu",side_effect=lambda im:(dict(edu),lines)), \
             patch.object(om,"_realign_info",side_effect=[None,(info,[])]):
            self.assertEqual(om.parse(screen())["标签页"],"未知页")
            row = om.parse(screen())
            self.assertEqual(row["标签页"],"基础信息")
            self.assertFalse(row.get("科普"))


class ScientificSpacing(unittest.TestCase):
    def reread(self,words,text="Abcdefghi"):
        img = Image.new("RGB",(1280,40),"white")
        draw = ImageDraw.Draw(img)
        for l,r in ((0,31),(37,39),(52,96),(105,156)):
            draw.rectangle((l,3,r,12),fill="black")
        reader = Mock()
        reader.text_recognizer.return_value = ([(x,.99) for x in words],0)
        with patch.object(om,"get_ocr",return_value=reader):
            result = om.latin_words(img,[dict(left=0,top=0,h=16,right=160)],text)
        return reader,result

    def test_colon_is_not_a_word(self):
        reader,value = self.reread(["Abcd","efghi"])
        self.assertEqual(value,"Abcd efghi")
        self.assertEqual(len(reader.text_recognizer.call_args.args[0]),2)

    def test_no_letter_completion_or_punctuation_edits(self):
        self.assertEqual(self.reread(["Abcd","efg"])[1],"Abcdefghi")
        for text in ('A. sp. “Example”','A sp. "Two"','混排 Abc','X × Y','1.25'):
            reader,value = self.reread([],text)
            self.assertEqual(value,text)
            reader.text_recognizer.assert_not_called()

    def test_spacing_cannot_erase_conflict(self):
        page = dict(类别="鱼",编号="012",名称="测试",学名="Abcdefghi",学名间距复核="Abcd efghi")
        group = [dict(page,id="1"),dict(page,id="2",学名="Abcd efghi")]
        join_pages(group,lambda a,b:a+b)
        om.apply_spacing(group)
        self.assertIn("学名有冲突",group[0]["疑点"])
        self.assertNotIn("学名初读",group[0])
        om.apply_spacing([page])
        self.assertEqual(page["学名"],"Abcd efghi")
        self.assertEqual(page["学名初读"],"Abcdefghi")
        self.assertTrue(library_match._conflicts(page,dict(latin="Abcd efghi")))
        self.assertTrue(library_match._conflicts(page,dict(latin="Abcdefghi")))
        self.assertFalse(library_match._conflicts(page,dict(latin="")))
