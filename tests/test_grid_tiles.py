"""Local grid imports are review-only. No full screenshot or private assets required."""
import errno
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from PIL import Image, ImageDraw, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app
import grid_tiles
import pipeline
from config_io import ConfigError


def tile(color, size=(64,64), plain=False):
    out=BytesIO()
    img=Image.new("RGBA",size)
    if not plain:
        ImageDraw.Draw(img).ellipse((7,7,54,54),fill=color)
    tags=PngImagePlugin.PngInfo()
    tags.add_text("Comment","PRIVATE")
    img.save(out,"PNG",pnginfo=tags)
    return out.getvalue()


class GridTests(unittest.TestCase):
    def setUp(self):
        # Windows runners may expose TEMP through an 8.3 alias. The queue stores resolved paths.
        root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        self.folder=root/"out/uploads"
        self.cfg=root/"out/config.json"
        self.enterContext(patch.multiple(app,ROOT=root,UPLOADS=self.folder,CONFIG=self.cfg,
                                         IMAGES=[],BY_ID={},log=lambda *_:None))
        self.client=app.app.test_client()
        self.params=dict(width=600,height=370,first=[13,21,77,85],last=[401,261,465,325],
                         rows=4,cols=6,selected=[0,7,23],token=uuid4().hex)
        self.samples=[tile(c) for c in ("red","green","blue")]

    def send(self,code=200,blobs=None,**change):
        if blobs is None:
            blobs=self.samples
        plan=dict(self.params,digests=[sha256(b).hexdigest()for b in blobs])
        plan.update(change)
        result=self.client.post("/api/grid/import",data={
            "grid":json.dumps(plan),"tiles":[(BytesIO(b),"../../PRIVATE.png") for b in blobs]})
        self.assertEqual(result.status_code,code,result.data[:100])
        return result.json

    def test_positions_and_rounding(self):
        boxes=grid_tiles.boxes(self.params)
        self.assertEqual(len(boxes),24)
        self.assertEqual(boxes[7],(91,101,64,64))
        self.assertEqual(boxes[-1],(401,261,64,64))
        series=grid_tiles.boxes(dict(self.params, first=[13,21,76,84]))
        self.assertEqual(series[0],(13,21,64,64))
        self.assertEqual(series[7],(90,101,64,64))
        self.assertEqual(series[-1],(401,261,64,64))

    def test_wrong_geometry_malformed_markers_and_unordered_or_mismatched_slots(self):
        for patch_data in (dict(first=None),dict(first=[0,1,15,22]),dict(first=[-1,0,63,64]),
                           dict(rows=1),dict(rows=True),dict(width=8193),dict(cols=8),
                           dict(cols=6.0),dict(last=[401,261,491,340]),dict(height=300),
                           dict(first=[12,21,76,79],last=[401,261,465,305]),
                           dict(width=8000,height=7000),dict(token="../.."),dict(token=True),
                           dict(selected=[]),dict(selected=[0,7,7]),dict(selected=[False,7,23]),
                           dict(selected=[7,0,23]),dict(selected=[0,7,24]),dict(selected=[0,7]),
                           dict(digests=["wrong"]*3)):
            with self.subTest(data=patch_data):
                self.send(400,**patch_data)
        self.assertFalse(self.cfg.exists())
        self.assertEqual(list(self.folder.rglob("*.png")),[])

    def test_previews_keep_pixels_and_ignore_museum_override_even_after_restore(self):
        self.assertEqual(self.send()["added"],3)
        app.publish_inputs([])
        app.rescan_inputs(discover=False)
        info=self.client.get("/api/images").json
        self.assertEqual(len(info),3)
        self.assertEqual([r["name"] for r in info],
                         ["未命名-格图-R01C01","未命名-格图-R02C02","未命名-格图-R04C06"])
        for row,raw in zip(info,self.samples,strict=True):
            path=Path(row["source"])
            self.assertTrue(path.is_relative_to(self.folder))
            self.assertEqual(row["tpl"],"single")
            self.assertNotIn(b"PRIVATE",path.read_bytes())
            with Image.open(path) as im,Image.open(BytesIO(raw)) as expected:
                self.assertEqual(im.tobytes(),expected.tobytes())
                self.assertTrue(grid_tiles.is_tile(im))
            with patch.object(pipeline.ocr_museum,"parse",side_effect=AssertionError):
                for layout in ("museum","auto"):
                    key,_,data,error=pipeline.prepare_image(path,layout)
                    self.assertEqual((key,error),("S",None))
                    self.assertTrue(data[3][0]["grid"])
                    self.assertEqual(data[4],sha256(path.read_bytes()).hexdigest())
            self.assertEqual(self.client.post("/api/ocr",json={"image":row["id"]}).json["type"],"standalone")

    def test_failure_in_one_cell_never_changes_existing_queue(self):
        self.send()
        state=self.cfg.read_bytes()
        paths=[Path(x["file"]) for x in app.IMAGES]
        for invalid in (b"not png",tile("red",size=(65,64)),tile("red",plain=True),
                        tile("red")[:35]):
            self.send(400,blobs=[self.samples[0],invalid,self.samples[2]],token=uuid4().hex)
            self.assertEqual(self.cfg.read_bytes(),state)
            self.assertEqual([Path(x["file"])for x in app.IMAGES],paths)
            self.assertEqual(set(self.folder.rglob("*.png")),set(paths))
            self.assertEqual(len(list(self.folder.iterdir())),1)

    def test_busy_private_origin_and_disk_full_fail_closed(self):
        with patch.object(app,"inference_busy",return_value=True):
            self.send(409)
        r=self.client.post("/api/grid/import",headers={"Origin":"https://example.invalid"})
        self.assertEqual(r.status_code,403)
        with patch.object(app,"save_cfg",side_effect=ConfigError(OSError(errno.ENOSPC,"full"),"保存")):
            self.send(507)
        self.assertFalse(app.IMAGES)
        self.assertFalse(self.cfg.exists())
        self.assertFalse(list(self.folder.iterdir()))
        self.send()

    def test_same_request_once_independent_same_cell_twice(self):
        self.send()
        before=self.cfg.read_bytes()
        self.send(409)
        self.assertEqual(self.cfg.read_bytes(),before)
        self.send(token=uuid4().hex,blobs=self.samples[::-1])
        info=self.client.get("/api/images").json
        self.assertEqual(len(info),6)
        self.assertEqual(len(set(x["source"]for x in info)),6)
        self.assertNotEqual(Path(info[0]["source"]).read_bytes(),Path(info[3]["source"]).read_bytes())
