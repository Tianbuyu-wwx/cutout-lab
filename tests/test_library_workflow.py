"""Use the real Flask endpoints, with disposable review, library and delivery roots."""
import base64
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from PIL import Image, ImageDraw, PngImagePlugin
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app, library_api as api
import dataset
import proofdata
import review


class LibraryFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.data = self.base / "out/wiki_data"
        self.data.mkdir(parents=True)
        for obj, attr, value in [
            (app, "ROOT", self.base), (app, "log", lambda *_: None),
            (dataset, "DATA", self.data), (dataset, "HIST", self.data / "_history"),
            (proofdata, "DATA", self.data), (proofdata, "CORR", self.data / "corrections.json"),
            (api, "downloads", lambda: self.base), (api, "_PENDING", {})
        ]:
            mock = patch.object(obj, attr, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.client = app.app.test_client()
        self.rows = []
        for key, name, tint in zip("abc", ("鱼甲", "未收录", "未收录"), ("red", "red", "red")):
            im = Image.new("RGBA", (80, 80))
            ImageDraw.Draw(im).ellipse((8, 20, 70, 59), fill=tint)
            info = PngImagePlugin.PngInfo()
            info.add_text("Comment", r"C:\private\source.png")
            im.save(self.data/(key+".png"), pnginfo=info)
            self.rows.append(dict(id=key, 名称=name, 版式="万象馆图鉴", 类别="鱼", 编号="001",
                                  学名="Fish name", 科普="=123+5", 名称来源="OCR", 图标=key+".png",
                                  源文件路径=r"C:\private\source.png", cls_conf=1,
                                  **dict.fromkeys(review.BASIC, "已核")))
        dataset.save(self.rows, [], backup_first=False, import_id=uuid4().hex)
        app._proof_cache["rows"] = None

    def post(self, route, status=200, **params):
        response = self.client.post("/api/"+route, json=params)
        self.assertEqual(response.status_code, status, (route, response.data[:300]))
        return response.json

    def snapshot(self):
        return self.client.get("/api/library").json

    def cards(self):
        return {r["id"]:r for r in self.client.get("/api/review").json}

    def select(self, keys):
        cards = self.cards()
        return [dict(id=k, rev=cards[k]["rev"]) for k in keys]

    def confirm(self, keys):
        self.post("review/confirm", versions={r["id"]:r["rev"] for r in self.select(keys)})

    def setup_gallery(self):
        pic = Image.open(self.data/"a.png").convert("RGBA")
        pic.paste("blue", mask=pic.getchannel("A"))
        buf = io.BytesIO()
        pic.save(buf, "PNG")
        store = api.db()
        return store.apply_many([
            ("new", dict(name="草鱼", aliases=["鱼甲"], png=(self.data/"a.png").read_bytes(),
                         category="鱼", number="001", size="2-4")),
            ("new", dict(name="鱼乙", png=buf.getvalue()))], store.snapshot()["revision"])["results"][0]

    def scan(self):
        return self.post("library/search", ids=list("abc"))

    def test_panel_preview_dark_border_and_obstruction(self):
        from title_evidence import panel_preview
        screen = Image.new("RGB",(1000,600))
        buf = io.BytesIO()
        screen.save(buf,"PNG")
        with self.assertRaises(ValueError):
            panel_preview(buf.getvalue())
        draw = ImageDraw.Draw(screen)
        draw.rectangle((100,60,899,539),fill=(38,38,38))
        draw.rectangle((143,90,245,120),fill=(59,59,59))
        buf = io.BytesIO()
        screen.save(buf,"PNG")
        result = panel_preview(buf.getvalue())
        self.assertTrue(result["low_contrast"])
        self.assertIn("enhanced",result)
        self.assertAlmostEqual(result["box"][0],100,delta=4)
        self.assertAlmostEqual(result["box"][1],60,delta=4)
        with self.assertRaises(ValueError):
            panel_preview(buf.getvalue(),"wrong")

    @patch("title_evidence.Originals.inspect",return_value=None)
    def test_page_preview_identity_and_fallback_never_change_results(self, _):
        self.setup_gallery()
        p = self.base/"screen.png"
        Image.new("RGB",(600,400),"orange").save(p)
        page = dict(源文件=p.name,源文件路径=str(p),原始标题="原文",标签页="科普",
                    原图摘要=hashlib.sha256(p.read_bytes()).hexdigest())
        self.rows[0]["证据页"] = [dict(page,原图摘要="changed"),page]
        dataset.save(self.rows, [], backup_first=False, import_id=uuid4().hex)
        before = self.scan()
        params = dict(self.select("a")[0],batch_id=before["batch_id"])
        route = "library/evidence"
        self.assertIn("unavailable",self.post(route,**params))
        data = self.post(route,page=1,**params)
        self.assertEqual((data["count"],data["number"],data["fields"]["原始标题"]),(2,2,"原文"))
        self.assertNotIn(str(self.base),json.dumps(data))
        with Image.open(io.BytesIO(base64.b64decode(data["original"]))) as im:
            self.assertEqual(im.getpixel((1,1)),(255,165,0))
        for i in (-1,True,2,"1"):
            self.post(route,400,page=i,**params)
        for k in ("batch_id","rev"):
            self.post(route,409,**{**params,k:"stale"})
        self.assertEqual(before["results"],self.scan()["results"])

    @patch("title_evidence.Originals.inspect",return_value=dict(title="鱼甲",number="001",
            category="鱼",size="2-4",glyph=None,sha="fixture"))
    def test_cache_never_reuses_decisions_or_skips_source_checks(self, header):
        self.setup_gallery()
        self.post("library/clear-cache")
        original = self.snapshot()
        cold = self.scan()
        hot = self.scan()
        self.assertEqual(cold["results"], hot["results"])
        self.assertEqual(cold["metrics"]["feature_misses"], 1)
        self.assertEqual(hot["metrics"]["feature_hits"], 3)
        self.assertEqual(hot["results"][0]["status"], "candidate")
        self.assertEqual(self.snapshot(), original)
        header.return_value = None
        self.assertNotEqual(self.scan()["results"][0]["status"], "candidate")
        self.post("library/clear-cache")
        self.assertEqual(self.scan()["metrics"]["feature_misses"], 1)
        (self.data/"a.png").write_bytes(b"broken")
        self.assertEqual(self.scan()["results"][0]["status"], "poor")
        self.assertFalse(proofdata.load_corr())

    def test_cache_cannot_hide_new_conflicting_reference(self):
        self.setup_gallery()
        prior = self.scan()
        store = api.db()
        store.apply("new",dict(name="共图变体",png=(self.data/"a.png").read_bytes()),prior["revision"])
        with self.assertRaises(api.library.StaleRevision):
            store.references(revision=prior["revision"])
        after = self.scan()
        self.assertNotEqual(after["revision"], prior["revision"])
        self.assertEqual(after["results"][0]["status"], "ambiguous")
        self.assertEqual(after["metrics"]["feature_misses"], 0)

    def test_impact_undo_is_read_only_and_a_stale_preview_cannot_apply(self):
        item = self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        before = self.snapshot()
        original = proofdata.load_corr()
        op = dict(op="toggle", revision=before["revision"], active=False,
                  item_id=item["item_id"], sample_id=item["sample_id"])
        d = self.post("library/diagnostics",revision=before["revision"])
        self.assertTrue(d["samples"][item["sample_id"]]["selected"])
        self.post("library/impact",409,**dict(op,item_id="other"))
        preview = self.post("library/impact",**op)
        self.assertEqual((preview["active_before"],preview["active_after"]),(2,1))
        self.assertEqual([i["id"] for i in preview["affected"] if i["stale"]],["a"])
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(proofdata.load_corr(),original)
        changed = self.post("library/action",**op)
        self.post("library/action",409,**op)
        self.post("library/diagnostics",409,revision=before["revision"])
        self.assertTrue(self.cards()["a"]["binding"]["stale"])
        current = self.snapshot()
        undo = dict(op="undo",revision=changed["revision"])
        back = self.post("library/impact",**undo)
        self.assertFalse(back["affected"][0]["stale"])
        self.assertEqual(self.snapshot(),current)
        self.post("library/action",**undo)
        self.assertEqual(self.snapshot()["items"],before["items"])
        self.assertFalse(self.cards()["a"]["binding"]["stale"])
        self.assertEqual(proofdata.load_corr(),original)

    def test_binding_cannot_silently_change_version(self):
        item = self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        op = dict(op="edit", item_id=item["item_id"], version="2", revision=self.snapshot()["revision"])
        self.assertTrue(self.post("library/impact",**op)["affected"][0]["stale"])
        self.post("library/action",**op)
        self.assertTrue(self.cards()["a"]["binding"]["stale"])

    def test_undo_preview_of_bulk_insert_leaves_image_bytes(self):
        self.setup_gallery()
        before=self.snapshot()
        preview=self.post("library/impact",op="undo",revision=before["revision"])
        self.assertEqual(preview["active_after"],0)
        self.assertEqual(self.snapshot(),before)
        for item in before["items"]:
            self.assertTrue(api.db().png(item["samples"][0]["id"]))

    def decide(self, op, keys, status=200, scan=None, **data):
        result = scan or self.scan()
        return self.post("library/decision",status,op=op,rows=self.select(keys),
                         batch_id=result["batch_id"],revision=result["revision"],**data)

    def bundle(self):
        response = self.client.post("/api/bundle/export", json={})
        try:
            self.assertEqual(response.status_code, 200)
            return response.data
        finally:
            response.close()

    @patch("title_evidence.Originals.inspect",return_value=dict(title="鱼甲",number="001",
            category="鱼",size="2-4",glyph=None,sha="fixture"))
    def test_ignore_restart_confirm_export_reimport(self, _header):
        self.setup_gallery()
        snap = self.snapshot()
        scan = self.scan()
        self.assertEqual([r["status"] for r in scan["results"]], ["candidate","conflict","conflict"])
        self.assertEqual(scan["groups"], [["b","c"]])
        self.assertEqual(proofdata.load_corr(), {})
        self.client = app.app.test_client()
        self.confirm("ab")
        self.assertEqual(set(proofdata.load_corr()), {"__review"})
        original = self.bundle()
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            raw = archive.read("_raw.json").decode()
            rows = json.loads(raw)["details"]
            self.assertNotIn("草鱼", raw)
            self.assertNotIn("__links", raw)
            self.assertEqual([r.get("来源已核", False) for r in rows], [True,True,False])
            self.assertEqual([r["名称"] for r in rows], ["鱼甲","未收录","未收录"])
        for _ in range(2):
            self.post("bundle/import", data=base64.b64encode(original).decode())
            self.assertEqual(proofdata.load_corr(), {})
            self.assertTrue(self.cards()["a"]["source_reviewed"])
            self.assertEqual(self.cards()["a"]["status"], "待校对")
            self.assertEqual(self.snapshot(), snap)
            self.decide("name","a",409,scan,name="草鱼")
            self.confirm("a")
            with zipfile.ZipFile(io.BytesIO(self.bundle())) as z:
                self.assertTrue(json.loads(z.read("_raw.json"))["details"][0]["来源已核"])

    def test_bind_rename_undo_and_reject(self):
        key = self.setup_gallery()["item_id"]
        self.confirm("ab")
        self.decide("bind","a",item_id=key)
        r = self.cards()["a"]
        self.assertFalse(r["binding"]["stale"])
        self.assertEqual(r["fields"][0][1], "鱼甲")
        self.decide("name","a",name="草鱼",item_id=key)
        self.assertEqual(self.cards()["a"]["status"], "需重核")
        self.assertTrue(self.cards()["a"]["binding"]["stale"])
        self.confirm("a")
        self.post("delivery",409,kind="wiki",rows=self.select("a"))
        self.decide("unbind","a")
        self.assertNotIn("binding", self.cards()["a"])
        self.decide("reject","a",item_id=key)
        self.assertNotIn(key, [x["item_id"] for x in self.scan()["results"][0]["candidates"]])
        self.decide("name","bc",name="全新物品")
        self.assertEqual(self.cards()["b"]["status"], "需重核")
        self.decide("undo_name","")
        self.assertEqual(self.cards()["b"]["fields"][0][1], "未收录")
        self.assertEqual(len(self.snapshot()["items"]),2)
        self.assertEqual(len(self.cards()),3)

    def test_reference_approval_stale_and_snapshots(self):
        self.decide("new","a",409,name="鱼甲")
        self.confirm("a")
        old = self.scan()
        added = self.decide("new","a",name="鱼甲")
        self.decide("bind","a",409,old,item_id=added["item_id"])
        self.assertEqual(self.scan()["results"][0]["status"],"insufficient")
        self.assertNotIn("binding",self.cards()["a"])
        old_spec = self.select("a")
        image = self.data/"a.png"
        original = image.read_bytes()
        image.write_bytes(b"changed")
        self.post("delivery",409,kind="icons",rows=old_spec)
        self.assertEqual(api.db().png(added["sample_id"]),original)
        self.assertEqual(self.cards()["a"]["status"],"需重核")
        self.decide("sample","a",409,item_id=added["item_id"])

    def test_preview_duplicate_approval_and_restore(self):
        with patch.object(api,"picker",return_value=self.data):
            preview = self.post("library/preview",picker="folder")
        self.assertEqual(len(preview["rows"]),3)
        self.assertFalse(self.snapshot()["items"])
        args = dict(token=preview["token"],revision=preview["revision"],
                    rows=[dict(index=i,op="new",name="鱼"+str(i)) for i in range(2)])
        self.post("library/import",400,**args)
        for entry in args["rows"]:
            entry["reviewed"]=True
        self.post("library/import",**args)
        self.post("library/import",409,**args)
        snap = self.snapshot()
        self.assertEqual(len(snap["items"]),2)
        self.assertEqual(self.scan()["results"][0]["status"],"ambiguous")
        backup = self.post("library/backup")
        self.post("library/action",op="undo",revision=snap["revision"])
        self.assertFalse(self.snapshot()["items"])
        with patch.object(api,"picker",return_value=Path(backup["path"])):
            self.post("library/restore",revision=self.snapshot()["revision"])
        self.assertEqual(self.snapshot()["items"],snap["items"])

    def test_delivery_whitelist_text_number_collision(self):
        self.setup_gallery()
        self.scan()
        self.post("delivery",409,kind="icons",rows=self.select("b"))
        self.confirm("bc")
        res = self.post("delivery",kind="wiki",rows=self.select("bc"))
        with zipfile.ZipFile(res["path"]) as z:
            data = z.read("manifest.json")
            rows = json.loads(data)
            self.assertNotIn(b"private",data)
            self.assertNotIn("草鱼",data.decode())
            self.assertEqual([r["图标"] for r in rows], ["icons/未收录.png","icons/未收录_2.png"])
            for r in rows:
                with Image.open(io.BytesIO(z.read(r["图标"]))) as pic:
                    self.assertNotIn("Comment",pic.info)
            book = load_workbook(io.BytesIO(z.read("Wiki资料.xlsx")))
            sheet = book.active
            self.assertEqual(sheet.max_row,3)
            for key in ("科普","编号","图标","序号","条目标识"):
                cell = sheet.cell(2, next(c.column for c in sheet[1] if c.value==key))
                self.assertEqual((cell.value,cell.data_type),(rows[0][key],"s"))
            book.close()
        single = self.post("delivery",kind="wiki",rows=self.select("c"))
        with zipfile.ZipFile(single["path"]) as z:
            self.assertEqual(json.loads(z.read("manifest.json"))[0]["条目标识"], rows[1]["条目标识"])
        neutral = self.post("delivery",kind="icons",naming="sequence",rows=self.select("b"))
        with zipfile.ZipFile(neutral["path"]) as z:
            self.assertEqual(json.loads(z.read("manifest.json")),[{"序号":"0001","图标":"icons/0001.png"}])
        for v in ("",r"C:\private\source.png"):
            self.post("proof/save",id="b",field="学名",value=v)
            self.confirm("b")
            self.post("delivery",400,kind="wiki",rows=self.select("b"))

    def test_same_paths_and_hostile_legacy_ids_do_not_share_edits(self):
        self.post("proof/save",id="a",field="名称",value="另一个")
        dataset.save(self.rows,[],import_id=uuid4().hex)
        self.assertEqual(self.cards()["a"]["fields"][0][1],"鱼甲")
        blob = io.BytesIO()
        with zipfile.ZipFile(blob,"w") as z:
            rows = [dict(self.rows[0],id=k) for k in ("a","a",None,"__links")]
            z.writestr("_raw.json",json.dumps(dict(details=rows)))
            z.write(self.data/"a.png","icons/a.png")
        dataset.import_bundle(io.BytesIO(blob.getvalue()))
        self.post("proof/save",id="a",field="名称",value="独立")
        self.assertEqual([c["fields"][0][1] for c in self.cards().values()],["独立","鱼甲","鱼甲","鱼甲"])
        self.post("proof/save",400,id="__links",field="名称",value="x")

    def test_name_origin_and_category_changes_cannot_make_a_match(self):
        self.setup_gallery()
        self.post("proof/save",id="a",field="类别",value="昆虫")
        self.post("proof/save",id="b",field="名称",value="草鱼")
        self.assertNotIn("candidate", [r["status"] for r in self.scan()["results"]])
        self.post("bundle/import", data=base64.b64encode(self.bundle()).decode())
        self.assertEqual(dataset.load()["details"][1]["名称来源"], "人工修订")
        self.assertNotIn("candidate", [r["status"] for r in self.scan()["results"]])


if __name__ == "__main__":
    unittest.main()
