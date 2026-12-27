"""The original behind a record must never be inferred from its basename."""
import base64
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gui import app
import dataset
import proofdata
import originals
import title_evidence


class OriginalIdentity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "out/wiki_data"
        for ctx in (
            patch.multiple(app, ROOT=self.root, log=Mock(), _proof_cache={"rows": None, "ts": 0}),
            patch.multiple(dataset, DATA=self.data, HIST=self.data/"_history"),
            patch.multiple(proofdata, ROOT=self.root, DATA=self.data, CORR=self.data/"corrections.json"),
            patch.object(proofdata, "SRC_ROOT", self.root/"wiki截图"),
            patch.object(originals, "_links", {}),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.a = self.root/"private-folder/同名.png"
        self.b = self.root/"wiki截图/同名.png"
        self.rows = []
        for key, path, color in (("a", self.a, "red"), ("b", self.b, "blue")):
            path.parent.mkdir()
            icon = Image.new("RGBA", (80, 80), color)
            icon.putpixel((79, 79), (0, 0, 0, 0))
            icon.save(path)
            self.rows.append(dict(id=key, 名称=key, 版式="独立素材", 源文件=path.name,
                                  源文件路径=str(path), 原图摘要=sha256(path.read_bytes()).hexdigest(),
                                  cutout={"crop_box": [0, 0, 80, 80]}, cls_conf=1))
        self.original = self.a.read_bytes()
        self.capture = dict(_file=self.a.name, _path=str(self.a), caption="初见", match="a",
                            原图摘要=self.rows[0]["原图摘要"])
        self.save()
        self.client = app.app.test_client()

    def save(self):
        dataset.save(self.rows, [self.capture], str(self.a.parent), backup_first=False,
                     import_id=self.root.name)

    def read(self, url, status=200):
        with self.client.get(url+"?full=1") as result:
            self.assertEqual(result.status_code, status, url)
            return result.data

    def test_missing_original_cannot_borrow_another_rows_file(self):
        url = "/api/proof/source/a"
        self.assertEqual(self.read(url), self.original)
        self.a.unlink()
        self.read(url, 404)
        self.read("/api/review/a/page/0", 404)
        self.assertEqual(self.read("/api/proof/source/b"), self.b.read_bytes())
        self.read("/api/proof/capture/"+proofdata.capture_source_id(self.capture), 404)
        row = next(r for r in proofdata.build_rows() if r["id"] == "a")
        self.assertFalse(row["crop"] or row["src_url"] or row["caps"])

    def test_old_name_only_route_requires_one_record(self):
        self.read("/api/orig/同名.png", 404)
        self.rows.pop()
        self.save()
        self.assertEqual(self.read("/api/orig/同名.png"), self.original)
        self.a.unlink()
        self.read("/api/orig/同名.png", 404)

    def test_same_path_new_bytes_rejected_no_stale_hit(self):
        url = "/api/proof/source/a"
        self.assertEqual(self.read(url), self.original)
        self.a.write_bytes(self.b.read_bytes())
        self.read(url, 404)
        self.read("/api/proof/capture/"+proofdata.capture_source_id(self.capture), 404)
        self.read("/api/review/a/page/0", 404)
        self.assertFalse(proofdata.build_rows()[0]["crop"])
        self.a.write_bytes(self.original)
        self.assertEqual(self.read(url), self.original)

    def test_legacy_exact_path_only(self):
        self.rows[0].pop("原图摘要")
        self.save()
        self.assertEqual(self.read("/api/proof/source/a"), self.original)
        self.a.unlink()
        self.read("/api/proof/source/a", 404)
        for invalid in ("", str(self.root/"wiki截图"/"missing.png"), "同名.png", 7):
            self.rows[0]["源文件路径"] = invalid
            self.save()
            self.read("/api/proof/source/a", 404)

    def test_fix_and_recut_do_not_use_wrong_image_or_write_history(self):
        before = (self.data/"_raw.json").read_bytes()
        self.a.write_bytes(self.b.read_bytes())
        self.read("/api/fix/base/a", 404)
        for action in ("preview", "apply"):
            resp = self.client.post("/api/fix/"+action, json={"id": "a", "points": []})
            self.assertEqual(resp.status_code, 404)
            self.assertIn("原图", resp.json["error"])
        worker = Mock()
        worker.request.return_value = {"items": [{"ok": True}]}
        rows = dict(zip(("a","b"), self.rows))
        result = list(app._max_results(["a","b"], rows, "single_ben2", 512, worker, 2))
        self.assertIn("error", result[0][2])
        self.assertEqual(result[1][2], {"ok": True})
        jobs = worker.request.call_args.args[0]["batch"]
        self.assertEqual([j["file"] for j in jobs], [str(self.b)])
        self.assertEqual(jobs[0]["digest"], self.rows[1]["原图摘要"])
        self.assertEqual(before, (self.data/"_raw.json").read_bytes())
        self.assertFalse(dataset.HIST.exists())

    def test_unavailable_recut_keeps_previous_result_and_confirmation(self):
        for i, row in enumerate(self.rows):
            row["图标"] = f"{i}.png"
            (self.data/row["图标"]).write_bytes(self.original)
        self.save()
        card = next(r for r in self.client.get("/api/review").json if r["id"] == "a")
        result = self.client.post("/api/review/confirm", json={"versions": {"a": card["rev"]}})
        self.assertEqual(result.status_code, 200)
        snapshot = (self.data/"_raw.json").read_bytes()
        self.a.unlink()
        state = dict(running=True, total=1, done=0, items=[], events=[], error="", cur="")
        with patch.object(app, "REFUSE", state), patch.object(app, "load_cfg", return_value={}), \
                patch.object(app, "CutoutWorker") as worker:
            app._refuse_worker(["a"], "single_ben2", 512)
            worker.return_value.__enter__.return_value.request.assert_not_called()
        self.assertIn("原图", state["error"])
        self.assertEqual((self.data/"0.png").read_bytes(), self.original)
        self.assertEqual((self.data/"_raw.json").read_bytes(), snapshot)
        self.assertFalse(dataset.HIST.exists())
        after = next(r for r in self.client.get("/api/review").json if r["id"] == "a")
        self.assertEqual((after["rev"], after["status"]), (card["rev"], "已确认"))

    def test_worker_checks_original_after_enqueue_and_continues(self):
        import subprocess
        expected = self.rows[0]["原图摘要"]
        self.a.write_bytes(self.b.read_bytes())
        job = dict(file=str(self.a), layout="S", digest=expected)
        good = dict(file=str(self.b), layout="S", digest=self.rows[1]["原图摘要"])
        requests = [job, dict(batch=[job, good], mode="single_ben2", size=512)]
        payload = "".join(json.dumps(r)+"\n" for r in requests).encode()
        result = subprocess.run([sys.executable, "-B", "-I", "-X", "utf8", ROOT/"gui/one.py",
                                 "--requests", "--cpu"], input=payload, capture_output=True,
                                timeout=60, cwd=ROOT, check=True)
        one, many = map(json.loads, result.stdout.splitlines())
        self.assertIn("原图", one["error"])
        blocked, passed = many["items"]
        self.assertTrue(blocked["source_unavailable"])
        self.assertIn("原图", blocked["error"])
        self.assertEqual(passed["metrics"]["method"], "source_alpha")

    def test_recovery_rechecks_batch_and_ignores_nonimages(self):
        self.a.unlink()
        folder = self.root/"恢复"
        folder.mkdir()
        (folder/"image.txt").write_bytes(self.original)
        body = {"folder": str(folder)}
        def locate():
            return self.client.post("/api/proof/locate", json=body)
        self.assertEqual(locate().json["matched"], 0)
        (folder/"new.png").write_bytes(self.original)
        def swap(folder, raw):
            self.rows.reverse()
            self.save()
            return {"invalid": self.a}
        with patch.object(originals, "locate", side_effect=swap):
            self.assertEqual(locate().status_code, 409)
        self.read("/api/proof/source/a", 404)
        self.assertFalse(originals._links)
        for invalid in ("", ".", None, 1, "Z:relative"):
            body["folder"] = invalid
            self.assertEqual(locate().status_code, 400)

    def test_digest_uses_decoded_bytes_even_when_input_changes(self):
        import pipeline
        with patch.object(pipeline, "resolve_layout", return_value=("A", 1., [])):
            decoded = pipeline.load_image(self.a, "auto")
        self.a.write_bytes(self.b.read_bytes())
        with patch.object(pipeline, "parse_capture", return_value={"name": "样例"}):
            _, _, prepared, error = pipeline.recognize_image(self.a, decoded)
        self.assertIsNone(error)
        self.assertEqual(prepared[0].getpixel((0,0)), (255, 0, 0, 255))
        self.assertEqual(prepared[-1], sha256(self.original).hexdigest())

    def test_import_export_never_carries_local_paths(self):
        self.rows[0]["证据页"] = [self.rows[0].copy()]
        self.save()
        with self.client.post("/api/bundle/export", json={}) as result:
            self.assertEqual(result.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
                raw = json.loads(archive.read("_raw.json"))
        self.assertNotIn("private-folder", json.dumps(raw))
        self.assertEqual(raw["details"][0]["原图摘要"], self.rows[0]["原图摘要"])
        self.assertEqual(self.read("/api/proof/source/a"), self.original)
        # Old packages can contain paths even on the top-level row and pop-up.
        legacy = io.BytesIO()
        with zipfile.ZipFile(legacy, "w") as archive:
            archive.writestr("_raw.json", (self.data/"_raw.json").read_bytes())
        self.assertEqual(self.client.post("/api/bundle/import", json={
            "data": base64.b64encode(legacy.getvalue()).decode()}).status_code, 200)
        self.assertNotIn("private-folder", json.dumps(dataset.load()))
        self.read("/api/proof/source/a", 404)
        self.read("/api/review/a/page/0", 404)

    def test_explicit_folder_recovery_by_bytes_is_session_only(self):
        target = self.root/"搬移"
        target.mkdir()
        (target/self.a.name).write_bytes(self.b.read_bytes())
        self.a.unlink()
        state = (self.data/"_raw.json").read_bytes()
        def locate():
            result = self.client.post("/api/proof/locate", json={"folder": str(target)})
            self.assertEqual(result.status_code, 200, result.data[:160])
            self.assertNotIn(str(target), str(result.json))
            return result.json
        locate()
        self.read("/api/proof/source/a", 404)
        found = target/"改名.PNG"
        found.write_bytes(self.original)
        locate()
        for route in ("/api/proof/source/a", "/api/review/a/page/0",
                      "/api/proof/capture/"+proofdata.capture_source_id(self.capture)):
            self.assertEqual(self.read(route), self.original)
        self.read("/api/fix/base/a")
        self.assertIsNone(title_evidence.Originals(self.rows).find(self.rows[0]))
        self.assertEqual(state, (self.data/"_raw.json").read_bytes())
        self.assertEqual(proofdata.load_corr(), {})
        found.write_bytes(self.b.read_bytes())
        self.read("/api/proof/source/a", 404)


if __name__ == "__main__":
    unittest.main()
