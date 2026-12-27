"""Calibration profiles, selection boundaries, recovery and isolation."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gui import app
import calibration
import cutout
import pipeline


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        shutil.copytree(ROOT / "templates", self.root / "templates")
        self.enterContext(patch.multiple(app, ROOT=self.root, IMAGES=[], _proof_cache={"rows":[]}))
        self.enterContext(patch.dict(app.TEMPLATES))
        self.client = app.app.test_client()
        self.path = self.root / "out/calib/v2.json"
        self.original = (self.root / "templates/ui02.json").read_bytes()

    def data(self, key="v2"):
        state = self.client.get("/api/calib/base?tpl=" + key).get_json()
        return {"tpl": key, "revision": state["revision"], "boxes": state["boxes"]}

    def test_effective_geometry_for_process_and_subsequent_launch(self):
        data = self.data()
        data["boxes"]["icon_box"] = [120,60,400,300]
        reply = self.client.post("/api/calibrate", json=data)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(cutout.template_box(Image.new("L", (3840,2160)), "B"), (240,120,800,600))
        self.assertEqual(pipeline.TPL["B"], calibration.load(self.root, "v2"))
        self.assertEqual(pipeline.TPL["B"]["ref_size"], [1920,1080])
        self.assertEqual((self.root / "templates/ui02.json").read_bytes(), self.original)
        self.assertIsNone(app._proof_cache["rows"])
        self.assertEqual(self.client.post("/api/calibrate", json=data).status_code, 409)
        self.assertEqual(self.data()["boxes"], data["boxes"])

    def test_existing_fields_only_and_museum_metadata_unchanged(self):
        for key, fields in [("v0",{"crop_box"}), ("v1",{"icon_box","desc_box"}),
                            ("v2",{"icon_box","desc_box"}), ("v3",{"icon_box"})]:
            data = self.data(key)
            self.assertEqual(set(data["boxes"]), fields)
            before = calibration.load(self.root, key)
            k = next(iter(fields))
            data["boxes"][k] = [101,201,301,401]
            self.assertEqual(self.client.post("/api/calibrate", json=data).status_code, 200)
            self.assertEqual(calibration.load(self.root, key), before | {k:data["boxes"][k]})

    def test_reject_unsupported_or_incomplete_edits(self):
        data = self.data()
        for other in [{"boxes":{}}, {"boxes":{"icon_box":[2,3,10,11]}},
                      {"boxes":data["boxes"]|{"other":[1,1,3,4]}},
                      {"ref_size":[12,12]}, {"tpl":None}, {"tpl":"unlisted"}, {"tpl":[]}]:
            self.assertEqual(self.client.post("/api/calibrate", json=data|other).status_code,400)
        for box in (None, {}, [1], [0,0,0,10], [0,0,1921,50], [0,-1,100,200],
                    [True,0,4,4], [1.0,2,3,5], [6,1,4,4], [1,1,4,1081]):
            body = deepcopy(data)
            body["boxes"]["icon_box"] = box
            self.assertEqual(self.client.post("/api/calibrate", json=body).status_code,400)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.client.get("/api/calib/base?tpl=unknown").status_code,400)

    def test_restore_preview_is_read_only_and_noop_keeps_previous(self):
        source = self.data()
        update = deepcopy(source)
        update["boxes"]["desc_box"] = [12,15,415,643]
        new = self.client.post("/api/calibrate",json=update).get_json()
        saved = self.path.read_bytes()
        self.assertEqual(new["previous"],source["boxes"])
        self.assertEqual(self.client.post("/api/calibrate",json=self.data()).status_code,200)
        self.assertEqual(saved,self.path.read_bytes())
        restored = self.data() | {"boxes":new["previous"]}
        self.assertEqual(self.client.post("/api/calibrate",json=restored).status_code,200)
        self.assertEqual(self.data()["boxes"],source["boxes"])

    def test_busy_failure_during_write_and_stale_request_never_erase(self):
        data = self.data()
        data["boxes"]["icon_box"] = [10,10,120,120]
        calibration.save(self.root,data)
        saved = self.path.read_bytes()
        data = self.data()
        data["boxes"]["icon_box"] = [13,13,121,121]
        with patch.object(app,"inference_busy",return_value=True):
            self.assertEqual(self.client.post("/api/calibrate",json=data).status_code,409)
        with patch("dataset.os.replace",side_effect=OSError("busy")):
            self.assertEqual(self.client.post("/api/calibrate",json=data).status_code,503)
        self.assertEqual(self.path.read_bytes(),saved)
        self.assertEqual(list(self.path.parent.iterdir()),[self.path])

    def test_mismatched_or_damaged_copy_ignored_and_never_overwritten(self):
        data = self.data()
        data["boxes"]["icon_box"] = [7,7,470,470]
        calibration.save(self.root,data)
        saved = json.loads(self.path.read_bytes())
        for bad in [saved|{"version":2}, saved|{"version":True}, saved|{"layout":"v3"},
                    saved|{"source":"different"}, saved|{"extra":5},
                    saved|{"boxes":{"icon_box":[0,0,-4,10]}}, saved|{"previous":[]}, None]:
            text = json.dumps(bad) if bad else "{"
            self.path.write_text(text,"utf8")
            with self.assertWarns(RuntimeWarning):
                self.assertEqual(calibration.load(self.root,"v2"),json.loads(self.original))
            self.assertEqual(self.client.post("/api/calibrate",json=data).status_code,400)
            self.assertEqual(self.path.read_text("utf8"),text)

    def test_thumbnail_dimensions_separate_from_template(self):
        src = self.root / "sample.png"
        Image.new("L",(3840,2160)).save(src)
        app.IMAGES.append({"file":str(src)})
        state = self.client.get("/api/calib/base?tpl=v2").get_json()
        self.assertEqual([state["w"],state["h"]],[3840,2160])
        self.assertEqual(state["ref_size"],[1920,1080])
        self.assertTrue(state["img"].startswith("data:image/png;base64,"))
        self.assertFalse(self.path.parent.exists())
