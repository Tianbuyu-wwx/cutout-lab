"""Private drafts, revision-safe offline handoff and lossless identity isolation."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from PIL import Image,PngImagePlugin

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app,library_api
import asset_tools as tools
import dataset
import proofdata
import review


class Assets(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.data=self.root/"out/wiki_data"
        self.data.mkdir(parents=True)
        for obj,k,v in [(app,"ROOT",self.root),(app,"log",lambda *_:None),
                        (dataset,"DATA",self.data),(dataset,"HIST",self.data/"history"),
                        (proofdata,"DATA",self.data),(proofdata,"CORR",self.data/"edits.json"),
                        (library_api,"downloads",lambda:self.root)]:
            p=patch.object(obj,k,v)
            p.start()
            self.addCleanup(p.stop)
        rows=[]
        for i in range(10):
            k=str(i+1)
            im=Image.new("RGBA",(80,100))
            im.paste((20,30,190,255),(15,10,50,90))
            info=PngImagePlugin.PngInfo()
            info.add_text("Comment","PRIVATE-MARKER")
            im.save(self.data/(k+".png"),pnginfo=info)
            rows.append(dict(id=k,名称="鱼"+k,编号=k,类别="鱼",版式="万象馆图鉴",图标=k+".png",
                             源文件="PRIVATE-MARKER.png",简介="=SUM(A2:A3)",cls_conf=1,**dict.fromkeys(review.BASIC,"有")))
        self.batch=uuid4().hex
        dataset.save(rows,[],import_id=self.batch,backup_first=False)
        self.client=app.app.test_client()
        self.token=""
        self.refresh()

    def refresh(self):
        self.cards=self.client.get("/api/review").get_json()
        self.spec=[dict(id=r["id"],rev=r["rev"]) for r in self.cards]

    def api(self,action,code=200,**kw):
        d=dict(action=action,batch=self.batch,token=self.token,rows=self.spec)
        d.update(kw)
        r=self.client.post("/api/assets",json=d)
        self.assertEqual(r.status_code,code,r.data[:250])
        self.token=r.json.get("token",self.token)
        return r.json

    def confirm(self):
        proofdata.save_corr({"__review":{r["id"]:r["rev"] for r in self.spec}})

    def test_line_count_blank_duplicate_and_invalid(self):
        for n in (9,11):
            lines=["一","","一"]+["别名"]*(n-3)
            self.api("draft",lines=lines,pairs={"1":0,"2":2})
            state=self.api("open",rows=self.spec[::-1])["draft"]
            self.assertEqual(state["lines"],lines)
            self.assertEqual(state["pairs"],{"1":0,"2":2})
            self.assertTrue(all(c["error"] for c in self.api("plan",**state)["changes"]))
            self.api("draft",400,lines=lines,pairs={"1":0,"2":0})
            self.api("draft",400,lines=lines,pairs={"1":1})
        for bad in ("a.","a ","con","LPT2.png","../x","a/b","A:B","\t","x"*85):
            with self.assertRaises(ValueError):
                tools.filename(bad)
        self.assertEqual(tools.filename("海🐟"),"海🐟")

    def test_preview_atomic_undo_and_other_confirmations(self):
        self.confirm()
        index=(self.data/"_raw.json").read_bytes()
        names=dict(lines=["A","B"],pairs={"1":1,"2":0})
        plan=self.api("plan",**names)
        params=dict(fingerprint=plan["fingerprint"],**names)
        with patch.object(proofdata,"save_corr",side_effect=OSError):
            self.api("rename",400,**params)
        self.assertEqual(len(proofdata.load_corr()["__review"]),10)
        self.api("rename",**params)
        self.refresh()
        self.assertEqual(self.cards[0]["fields"][0][1],"B")
        self.assertEqual(self.cards[2]["status"],"已确认")
        self.assertEqual(len(proofdata.load_corr()["__review"]),8)
        self.api("undo")
        self.assertEqual((self.data/"_raw.json").read_bytes(),index)
        self.assertNotIn("名称",proofdata.load_corr()["1"])

    def test_later_revision_rejects_entire_undo(self):
        d=dict(lines=["别名1","别名2"],pairs={"1":0,"2":1})
        self.api("rename",fingerprint=self.api("plan",**d)["fingerprint"],**d)
        edits=proofdata.load_corr()
        edits["2"]["简介"]="新修改"
        proofdata.save_corr(edits)
        self.refresh()
        self.api("undo",409)
        self.assertEqual(proofdata.load_corr(),edits)

    def test_group_representative_only_changes_private_desk(self):
        g=dict(ids=["1","2"],representative="1",reason="更清晰")
        self.api("groups",groups=[g])
        self.assertEqual(self.api("open")["groups"],[g])
        self.api("groups",400,groups=[g,g])
        self.api("groups",400,groups=[dict(g,representative="3")])
        self.api("groups",groups=None)
        self.assertIsNone(self.api("open")["groups"])
        self.assertFalse(proofdata.load_corr())

    def test_faint_nonempty_support_is_not_lost_or_drawn_into_clear_holes(self):
        from PIL import ImageDraw
        im=Image.new("RGBA",(2400,1200))
        draw=ImageDraw.Draw(im)
        draw.ellipse((155,150,766,1003),fill=(104,37,77,200))
        draw.ellipse((112,110,2247,1109),outline=(91,187,231,1))
        draw.point((2372,8),fill=(45,72,120,3))
        buf=io.BytesIO()
        im.save(buf,"PNG")
        source=im.crop(im.getchannel("A").getbbox())
        for size in (256,512,1024):
            raw,info=tools.render(buf.getvalue(),size,86)
            x,y=info["偏移"]
            w,h=info["尺寸"]
            with Image.open(io.BytesIO(raw)) as pic:
                self.assertEqual(pic.mode,"RGBA")
                self.assertEqual(pic.size,(size,size))
                self.assertEqual(pic.getchannel("A").getbbox(),(x,y,x+w,y+h))
                self.assertLessEqual(abs(max(w,h)-.86*size),.5)
                self.assertLessEqual(abs(h-w*source.height/source.width),.5)
                crop=pic.crop((x,y,x+w,y+h))
                self.assertEqual(crop.getpixel((w//2,h//2))[3],0)
                ordinary=source.resize((w,h),Image.Resampling.LANCZOS)
                mask=ordinary.getchannel("A").point(lambda a:255 if a else 0)
                self.assertEqual(Image.composite(crop,ordinary,mask).tobytes(),ordinary.tobytes())
                self.assertGreater(info["微透明边缘像素"],0)
                self.assertEqual(crop.getpixel((w-1,0)),(45,72,120,1))

    def test_visual_size_from_single_source_at_all_resolutions(self):
        from PIL import ImageDraw
        for dims in [(4050,1),(1,3500),(5,8),(107,201),(3072,1740)]:
            w,h=dims
            image=Image.new("RGBA",(w+24,h+17))
            d=ImageDraw.Draw(image)
            d.rectangle((17,11,16+w,10+h),fill=(165,43,17,82))
            buf=io.BytesIO()
            image.save(buf,"PNG")
            for n,pct in ((256,50),(512,86),(1024,98)):
                raw,stats=tools.render(buf.getvalue(),n,pct)
                ref=image.crop((17,11,17+w,11+h)).resize(stats["尺寸"],Image.Resampling.LANCZOS)
                with Image.open(io.BytesIO(raw))as p:
                    box=p.getchannel("A").getbbox()
                    self.assertEqual(p.crop(box).tobytes(),ref.tobytes())
                    self.assertEqual(stats["微透明边缘像素"],0)
                    self.assertEqual(stats["原始主体"],dims)
                    self.assertLessEqual(abs(max(ref.size)-pct*n/100),.5)
                    self.assertEqual(stats["放大"],max(dims)<max(ref.size))

    def test_multi_export_render_and_manifest(self):
        self.confirm()
        opts=dict(sizes=[256,512,1024],percent=80,overrides={"1":92})
        d=dict(options=opts,rows=self.spec[:2])
        plan=self.api("preview_export",**d)
        self.assertEqual(len(plan["files"]),6)
        self.api("export",400,fingerprint="stale",**d)
        saved=self.api("export",fingerprint=plan["fingerprint"],**d)
        with zipfile.ZipFile(saved["path"]) as z:
            content=json.loads(z.read("manifest.json"))
            self.assertEqual(len(z.namelist()),7)
            for i,m in enumerate(content):
                self.assertTrue(m["文件"].startswith("icons/鱼/"))
                buf=z.read(m["文件"])
                self.assertNotIn(b"PRIVATE-MARKER",buf)
                with Image.open(io.BytesIO(buf)) as im:
                    self.assertEqual(im.size,(m["规格"],)*2)
                    self.assertEqual(im.mode,"RGBA")
                    x,y,w,h=im.getchannel("A").getbbox()
                    self.assertLessEqual(abs(max(w-x,h-y)-round(im.width*(.92 if i<3 else .8))),1)
        with patch("asset_tools.render",side_effect=OSError):
            self.api("export",400,fingerprint=plan["fingerprint"],**d)
        self.assertEqual(len(list(self.root.glob("*.zip"))),1)

    def test_unknown_and_invalid_outputs_rejected(self):
        opts=dict(sizes=[256])
        self.api("preview_export",409,options=opts)
        self.confirm()
        for bad in (dict(sizes=[64]),dict(percent=100),dict(sizes=[512,512])):
            self.api("preview_export",400,options=bad)
        for alpha in (0,255):
            buf=io.BytesIO()
            Image.new("RGBA",(10,10),(1,2,3,alpha)).save(buf,format="PNG")
            with self.assertRaises(ValueError):
                tools.render(buf.getvalue(),256,86)

    def test_form_template_exemption_receipt_and_rework(self):
        self.confirm()
        first=self.spec[0]
        def send(preview):
            return self.client.post("/api/delivery",json=dict(rows=[first],kind="wiki",preview=preview))
        self.assertFalse(send(True).json["items"][0]["ready"])
        self.assertEqual(send(False).status_code,400)
        self.api("no_edu",value=True,**first)
        self.assertTrue(send(True).json["items"][0]["ready"])
        dest=send(False).json["path"]
        with zipfile.ZipFile(dest) as z:
            record=json.loads(z.read("manifest.json"))[0]
            self.assertIn("无入口",record["科普入口"])
            self.assertNotIn(b"PRIVATE-MARKER",z.read(record["图标"]))
        self.assertEqual(self.api("receipt",**first)["status"],"已准备")
        self.assertEqual(self.api("mark",**first,status="已录入")["status"],"已录入")
        c=proofdata.load_corr()
        c["1"]={"名称":"修改"}
        proofdata.save_corr(c)
        self.refresh()
        self.api("mark",409,**first,status="已录入")
        state=self.api("open")
        self.assertEqual(state["receipts"]["1"],"待返工")
        self.assertEqual(state["receipts"]["2"],"待录入")
        self.assertFalse(self.api("receipt",**self.spec[0])["no_edu"])
        self.assertFalse(any(t["verified"] for t in state["templates"].values()))


if __name__=="__main__":
    unittest.main()
