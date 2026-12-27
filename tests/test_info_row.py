"""Basic-table source boxes and review-only proposals. No external model or data."""
from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app
import dataset
import proofdata
import ocr_desc
import field_evidence
import info_row
import review


def example(scale=1, tail=False):
    def rect(x, y, r, b):
        return [s*scale for s in (x, y, r, b)]

    def line(key, x, y, r, b):
        return dict(text=key, left=x*scale, top=y*scale, right=r*scale, h=(b-y)*scale)

    image = Image.new("RGB", (1280*scale, 800*scale), "white")
    pen = ImageDraw.Draw(image)
    for x in (98, 116, 134, 152, 332):
        l, t, r, b = rect(x, 670, x+15, 686)
        pen.rectangle((l, t, r-1, b-1), fill="#343434")
    parts = [line("地区", 96, 642, 133, 662), line("出没地", 320, 642, 381, 662)]
    box = (98, 670, 131, 686) if tail else (134, 670, 167, 686)
    parts.append(dict(line("片段", *box), field="地区"))
    page = dict(版式="万象馆图鉴", 标签页="基础信息", 地区="片段", _raw=parts,
                原图摘要=hashlib.sha256(image.tobytes()).hexdigest(),
                **field_evidence.annotate(parts, image.size))
    return image, page


class InfoRowTests(unittest.TestCase):
    def test_preserve_initial_and_bound_all_ink(self):
        for scale in (1, 2, 3):
            for tail in (False, True):
                image, page = example(scale, tail)
                before = deepcopy(page)
                info_row.record(image, page)
                line = page["字段来源"]["地区"][0]
                self.assertEqual(line["box"], [scale*n for n in (98, 670, 167, 686)])
                self.assertEqual(line["first_box"], before["字段来源"]["地区"][0]["box"])
                self.assertTrue(line["row_warning"])
                self.assertEqual(page["_raw"], before["_raw"])
                self.assertEqual(page["地区"], "片段")
                self.assertEqual(line["raw"], "片段")
                self.assertTrue(review.row_warning(page, "地区"))
                expected = deepcopy(page)
                info_row.record(image, page)
                self.assertEqual(page, expected)

    def test_ambiguous_or_invalid_sources_are_not_expanded(self):
        im, page = example()
        for change in (dict(标签页="万象科普"), dict(原图摘要=""), dict(版式="详情"),
                       dict(_raw=page["_raw"][1:]), dict(_raw=page["_raw"]+page["_raw"][:1]),
                       dict(_raw=[dict(page["_raw"][0], h=float("nan"))]+page["_raw"][1:]),
                       dict(_raw=page["_raw"]+[dict(page["_raw"][-1], field="出没地")])):
            candidate = deepcopy(dict(page, **change))
            info_row.record(im, candidate)
            self.assertEqual(candidate["字段来源"], page["字段来源"])
        for extra in (dict(kind="图形补读"), dict(box=[1, 1, 2, 2])):
            lines = [dict(page["字段来源"]["地区"][0], **extra)]
            self.assertIsNone(info_row.locate(im, page, "地区", lines))

    def test_neighbouring_column_limits_scan_before_or_after_stroke(self):
        image, page = example()
        boxes = page["字段来源"]["地区"]
        page["_raw"][1].update(left=204, right=264)
        pen = ImageDraw.Draw(image)
        pen.rectangle((210, 670, 250, 685), fill="black")
        for _ in range(2):
            page["_raw"].reverse()
            self.assertEqual(info_row.locate(image, page, "地区", boxes).box[2], 167)
        pen.rectangle((196, 670, 225, 685), fill="black")
        self.assertIsNone(info_row.locate(image, page, "地区", boxes))

    def test_disagreement_too_faint_and_empty(self):
        im, page = example()
        for color in ("white", "#eeeeee"):
            blank = Image.new("RGB", im.size, color)
            self.assertIsNone(info_row.locate(blank, page, "地区", page["字段来源"]["地区"]))
        row = info_row.locate(im, page, "地区", page["字段来源"]["地区"])
        for pair in ([], [("甲", .9)], [("甲", .99), ("乙", .99)], [("乙", .4)]*2,
                     [("甲", float("nan"))]*2, [("地区", .99)]*2, [("", .9)]*2):
            with self.assertRaises(ValueError):
                info_row.reread(row, Mock(return_value=(pair, None)))
        mock = Mock(return_value=([("冬季，春季", .7), ("冬季,春季", .8)], None))
        self.assertEqual(info_row.reread(row, mock), "冬季,春季")
        self.assertEqual(len(mock.call_args.args[0]), 2)


class ReviewIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        data = self.data = root / "out/wiki_data"
        data.mkdir(parents=True)
        for obj, key, value in ((app, "ROOT", root), (dataset, "DATA", data),
                                (dataset, "HIST", data/"history"), (proofdata, "DATA", data),
                                (proofdata, "CORR", data/"corrections.json")):
            ctx = patch.object(obj, key, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.client = app.app.test_client()
        self.pages = []
        for i in (0, 1):
            im, page = example(i+1)
            path = root / str(i) / "同名.png"
            path.parent.mkdir()
            im.save(path)
            page.update(id=str(i), 源文件路径=str(path), 源文件=path.name,
                        原图摘要=hashlib.sha256(path.read_bytes()).hexdigest())
            if i:
                info_row.record(im, page)
            self.pages.append(page)

    def save(self):
        row = dict(self.pages[0], 证据页=self.pages, 名称="样例", 类别="鱼", cls_conf=1)
        dataset.save([row], [], import_id="example", backup_first=False)
        app._proof_cache["rows"] = None
        self.card = self.client.get("/api/review").get_json()[0]

    def view(self, status=200, **kwargs):
        key = {k:self.card[k] for k in ("id", "rev", "batch")}
        response = self.client.post("/api/review/field", json=dict(key, field="地区", **kwargs))
        self.assertEqual(response.status_code, status, response.data[:200])
        return response.get_json()

    def test_select_warning_before_legacy_page_and_never_save(self):
        self.save()
        before = (self.data / "_raw.json").read_bytes()
        self.assertIn("待补资料", self.card["risks"])
        self.assertEqual(self.card["row_warnings"], ["地区"])
        view = self.view()
        self.assertEqual(view["page"], 1)
        self.assertEqual(view["boxes"], [[196, 1340, 334, 1372]])
        self.assertEqual(view["row"]["first"], [268, 1340, 334, 1372])
        self.assertTrue(view["row"]["image"])
        self.assertEqual(self.view(page=0)["boxes"], [[98, 670, 167, 686]])
        with patch.object(ocr_desc, "get_ocr") as model:
            model().text_recognizer.return_value = ([("完整片段", .92)]*2, None)
            self.assertEqual(self.view(read=True)["proposal"], "完整片段")
            model().text_recognizer.return_value = ([("完整片段", .92), ("别的", .94)], None)
            self.view(400, read=True)
        self.assertEqual(before, (self.data/"_raw.json").read_bytes())
        self.assertFalse(proofdata.load_corr())
        self.assertEqual(self.client.get("/api/review").get_json()[0], self.card)

    def test_never_trust_stale_coordinates_or_replaced_original(self):
        self.pages[1]["字段来源"]["地区"][0]["box"][2] += 1
        self.save()
        self.assertIn("不符", self.view()["notice"])
        self.view(400, read=True)
        Path(self.pages[0]["源文件路径"]).write_bytes(b"changed")
        self.assertIn("变化", self.view(page=0)["notice"])
        self.view(400, page=0, read=True)
