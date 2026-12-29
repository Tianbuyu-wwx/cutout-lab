"""Open-set regression tests without personal assets, installed fonts or an OCR model."""
from pathlib import Path
import base64
import hashlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
import image_features
import library_match as lm
import library_verify as lv
import title_evidence as te


def feature(colour):
    im = Image.new("RGBA",(96,96))
    ImageDraw.Draw(im).ellipse((10,22,84,71),fill=colour)
    return image_features.extract(im)


def reading(**fields):
    return dict(dict(title="彩虹鱥", number="001", size="2-4", category="鱼",
                     glyph=None, sha="a"*64), **fields)


def stamp(code):
    return dict(width=3.,bits=base64.b64encode(bytes([code])*1536).decode("ascii"))


class MuseumEvidenceTests(unittest.TestCase):
    def test_feature_cache_content_eviction_and_copy(self):
        import io
        def icon(c):
            data = io.BytesIO()
            Image.new("RGBA",(36,36),c).save(data,"PNG")
            return data.getvalue()
        a,b=icon("red"),icon("blue")
        cache=image_features.QueryCache(limit=1)
        result=cache.extract(a)
        result["issues"].clear()
        result["hist"][0]=88
        self.assertEqual(cache.extract(a),image_features.extract(a))
        self.assertEqual(cache.extract(b),image_features.extract(b))
        cache.extract(a)
        self.assertEqual((cache.hits,cache.misses),(1,3))
        with patch.object(image_features,"FEATURE_VERSION",999):
            self.assertEqual(cache.extract(a)["version"],999)
        self.assertEqual(cache.misses,4)

    def test_same_size_and_timestamp_never_hide_screenshot_change(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"原图.bmp"
            Image.new("RGB",(72,72),"blue").save(p)
            before=p.stat()
            digest=hashlib.sha256(p.read_bytes()).hexdigest()
            with patch.dict(te._CACHE, {digest:reading()}):
                self.assertEqual(te.read(p,digest),reading())
                Image.new("RGB",(72,72),"red").save(p)
                os.utime(p,ns=(before.st_atime_ns,before.st_mtime_ns))
                self.assertEqual(p.stat().st_size,before.st_size)
                with self.assertRaisesRegex(ValueError,"内容已变化"):
                    te.read(p,digest)
                with patch.object(te,"MAX_FILE",100), self.assertRaises(ValueError):
                    te.file_bytes(p)

    def setUp(self):
        self.red = feature((222,44,29))
        self.query = feature((219,46,28))
        self.other = feature("blue")
        self.r = dict(id="q",名称="彩虹鱥",名称来源="OCR",编号="001",尺寸="2-4",类别="鱼",
                      版式=lv.MUSEUM,源文件="raw.png")
        self.refs = [dict(name="彩虹鱥",item_id="a",sample_id="aa",feature=self.red),
                     dict(name="草鱼",item_id="b",sample_id="bb",feature=self.other)]

    def lookup(self,header,ft=None,edited=False,**changes):
        r = dict(self.r,**changes)
        ft = ft or self.query
        idx = lm.prepare_references(self.refs)
        check = lv.Verifier([r],idx,lambda row: None)
        check.originals.inspect = lambda row: header
        result = lm.match(ft,idx,r)
        return check.verify(r,ft,result,edited=edited)

    def reject(self,*args,**kwargs):
        x = self.lookup(*args,**kwargs)
        self.assertNotEqual(x["status"],"candidate",x)

    @patch("title_evidence.can_verify_characters", return_value=True)
    def test_usable_original_positive_control(self, _font):
        self.assertEqual(self.lookup(reading())["status"],"candidate")

    def test_loss_of_original_or_conflict_prevents_candidate(self):
        self.reject(None)
        self.reject(reading())
        for h in (reading(title="彩虹鲷"),reading(title="彩虹"),reading(title=""),
                  reading(category="昆虫"),reading(number="026"),reading(size="2-5")):
            self.reject(h)

    @patch("title_evidence.can_verify_characters",return_value=True)
    def test_two_real_page_readings_allow_only_a_strong_primary(self,_font):
        a=dict(self.r,图标="one.png",标签页="基础信息",原始标题="彩虹鱥",原图摘要="a"*64)
        b=dict(a,id="p2",图标="two.png",标签页="万象科普",尺寸="3-6",源文件="b.png",原图摘要="b"*64)
        changes={"尺寸":[{"值":"2-4","页":[0]},{"值":"3-6","页":[1]}]}
        row=dict(a,证据页=[a,b],疑点=["尺寸有冲突"],字段冲突=changes)
        idx=lm.prepare_references(self.refs)
        def scan(r,secondary=None,image=None,edited=False):
            verify=lv.Verifier([r],idx,lambda p:self.fail("副图不应投票"))
            verify.originals.inspect=lambda page: reading() if page.get("id")=="q" else reading(
                **{"size":"3-6","sha":"b"*64,**(secondary or {})})
            ft=image or self.query
            return verify.verify(r,ft,lm.match(ft,idx,r),edited=edited)
        out=scan(row)
        self.assertEqual(out["status"],"candidate",out)
        self.assertTrue(out["primary_only"])
        self.assertIn("尺寸不同",out["issues"][0])
        for alt in (dict(title=""),dict(title="彩虹鲷"),dict(sha="a"*64),dict(size="2-4"),
                    dict(category="昆虫"),dict(number="002")):
            self.assertNotEqual(scan(row,alt)["status"],"candidate")
        for invalid in (dict(row,证据页=[a]),dict(row,字段冲突={}),dict(row,图标="other.png"),
                        dict(row,疑点=["尺寸有冲突","同编号名称冲突"]),dict(row,名称来源="OCR 字库补全"),
                        dict(row,证据页=[a,dict(b,名称="假名")]),dict(row,证据页=[a,dict(b,版本="新")])):
            self.assertNotEqual(scan(invalid)["status"],"candidate")
        self.assertNotEqual(scan(row,image=self.other)["status"],"candidate")
        self.assertNotEqual(scan(row,edited=True)["status"],"candidate")

    def test_revision_or_metadata_veto(self):
        self.reject(reading(),edited=True)
        for change in (dict(名称来源="文件名"),dict(名称来源="OCR 字库补全"),dict(原始标题="彩虹鲷"),
                       dict(身份字段已修订=True),dict(version="未核"),dict(疑点=["疑似截断"]),
                       dict(疑点=["同编号名称冲突"]),dict(name_suspect=True)):
            self.reject(reading(),**change)

    def test_shared_icon_blocks_even_with_secondary_metadata(self):
        self.refs[0].update(number="001",size="2-4",category="鱼")
        self.refs[1]["feature"] = self.red
        self.reject(reading())
        self.reject(reading(),self.red)

    def test_pixel_identity_needs_more_than_one_ocr_reading(self):
        self.reject(reading(),self.red)
        self.refs[0].update(number="001",size="2-4",category="鱼")
        self.assertEqual(self.lookup(reading(),self.red)["status"],"candidate")

    def near_copy(self, *, ft=None, distance=.0002, status=None, header=None, **fields):
        r = dict(self.r, 原图摘要="a"*64, 原始标题=self.r["名称"])
        r.update(fields)
        idx = lm.prepare_references(self.refs)
        check = lv.Verifier([r], idx, lambda row: None)
        check.originals.inspect = lambda row: header or reading()
        ft = ft or self.query
        result = lm.match(ft, idx, r)
        if status:
            result["status"] = status
        result["candidates"][0].update(distance=distance, shape=.999, texture=.0004)
        return check.verify(r, ft, result)

    @patch.object(te, "can_verify_characters", return_value=True)
    @patch.object(te.Originals, "native_characters", return_value="彩虹鱥")
    def test_near_copy_uses_native_band_only_for_clean_abstention(self, native, font):
        checked = self.near_copy()
        self.assertEqual(checked["status"], "candidate")
        self.assertTrue(checked["native_character_check"])
        native.assert_called_once()
        native.reset_mock()
        cases = [dict(distance=0), dict(ft=self.red), dict(原始标题=""), dict(原始标题="彩虹"),
                 dict(证据页=[self.r]), dict(身份字段已修订=True), dict(字形复读={"名称":"彩虹鱥"}),
                 dict(status="insufficient"), dict(header=reading(number="")), dict(疑点=[lv.TEXT_FLAG])]
        for fields in cases:
            with self.subTest(fields=fields.keys()):
                self.assertNotEqual(self.near_copy(**fields)["status"], "candidate")
        with patch.object(te, "read_characters", return_value="彩虹鲷"):
            self.assertNotEqual(self.near_copy()["status"], "candidate")
        self.refs[0].update(name="旧名称", aliases=["彩虹鱥"])
        self.assertNotEqual(self.near_copy()["status"], "candidate")
        native.assert_not_called()

    @patch.object(te, "can_verify_characters", return_value=True)
    def test_native_read_never_beats_conflicting_character_or_competitor(self, font):
        with patch.object(te.Originals, "native_characters", return_value="彩虹鲷"):
            self.assertNotEqual(self.near_copy()["status"], "candidate")
        with patch.object(te.Originals, "native_characters", return_value="彩虹鱥"):
            self.refs[1].update(aliases=["彩虹鲷"], feature=feature((210,40,25)))
            self.assertNotEqual(self.near_copy()["status"], "candidate")
            self.refs[1].update(aliases=[], feature=self.red)
            self.assertNotEqual(self.near_copy()["status"], "candidate")

    @patch.object(te, "_alphabet", return_value=np.eye(2, dtype=np.float32))
    def test_native_score_and_runner_up_must_pass_for_every_character(self, font):
        mask = np.ones((50,100), dtype=np.float32)
        for second, expected in [([.88,.92], "一丁"), ([.9,.92], ""), ([.2,.74], "")]:
            with patch.object(te, "_vector", side_effect=[[.9,.1],second]):
                self.assertEqual(te._read_mask(mask, 2, .03), expected)

    @patch.object(te, "_alphabet", return_value=True)
    def test_native_verification_requires_exact_file_and_stable_full_resolution(self, font):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.png"
            Image.new("RGB",(64,64),"white").save(path)
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            row = dict(id=te.path_key(path), 源文件路径=str(path), 源文件=path.name, 原图摘要=sha)
            originals = te.Originals([row])
            mask = np.eye(56,168,dtype=np.float32)
            h = reading(sha=sha, glyph=te._pack_glyph(mask, 3.))
            with patch.object(te,"title_region",return_value=(mask,3.,[])) as band, \
                    patch.object(te,"_read_mask",side_effect=["彩虹鱥","彩虹鱥","彩虹鱥","彩虹鲷"]) as read:
                self.assertEqual(originals.native_characters(row,h),"彩虹鱥")
                self.assertEqual(originals.native_characters(row,h),"")
                self.assertEqual(originals.native_characters(dict(row,id="other"),h),"")
                self.assertEqual(originals.native_characters(dict(row,原图摘要=""),h),"")
                self.assertEqual(originals.native_characters(row,dict(h,glyph=stamp(51))),"")
                band.return_value = (mask[:30],3.,[])
                self.assertEqual(originals.native_characters(row,h),"")
                Image.new("RGB",(64,64),"black").save(path)
                band.return_value = (mask,3.,[])
                self.assertEqual(originals.native_characters(row,h),"")
                self.assertEqual(read.call_count,4)

    @patch("title_evidence.can_verify_characters", return_value=True)
    def test_neighbouring_alias_and_official_name(self, _font):
        self.assertTrue(lv._edit_neighbour("彩虹鱥","彩虹鲷"))
        self.assertTrue(lv._edit_neighbour("彩虹","彩虹鱥"))
        self.assertFalse(lv._edit_neighbour("彩虹","彩色鱼"))
        self.refs[1]["feature"] = feature((210,40,25))
        self.refs[1]["aliases"] = ["彩虹鲷"]
        self.reject(reading())
        self.refs[1]["aliases"] = ["彩虹鱥"]
        self.reject(reading())

    def test_visual_mismatch_vetoes_two_identical_ocr_mistakes(self):
        with patch.object(te,"contradicts",return_value=True):
            self.reject(reading())
        self.reject(reading(glyph=dict(stamp(51),width=4.)))

    @patch("title_evidence.can_verify_characters", return_value=True)
    def test_secondary_page_cannot_override_conflicting_name(self, _font):
        page=dict(self.r,id="other",名称="彩虹鲷")
        self.reject(reading(),证据页=[self.r,page])
        page=dict(self.r,id="other",尺寸="2-7")
        self.reject(reading(),证据页=[self.r,page],疑点=[lv.TEXT_FLAG])

    def test_excluding_source_cannot_promote_an_identical_other_title(self):
        header = reading(glyph=stamp(51))
        sample = te.as_template(header, "彩虹鱥")
        self.refs[0]["title_sample"] = sample
        self.refs[1].update(name="大黄鱼", title_sample=dict(sample, sha="b"*64))
        titles = te.Titles(lm.prepare_references(self.refs))
        self.assertIsNone(titles.identify(header))
        self.assertIsNone(titles.identify(dict(header,sha="c"*64)))
        self.assertTrue(titles.conflicting_source(header,"a"))
        self.assertTrue(titles.conflicting_source(dict(header,glyph=None),"b"))
        self.assertFalse(titles.conflicting_source(dict(header,glyph=None),"a"))
        self.reject(header)

    def test_same_screenshot_does_not_verify_itself(self):
        header=reading(glyph=stamp(51))
        templ=te.as_template(header,"彩虹鱥")
        self.refs[0]["title_sample"]=templ
        # The distractor has distinct bands even after smoothing the 2-bit mask.
        bands=dict(width=3.,bits=base64.b64encode((b"\xff"*8+b"\x00"*8)*96).decode("ascii"))
        other=reading(sha="b"*64,glyph=bands)
        self.refs[1].update(name="大黄鱼",title_sample=te.as_template(other,"大黄鱼"))
        titles=te.Titles(lm.prepare_references(self.refs))
        self.assertIsNone(titles.identify(header))
        self.assertEqual(titles.identify(dict(header,sha="f"*64)),"a")
        self.assertIsNone(titles.identify(dict(header,sha="f"*64,number="010")))
        self.assertNotIn("title",templ)
        with self.assertRaises(ValueError):
            te.checked_template(dict(templ,bits="AA=="),"彩虹鱥")

    def test_no_font_does_not_confirm_a_rule(self):
        with patch.object(te,"_alphabet",return_value=None):
            self.reject(reading(title="彩虹",glyph=stamp(51)),名称来源="OCR 字库补全")

    def test_low_contrast_title_is_not_evidence_even_if_ocr_agrees(self):
        dim=reading(glyph=stamp(85))
        with self.assertRaises(ValueError):
            te.as_template(dim,"彩虹鱥")
        self.refs[0].update(number="001",size="2-4",category="鱼")
        self.reject(dim)

    def test_new_original_hash_and_legacy_same_basename(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            for folder in ("x","y"):
                (base/folder).mkdir()
                (base/folder/"a.png").write_bytes(folder.encode())
            a=base/"x/a.png"
            b=base/"y/a.png"
            row=dict(id=te.path_key(a),源文件路径=str(a),源文件="a.png")
            lookup=te.Originals([row])
            self.assertEqual(lookup.find(row),a)
            self.assertIsNone(lookup.find(dict(row,源文件路径=str(b))))
            self.assertIsNone(lookup.find(dict(row,源文件="../a.png")))
            with self.assertRaisesRegex(ValueError,"变化"):
                te.read(a,hashlib.sha256(b"original").hexdigest())

    def test_no_catalogue_for_reading(self):
        lines=[dict(h=10,text="编号 012"),dict(h=40,text="彩虹"),dict(h=16,text="2.00-5.50 厘米")]
        self.assertEqual(te.raw_fields(lines),dict(title="彩虹",number="012",size="2.00-5.50"))
