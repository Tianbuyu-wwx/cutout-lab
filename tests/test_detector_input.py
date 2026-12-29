"""Compare the optimized detector input with the pinned RapidOCR transforms."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import ocr_desc


class DetectorInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Use actual packaged detector operators and inference sessions, not a
        # separately implemented approximation of their rounding or layout.
        with patch.multiple(ocr_desc, _ocr=None, _ocr_cpu_threads=None, _arena="off",
                            _fallback_reason=None, _detector_input=None):
            ocr_desc.limit_ocr_cpu(2)
            cls.reader = ocr_desc.get_ocr()
        cls.detector = cls.reader.text_detector
        cls.original = cls.detector.preprocess_op

    def setUp(self):
        self.enterContext(patch.object(self.detector, "preprocess_op", list(self.original)))
        self.lookup = ocr_desc._DetectorInput()

    def attach(self):
        self.lookup.install(self.reader)
        self.assertIs(self.detector.preprocess_op[1], self.lookup)
        self.assertFalse(self.lookup.fallback)

    def normal(self, data):
        return self.original[2](self.original[1](data))

    def compare(self, image):
        untouched = image.copy()
        data = {"image": image, "shape": (1, 2, 3, 4)}
        expected = self.normal(dict(data))
        result = self.lookup(data)
        self.assertEqual(result["shape"], expected["shape"])
        actual = result["image"]
        self.assertEqual(actual.dtype, expected["image"].dtype)
        self.assertEqual(actual.shape, expected["image"].shape)
        self.assertEqual(actual.tobytes(), expected["image"].tobytes())
        self.assertEqual(image.tobytes(), untouched.tobytes())
        return actual

    def test_all_byte_values_strides_and_rounding(self):
        self.attach()
        gradient = np.arange(256, dtype=np.uint8)
        pixels = np.stack((gradient, gradient ^ 177, gradient[::-1]), axis=1)
        prior = self.compare(pixels.reshape(1, 256, 3))
        saved = prior.tobytes()
        rng = np.random.default_rng(58)
        for w, h in ((1, 1), (11, 29), (736, 92), (32, 512)):
            image = rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)
            for source in (image, image[::-1, ::-2, ::-1]):
                source.flags.writeable = False
                result = self.compare(source)
                self.assertTrue(result.flags.c_contiguous)
                self.assertFalse(np.shares_memory(result, prior))
        self.assertEqual(self.lookup.converted, 9)
        self.assertEqual(saved, prior.tobytes())
        self.assertFalse(self.lookup.fallback)

    def test_incompatible_operators_and_inexact_probe_do_not_install(self):
        ops = self.detector.preprocess_op
        with patch.object(self.detector, "preprocess_op", ops[:2]):
            self.lookup.install(self.reader)
            self.assertTrue(self.lookup.fallback)
        for wrong in (True, False):
            lookup = ocr_desc._DetectorInput()
            altered = list(ops)
            if wrong:
                altered[1], altered[2] = altered[2], altered[1]
            with patch.object(self.detector, "preprocess_op", altered), \
                    patch.object(lookup, "_convert", return_value=np.zeros((3, 8, 32), np.float32)):
                lookup.install(self.reader)
                self.assertTrue(lookup.fallback)
                self.assertIs(self.detector.preprocess_op, altered)
        self.assertIs(self.detector.preprocess_op, ops)

    def test_unusual_dtype_keeps_original_conversion(self):
        self.attach()
        self.compare(np.full((3, 16, 3), 21.3, dtype=np.float32))
        self.assertTrue(self.lookup.fallback)
        self.assertEqual(self.lookup.converted, 0)

    def test_failure_mid_region_never_passes_a_partial_output_or_retries(self):
        self.attach()
        a = np.full((8, 16, 3), 10, dtype=np.uint8)
        self.compare(a)
        convert = cv2.LUT
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise cv2.error("simulated")
            return convert(*args, **kwargs)
        with patch.object(cv2, "LUT", side_effect=fail_second):
            self.compare(a + 1)
            self.compare(a + 2)
        self.assertEqual(len(calls), 2)
        self.assertTrue(self.lookup.fallback)
        self.assertEqual(self.lookup.converted, 1)

    def test_actual_detection_scores_boxes_and_text_and_reset(self):
        image = np.full((160, 296, 3), 250, dtype=np.uint8)
        cv2.putText(image, "Lab 852", (10, 85), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (10, 35, 66), 3)
        expected = self.reader(image)[0]
        self.assertTrue(expected)
        with patch.multiple(ocr_desc, _ocr=None, _ocr_cpu_threads=None, _arena="off",
                            _fallback_reason=None, _detector_input=None):
            ocr_desc.limit_ocr_cpu(2, pixel_lookup=True)
            engine = ocr_desc.get_ocr()
            self.assertEqual(engine(image)[0], expected)
            self.assertEqual(ocr_desc.detector_input_stats(), dict(converted=1, fallback=False))
            ocr_desc.limit_ocr_cpu(2, pixel_lookup=True)
            self.assertIs(ocr_desc.get_ocr(), engine)
            self.assertEqual(ocr_desc.detector_input_stats(), dict(converted=0, fallback=False))
            ocr_desc.limit_ocr_cpu(2)
            self.assertIsNone(ocr_desc.detector_input_stats())
            self.assertIsNone(ocr_desc._ocr)
