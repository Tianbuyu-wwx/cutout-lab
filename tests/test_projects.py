"""Archive isolation, reversible project decisions and damage recovery."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch
import unittest
from uuid import uuid4

from PIL import Image,PngImagePlugin

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app,project_api as api
import dataset
import proofdata
import project_store as ps


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.data=self.root/"out/wiki_data"
        self.data.mkdir(parents=True)
        for obj,name,value in [(app,"ROOT",self.root),(app,"log",lambda *_:None),(dataset,"DATA",self.data),
                (dataset,"HIST",self.data/"history"),(proofdata,"DATA",self.data),
                (proofdata,"CORR",self.data/"corrections.json")]:
            ctx=patch.object(obj,name,value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.client=app.app.test_client()
        self.store=api.store()
        self.pid=self.store.create("同名")
        self.row=dict(id="one",图标="icon.png",类别="鱼",名称="鱼甲",版式="万象馆图鉴",编号="018",
                      科普="正文",简介="简介",源文件="同名.png",源文件路径=str(self.root/"private.png"),cls_conf=1)
        self.new_batch()
        self.rev=self.view()["rev"]

    def new_batch(self,color="blue",**kw):
        Image.new("RGBA",(128,128),color).save(self.data/"icon.png")
        dataset.save([{**self.row,**kw}],[],import_id=uuid4().hex,backup_first=False)

    def view(self):
        return self.store.view(self.pid)

    def post(self,action,status=200,**data):
        res=self.client.post("/api/projects",json=dict({"project":self.pid,"action":action,
                            "rev":self.rev},**data))
        self.assertEqual(res.status_code,status,res.data[:180])
        return res.get_json()

    def change(self,action,key,**kw):
        args=dict(record=key,**kw)
        before=self.view()
        self.assertTrue(self.post(action,preview=True,**args)["summary"])
        self.assertEqual(before,self.view())
        self.rev=self.post(action,preview=False,**args)["rev"]

    def archive(self,version="1",duplicate=False):
        info=self.post("inspect")
        b=self.post("archive",fingerprint=info["fingerprint"],version=version,name="批次",duplicate=duplicate)
        data=self.view()
        self.rev=data["rev"]
        return next(k for k,r in data["body"]["records"].items() if r["batch"]==b["batch"])

    def record(self,key):
        return self.view()["body"]["records"][key]

    def test_same_name_isolated_and_move(self):
        second=self.store.create("同名")
        raw=(self.data/"_raw.json").read_bytes()
        key=self.archive()
        self.assertFalse(self.record(key)["entity"])
        self.assertFalse(self.store.view(second)["body"]["records"])
        self.assertNotIn("private.png",json.dumps(self.view()))
        self.assertEqual(raw,(self.data/"_raw.json").read_bytes())
        self.assertFalse(proofdata.load_corr())
        self.store.root.rename(self.root/"moved")
        self.assertIn(key,ps.Store(self.root/"moved").view(self.pid)["body"]["records"])

    def test_supplements_require_verified_matching_version_and_full_identity(self):
        self.new_batch(科普="",尺寸="2-5",标签页="基础信息")
        k=self.archive()
        self.change("verify",k)
        self.change("new",k,version="1")
        for n,v,no,size in (("鱼甲","1","018","2-5"),("鱼乙","1","018","2-5"),
                            ("鱼甲","2","018","2-5"),("鱼甲","1","","2-5"),("鱼甲","1","018","3-8")):
            self.new_batch(名称=n,编号=no,尺寸=size,标签页="万象科普",简介="")
            new=self.archive(v,duplicate=True)
            self.assertNotIn("supplements",self.record(new))
            self.change("verify",new)
            current=self.record(new)
            self.assertFalse(current["entity"])
            if n=="鱼甲" and v=="1" and no and size=="2-5":
                self.assertEqual(current["supplements"],[dict(other=k,fields=["科普"])])
                self.change("link",new,other=k,version=v)
                self.assertEqual(self.record(new)["entity"],self.record(k)["entity"])
                self.change("unassign",new)
                self.assertFalse(self.record(new)["entity"])
                self.assertEqual(self.record(new)["fields"]["科普"],"正文")
            else:
                self.assertNotIn("supplements",current)

    def test_incremental_rejects_cross_version_manual_blank_and_ambiguous_values(self):
        def item(batch,text,**extra):
            row=dict(batch=batch,fields={"地区":text},category="鱼",entity="one",variant="",version="1",
                     verified=True,conflicts=[],manual=[],edu="待核")
            row.update(extra)
            return row
        for altered in [dict(category="昆虫"),dict(entity="two"),dict(version="2"),dict(variant="蓝"),
                        dict(conflicts=["地区"]),dict(verified=False)]:
            rows={"a":item("a",""),"b":item("b","山",**altered)}
            ps.incremental(rows)
            self.assertNotIn("fills",rows["a"])
        for blank in [item("a","",manual=["地区"]),item("b","")]:
            ps.incremental({"a":blank,"b":item("b","山")})
            self.assertNotIn("fills",blank)
        for text in ("海","山"):
            rows={"a":item("a",""),"b":item("b","山"),"c":item("c",text)}
            ps.incremental(rows)
            self.assertFalse(rows["a"]["fields"]["地区"])
            if text=="海":
                self.assertEqual(rows["a"]["disputed"],["地区"])
                self.assertNotIn("fills",rows["a"])
            else:
                self.assertEqual(rows["a"]["fills"],[dict(other="b",fields=["地区"])])

    def test_duplicate_detection_and_race(self):
        key=self.archive()
        info=self.post("inspect")
        self.assertEqual(len(info["duplicates"]),1)
        self.post("archive",409,name="重复",fingerprint=info["fingerprint"])
        self.assertNotEqual(self.archive(duplicate=True),key)
        self.assertEqual(self.post("check")["assets"],1)
        self.new_batch("green")
        self.post("archive",409,name="变更",fingerprint=info["fingerprint"])

    def test_concurrent_archive_commits_one_transaction(self):
        rows,blobs=api.capture()
        def run(_):
            try:
                self.store.archive(self.pid,self.rev,"一批","1",rows,blobs,ps.digest(rows))
                return True
            except RuntimeError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(run,[1,2])),1)
        self.assertEqual(len(self.view()["body"]["records"]),1)

    def test_immutable_original_and_undo_stale_revision(self):
        key=self.archive()
        first=self.rev
        self.post("official",400,record=key,preview=False)
        self.change("verify",key)
        self.change("new",key,version="1")
        self.change("official",key)
        old=self.store.png(self.pid,self.record(key)["official"])
        self.new_batch("red")
        self.assertEqual(self.store.png(self.pid,self.record(key)["official"]),old)
        self.post("undo",409,record=key,preview=False,rev=first)
        self.change("undo",key)
        self.assertFalse(self.record(key)["official"])
        self.assertFalse(self.post("view",history=first)["body"]["records"][key]["verified"])
        self.assertFalse(proofdata.load_corr())

    def pair(self,version="1",variant="标准"):
        first=self.archive()
        self.change("verify",first)
        self.change("new",first,variant="标准",version="1")
        self.change("official",first)
        self.new_batch("red",名称="近名",简介="")
        other=self.archive()
        self.change("verify",other)
        self.change("link",other,other=first,version=version,variant=variant)
        return first,other

    def test_variant_mismatch_and_split_undo(self):
        first,other=self.pair(variant="蓝")
        self.post("compare",400,record=other,other=first)
        self.change("split",other,version="2",variant="蓝")
        self.assertNotEqual(self.record(first)["entity"],self.record(other)["entity"])
        self.change("undo",other)
        self.assertEqual(self.record(first)["entity"],self.record(other)["entity"])
        self.assertEqual(self.record(other)["variant"],"蓝")
        self.assertEqual(len(self.record(other)["pages"]),1)

    def test_version_mismatch_blocked(self):
        first,other=self.pair(version="2")
        self.post("compare",400,record=other,other=first)
        self.post("fill",400,record=other,other=first,fields=["简介"],preview=False)

    def test_detach_only_real_secondary_page_and_undo(self):
        self.new_batch(证据页=[dict(self.row),dict(self.row,id="two",科普="另一页")])
        k=self.archive()
        self.post("detach",400,record=k,preview=False,page=0)
        self.change("detach",k,page=1)
        records=self.view()["body"]["records"]
        second=next(v for key,v in records.items() if key!=k)
        self.assertEqual(second["fields"]["科普"],"另一页")
        self.assertFalse(second["entity"] or second["icon"] or second["verified"])
        self.change("undo",k)
        self.assertEqual(len(self.record(k)["pages"]),2)
        self.assertEqual(len(self.view()["body"]["records"]),1)

    def test_opt_in_fill_edit_explicit_blank_history(self):
        first,other=self.pair()
        self.assertEqual(self.record(other)["fills"],[dict(other=first,fields=["简介"])])
        self.change("fill",other,other=first,fields=["简介"])
        self.assertEqual(self.record(other)["fields"]["简介"],"简介")
        self.assertEqual(self.record(other)["fields"]["名称"],"近名")
        self.assertFalse(self.record(other)["verified"])
        self.change("edit",other,field="简介",value="")
        self.change("verify",other)
        self.post("fill",400,record=other,other=first,fields=["简介"],preview=False)
        self.assertNotIn("fills",self.record(other))
        history=self.post("history",record=other)["history"]
        self.assertEqual([h["after"] for h in history],["简介",""])
        self.assertEqual(history[0]["source"],first)
        self.change("image",other,other=first)
        self.assertEqual(self.record(other)["icon"],self.record(first)["official"])
        self.assertFalse(self.record(other)["verified"])

    def test_unpublished_files_are_retained_but_not_listed(self):
        backup = self.store.backup(self.pid)
        folder = self.store.root / "backups"
        payload = (folder / (backup + ".json")).read_bytes()
        with dataset.atomic_path(self.store.path(uuid4().hex)) as pending, \
                dataset.atomic_path(folder / (uuid4().hex + ".json")) as meta:
            pending.write_bytes(b"partial")
            meta.write_bytes(payload)
            self.assertEqual([p["id"] for p in self.store.list()], [self.pid])
            self.assertEqual([b["key"] for b in self.store.backups(self.pid)], [backup])
            self.assertEqual(pending.read_bytes(), b"partial")
            self.assertEqual(meta.read_bytes(), payload)
        damaged = [p for p in self.store.list() if p.get("damaged")]
        self.assertEqual(len(damaged), 1)
        self.assertNotEqual(damaged[0]["id"], self.pid)

    def test_integrity_restore_and_unknown_schema(self):
        key=self.archive()
        backup=self.post("backup")["backup"]
        restored=self.post("restore",key=backup)["project"]
        self.assertNotEqual(self.pid,restored)
        self.assertIn(key,self.store.view(restored)["body"]["records"])
        with closing(sqlite3.connect(self.store.path(self.pid))) as db,db:
            db.execute("UPDATE assets SET data=x'01'")
        self.post("check",400)
        with closing(sqlite3.connect(self.store.path(self.pid))) as db,db:
            db.execute("PRAGMA user_version=98")
        self.post("verify",400,record=key,preview=False)
        self.assertTrue(self.store.view(restored)["body"]["records"])
        path=self.store.root/"backups"/(backup+".sqlite3")
        path.write_bytes(b"corrupt")
        self.post("restore",400,key=backup)
        self.assertEqual(len(self.store.list()),2)

    def test_abort_event_does_not_commit_assets(self):
        with patch.object(ps,"_append",side_effect=OSError("No space")):
            r=self.post("inspect")
            self.post("archive",400,fingerprint=r["fingerprint"],name="不会提交")
        self.assertEqual(self.post("check")["assets"],0)
        self.assertEqual(self.view()["rev"],self.rev)

    def test_visible_pixel_and_status_comparison(self):
        old=self.data/"icon.png"
        key,pix,*_=ps.identify(old.read_bytes())
        info=PngImagePlugin.PngInfo()
        info.add_text("test","other encoding")
        Image.new("RGBA",(128,128),"blue").save(old,pnginfo=info)
        new,pix2,*_=ps.identify(old.read_bytes())
        self.assertNotEqual(key,new)
        self.assertEqual(pix,pix2)
        self.new_batch(科普="")
        k=self.archive()
        self.assertTrue(self.record(k)["progress"]["unknown"])
        self.change("edu",k,value="无入口")
        self.assertNotIn("科普",self.record(k)["progress"]["missing"])
        self.change("edu",k,value="有入口")
        self.assertIn("科普",self.record(k)["progress"]["missing"])
