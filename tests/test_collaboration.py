"""Two independent workspaces, the shipped bundle importer and local review endpoints."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app, field_api
import collaboration as co
import dataset
import proofdata


class OfflineReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.client = app.app.test_client()
        for obj, attr in [(dataset, "DATA"), (dataset, "HIST"), (app, "ROOT"),
                          (proofdata, "DATA"), (proofdata, "CORR"), (app, "log")]:
            ctx = patch.object(obj, attr, getattr(obj, attr))
            ctx.start()
            self.addCleanup(ctx.stop)
        app.log = lambda message: None
        self.use("sender")
        Image.new("RGBA", (64, 64), "red").save(dataset.DATA/"原图.png")
        rows = [dict(id="private-id-"+str(i), 名称="青鱼", 类别="鱼", 版式="万象馆图鉴",
                     图标="原图.png", 学名="Fish", 编号=str(i), 地区="湖边", 出没地="浅滩",
                     简介="原文", 源文件路径="C:/private/照片.png", cls_conf=1.0) for i in range(2)]
        self.batch = "a"*32
        dataset.save(rows, [], backup_first=False, import_id=self.batch)
        with self.client.post("/api/bundle/export", json={}) as bundle:
            self.bundle = base64.b64encode(bundle.data).decode()
        self.start()
        self.use("receiver")
        # Also exercise an import into a folder with a colliding icon name.
        Image.new("RGBA", (64, 64), "blue").save(dataset.DATA/"原图.png")
        self.load()
        self.start()
        self.assertNotEqual(self.batch, "a"*32)
        self.assertNotEqual(dataset.load()["details"][0]["图标"], "原图.png")

    def use(self, name):
        app.ROOT = self.root/name
        dataset.DATA = proofdata.DATA = app.ROOT/"out/wiki_data"
        dataset.DATA.mkdir(parents=True, exist_ok=True)
        proofdata.CORR = dataset.DATA/"corrections.json"
        dataset.HIST = dataset.DATA/"history"
        self.batch = dataset.load()["meta"].get("import_id")

    def load(self):
        res = self.client.post("/api/bundle/import", json={"data": self.bundle})
        self.assertEqual(res.status_code, 200, res.json)
        self.batch = field_api.batch()

    def api(self, op, status=200, **params):
        res = self.client.post("/api/review/collaboration", json=dict(op=op, batch=self.batch, **params))
        self.assertEqual(res.status_code, status, res.json)
        return res.json

    def start(self):
        self.api("start", token=self.api("overview")["token"])

    def edit(self, i=0, **values):
        for field, value in values.items():
            res = self.client.post("/api/proof/save", json=dict(id="private-id-"+str(i), field=field, value=value))
            self.assertEqual(res.status_code, 200)

    def confirm(self, i=0):
        card = self.client.get("/api/review").json[i]
        res = self.client.post("/api/review/confirm", json=dict(batch=self.batch, versions={card["id"]:card["rev"]}))
        self.assertEqual(res.status_code, 200, res.json)

    def outgoing(self):
        return self.api("outgoing", token=self.api("overview")["token"])

    def export(self, picks=None):
        out = self.outgoing()
        indices = picks if picks is not None else list(range(len(out["rows"])))
        result = self.api("export", indices=indices, token=out["token"])
        return dict(text=Path(result["path"]).read_text("utf8"), code=result["code"])

    def send(self, **values):
        self.use("sender")
        self.edit(**values)
        packet = self.export()
        self.use("receiver")
        return packet

    def prepare(self, packet):
        view = self.api("preview", text=packet["text"])
        indices = [r["index"] for r in view["rows"] if r["kind"] != "locked"]
        conflicts = [r["index"] for r in view["rows"] if r["kind"] == "conflict"]
        return dict(**packet, token=view["token"], indices=indices, conflicts=conflicts)

    def undo(self, index=0, status=200):
        info = self.api("overview")
        result = self.api("withdraw", status=status, token=info["token"], id=info["history"][index]["id"])
        return result.get("count")

    def local(self, i=0):
        return proofdata.load_corr().get("private-id-"+str(i), {})

    def test_partial_conflict_then_reimport_and_reapprove(self):
        packet = self.send(地区="北方", 出没地="深水")
        self.edit(地区="南方", 简介="本机内容")
        self.confirm()
        args = self.prepare(packet)
        self.assertEqual(args["conflicts"], [0])
        self.api("receive", 400, **(args | dict(conflicts=[])))
        self.assertEqual(self.local()["地区"], "南方")
        self.api("receive", **(args | dict(indices=[1], conflicts=[])))
        self.assertEqual(self.local(), dict(地区="南方", 简介="本机内容", 出没地="深水"))
        self.assertEqual(self.local(1), {})
        self.assertNotIn("private-id-0", proofdata.load_corr()["__review"])
        args = self.prepare(packet)
        self.assertEqual(args["indices"], [0])
        self.api("receive", **args)
        self.assertEqual(self.local()["地区"], "北方")
        self.confirm()
        self.assertEqual(self.undo(1), 1)
        self.assertEqual(self.local(), dict(地区="北方", 简介="本机内容"))
        self.assertNotIn("private-id-0", proofdata.load_corr()["__review"])
        self.assertEqual(self.undo(), 1)
        self.assertEqual(self.local()["地区"], "南方")
        self.assertEqual(self.prepare(packet)["indices"], [])
        self.api("receive", 400, **(self.prepare(packet) | dict(indices=[0], conflicts=[0])))

    def test_unknown_or_changed_file_and_stale_view(self):
        packet = self.send(地区="北方")
        args = self.prepare(packet)
        self.api("receive", 409, **(args | dict(code="wrong")))
        self.api("receive", 409, **(args | dict(text=args["text"].replace("北方","西方"))))
        self.edit(出没地="山涧")
        self.api("receive", 409, **args)
        self.assertEqual(self.local(), dict(出没地="山涧"))
        self.api("receive", **self.prepare(packet))
        self.assertEqual(self.local(), dict(地区="北方", 出没地="山涧"))

    def test_undo_preserves_new_edits_even_when_text_returns(self):
        packet = self.send(地区="北方", 出没地="深水", 学名="New species")
        self.api("receive", **self.prepare(packet))
        self.edit(地区="西方", 出没地="池塘")
        self.edit(地区="北方")
        self.assertEqual(self.undo(), 1)
        self.assertEqual(self.local(), dict(地区="北方", 出没地="池塘"))

    def test_out_of_order_withdraw_does_not_resurrect(self):
        self.edit(地区="起点")
        for value in ["北","中","南"]:
            self.api("receive", **self.prepare(self.send(地区=value)))
        self.assertEqual(self.undo(1), 0)
        self.assertEqual(self.local()["地区"], "南")
        self.assertEqual(self.undo(0), 1)
        self.assertEqual(self.local()["地区"], "北")
        self.assertEqual(self.undo(2), 1)
        self.assertEqual(self.local()["地区"], "起点")

    def test_same_value_and_repeat_are_no_ops(self):
        packet = self.send(地区="湖心")
        self.edit(地区="湖心")
        self.assertEqual(self.prepare(packet)["indices"], [])
        self.use("sender")
        self.assertEqual(self.prepare(packet)["indices"], [])

    def test_identity_requires_individual_decision(self):
        args = self.prepare(self.send(名称="青鳞鱼", 学名="Fish minor", 地区="湖心"))
        self.assertEqual(args["conflicts"], [0, 1, 2])
        self.api("receive", 400, **(args | dict(indices=[1], conflicts=[])))
        self.assertFalse(self.local())

    def test_nonmatching_or_missing_baseline_is_read_only(self):
        packet = self.send(地区="北方")
        self.use("third")
        self.load()
        self.assertEqual(self.prepare(packet)["indices"], [])
        self.edit(学名="Other fish")
        self.start()
        args = self.prepare(packet)
        self.assertEqual(args["indices"], [])
        self.api("receive", 409, **(args | dict(indices=[0])))
        self.assertEqual(self.local(), dict(学名="Other fish"))

    def test_changed_icons_are_not_transferred(self):
        self.use("sender")
        Image.new("RGBA", (64,64), "green").save(dataset.DATA/"原图.png")
        packet = self.export()
        self.use("receiver")
        picture = dataset.DATA/dataset.load()["details"][0]["图标"]
        Image.new("RGBA", (64,64), "black").save(picture)
        content = picture.read_bytes()
        view = self.api("preview", text=packet["text"])
        self.assertTrue(all("双方都改了图标" in r["status"] for r in view["rows"]))
        self.api("receive", 400, **(self.prepare(packet) | dict(indices=[0])))
        self.assertEqual(content, picture.read_bytes())

    def test_same_id_name_and_png_cannot_bridge_games_versions_or_layouts(self):
        packet = self.send(地区="北方")
        for field in ("游戏", "game", "版本", "version", "变体", "variant", "版式", "layout", "标签页"):
            with self.subTest(field=field):
                self.use("separate-"+field)
                self.load()
                data = dataset.load()
                data["details"][0][field] = "独立副本"
                dataset.save(data["details"], [], backup_first=False, import_id=self.batch)
                self.start()
                args = self.prepare(packet)
                self.assertEqual(args["indices"], [])
                self.api("receive",409,**(args | dict(indices=[0])))
                self.assertFalse(self.local())

    def test_metadata_switch_after_preview_and_after_baseline(self):
        packet = self.send(地区="北方")
        args = self.prepare(packet)
        raw = dataset.load()
        raw["meta"]["game"] = "另一款"
        (dataset.DATA/"_raw.json").write_text(json.dumps(raw),"utf8")
        self.api("receive",409,**args)
        self.assertEqual(self.prepare(packet)["indices"], [])
        self.assertFalse(self.local())

    def test_private_values_and_non_selected_fields_never_leave(self):
        self.edit(地区="北方", 名称="鱼乙", 简介="C:\\private\\秘密", 学名="me@example.org",
                  活跃天气="https://example.org", 出没地="13800000000", 颜色="=formula", 副标题="x"*4097)
        self.confirm()
        out = self.outgoing()
        allowed = {r["field"]:r["index"] for r in out["rows"] if r["kind"]=="export"}
        self.assertEqual(set(allowed), {"地区","名称"})
        self.api("export", 400, token=out["token"], indices=[allowed["地区"],1])
        text = self.export([allowed["地区"]])["text"]
        for secret in ["private", "原图", "example", "鱼乙", "湖边", "确认", "review\"", "138000", "秘密"]:
            self.assertNotIn(secret, text.replace("cutout-review/1", ""))
        self.assertEqual(co.parse(text)["changes"][0]["value"], "北方")

    def test_reject_duplicate_keys_unknown_fields_bad_before_and_bad_indices(self):
        packet = self.send(地区="北方")
        obj = co.parse(packet["text"])
        for text in [packet["text"].replace("{", '{"format":0,', 1), " "*(co.MAX_BYTES+1),
                     json.dumps(obj | {"review":True}),json.dumps(obj | {"changes":obj["changes"]*2}),
                     packet["text"].replace("地区","__review"),packet["text"].replace("北方","/private")]:
            self.api("preview",400,text=text)
        for invalid in [[],[True],[-1],[1],[0,0]]:
            self.api("receive",400,**(self.prepare(packet) | dict(indices=invalid)))
        obj["changes"][0]["before"] = "a"*64
        self.assertFalse(self.api("preview",text=json.dumps(obj))["matched"])
        self.assertFalse(self.local())

    def test_draft_and_hold_protection(self):
        packet = self.send(地区="北方")
        args = self.prepare(packet)
        card = self.client.get("/api/review").json[0]
        for item in [dict(held=card["rev"]),dict(draft={"owner":"local"})]:
            field_api.store({"batches":{self.batch:{card["id"]:item}}})
            self.api("receive",409,**args)
            self.assertEqual(self.prepare(packet)["indices"], [])
        field_api.store({})
        self.api("receive",**self.prepare(packet))
        field_api.store({"batches":{self.batch:{card["id"]:dict(draft={"owner":"local"})}}})
        self.undo(status=409)
        self.assertEqual(self.local(),dict(地区="北方"))

    def test_export_race_and_failed_commit_are_atomic(self):
        self.edit(地区="北方")
        out = self.outgoing()
        self.edit(地区="东海")
        self.api("export",409,token=out["token"],indices=[0])
        args = self.prepare(self.send(地区="南方"))
        path = proofdata.correction_path()
        old = path.read_bytes()
        with patch.object(Path,"write_text",side_effect=OSError("disk full")):
            self.api("receive",400,**args)
        self.assertEqual(path.read_bytes(),old)
        path.write_bytes(b"invalid")
        self.api("receive",400,**args)
        self.assertEqual(path.read_bytes(),b"invalid")

    def test_bidirectional_exchange_without_losing_independent_fields(self):
        self.edit(地区="南", 学名="My fish")
        first = self.export()
        second = self.send(地区="北", 简介="对方内容")
        receive = self.prepare(second)
        self.assertEqual(receive["conflicts"], [0,1])
        self.api("receive", **(receive | dict(indices=[1], conflicts=[1])))
        self.assertEqual(self.local(), dict(地区="南", 学名="My fish", 简介="对方内容"))
        self.use("sender")
        self.api("receive", **self.prepare(first))
        self.assertEqual(self.local(), dict(地区="南", 学名="My fish", 简介="对方内容"))

    def test_prior_approval_never_enters_bundle_or_copy_after_receipt(self):
        self.confirm()
        card = self.client.get("/api/review").json[0]
        self.api("receive", **self.prepare(self.send(地区="北方")))
        self.assertEqual(self.undo(),1)
        again = self.client.get("/api/review").json[0]
        self.assertEqual(card["rev"], again["rev"])
        self.assertEqual(again["status"], "待校对")
        res = self.client.post("/api/review/copy-image", json={k:card[k] for k in ("batch","id","rev")})
        self.assertEqual(res.status_code,409)
        import io
        import zipfile
        with self.client.post("/api/bundle/export",json={}) as bundle:
            with zipfile.ZipFile(io.BytesIO(bundle.data)) as archive:
                raw = json.loads(archive.read("_raw.json"))
                self.assertNotIn("来源已核",raw["details"][0])
                self.assertNotIn(co.KEY,str(raw))
                self.assertNotIn("history",str(raw))

    def test_240_rows_against_independent_manual_oracle(self):
        import time
        entries = [dict(dataset.load()["details"][0],id=f"private-id-{i}") for i in range(240)]
        for name in ["local","peer"]:
            self.use(name)
            self.batch = name[0]*32
            Image.new("RGBA",(64,64),"red").save(dataset.DATA/"图标.png")
            dataset.save([dict(r, 图标="图标.png") for r in entries],[],backup_first=False,import_id=self.batch)
            self.start()
            changes = proofdata.load_corr()
            for i in range(240):
                if name=="peer":
                    changes[f"private-id-{i}"]=dict(地区=f"建议{i}")
                elif i<40:
                    changes[f"private-id-{i}"]=dict(地区=f"本机{i}" if i<20 else f"建议{i}")
                else:
                    changes[f"private-id-{i}"]=dict(出没地=f"本机{i}")
            proofdata.save_corr(changes)
        packet = self.export()
        self.use("local")
        start = time.perf_counter()
        view = self.api("preview", text=packet["text"])
        elapsed = time.perf_counter()-start
        self.assertEqual([r["kind"] for r in view["rows"]],["conflict"]*20+["locked"]*20+["safe"]*200)
        start = time.perf_counter()
        self.api("receive", **packet, token=view["token"], indices=list(range(40,240)), conflicts=[])
        applied = time.perf_counter()-start
        saved = proofdata.load_corr()
        for i in range(240):
            expected = dict(地区=f"本机{i}" if i<20 else f"建议{i}")
            if i>=40:
                expected["出没地"]=f"本机{i}"
            self.assertEqual(saved[f"private-id-{i}"],expected)
        self.assertEqual(self.prepare(packet)["indices"],list(range(20)))
        self.assertEqual(self.undo(),200)
        print(f"240 rows: preview {elapsed*1000:.1f} ms, accept 200 {applied*1000:.1f} ms")
