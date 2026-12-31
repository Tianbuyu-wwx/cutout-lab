"""Reviewing a proposal must never approve an entry, change an icon or provide new OCR evidence."""
import base64
import hashlib
from io import BytesIO
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app, field_api
import dataset
import field_evidence as fe
import ocr_desc
import ocr_museum
import proofdata
import review
from pipeline import merge_museum_pages


class ParsingTests(unittest.TestCase):
    def test_absolute_coordinates_and_no_inference_by_order(self):
        line=dict(field="学名",text="已修订",original="a.b",left=1.6,top=0,right=80.3,h=9.3)
        out=fe.annotate([dict(line,field=""),line,dict(line,left=-100)],(1280,720),(100,600))
        self.assertEqual(fe.fragments(out,"学名",(1280,720)),[
            dict(raw="a.b",kind="OCR",box=[101,600,181,610])])
        self.assertFalse(fe.fragments(out,"学名",(720,1280)))
        self.assertFalse(fe.fragments({},"学名",(1280,720)))
        out["字段来源"]["学名"][0]["box"][2]=1281
        with self.assertRaises(ValueError):
            fe.fragments(out,"学名",(1280,720))

    def test_details_title_tag_and_description(self):
        lines=[dict(text=t,top=i*34,bottom=i*34+h,left=10,right=180,height=h)
               for i,(t,h) in enumerate([("原木",29),("家具含材料",15),("用于制作家具。",18),("来源",15),("商店",15)])]
        with patch.object(ocr_desc,"_lines",return_value=lines):
            result=ocr_desc.parse(Image.new("RGB",(600,400)),(10,5,300,200))
        self.assertEqual(result["desc"],"用于制作家具。")
        self.assertEqual(result["sources"],["商店"])
        self.assertEqual(result["raw"][0]["field"],"名称")
        self.assertEqual(result["raw"][-1]["field"],"获得途径")

    @staticmethod
    def record_image(active=True):
        im=Image.new("RGB",(2560,1440),"#85b4c6")
        # A hover also brightens the pill. Only selection has the light rim above it.
        im.paste("#fffce3",(460,1020,733,1082))
        if active:
            im.paste("#fffce3",(584,998,612,1004))
        return im

    def test_personal_record_requires_marker_header_and_identity(self):
        def parse(image, header, number="042", name="示例"):
            title=dict(名称=name,编号=number)
            title_lines=[dict(text=name,field="名称",left=100,top=72,h=24,right=260)]
            lines=[dict(top=1125,left=188,text=header),dict(top=1184,left=188,text="19.05.06 1,001 9.13厘")]
            with patch.object(ocr_museum,"parse_title",return_value=(title,title_lines)), \
                 patch("capture_watch.analyze",return_value="待核"), \
                 patch.object(ocr_museum,"parse_edu",return_value=(dict(学名="",科普="私人资料"*20),lines)):
                return ocr_museum.parse(image)
        labels="首次捕获 累积捕获 佳捕获纪录 最佳记录时间"
        on,off=self.record_image(),self.record_image(False)
        for row,expected in [(parse(on,labels),"收藏纪录"),(parse(off,labels),"未知页"),
                             (parse(on,labels,"",""),"未知页"),(parse(on,"首次捕获 累积捕获"),"未知页")]:
            self.assertEqual(row["标签页"],expected)
            self.assertTrue(row["收藏栏"])
            for field in [*ocr_museum.INFO_FIELDS,"简介","科普","学名"]:
                self.assertFalse(row.get(field))
            self.assertEqual(len(row["_lines"]),1)
            self.assertNotIn("9.13",str(row))
        self.assertEqual(parse(off,"这里会说到首次捕获和最佳记录时间")["标签页"],"万象科普")
        # The five basic headers, without readable values, already fall back to unknown.
        empty_table=parse(off,"地区出没地活跃季节出没时间活跃天气")
        self.assertEqual(empty_table["标签页"],"未知页")
        self.assertNotIn("收藏栏",empty_table)
        self.assertFalse(ocr_museum._collection_selected(Image.new("RGB",on.size,"white")))
        self.assertFalse(ocr_museum._collection_selected(on.resize((1600,1100))))

    def test_unlock_notice_is_not_table_data(self):
        image=self.record_image(False)
        label=dict(text="完成万象馆捐赠手续后将解锁更多内容",left=963,right=1557,top=1213)
        for wrong in ([label,label],[dict(label,left=40)],[dict(label,text="学名 Test fish")],
                      [dict(label,text="据说"+label["text"])],[]):
            self.assertFalse(ocr_museum._locked_education(image,wrong))
        with patch("capture_watch.analyze",return_value="待核"), \
             patch.object(ocr_museum,"parse_title",return_value=(dict(名称="甲"),[])), \
             patch.object(ocr_museum,"parse_edu",return_value=(dict(科普=label["text"],学名=""),[label])), \
             patch.object(ocr_museum,"parse_info") as table:
            row=ocr_museum.parse(image)
        table.assert_not_called()
        self.assertEqual(row["标签页"],"未解锁")
        self.assertFalse(row.get("科普"))
        self.assertNotIn("收藏栏",row)
        self.assertNotIn(label["text"],str(row))

    def test_record_from_individual_columns_never_becomes_basic(self):
        lines=[dict(left=i*500,top=1128,text=text) for i,text in
               enumerate(("首次捕获","累计捕获","最佳捕获记录","最佳纪录时间"))]
        with patch("capture_watch.analyze",return_value="已收基础页"), \
             patch.object(ocr_museum,"parse_title",return_value=(dict(编号="041"),[])), \
             patch.object(ocr_museum,"parse_info",return_value=(dict.fromkeys(ocr_museum.INFO_FIELDS,"个人数据"),lines)):
            row=ocr_museum.parse(self.record_image())
        self.assertEqual(row["标签页"],"收藏纪录")
        self.assertEqual(row["名称"],"未命名041")
        self.assertNotIn("个人数据",str(row))

    def test_private_page_cannot_change_primary_or_cross_page_evidence(self):
        common=dict(编号="055",名称="示例",类别="鱼",版式="万象馆图鉴")
        rows=[dict(common,id="r",标签页="收藏纪录",收藏栏=True,图标="r.png"),
              dict(common,id="u",标签页="未知页",收藏栏=True),
              dict(common,id="b",标签页="基础信息",地区="一区",图标="b.png"),
              dict(common,id="e",标签页="万象科普",科普="示例描述")]
        self.assertEqual(merge_museum_pages(rows),3)
        self.assertEqual([x["id"] for x in rows],["r","u","b"])
        self.assertEqual({x["id"] for x in rows[-1]["证据页"]},{"b","e"})
        self.assertEqual(rows[-1]["地区"],"一区")

    def test_unknown_does_not_claim_collection(self):
        with patch.object(ocr_museum,"_read_box",return_value=[]),patch.object(ocr_museum,"get_ocr",return_value=None):
            row=ocr_museum.parse(Image.new("RGB",(1280,720)))
        self.assertEqual(row["标签页"],"未知页")
        self.assertFalse(row.get("科普"))

    def test_latin_warnings_do_not_modify_symbols(self):
        self.assertFalse(fe.latin_warnings('G. species × Test “Gold”'))
        self.assertEqual(len(fe.latin_warnings('a  b中“')),3)

    def test_join_identity_conflicts_and_ambiguous_seams(self):
        base=dict(名称="鱼甲",类别="鱼",编号="018",版本="1",尺寸="1-2",科普="开头abcdefgh")
        pages=[dict(base,id="a"),dict(base,id="b",尺寸="1-3",科普="abcdefgh末尾"),
               dict(base,id="c",类别="昆虫"),dict(base,id="d",版本="2"),dict(base,id="e",变体="蓝")]
        self.assertEqual(merge_museum_pages(pages),4)
        merged=pages[0]
        self.assertEqual(merged["字段冲突"]["尺寸"][1],{"值":"1-3","页":[1]})
        self.assertEqual(merged["科普接缝"][0]["重叠"],8)
        for part in ("完全不同的段落","z开头abcdefgh","abcdefgh开头abcdefgh","开头abcdefgh"):
            rows=[dict(base,id="a"),dict(base,id="b",科普=part)]
            merge_museum_pages(rows)
            self.assertTrue(any("待核" in f for f in rows[0]["疑点"]))
            self.assertEqual(rows[0]["证据页"][1]["科普"],part)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.data=root/"out/wiki_data"
        self.data.mkdir(parents=True)
        for obj,name,value in [(app,"ROOT",root),(app,"log",lambda *_:None),(dataset,"DATA",self.data),
                (dataset,"HIST",self.data/"history"),(proofdata,"DATA",self.data),
                (proofdata,"CORR",self.data/"corrections.json")]:
            ctx=patch.object(obj,name,value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.client=app.app.test_client()
        self.rows=[]
        self.paths=[]
        for i in range(3):
            p=root/str(i)/"同名.png"
            p.parent.mkdir()
            Image.new("RGB",(500,300),("white","pink","black")[i]).save(p)
            self.paths.append(p)
            icon=str(i)+".png"
            Image.new("RGBA",(64,64),"red").save(self.data/icon)
            box=fe.annotate([dict(text="原始",field="名称",left=12,right=100,top=20,h=21)],(500,300))
            self.rows.append(dict(id=str(i),源文件=p.name,源文件路径=str(p),原图摘要=hashlib.sha256(p.read_bytes()).hexdigest(),
                名称="原始",原始标题="原始",编号="001",类别="鱼",版本=str(i),尺寸="小",图标=icon,版式="万象馆图鉴",
                cls_conf=1,学名="Test fish",科普="测试正文",地区="区域",**box))
        self.write()

    def write(self):
        dataset.save(self.rows,[],import_id=uuid4().hex,backup_first=False)
        app._proof_cache["rows"]=None
        self.cards=self.get()
        self.key={k:self.cards[0][k] for k in ("id","rev","batch")}

    def get(self):
        return self.client.get("/api/review").get_json()

    def post(self,route,status=200,**args):
        resp=self.client.post("/api/review/"+route,json={**self.key,**args})
        self.assertEqual(resp.status_code,status,resp.data[:180])
        return resp.get_json()

    def old_record(self, i=0):
        row = self.rows[i]
        lines = [dict(text="首次捕获", left=38, top=234), dict(text="累计捕获", left=149, top=235)]
        row.update(标签页="基础信息", _raw=lines, 地区="24.01.02", 出没地="23次", 活跃季节="3.1厘",
                   出没时间="全天", 活跃天气="晴")
        row["字段来源"].update({key: [dict(raw=row[key])] for key in ("地区", "出没地", "活跃季节")})
        return row

    def test_legacy_requires_aligned_distinct_table_headers_and_field_transcript(self):
        row = self.old_record()
        a, b = row["_raw"]
        self.assertEqual(review.legacy_page(row), "收藏纪录")
        for lines in ([a], [a,a], [a,dict(b,left=49)], [a,dict(b,top=240)],
                      [dict(a,text="谈到首次捕获"),b], [dict(a,text="首次捕获 累计捕获")],
                      [None,b,{}], [a,dict(b,left=float("nan"))], [a,dict(b,top="235")]):
            self.assertFalse(review.legacy_page(dict(row,_raw=lines)))
        for changes in (dict(版式="其他"),dict(标签页="万象科普"),dict(原图尺寸=[500,0]),
                        dict(原图尺寸=True),dict(收藏栏=True),dict(字段来源={"地区":None})):
            self.assertIsNone(review.legacy_misreads(dict(row,**changes),row))
        # An edited, re-imported single page still has the original field transcript.
        row.update(地区="南部",出没地="河流",活跃季节="夏")
        self.assertIsNone(review.legacy_misreads(row,row))

    def test_legacy_locked_notice_is_not_prose(self):
        row = self.old_record()
        left = dict(text="万象馆捐赠手续后将解锁更",left=205,top=252)
        right = dict(text="内容",left=291,top=253)
        row.update(_raw=[right,left],活跃季节=left["text"],出没时间="内容",
                   字段来源={"活跃季节":[dict(raw=left["text"])],"出没时间":[dict(raw="内容")]})
        self.assertEqual(review.legacy_page(row),"未解锁")
        self.assertEqual(review.legacy_misreads(row,row)["fields"],["活跃季节","出没时间"])
        for lines in ([left],[right],[dict(left,left=5),right],[left,dict(right,top=246)],
                      [dict(left,text="参观"+left["text"]),right]):
            self.assertFalse(review.legacy_page(dict(row,_raw=lines)))

    def test_legacy_merged_page_digest_and_batch_required_before_read(self):
        bad = self.old_record(1)
        main = self.rows[0]
        main.update(证据页=[dict(main), dict(bad)], 活跃季节=bad["活跃季节"])
        self.write()
        risk = self.cards[0]["legacy"]
        self.assertEqual(risk["fields"],["活跃季节"])
        self.assertEqual(risk["pages"],[dict(page=1,kind="收藏纪录",digest=bad["原图摘要"])])
        url = "/api/review/0/page/1?legacy=1&full=1&batch="+self.key["batch"]+"&digest="+bad["原图摘要"]
        resp = self.client.get(url)
        self.assertTrue(resp.cache_control.no_store)
        with Image.open(BytesIO(resp.data)) as im:
            self.assertEqual(im.size,(500,96))
            self.assertEqual(im.getpixel((2,4)),(255,192,203))
        with patch.object(fe,"read_bytes",side_effect=AssertionError("must reject before reading")):
            self.assertEqual(self.client.get(url.replace("/1?","/0?")).status_code,404)
            self.assertEqual(self.client.get(url+"1").status_code,404)
            self.assertEqual(self.client.get(url.replace("batch=","batch=x")).status_code,409)
        self.paths[1].write_bytes(self.paths[0].read_bytes())
        self.assertEqual(self.client.get(url).status_code,404)
        main["证据页"][1].pop("原图摘要")
        self.write()
        self.assertEqual(self.cards[0]["legacy"]["pages"][0]["digest"],"")

    def test_legacy_bulk_block_and_edited_transcript_cannot_hide_or_create_risk(self):
        self.old_record()
        self.write()
        versions = {r["id"]:r["rev"] for r in self.cards}
        for params in [dict(versions=versions),dict(versions={"0":versions["0"]},bulk=True)]:
            self.post("confirm",409,**params)
        self.assertFalse(proofdata.load_corr())
        self.post("confirm",versions={"0":versions["0"]})
        self.assertEqual(self.get()[0]["status"],"已确认")
        old = (self.data/"_raw.json").read_bytes()
        edits = proofdata.load_corr()
        edits["0"]={"地区":"南部","出没地":"23次","__lines":{"0":"地区"}}
        proofdata.save_corr(edits)
        card = self.get()[0]
        self.assertEqual(card["status"],"需重核")
        self.assertEqual(card["legacy"]["fields"],["出没地","活跃季节"])
        self.assertEqual(card["legacy"]["clearable"],["活跃季节"])
        self.post("item",409,fields={"地区":""})
        fixed = self.post("item",rev=card["rev"],fields={"出没地":"河流","活跃季节":"夏"})
        self.assertNotIn("legacy",fixed)
        self.assertEqual(fixed["status"],"需重核")
        self.assertEqual(old,(self.data/"_raw.json").read_bytes())

    def test_legacy_wiki_only_quarantines_residual_values(self):
        import delivery
        row = self.old_record()
        self.write()
        with self.assertRaisesRegex(ValueError,"旧版疑似误填"):
            delivery.prepare([row],"wiki","name")
        _, icons = delivery.prepare([row],"icons","name")
        self.assertNotIn("地区", icons[0])
        fixed = dict(row, 地区="南部", 出没地="河流", 活跃季节="夏")
        _, ready = delivery.prepare([fixed],"wiki","name")
        self.assertEqual(ready[0]["地区"],"南部")

    def test_personal_band_uses_only_current_verified_pixels(self):
        url="/api/review/0/page/0?collection=1&full=1"
        self.assertEqual(self.client.get(url).status_code,404)
        self.rows[0].update(收藏栏=True,标签页="收藏纪录")
        self.write()
        self.assertTrue(self.cards[0]["collection"])
        self.assertNotIn("collection",self.cards[1])
        response=self.client.get(url)
        self.assertTrue(response.cache_control.no_store)
        with Image.open(BytesIO(response.data)) as im:
            self.assertEqual(im.size,(500,96))
        Image.new("RGB",(500,300),"red").save(self.paths[0])
        self.assertEqual(self.client.get(url).status_code,404)
        self.rows[0].pop("原图摘要")
        self.write()
        self.assertEqual(self.client.get(url).status_code,404)

    def title_case(self):
        row=self.rows[0]
        row.update(字形复读=dict(初读="原始", 读数="原始鱼", box=[12,20,100,41],
                           字位=[dict(char="鱼", position=3)]))
        row["证据页"]=[dict(row,标签页="基础信息"),dict(self.rows[1],标签页="万象科普")]
        self.write()

    def test_name_check_only_updates_one_correction_and_preserves_pages(self):
        self.title_case()
        before=(self.data/"_raw.json").read_bytes()
        self.assertEqual([r["title_issue"] for r in self.cards],["字形复读不同","",""])
        res=self.post("name-check",op="preview")
        self.assertEqual([p["reading"] for p in res["pages"]],["原始鱼",""])
        self.assertTrue(all(p["image"] for p in res["pages"]))
        self.assertNotIn(str(self.paths[0].parent),str(res))
        self.assertFalse(proofdata.correction_path().exists())
        result=self.post("name-check",op="save",value="原始鱼",fields={"编号":"099"})
        self.assertEqual(result["status"],"待校对")
        self.assertEqual(result["title_issue"],"")
        self.assertEqual(result["fields"][0][1],"原始鱼")
        self.assertEqual(proofdata.load_corr(),{"0":{"名称":"原始鱼"}})
        self.assertEqual((self.data/"_raw.json").read_bytes(),before)
        self.assertEqual(self.get()[0]["rev"],result["rev"])
        self.post("name-check",409,op="save",value="重复提交")
        self.key["rev"]=result["rev"]
        self.post("name-check",409,op="save",value="覆盖手改")

    def test_name_check_does_not_substitute_the_number_band_for_invalid_title_pixels(self):
        self.title_case()
        self.rows[0]["证据页"][0]["字形复读"]["box"]=[0,0,501,80]
        self.write()
        self.post("name-check",400,op="preview")
        self.post("name-check",400,op="save",value="新名")
        self.assertFalse(proofdata.correction_path().exists())

    def test_name_check_rechecks_every_original_and_late_conflicts(self):
        self.title_case()
        self.post("name-check",op="preview")
        old=self.paths[1].read_bytes()
        self.paths[1].write_bytes(self.paths[0].read_bytes())
        self.post("name-check",400,op="save",value="新名")
        self.post("name-check",400,op="preview")
        self.paths[1].write_bytes(old)
        self.post("name-check",409,op="save",value="新名",batch="old")
        self.post("name-check",409,op="save",value="新名",rev="old")
        self.post("workspace",op="draft",owner="other",fields={"名称":"另一个窗口"})
        self.assertFalse(self.get()[0]["title_issue"])
        self.post("name-check",409,op="save",value="新名")
        self.assertFalse(proofdata.correction_path().exists())

    def test_name_check_rejects_changed_state_while_reading(self):
        self.title_case()
        read=fe.read_bytes
        def changed(*args,**kwargs):
            proofdata.save_corr({"0":{"名称":"其他窗口已改"}})
            return read(*args,**kwargs)
        with patch.object(fe,"read_bytes",side_effect=changed):
            self.post("name-check",409,op="save",value="别名")
        self.assertEqual(proofdata.load_corr(),{"0":{"名称":"其他窗口已改"}})

    def test_name_check_excludes_prefill_linked_confirmed_held_and_missing_evidence(self):
        self.title_case()
        row=self.rows[0]
        for extra in [dict(名称来源="OCR 字形复读"),dict(版式="独立素材"),dict(身份字段已修订=True),
                      dict(证据页=[dict(row,原图摘要="")]),dict(处理错误="失败")]:
            self.assertFalse(field_api.title_issue(dict(row,**extra)))
        self.assertTrue(field_api.title_issue(dict(row,名称="未命名001")))
        for edits in [{"__links":{"0":{"item_id":"sample"}}},{"__review":{"0":"any"}},{"0":{"名称":"原始"}}]:
            proofdata.save_corr(edits)
            self.post("name-check",409,op="save",value="新名")
            self.assertEqual(proofdata.load_corr(),edits)
        proofdata.save_corr({})
        self.post("workspace",op="held",enabled=True)
        self.post("name-check",409,op="preview")
        self.post("name-check",409,op="save",value="新名")

    def test_name_check_preview_uses_two_snapshots_and_rejects_duplicate_id(self):
        self.title_case()
        with patch.object(dataset,"load",wraps=dataset.load) as load:
            self.post("name-check",op="preview")
            self.assertEqual(load.call_count,2)
        self.rows[1]["id"]="0"
        self.write()
        self.post("name-check",409,op="save",value="不能写")
        self.assertFalse(proofdata.correction_path().exists())

    def test_name_check_undo_is_one_use_and_keeps_other_fields_and_sources(self):
        self.title_case()
        before=(self.data/"_raw.json").read_bytes()
        other={"0":{"地区":"手填地区"},"1":{"名称":"同名记录"}}
        proofdata.save_corr(other)
        original=self.get()[0]
        saved=self.post("name-check",op="save",rev=original["rev"],value="候选一")
        key=dict(op="undo",token=saved["undo_name"],rev=saved["rev"])
        self.assertNotIn("undo_name",self.get()[0])
        for changed in (dict(id="1"),dict(batch="old"),dict(rev=original["rev"]),dict(token="wrong")):
            self.post("name-check",409,**{**key,**changed})
        self.assertEqual(proofdata.load_corr()["0"]["名称"],"候选一")
        restored=self.post("name-check",**key,value="不能指定撤销值")
        self.assertEqual(restored["rev"],original["rev"])
        self.assertEqual(restored["title_issue"],original["title_issue"])
        self.assertEqual(self.get()[0]["rev"],restored["rev"])
        self.assertEqual(proofdata.load_corr(),other)
        self.post("name-check",409,**key)
        self.assertEqual((self.data/"_raw.json").read_bytes(),before)

    def test_name_check_undo_rejects_superseded_tokens_and_identical_later_writes(self):
        self.title_case()
        first=self.post("name-check",op="save",value="新名")
        previous=dict(op="undo",token=first["undo_name"],rev=first["rev"])
        self.post("name-check",**previous)
        self.assertEqual(proofdata.load_corr(),{})
        again=self.post("name-check",op="save",value="新名")
        self.assertEqual(first["rev"],again["rev"])
        self.post("name-check",409,**previous)
        proofdata.save_corr({"0":{"名称":"在别处修改"}})
        proofdata.save_corr({"0":{"名称":"新名"}})
        self.post("name-check",409,op="undo",rev=again["rev"],token=again["undo_name"])
        self.assertEqual(proofdata.load_corr(),{"0":{"名称":"新名"}})

    def test_name_check_undo_refuses_new_draft_or_changed_icon(self):
        self.title_case()
        saved=self.post("name-check",op="save",value="新名")
        key=dict(rev=saved["rev"],op="undo",token=saved["undo_name"])
        draft=self.post("workspace",op="draft",rev=saved["rev"],owner="other",fields={"地区":"手填"})
        self.post("name-check",409,**key)
        self.post("workspace",op="discard",rev=saved["rev"],token=draft["token"])
        Image.new("RGBA",(64,64),"blue").save(self.data/"0.png")
        self.post("name-check",409,**key)
        self.assertEqual(proofdata.load_corr(),{"0":{"名称":"新名"}})

    def test_name_check_undo_retry_after_io_failure(self):
        self.title_case()
        saved=self.post("name-check",op="save",value="新名")
        key=dict(rev=saved["rev"],op="undo",token=saved["undo_name"])
        with patch.object(proofdata,"save_corr",side_effect=OSError("disk")):
            self.post("name-check",400,**key)
        self.assertEqual(proofdata.load_corr(),{"0":{"名称":"新名"}})
        self.post("name-check",**key)
        self.assertEqual(proofdata.load_corr(),{})

    def test_name_check_cannot_shadow_legacy_correction_or_overwrite_broken_json(self):
        self.title_case()
        dataset.save(self.rows,[],backup_first=False)
        proofdata.save_corr({"原始":{"地区":"手改"}})
        card=self.get()[0]
        self.assertFalse(card["title_issue"])
        self.post("name-check",409,batch=card["batch"],rev=card["rev"],op="save",value="另名")
        self.assertEqual(proofdata.load_corr(),{"原始":{"地区":"手改"}})
        self.write()
        path=proofdata.correction_path()
        path.write_bytes(b'{"partial":')
        self.post("name-check",400,op="save",value="另名")
        self.assertEqual(path.read_bytes(),b'{"partial":')

    def test_name_check_missing_character_follows_original_only(self):
        row=self.rows[0]
        row.update(标题估计字数=3)
        self.write()
        self.assertEqual(self.cards[0]["title_issue"],"可能漏字")
        suggestion=dict(position=1,letters=["名","字"],original="原始")
        with patch.object(fe,"spelling",return_value=suggestion) as spell:
            data=self.post("name-check",op="preview",value="其他")
            self.assertEqual(data["pages"][0]["gap"],suggestion)
            self.assertEqual(spell.call_args.args[0]["名称"],"原始")
        for value in (None,"","原始","未命名000","改\n名","x"*65):
            self.post("name-check",400,op="save",value=value)
        self.assertFalse(proofdata.correction_path().exists())

    def extra_page(self):
        self.rows[0]["标签页"]="万象科普"
        self.write()
        buf=BytesIO()
        Image.new("RGB",(960,540),"skyblue").save(buf,"PNG")
        image=base64.b64encode(buf.getvalue()).decode()
        return image,dict(标签页="万象科普",类别="鱼",名称="原始",编号="001",学名="Test fish",
                          尺寸="小",科普="只来自新增图的段落",名称来源="OCR",原始标题="原始")

    def test_extra_page_suggestion_does_not_edit_confirm_or_leak(self):
        image,reading=self.extra_page()
        self.post("item",fields={"科普":"人工修订必须保留"})
        self.key["rev"]=self.get()[0]["rev"]
        before={p:p.read_bytes() for p in self.data.rglob("*") if p.is_file()}
        field=self.post("field",field="科普")
        self.assertTrue(field["assembly"]["allowed"])
        self.assertEqual(field["options"][0]["value"],"测试正文")
        with patch.object(ocr_museum,"parse",return_value={**reading,"源文件路径":"PRIVATE","_lines":["PRIVATE"]}):
            result=self.post("edu-page",sameEdition=True,image=image)
        self.assertEqual(result,{"text":reading["科普"],"digest":hashlib.sha256(base64.b64decode(image)).hexdigest()})
        self.assertEqual({p:p.read_bytes() for p in self.data.rglob("*") if p.is_file()},before)
        self.assertEqual(self.get()[0]["rev"],self.key["rev"])
        self.assertEqual(proofdata.load_corr()["0"]["科普"],"人工修订必须保留")
        self.assertNotIn("0",proofdata.load_corr().get("__review",{}))

    def test_extra_page_rejects_unknown_cross_identity_and_edited_fields(self):
        image,reading=self.extra_page()
        for change in [dict(名称="相似"),dict(原始标题="未知"),dict(编号="002"),dict(类别="昆虫"),
                       dict(类别=""),dict(尺寸="大"),dict(学名="Other fish"),dict(标签页="基础信息"),
                       dict(名称来源="编号与学名复核"),dict(版本="1"),dict(科普="  "),dict(处理错误="坏图")]:
            with self.subTest(change=change),patch.object(ocr_museum,"parse",return_value=reading|change):
                self.post("edu-page",400,sameEdition=True,image=image)
        self.post("item",fields={"名称":"人工改名"})
        self.key["rev"]=self.get()[0]["rev"]
        self.assertFalse(self.post("field",field="科普")["assembly"]["allowed"])
        with patch.object(ocr_museum,"parse") as parse:
            self.post("edu-page",400,sameEdition=True,image=image)
            parse.assert_not_called()

    def test_extra_page_rejects_ambiguous_source_and_mixed_versions(self):
        image,reading=self.extra_page()
        row=self.rows[0]
        original={**row,"标签页":"万象科普"}
        for change in [dict(类别=""),dict(编号=""),dict(名称="未命名001"),dict(版本="1"),dict(变体="变体"),
                       dict(version="B"),dict(标签页="未知页"),dict(标签页=""),dict(尺寸=5),
                       dict(尺寸="大"),dict(学名="Other fish"),dict(处理错误="坏图"),dict(身份字段已修订=True)]:
            row["证据页"]=[original,original|change]
            self.write()
            with self.subTest(change=change):
                self.assertFalse(self.post("field",field="科普")["assembly"]["allowed"])
                self.post("edu-page",400,sameEdition=True,image=image)

    def test_extra_page_invalid_bytes_duplicate_source_and_stale_request(self):
        image,reading=self.extra_page()
        with patch.object(ocr_museum,"parse") as parse:
            self.post("edu-page",400,image=image)
            for val in (None,[],{},True,"?","YWJj",base64.b64encode(self.paths[0].read_bytes()).decode()):
                self.post("edu-page",400,sameEdition=True,image=val)
            self.post("edu-page",409,sameEdition=True,image=image,rev="old")
            self.post("edu-page",409,sameEdition=True,image=image,batch="old")
            parse.assert_not_called()
        def change(_):
            self.post("item",fields={"科普":"另一窗口的修订"})
            return reading
        with patch.object(ocr_museum,"parse",side_effect=change):
            self.post("edu-page",409,sameEdition=True,image=image)

    def test_extra_page_backend_failure_is_safe(self):
        image,_=self.extra_page()
        with patch.object(ocr_museum,"parse",side_effect=RuntimeError("PRIVATE")):
            self.assertNotIn("PRIVATE",str(self.post("edu-page",400,sameEdition=True,image=image)))
        self.assertNotIn("assembly",self.post("field",field="学名"))

    def test_extra_page_limits_run_before_ocr(self):
        image,reading=self.extra_page()
        with patch.object(ocr_museum,"parse",return_value=reading) as parse:
            self.post("edu-page",413,sameEdition=True,image="a"*(17*1024*1024))
            self.post("edu-page",400,sameEdition=True,image="a"*(16*1024*1024+4))
            response=self.client.post("/api/review/edu-page",json={**self.key,"image":image,"sameEdition":True},
                                      headers={"Origin":"https://example.invalid"})
            self.assertEqual(response.status_code,403)
            self.rows[0]["证据页"]=[self.rows[0].copy()]*24
            self.write()
            self.post("edu-page",400,sameEdition=True,image=image)
            parse.assert_not_called()

    def test_draft_reopen_discard_and_isolation(self):
        res=self.post("workspace",op="draft",owner="a",fields={"名称":"未保存"})
        self.assertEqual(self.post("workspace",op="read")["draft"]["original"]["名称"],"原始")
        self.assertEqual(self.get()[0]["fields"][0][1],"原始")
        self.assertFalse(proofdata.load_corr())
        self.post("workspace",409,op="draft",owner="b",fields={"名称":"另一个"})
        self.post("workspace",409,op="discard",token="stale")
        self.post("workspace",op="discard",token=res["token"])
        self.assertFalse(self.get()[0]["has_draft"])
        self.post("workspace",op="draft",owner="a",fields={"名称":"未保存"})
        old=dict(self.key)
        self.write()
        self.assertFalse(self.get()[0]["has_draft"])
        self.post("workspace",409,op="read",**old)
        self.post("item",409,fields={"名称":"错误批次"},**old)

    def test_discard_after_conflict_needs_current_revision(self):
        res=self.post("workspace",op="draft",fields={"简介":"修改"})
        self.post("item",fields={"简介":"其他人先保存"})
        self.post("workspace",409,op="discard",token=res["token"])
        self.key["rev"]=self.get()[0]["rev"]
        self.assertEqual(self.post("workspace",op="read")["draft"]["fields"]["简介"],"修改")
        self.post("workspace",op="discard",token=res["token"])

    def test_same_basename_and_changed_source(self):
        for i,p in enumerate(self.paths):
            resp=self.client.get(f"/api/review/{i}/page/0?full=1")
            self.assertEqual(resp.data,p.read_bytes())
            resp.close()
        data=self.post("field",field="名称")
        self.assertEqual(data["raw"],"原始")
        self.assertEqual(data["boxes"],[[12,20,100,41]])
        self.paths[0].write_bytes(self.paths[1].read_bytes())
        self.assertIn("notice",self.post("field",field="名称"))
        self.post("field",400,field="名称",read=True)
        self.assertEqual(self.client.get("/api/review/0/page/0").status_code,404)
        self.post("field",400,field="名称",page=-1)
        self.post("field",400,field="名称",page=True)

    def test_reread_never_saves_and_rejects_late_result(self):
        with patch.object(fe,"excerpt",return_value={"proposal":"新名称"}):
            self.assertEqual(self.post("field",field="名称",read=True)["proposal"],"新名称")
        self.assertEqual(self.cards,self.get())
        def late(*_):
            self.post("item",fields={"名称":"手工改正"})
            return {"proposal":"晚到"}
        with patch.object(fe,"excerpt",side_effect=late):
            self.post("field",409,field="名称",read=True)
        self.assertEqual(self.get()[0]["fields"][0][1],"手工改正")

    def test_dictionary_is_explicit_versioned_and_removable(self):
        self.post("terms",400,op="add",field="名称",page=0,value="原始")
        self.post("terms",op="add",field="名称",page=0,value="核对后")
        term=self.post("field",field="名称")["terms"][0]
        self.assertEqual(term["value"],"核对后")
        self.assertFalse(self.post("field",field="名称",id="1",rev=self.cards[1]["rev"])["terms"])
        self.post("terms",op="toggle",term=term["id"])
        self.assertFalse(self.post("terms",op="list")["terms"][0]["enabled"])
        self.post("terms",op="remove",term=term["id"])
        self.assertEqual(self.cards,self.get())

    def test_bulk_undo_and_concurrent_update(self):
        versions={c["id"]:c["rev"] for c in self.cards}
        self.post("confirm",409,bulk=True,versions={**versions,"2":"expired"})
        self.assertFalse(proofdata.load_corr())
        res=self.post("confirm",bulk=True,versions=versions)
        self.assertEqual(self.post("undo-bulk",token=res["undo"])["reverted"],3)
        self.assertEqual(self.get(),self.cards)
        res=self.post("confirm",bulk=True,versions=versions)
        self.post("item",fields={"名称":"变化"})
        self.post("undo-bulk",409,token=res["undo"])
        self.assertEqual(self.get()[1]["status"],"已确认")

    def test_bulk_conflict_blocks_whole_request(self):
        self.rows[-1]["疑点"]=["同编号名称冲突"]
        self.write()
        self.assertIn("身份冲突",self.cards[-1]["risks"])
        self.post("confirm",409,bulk=True,versions={r["id"]:r["rev"] for r in self.cards})
        self.assertFalse(proofdata.load_corr())

    def test_review_flags_cover_clipped_and_unread_rows_without_changing_identity(self):
        row=self.rows[0]
        row.update(标签页="万象科普", 科普末行="未读", 疑点=[])
        self.write()
        self.assertIn("科普",self.cards[0]["row_warnings"])
        self.assertIn("待补资料",self.cards[0]["risks"])
        self.assertNotIn("待补拍",self.cards[0]["risks"])
        self.assertEqual(self.post("field",field="科普")["options"][0]["tail"],"未读")
        self.assertNotIn("tail",self.post("field",field="名称")["options"][0])
        row.update(科普末行="截断")
        self.write()
        self.assertIn("待补拍",self.cards[0]["risks"])
        row["证据页"]=[row.copy(),dict(row,科普末行="")]
        self.write()
        self.assertNotIn("科普",self.cards[0]["row_warnings"])
        self.assertEqual(row["疑点"],[])

    def test_scroll_checks_identities_revision_and_originals_on_server(self):
        row=self.rows[0]
        row.update(标签页="万象科普")
        row["证据页"]=[row.copy(),dict(row,版本="乙")]
        self.write()
        with patch("edu_review.compare_scroll") as compare:
            self.post("edu-compare",400)
            compare.assert_not_called()
        row["证据页"][1]["版本"]=row["版本"]
        self.write()
        before=self.get()
        self.assertIsNone(self.post("edu-compare",pages=[{"源文件路径":"not used"}])["comparison"])
        self.assertEqual(before,self.get())
        def stale(pages, *, punctuation):
            self.assertTrue(punctuation)
            self.assertEqual(pages[1]["科普"],row["科普"])
            self.post("item",fields={"科普":"另一个窗口刚提交的文字"})
        with patch("edu_review.compare_scroll",side_effect=stale):
            self.post("edu-compare",409)

    def test_review_basis_is_scoped_to_name_and_preserves_the_raw_title(self):
        row=self.rows[0]
        row.update(名称来源="OCR 字形复读",名称复核依据="多页标题一致",原始标题="旧读")
        self.write()
        before=(self.data/"_raw.json").read_bytes()
        result=self.post("field",field="名称")
        self.assertEqual(result["review_basis"],"多页标题一致")
        self.assertEqual(result["source"],"旧读")
        self.assertNotIn("review_basis",self.post("field",field="学名"))
        self.assertEqual(before,(self.data/"_raw.json").read_bytes())
        self.assertFalse(proofdata.load_corr())
        row["名称复核依据"]="未知依据"
        self.write()
        self.assertNotIn("review_basis",self.post("field",field="名称"))

    def test_overlap_is_read_only_field_scoped_and_preserves_original_after_source_loss(self):
        row = self.rows[0]
        row["科普复核"] = dict(初读="原始\n原始正文", 读数="原始正文", 路径="private")
        row["科普"] = "原始正文"
        self.write()
        self.assertTrue(self.cards[0]["body_reviewed"])
        self.assertFalse(self.cards[1]["body_reviewed"])
        self.paths[0].unlink()
        response = self.post("field",field="科普")
        self.assertEqual(response["overlap"],dict(original="原始\n原始正文",checked="原始正文",pages=[0]))
        self.assertNotIn("overlap",self.post("field",field="学名"))
        self.assertFalse(proofdata.load_corr())
        for bad in (["raw"], "", "字"*12001):
            row["科普复核"]["初读"] = bad
            self.write()
            self.assertNotIn("overlap",self.post("field",field="科普"))

    def test_spaced_latin_has_separate_initial_transcript(self):
        row = self.rows[0]
        row.update(学名="Abcd efghi",学名初读="Abcdefghi",学名间距复核="Abcd efghi")
        row["字段来源"]["学名"]=[dict(box=[10,10,100,30],raw="学名 Abcdefghi",kind="学名间距复核")]
        self.write()
        info=self.post("field",field="学名")
        self.assertEqual(info["source"],"Abcdefghi")
        self.assertEqual(info["spaced"],"Abcd efghi")
        self.assertEqual(info["raw"],"学名 Abcdefghi")
        self.assertFalse(proofdata.load_corr())

    def test_reread_preserves_raw_and_requires_individual_review(self):
        row = self.rows[0]
        row.update(名称="原初始", 名称来源="OCR 字形复读", 字段来源={},
                   字形复读=dict(初读="原始",读数="原初始",box=[12,20,100,41],
                                字位=[dict(position=2,old="",char="初")]))
        self.write()
        evidence = self.post("field",field="名称")
        self.assertEqual(evidence["second"], row["字形复读"])
        self.assertEqual([c["position"] for c in evidence["letter_images"]], [2])
        self.assertTrue(evidence["letter_images"][0]["image"])
        self.assertEqual(evidence["boxes"], [[12,20,100,41]])
        self.assertEqual(evidence["source"], "原始")
        self.assertIn("身份冲突",self.cards[0]["risks"])
        versions = {r["id"]:r["rev"] for r in self.cards}
        for bulk in (True, False):
            self.post("confirm",409,bulk=bulk,versions=versions)
        self.assertFalse(proofdata.load_corr())
        self.post("confirm",versions={row["id"]:self.key["rev"]})
        self.assertEqual(self.get()[0]["status"],"已确认")

    def test_reread_requires_valid_original_coordinates_and_digest(self):
        row = self.rows[0]
        row["字形复读"] = dict(初读="原始",读数="原初始",box=[12,20,800,41],字位=[])
        self.write()
        result = self.post("field",field="名称")
        self.assertIn("超出原图",result["notice"])
        self.assertNotIn("second",result)
        row["字形复读"]["box"] = [12,20,100,41]
        self.write()
        self.paths[0].write_bytes(self.paths[1].read_bytes())
        self.assertNotIn("second",self.post("field",field="名称"))

    def test_guide_remembers_only_position_and_never_confirms(self):
        self.post("workspace", op="guide", group="priority", fields={"名称": "无效载荷"})
        self.assertEqual(self.get()[0]["guide_group"], "priority")
        self.assertEqual(field_api.state()["guide"], dict(self.key, group="priority"))
        self.assertFalse(proofdata.load_corr())
        self.assertFalse(self.get()[0]["has_draft"])
        self.assertEqual(self.get()[0]["status"], "待校对")
        self.post("workspace", op="guide", group="tail", rev="stale", status=409)
        self.post("workspace", op="guide", group="unknown", status=400)
        self.assertEqual(self.get()[0]["guide_group"], "priority")
        self.post("workspace", op="draft", fields={"名称":"手改"}, owner="editor")
        self.post("workspace", op="guide", group="draft")
        self.assertEqual(self.post("workspace", op="read")["draft"]["fields"], {"名称":"手改"})
        self.assertFalse(proofdata.load_corr())

    def test_guide_position_does_not_follow_changed_pixels_or_another_import(self):
        first = self.key.copy()
        self.post("workspace", op="guide", group="photo")
        Image.new("RGBA",(64,64),"blue").save(self.data/"0.png")
        self.assertNotIn("guide_group", self.get()[0])
        self.write()
        self.assertNotIn("guide_group", self.get()[0])
        self.post("workspace", op="guide", group="identity", batch=first["batch"], status=409)
        field_api.store({"guide": dict(self.key, group=["malformed"])})
        self.assertNotIn("guide_group", self.get()[0])

    def test_sample_selection_and_hold_are_not_confirmation(self):
        self.post("workspace",op="sampled",enabled=True)
        self.post("workspace",op="held",enabled=True)
        card=self.get()[0]
        self.assertTrue(card["held"] and card["sampled"])
        self.assertEqual(card["status"],"待校对")
        self.assertEqual(self.get(),self.get())
        clean=[dict(id=str(i),status="待校对",flags=[],missing=[],kind=str(i%2),rev="a") for i in range(22)]
        field_api.decorate(clean,full=True)
        self.assertEqual(sum(bool(c.get("audit_selected")) for c in clean),4)
        self.assertFalse(proofdata.load_corr())

    def test_gap_alignment_preserves_every_read_character(self):
        import numpy as np
        for original in ("甲乙","甲乙丙丁戊己庚辛"):
            for idx in range(len(original)+1):
                word=original[:idx]+"雪"+original[idx:]
                scores=np.zeros((len(word),0xa000-0x4e00))
                for pos,char in enumerate(word):
                    scores[pos,ord(char)-0x4e00]=.91
                result=fe.locate_gap(original,scores)
                self.assertEqual(result,dict(position=idx,letters=["雪"]))
                scores[idx,ord("雷")-0x4e00]=.909
                self.assertIsNone(fe.locate_gap(original,scores))
                scores[idx,:]=0
                self.assertIsNone(fe.locate_gap(original,scores))

    def test_gap_unknown_positions_and_unsupported_characters(self):
        import numpy as np
        scores=np.ones((3,0xa000-0x4e00))
        self.assertIsNone(fe.locate_gap("甲甲",scores))
        for word in ("","𠀀甲","甲？","甲A","乙","甲乙丙"):
            self.assertIsNone(fe.locate_gap(word,scores))
        scores[0,1]=np.nan
        self.assertIsNone(fe.locate_gap("甲乙",scores))

    def test_gap_no_unbound_or_edited_source_and_no_auto_apply(self):
        self.assertIsNone(fe.spelling({"原始标题":"原始","名称":"原始"},[]))
        self.assertIsNone(fe.spelling({"原始标题":"原始","名称":"原文字","原图摘要":"a"},[]))
        self.assertIsNone(fe.spelling({"原始标题":"原始","名称":"原始","原图摘要":"a","名称来源":"人工修订"},[]))
        self.post("field",400,field="编号",page=0,spelling=True)
        before=self.get()
        with patch.object(fe,"spelling",return_value={"original":"原始","position":1,"letters":["文"]}):
            hint=self.post("field",field="名称",page=0,spelling=True)["suggestion"]
            self.assertEqual(hint["letters"],["文"])
        self.assertEqual(before,self.get())
        self.assertFalse(proofdata.load_corr())
        self.paths[0].write_bytes(b"changed")
        self.post("field",400,field="名称",page=0,spelling=True)

    def test_possible_omission_enters_identity_queue_without_changing_text(self):
        self.rows[0]["标题估计字数"]=3
        self.write()
        card=self.get()[0]
        self.assertIn("身份冲突",card["risks"])
        self.assertEqual(card["fields"][0][1],"原始")
        self.assertNotIn("名称疑似漏字，待确认",proofdata.flags_of({**self.rows[0],"名称":"原文字"}))
        self.assertFalse(proofdata.load_corr())
