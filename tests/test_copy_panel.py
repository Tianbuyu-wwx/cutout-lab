"""End-to-end checks of the confirmed Wiki image from local copies."""
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app
import dataset
import proofdata
import review


class CopyPanel(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        self.data = root / "out/wiki_data"
        self.data.mkdir(parents=True)
        self.enterContext(patch.multiple(app, ROOT=root, _proof_cache={"rows":None}))
        self.enterContext(patch.multiple(dataset, DATA=self.data, HIST=self.data/"history"))
        self.enterContext(patch.multiple(proofdata, DATA=self.data, CORR=self.data/"corrections.json"))
        self.explorer = self.enterContext(patch("subprocess.Popen"))
        self.client = app.app.test_client()
        self.rows = []
        for i, color in enumerate(["#c22623","#2aaac5"]):
            name = f"图标-{i}.png"
            item = {"id":f"k{i}","名称":"同名鱼","图标":name,"类别":"鱼","版式":"万象馆图鉴",
                    "学名":"Test example","源文件":f"page-{i}.png","cls_conf":1.0}
            img = Image.new("RGBA",(64,64))
            img.paste(color,(10,12,58,49))
            info = PngImagePlugin.PngInfo()
            info.add_text("Comment","private note")
            img.save(self.data/name,pnginfo=info)
            self.rows.append(item)
        dataset.save(self.rows,[],backup_first=False,import_id="a"*32)
        self.cards = self.client.get("/api/review").get_json()
        self.identity = {k:self.cards[0][k] for k in ["id","batch","rev"]}
        self.file = self.data / self.rows[0]["图标"]

    def approve(self):
        reply = self.client.post("/api/review/confirm",json={
            "batch":self.identity["batch"],"versions":{"k0":self.identity["rev"]}})
        self.assertEqual(reply.status_code,200,reply.get_json())

    def reject(self, body):
        for route in ("copy-image","show-image"):
            response = self.client.post("/api/review/"+route,json=body)
            self.assertIn(response.status_code,(400,404,409,422))
            self.assertTrue(response.is_json)
            self.assertNotIn("private note",response.get_data(as_text=True))
        self.explorer.assert_not_called()

    def test_snapshot_pixels_without_private_metadata_and_exact_location(self):
        self.approve()
        before = self.file.read_bytes()
        result = self.client.post("/api/review/copy-image",json=self.identity)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.headers["Cache-Control"],"no-store")
        self.assertEqual(result.mimetype,"image/png")
        with Image.open(BytesIO(before)) as original,Image.open(BytesIO(result.data)) as png:
            self.assertEqual(png.tobytes(),original.tobytes())
            self.assertFalse(png.info)
        self.assertEqual(before,self.file.read_bytes())
        self.explorer.assert_not_called()
        reply = self.client.post("/api/review/show-image",json=self.identity)
        self.assertTrue(reply.json["ok"])
        self.explorer.assert_called_once_with(["explorer.exe","/select,",str(self.file)])

    def test_unconfirmed_wrong_row_and_revoked(self):
        self.reject(self.identity)
        self.approve()
        self.reject({k:self.cards[1][k] for k in self.identity})
        self.reject(self.identity|{"id":"k1"})
        self.reject(self.identity|{"rev":None})
        self.reject({k:v for k,v in self.identity.items() if k!="batch"})
        self.assertEqual(self.client.post("/api/review/unconfirm",json=self.identity).status_code,200)
        self.reject(self.identity)

    def test_new_batch_even_when_same_id_and_version(self):
        self.approve()
        dataset.save(self.rows,[],backup_first=False,import_id="b"*32)
        self.assertEqual(self.client.get("/api/review").json[0]["rev"],self.identity["rev"])
        self.reject(self.identity)

    def test_changed_text_same_icon_and_deleted_icon(self):
        self.approve()
        before = proofdata.load_corr()
        proofdata.save_corr(before|{"k0":{"名称":"名称有变化"}})
        self.reject(self.identity)
        proofdata.save_corr(before)
        self.file.unlink()
        self.reject(self.identity)

    def test_changed_pixels_and_read_race(self):
        self.approve()
        previous = self.file.read_bytes()
        other = (self.data/self.rows[1]["图标"]).read_bytes()
        real = Path.read_bytes
        reads = iter([previous,other])
        with patch.object(Path,"read_bytes",lambda f:next(reads) if f==self.file else real(f)):
            result = self.client.post("/api/review/copy-image",json=self.identity)
            self.assertEqual(result.status_code,409)
        self.file.write_bytes(other)
        self.reject(self.identity)
        self.assertEqual(review.revision_with_icon(self.rows[0],other),review.revision(self.rows[0],self.data))

    def test_duplicate_row_rejected(self):
        self.approve()
        dataset.save([self.rows[0],self.rows[0]],[],backup_first=False,import_id="a"*32)
        self.reject(self.identity)
