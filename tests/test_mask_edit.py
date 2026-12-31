"""The editor must leave every pixel outside the requested brush or rectangle untouched."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app
import dataset
import mask_edit as mask
import proofdata


def stroke(mode="erase",**args):
    return dict(mode=mode,radius=4,path=[[25,25],[30,25]],**args)


class MaskTests(unittest.TestCase):
    def setUp(self):
        self.icon=Image.new("RGBA",(64,64),"orange")

    def test_continuous_strokes_reversible_without_resizing(self):
        result=mask.render(self.icon,[stroke(strength=50)])
        self.assertIn(result.getpixel((28,25))[3],(127,128))
        self.assertEqual(self.icon.tobytes(),mask.render(self.icon,[]).tobytes())
        self.assertEqual(result.crop((0,0,64,18)).tobytes(),self.icon.crop((0,0,64,18)).tobytes())
        changed=mask.render(self.icon,[stroke(),stroke("add")])
        self.assertEqual(changed.getpixel((28,25)),self.icon.getpixel((28,25)))

    def test_local_replace_and_opaque_gap(self):
        alpha=Image.new("L",self.icon.size,60)
        out=mask.render(self.icon,[dict(mode="replace",box=[11,13,37,40])],candidate=alpha)
        outside=np.ones((64,64),bool)
        outside[13:40,11:37]=False
        np.testing.assert_array_equal(np.asarray(out)[outside],np.asarray(self.icon)[outside])
        self.assertEqual(out.getpixel((22,25))[3],60)
        self.assertGreater(out.getpixel((11,13))[3],60)
        self.assertEqual(out.convert("RGB").tobytes(),self.icon.convert("RGB").tobytes())

    def test_restore_requires_pixel_provenance(self):
        self.icon.paste((0,0,0,0),(0,0,32,64))
        with self.assertRaises(ValueError):
            mask.render(self.icon,[stroke("add")])
        source=Image.new("RGB",self.icon.size,"red")
        out=mask.render(self.icon,[stroke("add")],source=source,footprint=(27,3,61,61))
        self.assertEqual(out.getpixel((28,25)),(255,0,0,255))
        self.assertEqual(out.getpixel((26,25)),(0,0,0,0))

    def test_color_only_never_modifies_alpha(self):
        self.icon.paste((0,0,0,0),(0,0,25,64))
        self.icon.paste((244,186,75,127),(25,0,26,64))
        rgb=Image.new("RGB",(64,64),"white")
        out=mask.render(self.icon,[stroke("color")],source=rgb,footprint=(0,0,64,64))
        self.assertEqual(out.getchannel("A").tobytes(),self.icon.getchannel("A").tobytes())

    def test_reject_invalid_shapes_and_malformed_inputs(self):
        for entry in (dict(mode="replace",box=[2,2,3,4]),dict(mode="future",radius=2,path=[[1,1]]),
                      dict(mode="erase",path=[[64,1]],radius=4),stroke(hardness=-1),stroke(strength=True)):
            with self.assertRaises(ValueError):
                mask.render(self.icon,[entry])
        self.assertTrue(mask.risks(self.icon))
        with self.assertRaises(ValueError):
            mask.box_of([0,0,90,90],(64,64))

    def test_project_matches_source_and_rejects_old_canvas(self):
        meta=dict(crop_box=[20,30,90,90],geometry=dict(trim=[5,6,25,26],placed=[7,12,27,32]))
        im=Image.new("L",(100,100))
        im.putpixel((30,40),200)
        out=mask.project(im,meta,(64,64))
        self.assertEqual(out.getpixel((12,16)),200)
        self.assertEqual(mask.to_source((12,16),meta,im.size,out.size),(30.,40.))
        self.assertIsNone(mask.to_source((0,0),meta,im.size,out.size))
        with self.assertRaises(ValueError):
            mask.project(im,dict(meta,edit_canvas=True),out.size)


class MaskApiTests(unittest.TestCase):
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
        self.original=root/"item.png"
        Image.new("RGB",(64,64),"red").save(self.original)
        Image.new("RGBA",(64,64),"orange").save(self.data/"icon.png")
        self.previous=(self.data/"icon.png").read_bytes()
        geom=dict(trim=[0,0,64,64],placed=[0,0,64,64])
        first=dict(id="one",源文件=self.original.name,源文件路径=str(self.original),图标="icon.png",
                   原图摘要=hashlib.sha256(self.original.read_bytes()).hexdigest(),名称="item",版式="独立素材",
                   cutout=dict(size=64,crop_box=geom["trim"],geometry=geom))
        dataset.save([first,dict(first,id="two")],[],import_id=uuid4().hex,backup_first=False)
        self.key=self.keys()
        self.client.post("/api/review/confirm",json={"versions":{c["id"]:c["rev"] for c in self.cards()}})

    def cards(self):
        return self.client.get("/api/review").json

    def keys(self):
        card=self.cards()[0]
        return {k:card[k] for k in ("id","rev","batch")}

    def post(self,op,status=200,**kw):
        resp=self.client.post("/api/mask",json={**self.key,"op":op,**kw})
        self.assertEqual(resp.status_code,status,resp.data[:220])
        return resp.json

    def test_preview_save_and_revert_keep_other_record_and_history(self):
        start=self.cards()
        self.assertIsNotNone(self.post("open")["source"])
        result=self.post("preview",strokes=[stroke()])
        self.assertGreater(result["changed"],0)
        self.assertEqual(self.cards(),start)
        self.post("apply",strokes=[stroke()])
        self.assertEqual((self.data/"icon.png").read_bytes(),self.previous)
        self.assertEqual(self.cards()[1],start[1])
        self.assertEqual(self.cards()[0]["status"],"需重核")
        self.post("apply",409,strokes=[stroke()])
        self.key=self.keys()
        self.post("undo")
        self.assertEqual(self.cards(),start)
        self.assertEqual((self.data/"icon.png").read_bytes(),self.previous)

    def test_suggested_fleck_is_a_preview_and_revision_checked_undo(self):
        image=Image.new("RGBA",(64,64))
        image.paste((200,80,35,255),(12,12,52,52))
        image.putpixel((2,3),(255,255,255,255))
        image.save(self.data/"icon.png")
        self.key=self.keys()
        before=self.cards()
        notes=self.post("open")["diagnostics"]
        self.assertTrue(any(row.get("proposal")=="dust" for row in notes))
        self.post("plan",400,code="unknown")
        result=self.post("plan",code="dust")
        strokes=[dict(mode="repair",code="dust")]
        self.assertEqual(result["changed"],1)
        self.assertEqual(self.post("preview",token=result["token"],strokes=strokes)["changed"],1)
        self.assertEqual(self.cards(),before)
        self.post("apply",409,token="invalid",strokes=strokes)
        self.post("apply",409,token=result["token"],strokes=[dict(mode="repair",code="blue")])
        fresh=self.post("plan",code="dust")
        self.post("apply",409,token=result["token"],strokes=strokes)
        self.post("apply",token=fresh["token"],strokes=strokes)
        self.assertEqual(self.cards()[1],before[1])
        self.key=self.keys()
        self.post("undo")
        self.assertEqual(self.cards(),before)

    def test_consensus_checks_page_identity_source_and_saved_version(self):
        raw=dataset.load()
        row=raw["details"][0]
        row.update(编号="021",类别="物品")
        frames=[]
        for n,shift in enumerate([0,-1,2]):
            img=Image.new("RGBA",(64,64))
            img.paste((185,85,40,255),(8+shift,8,56+shift,56))
            source=self.data.parent/f"raw-{n}.png"
            img.convert("RGB").save(source)
            name=f"item-{n}.png"
            if not n:
                img.paste((0,0,0,0),(24,24,27,27))
            img.save(self.data/name)
            frames.append(dict(row,图标=name,源文件=source.name,源文件路径=str(source),
                               原图摘要=hashlib.sha256(source.read_bytes()).hexdigest()))
        row.update(frames[0])
        row["证据页"]=frames
        dataset.save(raw["details"],[],import_id=raw["meta"]["import_id"])
        self.key=self.keys()
        self.assertTrue(self.post("open")["multi"])
        plan=self.post("plan",code="multi")
        self.assertEqual(plan["changed"],9)
        start=self.cards()
        Path(frames[1]["源文件路径"]).write_bytes(b"changed")
        self.post("apply",400,token=plan["token"],strokes=[dict(mode="repair",code="multi")])
        self.assertEqual(start,self.cards())
        self.post("plan",400,code="multi")
        # A matching icon of a different number is not evidence, even with
        # a verified source and a near-identical outline.
        Image.open(self.data/frames[1]["图标"]).convert("RGB").save(frames[1]["源文件路径"])
        for extra in (dict(游戏="另一游戏"),dict(version="另版"),dict(变体="小")):
            frames[1].update(extra)
            dataset.save(raw["details"],[],import_id=raw["meta"]["import_id"])
            self.key=self.keys()
            self.post("plan",400,code="multi")
            del frames[1][next(iter(extra))]
        frames[1]["编号"]="023"
        dataset.save(raw["details"],[],import_id=raw["meta"]["import_id"])
        self.key=self.keys()
        self.post("plan",400,code="multi")

    def test_failed_publish_old_index_and_png_survive(self):
        index=(self.data/"_raw.json").read_bytes()
        with patch.object(dataset,"save",side_effect=OSError("disk full")):
            self.post("apply",400,strokes=[stroke()])
        self.assertEqual(index,(self.data/"_raw.json").read_bytes())
        self.assertEqual(self.previous,(self.data/"icon.png").read_bytes())

    def test_changed_original_and_invalid_candidate_refused(self):
        Image.new("RGB",(64,64),"green").save(self.original)
        self.assertIsNone(self.post("open")["source"])
        self.post("candidate",400,mode="single_u2")
        self.post("apply",409,strokes=[dict(mode="replace",box=[1,1,3,3])],token="wrong")
        self.post("apply",409,batch="another",strokes=[stroke()])
        self.post("undo",400)
        self.assertEqual(self.keys(),self.key)
