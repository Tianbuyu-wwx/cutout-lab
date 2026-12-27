"""Folder and queue parity in the actual CLI and the desktop image worker."""
import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gui import app
import dataset
import proofdata


class InputPaths(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="图片路径 复验 ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.images = self.root / "混合来源"
        files = ["01/同名.png", "02/同名.png", "03/快速测试鱼.PNG", "04/快速测试/普通.png"]
        self.paths = []
        for i, name in enumerate(files):
            path = self.images / name
            path.parent.mkdir(parents=True)
            im = Image.new("RGBA", (128, 128))
            ImageDraw.Draw(im).ellipse((12, 20, 112, 104), fill=("orange", "blue", "green", "red")[i])
            im.save(path)
            self.paths.append(path)
        (self.images / "说明.txt").write_text("ignored", encoding="utf8")

    def call(self, *args, request=b""):
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", *map(str, args)],
                                input=request, capture_output=True, cwd=ROOT, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf8", "replace")[-600:])
        return result.stdout

    def run_batch(self, *args):
        output = self.root / "out"
        self.call(ROOT / "pipeline.py", *args, "--output", output, "--cpu")
        data = json.loads((output / "_raw.json").read_text(encoding="utf8"))
        rows = data["details"]
        result = {}
        for row in rows:
            self.assertFalse(row.get("处理错误"))
            self.assertEqual(row["cutout"]["method"], "source_alpha")
            with Image.open(output / row["图标"]) as picture:
                self.assertEqual(picture.size, (512, 512))
                result[Path(row["源文件路径"])] = picture.convert("RGBA").tobytes()
        self.assertEqual(len(result), len(rows))
        return result

    def check_review(self):
        output = self.root / "out"
        rows = json.loads((output / "_raw.json").read_text(encoding="utf8"))["details"]
        ids = {row["id"]: Path(row["源文件路径"]) for row in rows}
        checked = []
        with patch.multiple(app, ROOT=self.root, _proof_cache={"rows": None, "ts": 0}), \
                patch.multiple(dataset, DATA=output, HIST=output/"_history"), \
                patch.multiple(proofdata, DATA=output, CORR=output/"corrections.json"):
            client = app.app.test_client()
            cards = client.get("/api/review").get_json()
            self.assertEqual({card["id"] for card in cards}, set(ids))
            for card in cards:
                self.assertNotEqual(card["status"], "已确认")
                rid = card["id"]
                with client.get("/api/proof/source/"+rid+"?full=1") as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, ids[rid].read_bytes())
                accepted = client.post("/api/review/confirm", json=dict(versions={rid:card["rev"]}))
                self.assertEqual(accepted.status_code, 200, accepted.data[:160])
                checked.append(ids[rid])
                fresh = client.get("/api/review").get_json()
                self.assertEqual({ids[c["id"]] for c in fresh if c["status"]=="已确认"}, set(checked))
        self.assertEqual(checked, self.paths)

    def test_folder_matches_preview_and_both_worker_modes(self):
        items, _, _, info = app.collect_inputs([self.images, self.paths[0]])
        self.assertEqual((info["errors"], info["duplicates"]), ([], 1))
        self.assertEqual([Path(item["file"]) for item in items], self.paths)
        self.assertEqual(len({item["id"] for item in items}), 4)
        batch = self.run_batch(self.images)
        self.assertEqual(list(batch), self.paths)
        self.assertEqual(len(set(batch.values())), 4)
        self.check_review()
        manifest = self.root / "preview.json"
        manifest.write_text(json.dumps([item["file"] for item in items]), encoding="utf8")
        via_manifest = self.run_batch("--input-list", manifest)
        self.assertEqual(list(via_manifest), self.paths)
        self.assertEqual(via_manifest, batch)
        self.check_review()
        jobs = [dict(file=str(path), layout="S") for path in self.paths]
        requests = [*jobs, dict(batch=jobs, mode="single_ben2", size=512)]
        payload = "".join(json.dumps(job)+"\n" for job in requests).encode()
        output = self.call(ROOT / "gui/one.py", "--requests", "--cpu", request=payload)
        replies = [json.loads(line) for line in output.splitlines()]
        self.assertEqual(len(replies), 5)
        for group in (replies[:4], replies[-1]["items"]):
            for path, item in zip(self.paths, group, strict=True):
                with Image.open(io.BytesIO(base64.b64decode(item["icon"]))) as picture:
                    self.assertEqual(picture.size, (512, 512))
                    self.assertEqual(picture.convert("RGBA").tobytes(), batch[path])

    def test_manifest_keeps_first_occurrence_and_applies_limit_after_aliases(self):
        a, b, c, d = self.paths
        alias = d.parent / ".." / "快速测试" / d.name
        ordered = [d, alias, d, a, b, c]
        selection = self.root / "顺序.json"
        selection.write_text(json.dumps([str(p) for p in ordered], ensure_ascii=False), encoding="utf8")
        items, _, _, info = app.collect_inputs(ordered)
        self.assertEqual(info["duplicates"], 2)
        expected = [Path(item["file"]) for item in items]
        self.assertEqual(expected, [d, a, b, c])
        output = self.run_batch("--input-list", selection, "--limit", "3")
        self.assertEqual(list(output), expected[:3])

    def test_all_formats_in_top_level_folder_and_repeated_paths(self):
        selected = self.root / "快速测试 🐟"
        selected.mkdir()
        for ext in ("png", "Jpg", "JPEG", "WebP", "BMP", "gif"):
            Image.new("RGB", (80, 80), "blue").save(selected / ("图片." + ext))
        nested = selected / "目录.png"
        nested.mkdir()
        expected = sorted(p for p in selected.iterdir() if p.is_file() and p.suffix != ".gif")
        self.assertEqual(dataset.folder_images(selected), expected)
        self.assertEqual(dataset.unique_paths(expected * 2), expected)
        items, _, _, info = app.collect_inputs([selected, selected])
        self.assertEqual([Path(item["file"]) for item in items], expected)
        self.assertEqual(info["duplicates"], 5)
        self.assertEqual(info["errors"], [])
