"""Temporary files only. No desktop or live game required."""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app
from capture_watch import Inbox
import capture_scope as cs
import dataset
import hotkey
import journal
import pipeline


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inbox = self.root/"inbox"
        self.ext = self.root/"游戏 图片"
        self.inbox.mkdir()
        self.ext.mkdir()
        self.ledger = self.root/"capture.jsonl"
        self.watch = Inbox(self.ledger)
        self.watch.scan(self.inbox,self.ext)
        self.client = app.app.test_client()

    def test_thirty_pairs_twenty_nearby_and_restart(self):
        for i in range(30):
            im = Image.new("RGB",(64,64),(i*8,i*8,i*8))
            a,b = self.inbox/f"{i}.png", self.ext/f"{i}.bmp"
            im.save(a)
            im.save(b)
            if i%2:
                self.watch.accept(b)
        for i in range(20):
            im = Image.new("RGB",(64,64),"white")
            im.putpixel((i,i),(0,0,0))
            im.save(self.ext/f"新{i}.png")
        for _ in range(14):
            self.watch.scan(self.inbox,self.ext)
        self.assertEqual(len(self.watch.snapshot()[0]),50)
        report=self.watch.report()
        self.assertEqual(len(report["sources"]),80)
        self.assertEqual(sum(r["duplicate"] for r in report["sources"]),30)
        self.assertEqual(report["backlog"],0)
        restarted = Inbox(self.ledger)
        for _ in range(14):
            restarted.scan(self.inbox,self.ext)
        self.assertEqual(len(restarted.snapshot()[0]),50)
        self.assertEqual(restarted.serial,0)
        self.assertNotEqual(self.watch.session,restarted.session)
        restarted.scan(self.inbox,None)
        self.assertEqual(len(restarted.snapshot()[0]),30)

    def test_primary_replaced_promote_alias_and_change_folder(self):
        a,b = self.inbox/"画面.png",self.ext/"画面.png"
        Image.new("RGB",(64,64),"red").save(a)
        b.write_bytes(a.read_bytes())
        self.watch.scan(self.inbox,self.ext)
        self.watch.scan(self.inbox,self.ext)
        self.assertEqual(self.watch.serial,1)
        self.assertEqual(self.watch.snapshot()[0],[a])
        Image.new("RGB",(65,65),"blue").save(a)
        self.watch.scan(self.inbox,self.ext)
        self.assertEqual(set(self.watch.snapshot()[0]),{a,b})
        a.unlink()
        self.assertEqual(self.watch.snapshot()[0],[b])
        self.watch.scan(self.inbox,None)
        self.assertEqual(self.watch.snapshot()[0],[])

    def test_broken_external_not_accepted_until_stable(self):
        p = self.ext/"图片.png"
        p.write_bytes(b"broken")
        self.watch.scan(self.inbox,self.ext)
        self.watch.scan(self.inbox,self.ext)
        self.assertEqual(self.watch.report()["errors"],[p.name])
        Image.new("RGBA",(64,64),"red").save(p)
        self.watch.scan(self.inbox,self.ext)
        self.assertFalse(self.watch.snapshot()[0])
        self.watch.scan(self.inbox,self.ext)
        self.assertEqual(self.watch.snapshot()[0],[p])
        self.assertFalse(self.watch.report()["errors"])
        row=json.loads(self.ledger.read_text("utf8"))
        self.assertEqual(row["path"],str(p))
        self.assertEqual(len(row["file"]),64)

    def test_scope_uses_physical_client_and_cancels_when_focus_changes(self):
        s=cs.Scope()
        target=cs.View(24,21,(-420,20,-100,220),(-410,50,-110,210),"游戏")
        wrong=cs.View(24,22,target.frame,target.client,"换进程")
        im=Image.new("RGB",(320,200),"red")
        with patch.object(cs,"foreground",return_value=target) as view,patch.object(cs.ImageGrab,"grab",return_value=im) as grab:
            self.assertIsNone(s.capture())
            grab.assert_not_called()
            with patch("capture_scope.time.sleep"):
                self.assertEqual(s.capture(True).size,(300,160))
            grab.assert_called_with(window=24)
            view.return_value=wrong
            with self.assertRaises(ValueError):
                s.capture()
            self.assertEqual(grab.call_count,2)
            view.side_effect=[target, wrong]
            with self.assertRaises(ValueError):
                s.capture()
        self.assertFalse(cs.still(im,Image.new("RGB",im.size,"blue")))
        with self.assertRaises(ValueError):
            cs.client_image(target,Image.new("RGB",(20,20)))

    def test_broken_config_does_not_reenable_desktop(self):
        c=self.root/"notice.json"
        c.write_text('{"broken"',encoding="utf8")
        with patch.object(app,"NCFG",c),patch.object(hotkey,"CFG",c),patch.object(cs.ImageGrab,"grab") as grab:
            with self.assertRaises(ValueError):
                hotkey.grab_and_save()
            grab.assert_not_called()
            self.assertTrue(self.client.get("/api/settings").json["damaged"])
            self.assertTrue(self.client.post("/api/settings",json=dict(mute_tips=True)).json["backup"])
            self.assertTrue(hotkey.load_cfg()["target_only"])
            self.assertEqual(next(self.root.glob("notice.broken-*.json")).read_text("utf8"),'{"broken"')
            for data in [{"unknown":True},{"stable":1},{"hotkey":123},[]]:
                self.assertEqual(self.client.post("/api/settings",json=data).status_code,400)

    def test_local_and_redacted(self):
        self.assertEqual(self.client.get("/api/settings",headers={"Origin":"https://example.org"}).status_code,403)
        self.assertEqual(self.client.get("/api/inbox",base_url="http://example.org").status_code,403)
        (self.root/"out").mkdir()
        (self.root/"out/gui_run.log").write_text("[1/2] 37ms | private.png | 失败",encoding="utf8")
        (self.root/"out/gui_config.json").write_text("private",encoding="utf8")
        with patch.object(app,"ROOT",self.root),patch.object(Path,"home",return_value=self.root):
            result=self.client.post("/api/log/export")
            with zipfile.ZipFile(result.json["path"]) as z:
                self.assertEqual(z.namelist(),["diagnostics.json"])
                payload=z.read("diagnostics.json")
                self.assertNotIn(b"private",payload)
                self.assertEqual(json.loads(payload)["gui_run.log"]["elapsed_ms"],[37])

    def test_checkpoint_wrong_record_cannot_be_resume_hit(self):
        a,b=self.root/"a",self.root/"b"
        a.write_bytes(b"same")
        b.write_bytes(b"same")
        j=journal.Journal(self.root,["v1"])
        j.put(j.key(a),{"id":"A"},"detail")
        j.key(b).write_bytes(j.key(a).read_bytes())
        self.assertIsNone(j.get(b))
        self.assertEqual(j.rejected,1)
        self.assertEqual(j.get(a)["row"]["id"],"A")

    def test_cache_requires_preview_and_exact_ownership(self):
        src=self.root/"原图.png"
        Image.new("RGB",(40,40),"blue").save(src)
        with patch.object(app,"ROOT",self.root),patch.dict(app.BY_ID,{"one":{"file":str(src)}}):
            cache=self.root/"out/thumbs"
            cache.mkdir(parents=True)
            keep=cache/("b"*24+".jpg")
            keep.write_bytes(b"private")
            with self.client.get("/api/thumb/one")as resp:
                original=resp.data
                self.assertEqual(resp.status_code,200)
            info=self.client.post("/api/cache",json={}).json
            self.assertEqual((info["count"],info["skipped"]),(1,1))
            with self.client.get("/api/thumb/one?size=320")as resp:
                self.assertEqual(resp.status_code,200)
            self.assertEqual(self.client.post("/api/cache",json=dict(clean=True,token=info["token"])).status_code,409)
            token=self.client.post("/api/cache",json={}).json["token"]
            clean=self.client.post("/api/cache",json=dict(clean=True,token=token)).json
            self.assertGreater(clean["freed"],0)
            self.assertEqual(list(cache.glob("*.jpg")),[keep])
            with self.client.get("/api/thumb/one")as resp:
                self.assertEqual(resp.data,original)
            with patch("gui.app._plain",return_value=False):
                self.assertEqual(self.client.post("/api/cache",json={}).status_code,400)
            self.assertEqual(keep.read_bytes(),b"private")

    def test_primary_and_secondary_need_matching_identity_and_intact_source(self):
        from contextlib import ExitStack
        from hashlib import sha256
        import title_evidence
        from gui import library_api as api
        first=dict(类别="鱼",编号="01",名称="甲",标签页="基础信息",尺寸="2-5",简介="有正文",图标="1.png",id="one")
        known={}
        pipeline.remember_primary(known,dict(first,cutout={"edge_hits":[4]}))
        self.assertFalse(known)
        pipeline.remember_primary(known,first)
        self.assertEqual(known[pipeline.page_identity(first)],"one")
        for patch_fields in [dict(名称="乙"),dict(编号=""),dict(尺寸="1-2"),dict(名称来源="人工"),dict(版本="p1")]:
            self.assertNotIn(pipeline.page_identity({**first,**patch_fields}),known)
        src=self.root/"证据.png"
        Image.new("RGB",(128,128),"red").save(src)
        secondary=dict(标签页="万象科普",源文件路径=str(src),源文件=src.name,原图摘要=sha256(src.read_bytes()).hexdigest(),
                       id=title_evidence.path_key(src),副页待算=dict(size=512,cpu=True))
        with ExitStack() as stack, patch.object(app,"CutoutWorker") as worker,patch.object(app,"compute") as render:
            render.return_value=(Image.new("RGBA",(512,512),"red"),None,{})
            icons=api.EvidenceIcons(stack)
            self.assertTrue(icons(secondary).startswith(bytes.fromhex("89504e47")))
            self.assertEqual(icons.rendered,1)
            src.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                icons(secondary)
            self.assertEqual(icons.failed,1)
            worker.assert_called_once_with(cpu=True)
            self.assertEqual(render.call_count,1)

    def test_exact_crop_requires_complete_match(self):
        fields=dict(类别="鱼",名称="鱼甲",编号="001")
        a=Image.new("RGB",(80,80),"red")
        b=a.copy()
        with patch("cutout.model_box",return_value=(20,20,60,60)):
            key=pipeline.subject_key(a,fields)
            self.assertIsNone(pipeline.subject_key(a,dict(fields,编号="")))
            self.assertIsNone(pipeline.subject_key(a,dict(fields,备注="冲突")))
            for name in ("名称","编号","类别","版本","变体"):
                self.assertNotEqual(key,pipeline.subject_key(a,{**fields,name:"不同"}))
            b.putpixel((10,10),(0,1,2))
            self.assertEqual(key,pipeline.subject_key(b,fields))
            b.putpixel((30,30),(0,1,2))
            self.assertNotEqual(key,pipeline.subject_key(b,fields))

    def test_ocr_thread_ceiling_is_opt_in_and_bounded(self):
        for cores,normal,fast in [(None,1,1),(1,1,1),(4,2,2),(8,2,4),(12,2,6),(64,2,8)]:
            with self.subTest(cores=cores):
                for requested,mode,model,memory,expected in [
                    (False,"auto","single_ben2",16384,normal),
                    (True,"auto","single_ben2",4096,fast),
                    (True,"auto","single_ben2",4095,normal),
                    (True,"auto","single_ben2",None,normal),
                    (True,"manual","single_ben2",16384,normal),
                    (True,"auto",pipeline.ASSISTED_MODE,16384,normal)]:
                    self.assertEqual(pipeline.ocr_thread_budget(requested,mode,model,cores,memory),expected)

    def test_changing_ocr_budget_invalidates_only_stale_sessions(self):
        import ocr_desc
        engine=object()
        with patch.multiple(ocr_desc,_ocr=engine,_ocr_cpu_threads=2):
            ocr_desc.limit_ocr_cpu(2)
            self.assertIs(ocr_desc.get_ocr(),engine)
            ocr_desc.limit_ocr_cpu(8)
            self.assertIsNone(ocr_desc._ocr)
            self.assertEqual(ocr_desc._ocr_cpu_threads,8)

    def test_integration_independent_icons_and_ocr_after_reuse(self):
        files=[self.ext/"a.png",self.ext/"b.png"]
        for p in files:
            Image.new("RGB",(80,80),"red").save(p)
        fields=dict(类别="鱼",名称="鱼甲",编号="001")
        output=self.root/"result"
        argv=["pipeline.py",str(self.ext),"--output",str(output),"--model","single_ben2",
              "--layout","museum","--reuse-subject","--cpu","--fast-ocr"]
        with patch.object(sys,"argv",argv),patch.object(dataset,"DATA",output),patch.object(dataset,"HIST",output/"hist"),\
                patch.object(pipeline,"OUT",output),patch("pipeline.resolve_layout",return_value=("D",1,[])),\
                patch("pipeline.ocr_museum.parse",side_effect=[dict(fields,简介="原文"),dict(fields,科普="全文")]) as read,\
                patch("hardware.available_ram_mib",return_value=16384),patch("cutout.Models.can_prefetch",return_value=True),\
                patch("cutout.model_box",return_value=(0,0,80,80)),patch("pipeline.cutout_image",return_value=(
                    Image.new("RGBA",(512,512),"blue"),None,dict(crop_box=[0,0,80,80]))) as infer:
            with patch("os.cpu_count",return_value=16),patch.object(pipeline,"limit_ocr_cpu") as set_limit:
                pipeline.main()
                set_limit.assert_called_once_with(8)
            self.assertEqual(read.call_count,2)
            self.assertEqual(infer.call_count,1)
            row=dataset.load()["details"][0]
            self.assertEqual((row["简介"],row["科普"]),("原文","全文"))
            icons=[output/p["图标"] for p in row["证据页"]]
            self.assertEqual(len(set(icons)),2)
            self.assertEqual(icons[0].read_bytes(),icons[1].read_bytes())
            profile=json.loads((output/"_timing.json").read_text())
            self.assertEqual(profile["reused"],1)
            self.assertEqual(profile["ocr_threads"],8)
            self.assertNotIn("鱼甲",json.dumps(profile,ensure_ascii=False))


if __name__=="__main__":
    unittest.main()
