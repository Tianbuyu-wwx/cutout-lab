"""Data-only profiles and independent, reviewed image crops."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import tempfile
import sys
from unittest import TestCase
from unittest.mock import patch
from PIL import Image,ImageDraw

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
import studio
import pipeline


def profile():
    return dict(name="北部图标",preset="new",settings=dict(model="single_ben2",size=512),
                layout=dict(size=[640,360],anchor=[15,7],regions=dict(icon=[18,16,230,228],title=[250,0,520,50])))


def item():
    im=Image.new("RGBA",(128,128),"white")
    ImageDraw.Draw(im).ellipse((20,20,110,110),fill="blue")
    handle=BytesIO()
    im.save(handle,"PNG")
    data=handle.getvalue()
    return dict(digest=sha256(data).hexdigest(),title="银鱼",description="一段说明"),SimpleNamespace(stream=BytesIO(data))


class Workflow(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name).resolve()
        self.upload=self.home/"out/uploads"
        for key,value in [("HOME",self.home),("TAG","one")]:
            ctx=patch.object(studio.game_spaces,key,value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_preview_ignores_nothing_and_never_writes(self):
        preview=lambda data:studio.profiles(self.home,dict(op="preview",profile=data))
        self.assertEqual(preview(profile())["preview"],profile())
        for data in [dict(profile(),url="https://invalid.example"),dict(profile(),preset="script"),
                     dict(profile(),layout=dict(profile()["layout"],action="run")),
                     dict(profile(),settings=dict(model="local",size=512)),
                     dict(profile(),layout=dict(profile()["layout"],regions=dict(icon=[-1,0,33,42]))),
                     dict(profile(),layout=dict(profile()["layout"],anchor=[False,17]))]:
            with self.assertRaises(ValueError):
                preview(data)
        self.assertFalse((self.home/"out").exists())

    def test_same_name_replace_remove_undo_invalid_revision_and_other_game(self):
        saved=studio.profiles(self.home,dict(op="save",revision="new",profile=profile()))
        other=dict(profile(),preset="images")
        newer=studio.profiles(self.home,dict(op="save",revision=saved["revision"],profile=other))
        self.assertEqual(newer["items"],[other])
        with self.assertRaises(RuntimeError):
            studio.profiles(self.home,dict(op="remove",name=other["name"],revision=saved["revision"]))
        reverted=studio.profiles(self.home,dict(op="undo",revision=newer["revision"]))
        self.assertEqual(reverted["items"],[profile()])
        removed=studio.profiles(self.home,dict(op="remove",name=other["name"],revision=reverted["revision"]))
        self.assertEqual(removed["items"],[])
        with patch.object(studio.game_spaces,"TAG","two"),self.assertRaises(ValueError):
            studio.profiles(self.home,{})

    def test_independent_crops_reject_retries_and_external_or_edited_text(self):
        row,file=item()
        meta=dict(token="a"*32,items=[row])
        with studio.stage(meta,[file],self.upload) as paths:
            path=paths[0]
        with Image.open(path) as image:
            self.assertTrue(studio.is_subject(image))
            self.assertEqual(pipeline.resolve_layout(image,"museum")[0],"S")
            self.assertNotIn("银鱼",str(image.info))
        actual=sha256(path.read_bytes()).hexdigest()
        result=pipeline.prepare_image(path,"museum")[2][3][0]
        self.assertTrue(result["subject"] and result["name_suspect"])
        self.assertEqual((result["name"],result["desc"]),("银鱼","一段说明"))
        for bad in ("0"*64,""):
            self.assertEqual(studio.subject(path,bad)["name"],path.stem)
        with patch.object(studio.game_spaces,"TAG","two"):
            self.assertNotIn("desc",studio.subject(path,actual))
        with self.assertRaises(FileExistsError):
            with studio.stage(meta,[item()[1]],self.upload):
                self.fail("duplicate")
        path.with_suffix(".json").write_text("{","utf8")
        self.assertEqual(studio.subject(path,actual)["name"],path.stem)

    def test_manual_template_and_grid_labels_are_not_completed_ocr(self):
        import proofdata
        for source,warning in [("模板裁图","模板名称待核"),("格图位置","格图名称待核")]:
            flags=proofdata.flags_of({"名称":"银鱼","名称来源":source,"版式":"独立素材"})
            self.assertIn(warning,flags)
            self.assertNotIn("标题经过补字",flags)

    def test_reject_corrupt_data_and_roll_back_failed_enqueue(self):
        for corrupt in (True,False):
            row,file=item()
            if corrupt:
                row["digest"]="0"*64
            with self.assertRaises(ValueError):
                with studio.stage(dict(token="b"*32,items=[row]),[file],self.upload):
                    self.assertFalse(corrupt)
                    raise ValueError("queue write failed")
            self.assertFalse(list(self.upload.iterdir()))
