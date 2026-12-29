"""Frozen source mappings, selected updates, checked replay and rollback."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image,PngImagePlugin

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app,library_api
import dataset
import project_store as ps
import version_store as vs


class Versions(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder=Path(root.name)
        self.store=ps.Store(self.folder/"projects")
        self.pid=self.store.create("测试")
        self.rev=self.store.view(self.pid)["rev"]
        self.client=app.app.test_client()

    def record(self,version,entity="fish",name="鱼甲",variant="",colour="red",note="私人来源",**fields):
        with self.store.connect(self.pid,True) as db:
            body=vs.require_current(db,self.rev)
            stream=io.BytesIO()
            info=PngImagePlugin.PngInfo()
            info.add_text("Comment",note)
            image=Image.new("RGBA",(80,80))
            image.paste(colour,(10,20,70,60))
            image.save(stream,format="PNG",pnginfo=info)
            icon=vs.put(db,stream.getvalue())
            batch=ps.uid()
            body["batches"][batch]=dict(name="批次",version=version)
            rid=ps.uid()
            body["records"][rid]=dict(entity=entity,category="鱼",variant=variant,version=version,
                verified=True,conflicts=[],order=len(body["records"]),fields={"名称":name,**fields},
                official=icon,icon=icon,manual=[],batch=batch,history=[],museum=True,
                pages=[dict(id=rid,tab="基础信息",digest="",path="C:/private",fields={})])
            self.rev=ps._append(db,body,"归档 测试",self.rev)
        return batch

    def freeze(self,batches,v,complete=True):
        result=vs.save_version(self.store,self.pid,self.rev,dict(action="freeze",version=v,batches=batches,complete=complete))
        self.rev=result["rev"]
        return result["head"]

    def current(self,pid=None):
        return self.store.view(pid or self.pid)["body"]

    def ship(self,start,end,selection=None):
        return vs.make_package(self.store,self.pid,self.rev,start,end,self.folder,selection)

    def receive(self,dest,path):
        r=self.store.view(dest)["rev"]
        preview=vs.load_package(self.store,dest,r,path)
        return vs.load_package(self.store,dest,r,path,True,preview["token"])

    def test_version_bundle_is_scoped_before_even_preview(self):
        from unittest.mock import patch
        import game_spaces as gs
        base=self.freeze([self.record("第一版")],"第一版")
        dest=self.store.create("同名")
        before=self.store.view(dest)
        legacy=self.ship("",base)["path"]
        with patch.object(gs,"TAG",gs.identity("游戏甲")):
            package=self.ship("",base)["path"]
            with self.assertRaises(gs.LegacyTransfer):
                self.receive(dest,legacy)
        with patch.object(gs,"TAG",gs.identity("游戏乙")),self.assertRaises(ValueError):
            self.receive(dest,package)
        self.assertEqual(self.store.view(dest),before)
        with patch.object(gs,"TAG",gs.identity("游戏甲")):
            self.receive(dest,package)
            self.assertEqual(self.current(dest)["head"],base)

    def test_order_variant_coverage_and_same_pixel_reencoding(self):
        first=self.freeze([self.record("旧",出没地="渡口、浅滩"),self.record("旧",variant="变体")],"旧")
        one=self.current()["snapshots"][first]
        later=self.freeze([self.record("新",出没地="浅滩、渡口",note="不同编码")],"新",False)
        changes=vs.changes(one,self.current()["snapshots"][later])
        self.assertEqual({k for c in changes for k in c["kinds"]},{"字段变更","无法判断"})
        self.assertEqual(one,self.current()["snapshots"][first])
        new=self.freeze([self.record("新",出没地="渡口、浅滩",note="其他")],"新")
        report=vs.changes(one,self.current()["snapshots"][new])
        self.assertEqual({k for c in report for k in c["kinds"]},{"疑似移除","仅来源变化"})
        self.assertEqual(len(self.current()["records"]),4)

    def test_drafts_duplicates_and_version_boundary(self):
        unknown=self.record("")
        key=self.freeze([unknown],"")
        self.assertFalse(self.current()["snapshots"][key]["complete"])
        a=self.record("v1")
        b=self.record("v1")
        key=self.freeze([a,b],"v1")
        snap=self.current()["snapshots"][key]
        self.assertEqual(len(snap["items"]),1)
        self.assertEqual(len(next(iter(snap["items"].values()))["sources"]),2)
        c=self.record("v1",name="新名称")
        key=self.freeze([a,b,c],"v1")
        self.assertEqual(len(self.current()["snapshots"][key]["pending"]),3)
        self.assertEqual(len(self.current()["snapshots"][key]["items"]),0)
        with self.assertRaises(ValueError):
            self.freeze([a],"v2")

    def test_incremental_equals_full_and_rollback_preserves_future(self):
        base=self.freeze([self.record("1"),self.record("1",entity="same")],"1")
        target=self.freeze([self.record("2",name="更名",colour="blue"),self.record("2",entity="same")],"2")
        a=self.ship("",base)
        b=self.ship(base,target)
        c=self.ship("",target)
        self.assertEqual((b["files"],b["dependencies"]),(1,1))
        self.assertTrue(any("图标变更" in x["kinds"] for x in vs.changes(
            self.current()["snapshots"][base],self.current()["snapshots"][target])))
        with zipfile.ZipFile(b["path"]) as z:
            self.assertNotIn(b"private",z.read("version.json"))
            self.assertFalse(any("私人来源".encode() in z.read(p) for p in z.namelist()))
        receiving=self.store.create("接收")
        with self.assertRaises(ValueError):
            self.receive(receiving,b["path"])
        self.receive(receiving,a["path"])
        v=self.receive(receiving,b["path"])
        self.assertTrue(self.receive(receiving,b["path"])["repeated"])
        self.assertEqual(v["rev"],self.store.view(receiving)["rev"])
        other=self.store.create("全量")
        self.receive(other,c["path"])
        self.assertEqual(self.current(receiving)["snapshots"][target],self.current(other)["snapshots"][target])
        back=vs.save_version(self.store,receiving,v["rev"],dict(action="switch",key=base))
        self.assertEqual(back["head"],base)
        self.assertIn(target,self.current(receiving)["snapshots"])
        self.assertEqual(self.receive(receiving,b["path"])["head"],target)
        restore=self.store.restore(receiving,self.store.backup(receiving))
        self.assertEqual(self.current(restore)["snapshots"],self.current(receiving)["snapshots"])

    def test_partial_update_retains_other_items(self):
        base=self.freeze([self.record("1"),self.record("1",entity="keep")],"1")
        target=self.freeze([self.record("2",name="甲改"),self.record("2",entity="keep",name="乙改")],"2")
        selected=ps.digest(["鱼","fish",""])
        send=self.ship(base,target,[selected])
        dest=self.store.create("收件")
        self.receive(dest,self.ship("",base)["path"])
        key=self.receive(dest,send["path"])["head"]
        self.assertNotEqual(key,target)
        snap=self.current(dest)["snapshots"][key]
        self.assertEqual({r["fields"]["名称"] for r in snap["items"].values()},{"甲改","鱼甲"})
        self.assertFalse(snap["complete"])

    def test_incomplete_zip_changed_manifest_and_failure_are_atomic(self):
        base=self.freeze([self.record("1")],"1")
        path=self.ship("",base)["path"]
        dest=self.store.create("接收")
        before=self.store.view(dest)
        for i in range(3):
            bad=self.folder/f"坏{i}.zip"
            with zipfile.ZipFile(path) as z,zipfile.ZipFile(bad,"w") as out:
                info=json.loads(z.read("version.json"))
                if i==2:
                    info["scope"]["version"]="篡改"
                out.writestr("version.json",json.dumps(info))
                for name in z.namelist():
                    if name!="version.json" and i!=0:
                        out.writestr(name,b"bad" if i==1 else z.read(name))
            with self.assertRaises((OSError,ValueError)):
                self.receive(dest,bad)
            self.assertEqual(before,self.store.view(dest))
        with patch("version_store._append",side_effect=OSError):
            with self.assertRaises(OSError):
                self.receive(dest,path)
        with self.store.connect(dest) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM assets").fetchone()[0],0)
        self.assertEqual(before,self.store.view(dest))

    def test_import_ticket_bound_to_project_and_revision(self):
        target=self.freeze([self.record("1")],"1")
        saved=self.ship("",target)["path"]
        dest=self.store.create("接收")
        rev=self.store.view(dest)["rev"]
        with patch.object(dataset,"DATA",self.folder/"wiki_data"),patch.object(library_api,"picker",return_value=saved):
            def post(action,**kw):
                return self.client.post("/api/projects",json=dict(project=dest,rev=rev,action=action,**kw))
            token=post("preview_update").json["ticket"]
            self.assertEqual(post("apply_update",ticket="bad").status_code,409)
            self.assertEqual(post("apply_update",ticket=token).json["head"],target)
            self.assertEqual(post("apply_update",ticket=token).status_code,409)

    def test_private_and_unknown_metadata_rejected(self):
        key=self.freeze([self.record("1",name=r"C:\private\image.png")],"1")
        with self.assertRaises(ValueError):
            self.ship("",key)
        self.assertFalse(list(self.folder.glob("*.zip")))
        key=self.freeze([self.record("2")],"2")
        for change in ("private","fields","manual","official","pending"):
            snap=self.current()["snapshots"][key]
            item=next(iter(snap["items"].values()))
            if change=="private":
                item["sources"][0]["pages"][0]["path"]="private"
            elif change=="fields":
                item["fields"]["源文件路径"]="private"
            elif change=="manual":
                item["manual"]=["编号"]
            elif change=="official":
                item["official"]="no"
            else:
                snap["complete"]=False
                snap["pending"]=[dict(name="待核",reason="缺证据",source={})]
            with self.subTest(change=change),self.assertRaises(ValueError):
                vs.validate_snapshot(ps.digest(snap),snap,vs.assets(snap))

    def test_selected_update_does_not_remove_absent_records(self):
        base=self.freeze([self.record("1"),self.record("1",entity="second")],"1")
        target=self.freeze([self.record("2",name="鱼乙")],"2")
        send=self.ship(base,target,[ps.digest(["鱼","fish",""])])
        dest=self.store.create("接收")
        self.receive(dest,self.ship("",base)["path"])
        key=self.receive(dest,send["path"])["head"]
        self.assertEqual(len(self.current(dest)["snapshots"][key]["items"]),2)
        self.assertFalse(self.current(dest)["snapshots"][key]["complete"])


if __name__=="__main__":
    unittest.main()
