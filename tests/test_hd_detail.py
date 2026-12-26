"""Source-scale contour correction and high-resolution preview contracts."""
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from gui import app
from matting import refine_museum_contour


class MuseumContour(unittest.TestCase):
    def setUp(self):
        self.alpha = np.zeros((96, 120), np.float32)
        self.alpha[20:76, 40:80] = 1
        self.alpha[35:45, 50:65] = 0
        self.rgb = np.full((96, 120, 3), [68, 144, 195], dtype=np.uint8)
        self.rgb[self.alpha > 0] = [230, 136, 43]
        self.rgb[20:76, 39] = [149, 140, 119]  # Half-coverage outer rim.

    def test_attached_detail_without_labels_or_filling_holes(self):
        self.rgb[27:50, 82] = [230, 136, 43]  # Detached by a two-pixel gap.
        self.rgb[50:60, 79] = [68, 144, 195]  # True foreground of backdrop color.
        rgb, result, count = refine_museum_contour(self.rgb, self.alpha, self.rgb)
        self.assertGreater(count, 0)
        self.assertGreater(result[43, 39], 0.1)
        self.assertLess(result[43, 39], 0.7)
        self.assertGreater(rgb[43, 39, 0], self.rgb[43, 39, 0])
        self.assertEqual(result[:, 82].max(), 0)
        self.assertEqual(result[35:45, 50:65].max(), 0)
        np.testing.assert_array_equal(rgb[self.alpha == 1], self.rgb[self.alpha == 1])
        self.assertEqual(result[self.alpha == 1].min(), 1)
        self.assertEqual(self.alpha[43, 39], 0)
        self.assertEqual(result.dtype, np.float32)

    def test_noop_for_unstable_backdrop_and_missing_core(self):
        noisy = self.rgb.copy()
        noisy[:, :8] = [0, 0, 0]
        for rgb, a in [(noisy, self.alpha), (self.rgb, self.alpha * 0.7)]:
            out, result, count = refine_museum_contour(rgb, a, rgb)
            self.assertEqual(count, 0)
            np.testing.assert_array_equal(result, a)
            np.testing.assert_array_equal(out, rgb)


class PreviewResolution(unittest.TestCase):
    def test_thumbnail_buckets_and_full_original(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = root / "原图.png"
            Image.new("RGBA", (1980, 990), (68, 144, 195, 150)).save(original)
            with patch.multiple(app, ROOT=root, BY_ID={"one": {"file": str(original)}}):
                client = app.app.test_client()
                for query, width in [("320", 320), ("512", 512), ("99999", 768), ("bad", 512)]:
                    with client.get("/api/thumb/one?size=" + query) as response:
                        self.assertEqual(response.status_code, 200)
                        with Image.open(io.BytesIO(response.data)) as img:
                            self.assertEqual(img.width, width)
                self.assertEqual(len(list((root/"out/thumbs").glob("*.jpg"))), 3)
                for query, width in [("", 1400), ("?full=1", 1980)]:
                    with app.app.test_request_context("/" + query):
                        with app.send_original(original) as response:
                            response.direct_passthrough = False
                            if query:
                                self.assertEqual(response.data, original.read_bytes())
                            with Image.open(io.BytesIO(response.data)) as img:
                                self.assertEqual(img.width, width)

    def test_zoom_reduces_the_area_of_a_manual_mark(self):
        import cv2
        image = Image.new("RGB", (256, 256), "blue")
        prior = Image.new("L", (256, 256), 255)
        with patch.object(cv2, "grabCut"):
            def point(zoom):
                return app._run_grabcut(image, [dict(x=100, y=100, fg=False, zoom=zoom)], prev_alpha=prior)
            self.assertEqual(point(8)[100, 100], 0)
            self.assertEqual(point(8)[100, 103], 1)
            self.assertEqual(point(1)[100, 103], 0)
            np.testing.assert_equal(point(0), point(1))
