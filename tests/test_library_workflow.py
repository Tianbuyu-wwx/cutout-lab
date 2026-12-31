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


    def test_recheck_only_suggests_and_obeys_cache_clear_(self):
        import library_recheck
        import title_evidence
        row = dict(self.rows[0], 名称="草鱼", 名称来源="OCR 字形复读", 原始标题="草",
                   尺寸="2-4", 标签页="基础信息", 疑点=[], 原图摘要="f"*64, 学名="")
        dataset.save([row], [], backup_first=False, import_id=uuid4().hex)
        self.setup_gallery()
        before = self.snapshot()
        agent = title_evidence.Originals
        h = dict(title="草", number="001", size="2-4", category="鱼", sha="f"*64, glyph={})
        with patch.object(agent, "inspect", return_value=h), patch.object(title_evidence, "usable", return_value=True), \
                patch.object(title_evidence, "contradicts", return_value=False), \
                patch.object(library_recheck, "original", return_value=library_recheck.Reading("草鱼", "草")):
            q = self.post("library/search", ids=["a"])["results"][0]
            self.assertEqual(q["status"], "candidate")
            self.assertTrue(q["spatial_check"])
            self.assertFalse(proofdata.load_corr())
            self.assertEqual(self.snapshot(), before)
            with patch.object(library_recheck, "clear_cache") as clear:
                self.post("library/clear-cache")
                clear.assert_called_once()

    def test_busy_query_does_not_start_concurrent_work_or_change_selection(self):
        before=self.snapshot()
        with app.ON_DEMAND:
            result=self.post("library/search",409,ids=["a"])
            self.assertIn("正在处理中",result["error"])
        self.assertEqual(len(self.post("library/search",ids=["a"])["results"]),1)
        self.assertEqual(self.snapshot(),before)

    def test_preview_shares_index_and_final_delivery_rereads_source(self):
        from gui import asset_api
        import delivery
        spec=self.select("abc")
        with patch.object(dataset,"load",wraps=dataset.load) as read:
            report=asset_api.preview_delivery(self.rows,spec,"wiki","name",{})
            self.assertEqual(read.call_count,1)
            self.assertTrue(all(p["ready"] for p in report))
        self.rows[1].update(标签页="基础信息",原图尺寸=[1000,600],
                            _raw=[dict(text="首次捕获",left=75,top=468),dict(text="最佳捕获",left=515,top=469)],
                            字段来源={"地区":[dict(raw=self.rows[1]["地区"])]})
        dataset.save(self.rows, [], backup_first=False, import_id=uuid4().hex)
        with self.assertRaisesRegex(ValueError,"旧版疑似误填"):
            delivery.create(self.rows,"wiki","name",self.base)
        self.assertFalse(list(self.base.glob("*.zip")))

    def test_legacy_table_residual_not_a_reference_or_group_vote(self):
        item=self.setup_gallery()
        self.rows[0].update(版式="万象馆图鉴",类别="鱼",标签页="基础信息",原图尺寸=[1000,600],
                            _raw=[dict(text="首次捕获",left=75,top=468),dict(text="最佳捕获",left=515,top=469)],
                            地区="23.01.01",字段来源={"地区":[dict(raw="23.01.01")]})
        dataset.save(self.rows, [], backup_first=False, import_id=uuid4().hex)
        app._proof_cache["rows"]=None
        before=self.snapshot()
        self.confirm("a")
        scan=self.post("library/search",ids=["a"])
        self.assertFalse(scan["groups"])
        result,=scan["results"]
        self.assertEqual((result["status"],result["candidates"]),("insufficient",[]))
        for op in ("new","sample","bind","name"):
            denial=self.decide(op,"a",400,scan=scan,item_id=item["item_id"],name="示例")
            self.assertIn("旧版疑似误填",denial["error"])
        self.assertEqual(self.snapshot(),before)

    def test_collection_not_a_reference_or_group_vote(self):
        item=self.setup_gallery()
        self.rows[0].update(收藏栏=True,标签页="收藏纪录")
        dataset.save(self.rows, [], backup_first=False, import_id=uuid4().hex)
        app._proof_cache["rows"]=None
        before=self.snapshot()
        self.confirm("a")
        search=self.post("library/search",ids=["a"])
        self.assertFalse(search["groups"])
        result,=search["results"]
        self.assertEqual(result["status"],"insufficient")
        self.assertEqual(result["candidates"],[])
        for op in ("new","sample","bind","name"):
            denial=self.decide(op,"a",400,scan=search,item_id=item["item_id"],name="示例")
            self.assertIn("个人纪录",denial["error"])
        self.assertEqual(self.snapshot(),before)

    def pose_source(self, name="草鱼", color=(230, 20, 15), delta=0):
        path = self.base/"poses"
        path.mkdir(exist_ok=True)
        im = Image.new("RGBA", (80, 80))
        ImageDraw.Draw(im).ellipse((8, 20+delta, 70, 59), fill=color)
        im.save(path/(name+".png"))
        return path

    def preview_in(self, path, picker="folder"):
        with patch.object(api, "picker", return_value=path):
            result = self.post("library/preview", picker=picker)
        return result.pop("rows"), result

    def test_pose_approval_is_explicit_atomic_bound_to_preview_and_undoable(self):
        item = self.setup_gallery()
        before = self.snapshot()
        folder = self.pose_source()
        original = (folder/"草鱼.png").read_bytes()
        _, request = self.preview_in(folder)
        self.pose_source(color="blue")  # consent applies only to the preview
        pair, = self.post("library/poses", **request)["rows"]
        self.assertEqual(pair, dict(index=0, item_id=item["item_id"], sample_id=item["sample_id"], slots=4))
        approved = dict(pair, reviewed=True)
        for bad in ([], [pair], [dict(approved, reviewed=1)], [dict(approved, index=False)],
                    [approved, approved], [dict(approved, item_id=before["items"][1]["id"])],
                    [dict(approved, sample_id="changed")], [dict(approved, name="更改标题")]):
            self.post("library/poses", 400, rows=bad, **request)
        self.assertEqual(self.snapshot(), before)
        out = self.post("library/poses", rows=[approved], **request)
        self.post("library/poses", 409, rows=[approved], **request)
        updated = self.snapshot()
        self.assertEqual(len(updated["items"]), 2)
        samples = updated["items"][0]["samples"]
        self.assertEqual(samples[:1], before["items"][0]["samples"])
        self.assertEqual(api.db().png(samples[1]["id"]), original)
        self.assertEqual(updated["items"][1], before["items"][1])
        api.db().apply("undo", {}, out["revision"])
        self.assertEqual(self.snapshot()["items"], before["items"])

    def test_pose_comparison_rejects_conflicts_aliases_shared_and_unusable_samples(self):
        self.setup_gallery()
        snap = self.snapshot()
        folder = self.pose_source()
        refs = api.db().references()
        from copy import deepcopy
        from library_import import pose_comparisons, preview, flag_conflicts
        def valid(items, **fields):
            entries = preview(folder)
            entries[0].update(fields)
            flag_conflicts(entries, items)
            return pose_comparisons(entries, items, refs, api.image_features.extract)["rows"]
        self.assertTrue(valid(snap["items"]))
        for field, bad in (("version","v2"), ("category","其他"), ("number","002"),
                           ("size","2-3"), ("name","鱼甲"), ("name","草虾")):
            self.assertFalse(valid(snap["items"], **{field:bad}))
        for change in (dict(shared=True), dict(active=False)):
            items = deepcopy(snap["items"])
            items[0]["samples"][0].update(change)
            self.assertFalse(valid(items))
        items = deepcopy(snap["items"])
        items[1]["aliases"] = ["草鱼"]
        self.assertFalse(valid(items))
        items[1]["aliases"] = []
        items[0]["samples"] *= 5
        self.assertFalse(valid(items))
        self.pose_source(color="blue", delta=3)
        self.assertFalse(valid(snap["items"]))  # visually belongs to a different item
        self.pose_source(color="red")
        self.assertFalse(valid(snap["items"]))  # identical pixels, different PNG metadata
        self.pose_source()
        self.pose_source(name="他物")
        self.assertFalse(valid(snap["items"]))  # shared within the import

    def test_pose_changed_revision_and_over_capacity_fail_before_writing(self):
        self.setup_gallery()
        _, request = self.preview_in(self.pose_source())
        pair, = self.post("library/poses", **request)["rows"]
        pair["slots"] = 1
        pairs = [pair,dict(pair,index=1)]
        with self.assertRaises(ValueError):
            api.pose_operations([dict(png=b"",source={})]*2, pairs,
                                [dict(row,reviewed=True) for row in pairs])
        api.db().apply("new", dict(name="临时"), request["revision"])
        self.post("library/poses", 409, **request)
        self.post("library/poses", 409, rows=[dict(pair, reviewed=True)], **request)
        self.assertEqual(len(self.snapshot()["items"][0]["samples"]), 1)

    def title_preview(self, texts):
        import numpy as np
        folder = self.base/"title"
        folder.mkdir(exist_ok=True)
        glyph = api.title_evidence._pack_glyph(np.eye(8, dtype=np.float32), 2.05)
        def read(path):
            k = int(path.stem)
            return dict(title=texts[k], sha=str(k)*64, glyph=glyph, number="001", category="鱼", size="2-4")
        for i in range(len(texts)):
            (folder/f"{i}.png").touch()
        (folder/"names.csv").write_text("文件名,名称\n0.png,鱼乙\n", "utf8")
        with patch.object(api.title_evidence, "read", side_effect=read):
            return self.preview_in(folder, "read_titles")

    @patch.object(api.title_evidence, "contradicts", return_value=False)
    def test_title_pixels_ignore_name_map_and_require_human_choices(self, _):
        first = self.setup_gallery()
        before = self.snapshot()
        entries, request = self.title_preview(["草鱼","","鱼甲","鱼乙"])
        self.assertEqual(entries[0]["item_id"],first["item_id"])
        self.assertNotIn("reading", entries[1])
        self.assertNotIn("title_sample", entries[0])
        self.assertTrue(entries[1]["manual"])
        self.assertNotIn("item_id",entries[1])
        self.assertTrue(entries[2]["invalid"])  # alias
        self.assertEqual(self.snapshot(), before)
        original = dict(index=0, op="title", reviewed=True)
        second_id = entries[3]["item_id"]
        manual = dict(original, index=1, item_id=second_id)
        for bad in ([dict(original,reviewed=False)], [dict(original,item_id=second_id)],
                    [dict(original,index=1)], [dict(original,index=2)], [manual,dict(original,index=3)]):
            self.post("library/import",400,rows=bad,**request)
        with patch.object(api.title_evidence, "contradicts", return_value=True):
            self.post("library/import",400,rows=[original,manual],**request)
        self.assertEqual(self.snapshot(), before)
        res = self.post("library/import", rows=[original,manual], **request)
        saved = self.snapshot()
        self.assertEqual([x["title_sample"]["sha"] for x in saved["items"]], ["0"*64,"1"*64])
        self.assertEqual(api.title_evidence.Titles(api.library_match.prepare_references(
            api.db().references())).identify(dict(glyph=saved["items"][0]["title_sample"],
                                                  sha="0"*64, number="001", category="鱼", size="2-4")), None)
        entries, _request = self.title_preview(["草鱼","","鱼甲","鱼乙"])
        self.assertTrue(entries[0]["invalid"])
        api.db().apply("undo",{},res["revision"])
        self.assertEqual(self.snapshot()["items"], before["items"])

    def focus_query(self):
        # A blue reference and a visibly different red query. A name can
        # narrow the intake but must not independently trigger a suggestion.
        self.setup_gallery()
        file = self.base/"source.png"
        Image.new("RGB", (100, 100), "blue").save(file)
        row = dict(self.rows[1], 名称="鱼乙", 原始标题="鱼乙", 类别="鱼", 编号="001",
                   尺寸="2-4", 源文件=file.name, 源文件路径=str(file),
                   原图摘要=hashlib.sha256(file.read_bytes()).hexdigest())
        dataset.save([row], [], backup_first=False, import_id=uuid4().hex)
        import numpy as np
        glyph = api.title_evidence._pack_glyph(np.eye(8, dtype=np.float32), 2.05)
        folder = self.base/"screens"
        folder.mkdir()
        for i in range(3):
            Image.new("RGB", (100, 100), ("blue", "magenta", "yellow")[i]).save(folder/f"{i}.png")

        def read(path, expected=""):
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            if expected and expected != sha:
                raise ValueError("原图变化")
            return dict(sha=sha, title="鱼乙", glyph=glyph, number="002" if path.stem=="2" else "001",
                        category="鱼", size="2-4")

        for mock in [patch.object(api.title_evidence, "read", side_effect=read),
                     patch.object(api.title_evidence, "contradicts", return_value=False)]:
            mock.start()
            self.addCleanup(mock.stop)
        scan = self.post("library/search", ids=["b"])
        self.assertNotEqual(scan["results"][0]["status"], "candidate")
        return file, folder, dict(batch_id=scan["batch_id"], revision=scan["revision"], rows=self.select("b"))

    def test_focus_limits_review_to_other_sources_then_rechecks_changes(self):
        file, folder, focus = self.focus_query()
        before = self.snapshot()
        with patch.object(api, "picker", return_value=folder):
            for bad in [dict(focus,batch_id="wrong"), dict(focus,revision="stale"),
                        dict(focus,rows=[dict(id="b",rev="wrong")])]:
                self.post("library/preview",409,picker="read_titles",focus=bad)
            self.post("library/preview",400,picker="titles",focus=focus)
            preview = self.post("library/preview",picker="read_titles",focus=focus)
        self.assertEqual(preview["focus"],dict(total=3,usable=1,requested=1))
        self.assertEqual([r["file"] for r in preview["rows"]],["1.png"])
        self.assertEqual(preview["rows"][0]["index"],0)
        self.assertNotIn("reading",preview["rows"][0])
        self.assertEqual(before,self.snapshot())
        request = dict(token=preview["token"],revision=focus["revision"])
        self.post("library/poses",400,**request)
        good = dict(index=0, op="title", reviewed=True)
        self.post("library/import",400,rows=[dict(good,index=1)],**request)
        file.write_bytes(b"changed")
        self.post("library/import",409,rows=[good],**request)
        self.assertEqual(before,self.snapshot())

    def test_focus_filters_wrong_strokes_even_when_overall_overlap_is_high(self):
        import numpy as np
        pack = api.title_evidence._pack_glyph
        similar = api.title_evidence.same_print
        mask = np.zeros((32,192), dtype=np.float32)
        mask[5:26,::2] = 1
        first = pack(mask, 10)
        self.assertTrue(similar(first, first))
        self.assertFalse(similar(first, dict(first,width=9)))
        self.assertFalse(similar(first, {"bits":"?"}))
        mask[5:26, :7] = 0
        # One altered cell in a long title vetoes good global overlap.
        self.assertFalse(similar(first, pack(mask, 10)))

    def test_focus_cannot_use_confirmed_matches_rejections_or_user_edits(self):
        _, folder, focus = self.focus_query()
        result = self.post("library/search",ids=["b"])
        for change in (dict(binding={"item_id":"B"}), dict(status="candidate"), dict(status="poor")):
            response = dict(result, results=[dict(result["results"][0], **change)])
            with patch.object(api,"search",return_value=response):
                self.assertFalse(api.focus_clues(focus,self.snapshot(),True)[2])
        for override in ({"__rejected":{"b":{}}},{"b":{"名称":"鱼乙"}}):
            with patch.object(proofdata,"load_corr",return_value=override):
                self.assertFalse(api.focus_clues(focus,self.snapshot(),True)[2])

    def test_focus_png_requires_manual_target_and_never_binds(self):
        file, folder, focus = self.focus_query()
        with patch.object(api, "picker", return_value=folder):
            p = self.post("library/preview",picker="read_titles",focus=focus)
        item = p["rows"][0]["item_id"]
        self.post("library/import",token=p["token"],revision=p["revision"],
                  rows=[dict(index=0,item_id=item,op="title",reviewed=True)])
        prior = self.snapshot()
        focus["revision"] = prior["revision"]
        folder = self.pose_source("鱼乙",(14,35,237),1)
        self.pose_source("草鱼")
        with patch.object(api,"picker",return_value=folder):
            png = self.post("library/preview",picker="folder",focus=focus)
        self.assertEqual(len(png["rows"]),1)
        row = png["rows"][0]
        self.assertTrue(row["manual"])
        self.assertFalse({"item_id","focus_target","source","reading"} & set(row))
        self.assertEqual(row["file"],"鱼乙.png")
        request = dict(token=png["token"],revision=png["revision"])
        good = dict(index=0,item_id=item,op="sample",reviewed=True)
        for changes in (dict(reviewed=1),dict(item_id="fake"),dict(op="new"),dict(name="ignored")):
            self.post("library/import",400,rows=[dict(good,**changes)],**request)
        self.assertEqual(prior,self.snapshot())
        self.post("library/import",rows=[good],**request)
        self.assertEqual(len(next(r for r in self.snapshot()["items"] if r["id"]==item)["samples"]),2)
        self.assertNotIn("binding", self.cards()["b"])
        self.assertEqual(proofdata.load_corr().get("__links",{}),{})
        self.post("library/import",409,rows=[good],**request)
        api.db().apply("undo",{},self.snapshot()["revision"])
        self.assertEqual(prior["items"],self.snapshot()["items"])

    def test_focus_veto_for_alias_shared_source_name_collision_and_version(self):
        lib = api.library_import
        for value in ("", "1-2 ", "2", "1.2-3cm", [1,2]):
            self.assertIsNone(lib.focus_key(dict(category="鱼",number="011",size=value)))
        import numpy as np
        glyph = api.title_evidence._pack_glyph(np.eye(8,dtype=np.float32),2.05)
        other = api.title_evidence._pack_glyph(np.fliplr(np.eye(8,dtype=np.float32)),2.05)
        template = dict(category="鱼",number="011",size="1-2",sha="f"*64,**glyph)
        key = lib.focus_key(template)
        subject = dict(name="甲鱼", title_sample=template)
        def titles(words, rows=(), sources=set()):
            return lib.focus_rows([subject], rows, {key:words}, sources, True, {key:glyph})
        self.assertEqual(titles({"甲鱼"}), [subject])
        self.assertFalse(titles({"乙鱼"}))
        self.assertFalse(lib.focus_rows([subject], [], {key:{"甲鱼"}}, set(), True, {key:other}))
        self.assertFalse(titles({"甲鱼","乙鱼"}))
        self.assertFalse(titles({"甲鱼"}, [subject]))
        self.assertFalse(titles({"甲鱼"}, sources={template["sha"]}))
        item = dict(name="甲鱼",id="A",title_sample=template,samples=[dict(digest="d",active=True,shared=False)])
        row = dict(name="甲鱼",source=dict(kind="png",file="甲鱼.png"),digest="e",issues=[])
        def pick(items, entries, keys={key:{"甲鱼"}}, sources=set()):
            return lib.focus_rows(entries,items,keys,sources,False,{key:glyph})
        self.assertEqual(len(pick([item],[row])),1)
        self.assertFalse(pick([item],[row],sources={template["sha"]}))
        for terms in ({"甲鱼","甲鲤"},{"甲鲤"},{""}):
            self.assertFalse(pick([item],[row],keys={key:terms}))
        for edits in [dict(version="v"),dict(source=dict(kind="png",file="乙鱼.png")),
                      dict(digest="d"),dict(size="2-3"),dict(issues=["同图异名"])]:
            self.assertFalse(pick([item],[dict(row,**edits)]))
        self.assertFalse(pick([item],[row,dict(row,name="乙鱼")]))
        self.assertFalse(pick([item,dict(item,id="B",name="乙鱼")],[row]))
        self.assertFalse(pick([item,dict(item,id="B",name="乙鱼",aliases=["甲鱼"],title_sample=None)],[row]))
        self.assertFalse(pick([dict(item,samples=[dict(item["samples"][0],shared=True)])],[row]))

    def scan(self):
        return self.post("library/search", ids=list("abc"))

    def test_manual_source_recovery_cannot_promote_unlisted_same_icon_or_ocr_collision(self):
        import originals
        self.setup_gallery()
        folder = (self.base/"找回").resolve()
        folder.mkdir()
        # The final two simulated OCR errors are exact registered titles.
        names = ["草魚", "早鱼", "艹鱼", "草鱼苗", "青草鱼", "鱼申", "魚甲", "甲鱼",
                 "鱼甲乙", "鱼乙甲", "鱼甲", "草鱼"]
        rows = []
        for i, name in enumerate(names):
            png = folder/f"改名-{i}.png"
            Image.new("RGB", (160, 90), (i, 150, 180)).save(png)
            rows.append(dict(self.rows[0], id=f"new{i}", 名称=name, 原始标题=name,
                             源文件="同名.png", 源文件路径=str(self.base/str(i)/"同名.png"),
                             原图摘要=hashlib.sha256(png.read_bytes()).hexdigest()))
        dataset.save(rows, [], backup_first=False, import_id=uuid4().hex)
        ids = [r["id"] for r in rows]
        before = self.post("library/search", ids=ids)["results"]
        self.assertEqual(len(before), len(names))
        self.assertNotIn("candidate", [r["status"] for r in before])
        revision = self.snapshot()["revision"]
        with patch.object(originals, "_links", {}):
            self.assertEqual(self.post("proof/locate", folder=str(folder))["matched"], len(names))
            for i, row in enumerate(rows):
                with self.client.get(f"/api/proof/source/new{i}?full=1") as image:
                    self.assertEqual(hashlib.sha256(image.data).hexdigest(), row["原图摘要"])
            self.assertEqual(before, self.post("library/search", ids=ids)["results"])
        self.assertEqual(revision, self.snapshot()["revision"])
        self.assertEqual(proofdata.load_corr(), {})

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

    def archive_binding(self, name, legacy=False):
        from gui import project_api
        import project_store
        store=project_api.store()
        pid=store.create(name)
        rows,blobs=project_api.capture()
        if legacy:
            for row in rows:
                for key in ("samples","identity","source_changed"):
                    row["binding"].pop(key,None)
        store.archive(pid,store.view(pid)["rev"],"同名批次","春",rows,blobs,project_store.digest(rows))
        return store.path(pid)

    def test_impact_checks_current_retained_and_archived_without_writes(self):
        item=self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        self.confirm("a")
        current=proofdata.correction_path()
        previous=self.data/("corrections-"+uuid4().hex+".json")
        previous.write_bytes(current.read_bytes())
        new=self.archive_binding("新项目")
        old=self.archive_binding("旧项目",legacy=True)
        locked=(new,old,previous,current,self.data/"a.png",self.data/"_raw.json")
        before=[p.read_bytes() for p in locked]
        op=dict(op="toggle",active=False,**item,revision=self.snapshot()["revision"])
        preview=self.post("library/impact",**op)
        self.assertNotIn("source.png",json.dumps(preview))
        self.assertEqual(len(preview["affected"]),1)
        info=preview["history"]
        self.assertEqual((info["projects"],info["retained"],info["skipped"]),(2,1,[]))
        self.assertEqual(len(info["rows"]),3)
        rows={r["project"]:r for r in info["rows"]}
        for name in ("新项目",""):
            self.assertEqual((rows[name]["before"],rows[name]["after"]),("匹配","无有效绑定图"))
        self.assertEqual(rows["旧项目"]["after"],"旧关联待核")
        self.assertTrue(rows["旧项目"]["limited"])
        self.assertEqual(rows["旧项目"]["image_after"],"不可用")
        self.assertEqual([p.read_bytes() for p in locked],before)
        applied=self.post("library/action",impact=preview["impact"],**op)
        self.assertIn("项目 2 条",self.snapshot()["history"][0]["detail"])
        self.assertTrue(self.cards()["a"]["binding"]["stale"])
        self.assertEqual(self.cards()["a"]["status"],"已确认")
        self.post("library/action",409,impact=preview["impact"],**op)
        undo=dict(op="undo",revision=applied["revision"])
        back=self.post("library/impact",**undo)
        self.assertEqual(sum(r["after"]=="匹配" for r in back["history"]["rows"]),2)
        self.post("library/action",impact=back["impact"],**undo)
        self.assertFalse(self.cards()["a"]["binding"]["stale"])
        self.assertEqual([p.read_bytes() for p in locked],before)

    def test_impact_rejects_changed_review_or_different_action_on_same_revision(self):
        item=self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        snap=self.snapshot()
        op=dict(op="edit",item_id=item["item_id"],version="下一版",revision=snap["revision"])
        preview=self.post("library/impact",**op)
        self.post("library/action",409,impact=preview["impact"],**dict(op,version="另一版"))
        self.archive_binding("另一个窗口新增归档")
        self.post("library/action",409,impact=preview["impact"],**op)
        preview=self.post("library/impact",**op)
        self.assertEqual(preview["history"]["rows"][0]["after"],"资料不符")
        self.decide("unbind","a")
        self.post("library/action",409,impact=preview["impact"],**op)
        self.assertEqual(self.snapshot(),snap)

    def test_reference_and_current_identity_are_checked_separately(self):
        item=self.setup_gallery()
        store=api.db()
        pic=Image.open(self.data/"a.png").convert("RGBA")
        pic.putpixel((30,30),(1,2,3,255))
        buf=io.BytesIO()
        pic.save(buf,"PNG")
        store.apply("sample",dict(item_id=item["item_id"],png=buf.getvalue()),store.snapshot()["revision"])
        self.decide("bind","a",item_id=item["item_id"])
        self.archive_binding("两张样图")
        info=self.post("library/impact",op="toggle",active=False,**item,revision=self.snapshot()["revision"])
        row=info["history"]["rows"][0]
        self.assertEqual((row["before"],row["after"]),("匹配","匹配"))
        self.assertEqual((row["image_before"],row["image_after"]),("可用","不可用"))
        self.assertFalse(info["affected"][0]["stale"])

    def test_partial_history_reports_unreadable_files_without_reading_exports(self):
        item=self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        good=self.archive_binding("完整项目")
        invalid=good.parent/(uuid4().hex+".sqlite3")
        invalid.write_bytes(b"truncated")
        old=self.data/("corrections-"+uuid4().hex+".json")
        old.write_bytes(b"{")
        (self.data/"corrections-temp.json").write_bytes(b"{")
        info=self.post("library/impact",op="toggle",active=False,**item,revision=self.snapshot()["revision"])
        self.assertEqual(len(info["history"]["skipped"]),2)
        self.assertEqual(len(info["history"]["rows"]),1)
        self.assertEqual(invalid.read_bytes(),b"truncated")
        self.assertEqual(old.read_bytes(),b"{")
        self.assertNotIn(str(self.base),json.dumps(info))

    def test_backup_history_is_separate_from_the_live_binding_and_bad_archives(self):
        item=self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        dataset.backup()
        backup=next(dataset.HIST.glob("_raw_*.zip"))
        contents=backup.read_bytes()
        self.decide("unbind","a")
        (dataset.HIST/"_raw_truncated.zip").write_bytes(b"bad zip")
        with zipfile.ZipFile(dataset.HIST/"_raw_empty.zip","w") as z:
            z.writestr("_raw.json",b"{}")
        op=dict(op="toggle",active=False,**item,revision=self.snapshot()["revision"])
        info=self.post("library/impact",**op)
        self.assertEqual(info["affected"],[])
        history=info["history"]
        self.assertEqual((history["backups"],len(history["skipped"])),(2,1))
        self.assertEqual(len(history["rows"]),1)
        row=history["rows"][0]
        self.assertEqual((row["kind"],row["after"]),("备份","无有效绑定图"))
        self.assertEqual(backup.read_bytes(),contents)

    def test_failed_impact_commit_rolls_back_and_other_same_name_is_independent(self):
        import library
        item=self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        self.archive_binding("归档")
        store=api.db()
        another=store.apply("new",dict(name="草鱼",png=(self.data/"c.png").read_bytes()),
                            self.snapshot()["revision"])
        before=self.snapshot()
        unrelated=self.post("library/impact",op="edit",name="新草鱼",item_id=another["item_id"],
                            revision=before["revision"])
        self.assertFalse(unrelated["affected"] or unrelated["history"]["rows"])
        op=dict(op="toggle",active=False,**item,revision=before["revision"])
        info=self.post("library/impact",**op)
        original=proofdata.correction_path().read_bytes()
        with patch.object(library,"_event",side_effect=OSError("中断")):
            self.post("library/action",400,impact=info["impact"],**op)
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(proofdata.correction_path().read_bytes(),original)
        self.assertFalse(self.cards()["a"]["binding"]["stale"])
        self.assertEqual(len(store.references()),3)

    def test_restore_rechecks_backup_and_never_guesses_by_same_name(self):
        item=self.setup_gallery()
        self.decide("bind","a",item_id=item["item_id"])
        self.archive_binding("恢复对照")
        store=api.db()
        selected=self.base/"old.zip"
        store.backup(selected)
        backup=selected.read_bytes()
        self.post("library/action",op="edit",item_id=item["item_id"],name="新名字",
                  revision=self.snapshot()["revision"])
        before=self.snapshot()
        rev=before["revision"]
        with patch.object(api,"picker",return_value=selected):
            info=self.post("library/restore",revision=rev,preview=True)
        row=info["history"]["rows"][0]
        self.assertEqual((row["before"],row["after"]),("名称不符","匹配"))
        self.assertNotIn(str(self.base),json.dumps(info))
        self.assertEqual(self.snapshot(),before)
        store.backup(selected)
        self.post("library/restore",409,revision=rev,token=info["token"],impact=info["impact"])
        self.assertEqual(self.snapshot(),before)
        selected.write_bytes(backup)
        with patch.object(api,"picker",return_value=selected):
            info=self.post("library/restore",revision=rev,preview=True)
        self.post("library/restore",revision=rev,token=info["token"],impact=info["impact"])
        self.post("library/restore",409,revision=rev,token=info["token"],impact=info["impact"])
        self.assertFalse(self.cards()["a"]["binding"]["stale"])
        self.assertNotEqual(self.snapshot()["revision"],rev)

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
