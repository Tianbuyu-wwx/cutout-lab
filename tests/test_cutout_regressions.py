import base64
from dataclasses import replace
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import numpy as np
from PIL import Image, ImageDraw

import pipeline
import dataset
import matting
import ocr_museum
import proofdata
from classify import CENTROIDS, classify
from cutout import (ASSISTED_MODE, DEFAULT_FUSION_MODE, MODES, Models, align_icon_alpha, cutout_image,
                    plan_inference, recover_box, recover_crop_alpha, refine_assisted, restore_card_detail, scale_box)
from gui import app
from hardware import MIB, Adapter, _with_device_memory
from matting import (MatteResult, defringe, fit_square, free_vram_mb, fuse_masks, paper_cut,
                     refine_assisted_edges, refine_model_edges, tight_box)


class MattingPixelTests(unittest.TestCase):
    def test_model_table_preserves_all_bytes_and_channel_order(self):
        v = np.arange(256, dtype=np.uint8)
        rgb = np.stack((v, v[::-1], v ^ 171), axis=1).reshape(16, 16, 3)
        expected = ((rgb.astype(np.float32) / 255.0 - matting.MEAN) / matting.STD).transpose(2, 0, 1)[None]
        for dtype in (np.float32, np.float16):
            x = matting._model_input(Image.fromarray(rgb), dtype)
            self.assertEqual(x.shape, (1, 3, 16, 16))
            self.assertEqual(x.dtype, dtype)
            self.assertEqual(x.tobytes(), expected.astype(dtype).tobytes())
            x.fill(0)
            self.assertEqual(matting._model_input(rgb, dtype).tobytes(), expected.astype(dtype).tobytes())

    def test_partial_lookup_is_discarded_if_backend_rejects_output(self):
        import cv2
        rng = np.random.default_rng(21)
        rgb = rng.integers(256, size=(9, 15, 3), dtype=np.uint8)
        exact = ((rgb.astype(np.float32) / 255.0 - matting.MEAN) / matting.STD).transpose(2, 0, 1)[None]
        for failure in (cv2.error("unsupported"), None):
            def lookup(src, lut, dst):
                if lookup.first:
                    lookup.first = False
                    dst.fill(0)
                    return dst
                if failure is not None:
                    raise failure
                return dst.copy()
            lookup.first = True
            with patch("cv2.LUT", side_effect=lookup) as call:
                self.assertEqual(matting._model_input(rgb, np.float32).tobytes(), exact.tobytes())
                self.assertEqual(call.call_count, 2)

    def test_crop_matches_full_conversion_including_transparency_and_palette(self):
        rng = np.random.default_rng(32)
        rgba = Image.fromarray(rng.integers(256, size=(22, 31, 4), dtype=np.uint8))
        palette = rgba.convert("P")
        for img in (rgba, rgba.convert("L"), rgba.convert("RGB"), palette, rgba.convert("LA")):
            for box in ((7, 6, 17, 21), (-4, 2, 32, 27)):
                expected = img.convert("RGB").crop(box)
                self.assertEqual(matting._rgb_crop(img, box).tobytes(), expected.tobytes())

    def test_gradient_and_rgb_distance_keep_half_step_thresholds(self):
        rng = np.random.default_rng(843)
        for width in (35, 88, 129):
            pixels = rng.integers(256, size=(183, width, 3), dtype=np.uint8)
            pixels[:4, 0, :] = [[0, 0, 26], [0, 0, 30], [0, 0, 45], [255, 255, 255]]
            before = pixels.copy()
            n = max(2, int(width * .06))
            rows = np.median(np.concatenate((pixels[:, :n], pixels[:, -n:]), axis=1), axis=1)
            np.testing.assert_array_equal(rows, matting.gradient_background(pixels))
            np.testing.assert_array_equal(pixels, before)
            for bg in (rows[:, None], rows[:, None].astype(np.float32), np.zeros(3, np.float32)):
                ref = np.linalg.norm(pixels.astype(np.float32) - bg, axis=2)
                np.testing.assert_array_equal(matting._rgb_distance(pixels, bg), ref)

    def test_final_background_is_local_to_each_expanded_image(self):
        for color in ((24, 58, 182), (205, 92, 60)):
            img = Image.new("RGBA", (500, 320), color)
            img.paste((0, 240, 35), (180, 100, 300, 186))
            boxes = []

            def predict(im, box, keys):
                boxes.append(box)
                rgb = np.asarray(im.convert("RGB").crop(box))
                alpha = (rgb[:, :, 1] == 240).astype(np.float32)
                return {k: MatteResult(rgb, alpha, box, "stub", "float", 0) for k in keys}

            with (patch("cutout.model_box", return_value=(195, 80, 330, 210)),
                  patch("cutout.gradient_background", wraps=matting.gradient_background) as compute,
                  patch("matting.gradient_background", side_effect=AssertionError("duplicate crop"))):
                icon, _, report = cutout_image(img, "D", predict)
            self.assertEqual(len(boxes), 2)
            compute.assert_called_once()
            np.testing.assert_array_equal(compute.call_args.args[0], np.asarray(img.crop(boxes[1]).convert("RGB")))
            self.assertEqual(report["trace"]["final_box"], list(boxes[1]))
            self.assertEqual(report["edge_hits"], (0, 0, 0, 0))
            self.assertEqual(icon.getpixel((256, 256))[3], 255)


class CutoutRegressionTests(unittest.TestCase):
    def test_unframed_pictures_are_not_forced_into_legacy_crop(self):
        self.assertEqual(classify(Image.new("RGB", (1830, 1086), "blue"))[0], "S")
        with patch("classify.features", return_value=CENTROIDS["B"]):
            self.assertEqual(classify(Image.new("RGB", (1920, 1080)))[0], "B")

    def test_filename_time_accepts_current_and_legacy_hotkey_files(self):
        self.assertEqual(pipeline.parse_time("20261203_140509.png"),
                         pipeline.parse_time("2026_12_03 14_05_09_450191.png"))
        self.assertEqual(pipeline.parse_time("20261203_140509.png"),
                         pipeline.parse_time("屏幕截图 2026-12-03 140509.png"))

    def test_museum_title_accepts_both_measurement_and_date_formats(self):
        image = Image.new("RGB", (960, 540))
        for measurement, day, points in (("36.00 - 72.00cm", "2026/12/04", "收藏积分＋23"),
                                         ("36.00～72.00厘米", "26.12.04", "收藏积分+23")):
            lines = [{"text": text, "h": 10} for text in ("002", "草鱼", measurement, points, day)]
            with patch.object(ocr_museum, "_read_box", return_value=lines):
                fields, _ = ocr_museum.parse_title(image)
            self.assertEqual([fields[k] for k in ("名称", "编号", "尺寸", "积分", "日期")],
                             ["草鱼", "002", "36.00-72.00", "23", "26.12.04"])
        self.assertEqual(ocr_museum._format_date("2026/02/30"), "")

    def test_museum_recognizes_navigation_buttons(self):
        img = Image.new("RGB", (960, 540), (130, 185, 185))
        draw = ImageDraw.Draw(img)
        for x in (42, 916):
            draw.ellipse((x - 21, 247, x + 21, 289), fill=(43, 43, 43))
            draw.polygon([(x - 9, 259), (x + 11, 268), (x - 9, 277)], fill="white")
        self.assertEqual(classify(img)[0], "D")
        self.assertEqual(classify(img.resize((1200, 540)))[0], "D")
        self.assertEqual(classify(Image.new("RGB", (1200, 540), (130, 185, 185)))[0], "S")
        self.assertEqual(scale_box(img, (100, 80, 360, 240), (1920, 1080)), (50, 40, 180, 120))

    def test_museum_recognizes_tabs_and_close_without_page_arrows(self):
        img = Image.new("RGB", (960, 540), (145, 167, 94))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((62, 392, 165, 416), radius=11, fill=(244, 241, 206))
        draw.rounded_rectangle((172, 392, 275, 416), radius=11, fill=(103, 118, 66))
        self.assertEqual(classify(img)[0], "S")
        draw.ellipse((894, 10, 934, 50), fill=(43, 43, 43))
        draw.line((906, 22, 922, 38), fill="white", width=6)
        draw.line((906, 38, 922, 22), fill="white", width=6)
        self.assertEqual(classify(img)[0], "D")
        self.assertEqual(classify(img.resize((640, 360)))[0], "D")
        draw.rectangle((170, 385, 280, 425), fill=(145, 167, 94))
        self.assertEqual(classify(img)[0], "S")

    def test_museum_retains_fins_with_strong_model_support_in_matching_colors(self):
        rgb = np.full((100, 120, 3), (90, 151, 185), dtype=np.uint8)
        alpha = np.zeros(rgb.shape[:2], dtype=np.float32)
        rgb[25:75, 30:88] = (193, 127, 43)
        alpha[25:75, 30:88] = .99
        alpha[36:50, 88:110] = .98
        alpha[36:50, 110:116] = .52
        rgb[49:57, 58:70] = rgb[0, 0]
        alpha[49:57, 58:70] = .74

        def predict(img, box, keys):
            return {key: MatteResult(rgb, alpha, box, "test", "float32", 0) for key in keys}

        for mode in ("single_ben2", "single_lite"):
            _, matte, _ = cutout_image(Image.fromarray(rgb), "D", predict, box=(0, 0, 120, 100), mode=mode)
            self.assertGreater(matte[42, 104], .90)
            self.assertLess(matte[42, 114], .2)
            self.assertLess(matte[53, 64], .2)

    def test_museum_crop_keeps_both_flanks_of_a_small_compound_subject(self):
        bg = (80, 155, 155)
        img = Image.new("RGB", (400, 200), bg)
        draw = ImageDraw.Draw(img)
        draw.rectangle((178, 65, 223, 141), fill=(248, 215, 90))
        draw.rectangle((139, 80, 167, 131), fill=(245, 219, 84))
        draw.rectangle((234, 79, 265, 132), fill=(245, 212, 86))
        draw.rectangle((312, 70, 345, 123), fill=(248, 206, 93))

        left, _, right, _ = tight_box(img, (0, 0, *img.size))
        self.assertLessEqual(left, 139)
        self.assertGreater(right, 265)
        self.assertLess(right, 312)

        draw.rectangle((139, 80, 167, 131), fill=bg)
        left, _, right, _ = tight_box(img, (0, 0, *img.size))
        self.assertGreater(left, 139)
        self.assertLess(right, 234)

    def test_museum_low_tier_recovers_material_and_preserves_real_hole(self):
        height, width = 120, 160
        background = np.broadcast_to(np.array([145, 165, 90], np.uint8), (height, 1, 3))
        rgb = np.broadcast_to(background, (height, width, 3)).copy()
        raw = np.zeros((height, width), dtype=np.float32)
        rgb[33:94, 42:114] = (69, 49, 151)
        raw[33:94, 42:114] = 0.98
        rgb[46:60, 113:135] = (45, 33, 83)
        raw[46:60, 114:135] = 0.12
        rgb[60:71, 80:88] = (145, 143, 90)
        raw[60:71, 80:88] = 0.70
        rgb[72:80, 85:97] = background[72:80]
        raw[72:80, 85:97] = 0.75
        rgb[30:42, 14:26] = (45, 33, 83)
        raw[30:42, 14:26] = 0.12

        def predict(img, box, keys):
            key, = keys
            return {key: MatteResult(rgb, raw, box, "test", "float32", 0)}

        img = Image.fromarray(rgb)
        box = (0, 0, width, height)
        _, low, info = cutout_image(img, "D", predict, box=box, mode="single_u2")
        _, high, _ = cutout_image(img, "D", predict, box=box, mode="single_ben2")
        self.assertGreater(info["restored_pixels"], 200)
        self.assertGreater(low[52, 127], 0.9)
        self.assertGreater(low[65, 85], 0.9)
        self.assertEqual(low[75, 90], 0)
        self.assertEqual(low[34, 20], 0)
        self.assertLess(high[52, 127], 0.5)

    def test_cpu_assisted_graph_cut_respects_points_and_holes(self):
        rgb = np.full((90, 112, 3), (38, 145, 71), dtype=np.uint8)
        rgb[16:73, 16:92] = (180, 42, 117)
        rgb[39:54, 44:63] = (38, 145, 71)
        prior = np.zeros(rgb.shape[:2], dtype=np.float32)
        prior[18:71, 18:90] = 0.94
        alpha, note = refine_assisted(rgb, prior, [(52, 45, False), (20, 25, True)])
        self.assertEqual(note, "")
        self.assertEqual(alpha[45, 52], 0)
        self.assertGreater(alpha[25, 20], 0.95)
        self.assertEqual(alpha[0, 0], 0)

    def test_cpu_assisted_uses_single_u2_result_and_rejects_gpu(self):
        rgb = np.full((90, 112, 3), (38, 145, 71), dtype=np.uint8)
        rgb[16:73, 16:92] = (180, 42, 117)
        raw = np.zeros(rgb.shape[:2], dtype=np.float32)
        raw[16:73, 16:92] = 1
        image = Image.fromarray(rgb)
        def predict(provider):
            def run(_image, box, keys):
                self.assertEqual(keys, ("u2",))
                return {"u2": MatteResult(rgb, raw, box, provider, "float32", 0)}
            return run
        icon, _, metrics = cutout_image(image, "S", predict("CPUExecutionProvider"), mode=ASSISTED_MODE)
        self.assertEqual(icon.size, (512, 512))
        self.assertIn("grabcut_ms", metrics)
        self.assertIn("edge_refined_pixels", metrics)
        _, hard_alpha, _ = cutout_image(image, "S", predict("CPUExecutionProvider"),
                                         mode=ASSISTED_MODE, feather=0)
        np.testing.assert_array_equal(np.unique(hard_alpha), [0, 1])
        with self.assertRaisesRegex(RuntimeError, "要求使用 CPU"):
            cutout_image(image, "S", predict("DmlExecutionProvider:0"), mode=ASSISTED_MODE)

    def test_rgba_is_not_multiplied_twice(self):
        image = Image.new("RGBA", (16, 16), (220, 100, 30, 128))
        self.assertEqual(fit_square(image, 16, 0).getpixel((8, 8)), (220, 100, 30, 128))

    def test_soft_alpha_and_hole_are_preserved(self):
        alpha = np.zeros((36, 36), dtype=np.float32)
        alpha[6:30, 6:30] = 0.9
        alpha[13:23, 13:23] = 0
        alpha[9:27, 5] = 0.3
        result = paper_cut(alpha, fill_holes=False, preserve_soft=True)
        self.assertAlmostEqual(result[18, 5], 0.3)
        self.assertEqual(result[18, 18], 0)
        self.assertEqual(paper_cut(alpha, fill_holes=True, preserve_soft=True)[18, 18], 1)

    def test_defringe_preserves_translucent_interior_and_real_highlight(self):
        bg = np.array((183, 203, 216), dtype=np.uint8)
        fg = np.array((33, 70, 96), dtype=np.uint8)
        rgb = np.broadcast_to(bg, (32, 36, 3)).copy()
        alpha = np.zeros(rgb.shape[:2], dtype=np.float32)
        rgb[4:28, 4:32] = fg
        alpha[4:28, 4:32] = 1
        rgb[4:28, 4] = np.rint((bg.astype(float) + fg) / 2)
        alpha[4:28, 4] = 0.5
        rgb[10, 4] = (250, 220, 56)
        alpha[12:20, 12:23] = 0.74
        rgb[12:20, 12:23] = (115, 140, 95)
        rgb[15:17, 13:21] = (164, 108, 56)

        result = defringe(rgb, alpha, background=bg)
        np.testing.assert_array_equal(result[12:20, 12:23], rgb[12:20, 12:23])
        np.testing.assert_array_equal(result[10, 4], rgb[10, 4])
        np.testing.assert_array_equal(result[14, 5], rgb[14, 5])
        np.testing.assert_array_equal(result[alpha == 0], rgb[alpha == 0])
        self.assertLess(np.linalg.norm(result[14, 4].astype(float) - fg),
                        0.5 * np.linalg.norm(rgb[14, 4].astype(float) - fg))

    def test_assisted_mix_recovers_known_alpha_and_composite(self):
        height, width = 192, 256
        truth = np.zeros((height, width), dtype=np.float32)
        truth[35:157, 49:195] = 1
        truth[35:157, 46:49] = (0.12, 0.42, 0.72)
        truth[35:157, 195:198] = (0.72, 0.42, 0.12)
        draft = truth.copy()
        draft[35:157, 45:50] = 0.96
        draft[35:157, 194:199] = 0.96
        yy, xx = np.mgrid[:height, :width]
        blue = np.stack((40 + yy * 0.20 + xx * 0.10, 112 + yy * 0.2, 169 + yy * 0.18), axis=-1)
        edge = (truth > 0) & (truth < 1)
        for background, fg in ((blue, (245, 217, 130)), (np.full(blue.shape, 248), (172, 87, 45))):
            with self.subTest(background=background[0, 0]):
                rgb = np.rint(truth[..., None] * fg + (1 - truth[..., None]) * background).astype(np.uint8)
                clean, alpha, corrected = refine_assisted_edges(rgb, draft, "S")
                self.assertGreater(corrected, 700)
                np.testing.assert_allclose(alpha[edge], truth[edge], atol=0.03)
                self.assertFalse(alpha[(draft > 0) & (truth == 0)].any())
                np.testing.assert_array_equal(alpha[:, 58:185], draft[:, 58:185])
                dark = np.array((41, 41, 41))
                expected = truth[..., None] * fg + (1 - truth[..., None]) * dark
                actual = alpha[..., None] * clean + (1 - alpha[..., None]) * dark
                self.assertLess(np.abs(actual[edge] - expected[edge]).mean(), 2)

    def test_assisted_edges_keep_highlights_thin_parts_and_marked_points(self):
        rgb = np.full((128, 160, 3), (62, 145, 194), np.uint8)
        draft = np.zeros(rgb.shape[:2], dtype=np.float32)
        draft[20:105, 28:118] = 1
        rgb[20:105, 28:118] = (225, 110, 90)
        rgb[40:58, 28:29] = (248, 236, 211)
        draft[66, 118:143] = 1
        rgb[66, 118:143] = (220, 180, 90)
        draft[72:88, 26:28] = 0.96
        clean, alpha, count = refine_assisted_edges(rgb, draft, "S", [(26, 80, True)])
        self.assertGreater(count, 0)
        np.testing.assert_array_equal(clean[40:58, 28:29], rgb[40:58, 28:29])
        np.testing.assert_array_equal(alpha[40:58, 28:29], draft[40:58, 28:29])
        np.testing.assert_array_equal(alpha[66, 118:143], draft[66, 118:143])
        self.assertEqual(alpha[72, 26], 0)
        self.assertEqual(alpha[80, 26], draft[80, 26])

        yy, xx = np.indices(draft.shape)
        textured = np.where(((yy // 3 + xx // 3) % 2)[..., None], rgb, 255 - rgb)
        clean, alpha, count = refine_assisted_edges(textured, draft, "S")
        self.assertEqual(count, 0)
        np.testing.assert_array_equal(clean, textured)
        np.testing.assert_array_equal(alpha, draft)

    def test_model_edges_reject_local_spill_on_two_different_backdrop_colors(self):
        truth = np.zeros((120, 180), np.float32)
        truth[20:100, 35:142] = 1
        truth[20:100, 33:35] = (0.25, 0.65)
        truth[20:100, 142:144] = (0.65, 0.25)
        draft = truth.copy()
        draft[20:100, 32:35] = (0.42, 0.76, 0.94)
        draft[20:100, 142:145] = (0.94, 0.76, 0.42)
        foreground = np.array([210, 99, 54], np.float32)
        backdrop = np.full((*truth.shape, 3), (43, 111, 159), dtype=np.float32)
        backdrop[60:, :] = (126, 163, 100)
        source = np.rint(foreground * truth[..., None] + backdrop * (1 - truth[..., None])).astype(np.uint8)

        clean, alpha, count = refine_model_edges(source, draft, source)
        self.assertGreater(count, 200)
        np.testing.assert_array_equal(alpha[:, 47:133], draft[:, 47:133])
        np.testing.assert_array_equal(clean[:, 47:133], source[:, 47:133])
        self.assertTrue(np.all(alpha <= draft))
        edge = (draft > 0) & (truth < 1)
        self.assertLess(np.abs(alpha - truth)[edge].mean(), 0.65 * np.abs(draft - truth)[edge].mean())
        dark = np.array([43, 43, 43])
        expected = truth[..., None] * foreground + (1 - truth[..., None]) * dark
        result = alpha[..., None] * clean + (1 - alpha[..., None]) * dark
        original = draft[..., None] * source + (1 - draft[..., None]) * dark
        self.assertLess(np.abs(result - expected)[edge].mean(), np.abs(original - expected)[edge].mean())

    def test_model_edges_leave_a_smooth_contour_over_textured_background_intact(self):
        yy, xx = np.indices((148, 202))
        depth = 41 - np.hypot(xx - 101, yy - 73)
        original_alpha = np.clip((depth + 2) / 4, 0, 1).astype(np.float32)
        background = np.where(((xx // 18 + yy // 14) % 2)[..., None],
                              (68, 124, 169), (175, 190, 129))
        true_coverage = np.clip((depth + 0.7) / 2, 0, 1)[..., None]
        crop = np.rint(background * (1 - true_coverage) + (102, 53, 72) * true_coverage).astype(np.uint8)
        clean, alpha, count = refine_model_edges(crop, original_alpha, crop,
                                                  strong_support=original_alpha)
        self.assertEqual(count, 0)
        np.testing.assert_array_equal(alpha, original_alpha)
        np.testing.assert_array_equal(clean, crop)

    def test_model_edge_cleanup_keeps_a_contrasting_rim_and_isolated_thin_detail(self):
        rgb = np.full((126, 174, 3), (54, 132, 180), np.uint8)
        alpha = np.zeros(rgb.shape[:2], np.float32)
        alpha[20:105, 30:128] = 1
        rgb[20:105, 30:128] = (95, 70, 38)
        rgb[21:104, 30:32] = (243, 232, 140)
        alpha[66, 128:163] = 1
        rgb[66, 128:163] = (224, 183, 46)
        alpha[25:60, 128:130] = 0.57
        strong = alpha.copy()
        strong[25:60, 128:130] = 0.1
        clean, result, count = refine_model_edges(rgb, alpha, rgb, strong_support=strong)
        self.assertGreater(count, 0)
        np.testing.assert_array_equal(clean[28:97, 30:32], rgb[28:97, 30:32])
        np.testing.assert_array_equal(result[28:97, 30:32], alpha[28:97, 30:32])
        np.testing.assert_array_equal(result[66, 133:163], alpha[66, 133:163])
        self.assertLess(float(result[43, 129]), 0.30)

    def test_card_repairs_enclosed_opacity_dips_without_filling_clear_holes(self):
        crop = np.full((90, 90, 3), (245, 245, 229), dtype=np.uint8)
        crop[10:80, 10:80] = (90, 110, 160)
        alpha = np.zeros((90, 90), dtype=np.float32)
        alpha[10:80, 10:80] = 1
        alpha[28:32, 22:26] = .7
        alpha[42:46, 35:39] = .7
        alpha[57:61, 37:41] = 0
        alpha[10:14, 42:46] = .7
        crop[42:46, 35:39] = (245, 245, 229)
        crop[57:61, 37:41] = (245, 245, 229)
        result, count = restore_card_detail(crop, alpha)
        self.assertEqual(count, 16)
        self.assertEqual(result[30, 24], 1)
        self.assertEqual(result[44, 37], alpha[44, 37])
        self.assertEqual(result[59, 39], 0)
        self.assertEqual(result[12, 44], alpha[12, 44])

    def test_museum_single_models_restore_real_mark_and_leave_background_gap(self):
        crop = np.full((150, 180, 3), (136, 167, 99), dtype=np.uint8)
        crop[24:128, 38:145] = (227, 160, 53)
        crop[48:55, 90:102] = (239, 211, 159)
        crop[66:73, 66:77] = (136, 167, 99)
        raw = np.zeros(crop.shape[:2], dtype=np.float32)
        raw[24:128, 38:145] = 1
        raw[48:55, 90:102] = 0.02
        raw[66:73, 66:77] = 0

        def predict(img, box, keys):
            key, = keys
            return {key: MatteResult(crop, raw, box, "CPUExecutionProvider", "float32", 0)}

        img = Image.fromarray(crop)
        for mode in ("single_ben2", "single_lite"):
            with self.subTest(mode=mode):
                _, result, meta = cutout_image(img, "D", predict, box=(0, 0, 180, 150), mode=mode)
                self.assertEqual(meta["restored_pixels"], 84)
                self.assertEqual(result[51, 96], 1)
                self.assertEqual(result[69, 70], 0)
                _, explicit, _ = cutout_image(img, "D", predict, box=(0, 0, 180, 150),
                                              mode=mode, fill_holes=False)
                self.assertEqual(explicit[51, 96], 0)

    def test_museum_lite_restores_a_broken_shell_rim_with_source_color_support(self):
        crop = np.full((160, 210, 3), (90, 171, 175), dtype=np.uint8)
        crop[27:117, 43:166] = (196, 102, 50)
        crop[117:130, 60:151] = (236, 222, 165)
        crop[74:84, 179:193] = (236, 222, 165)
        raw = np.zeros(crop.shape[:2], dtype=np.float32)
        raw[27:117, 43:166] = 1
        raw[117:121, 60:151] = 0.16
        raw[121:130, 60:151] = 0.002

        def predict(_img, box, _keys):
            return {"lite": MatteResult(crop, raw, box, "CPUExecutionProvider", "float32", 0)}

        _, alpha, meta = cutout_image(Image.fromarray(crop), "D", predict,
                                      box=(0, 0, 210, 160), mode="single_lite")
        self.assertGreater(meta["restored_pixels"], 1100)
        self.assertGreater(alpha[128, 100], 0.95)
        self.assertEqual(alpha[78, 182], 0)
        self.assertEqual(alpha[134, 100], 0)

    def test_assisted_discards_a_small_detached_ui_blob_without_trimming_subject(self):
        crop = np.full((160, 190, 3), (61, 135, 183), dtype=np.uint8)
        raw = np.zeros(crop.shape[:2], dtype=np.float32)
        raw[0:105, 47:149] = 1
        crop[raw > 0.5] = (224, 108, 50)
        candidate = raw.copy()
        candidate[146:159, 1:26] = 1
        crop[146:159, 1:26] = (238, 214, 148)

        def predict(_img, box, _keys):
            return {"u2": MatteResult(crop, raw, box, "CPUExecutionProvider", "float32", 0)}

        with patch("cutout.refine_assisted", return_value=(candidate, "")):
            _, result, meta = cutout_image(Image.fromarray(crop), "D", predict, box=(0, 0, 190, 160),
                                           mode=ASSISTED_MODE)
        self.assertEqual(meta["assist_border_debris_pixels"], 325)
        self.assertEqual(result[153, 10], 0)
        self.assertEqual(result[0, 85], 1)

    def test_fusion_modes_preserve_soft_values_and_declared_rule(self):
        base = np.zeros((40, 40), np.float32)
        base[15:25, 15:25] = 0.82
        lite = base.copy()
        u2 = base.copy()
        u2[:, 2:13] = 0.93
        masks = [base, lite, u2]
        self.assertAlmostEqual(fuse_masks(masks, "union")[20, 5], 0.93)
        self.assertEqual(fuse_masks(masks, "smart")[20, 5], 0)
        self.assertEqual(fuse_masks(masks, "vote")[20, 5], 0)
        self.assertAlmostEqual(fuse_masks(masks, "vote")[20, 20], 0.82)
        with self.assertRaisesRegex(RuntimeError, "缺少模型结果"):
            cutout_image(Image.new("RGB", (40, 40)), "S", lambda *_: {}, mode="fuse_vote")

    def test_fusion_plan_respects_budget_and_cpu_default(self):
        keys = MODES[DEFAULT_FUSION_MODE]
        self.assertEqual(DEFAULT_FUSION_MODE, "fuse_union")
        self.assertEqual(plan_inference(keys, []).gpu_models, ())
        self.assertFalse(plan_inference(("ben2",), []).gpu_models)
        small = Adapter(0, "UMA", 128, 12000, 0, 0, device_free_mib=128)
        mid = Adapter(1, "12 GiB", 12288, 11300, 0, 0, device_free_mib=12288)
        large = Adapter(2, "24 GiB", 24576, 22800, 0, 0, device_free_mib=24576)
        plan = plan_inference(keys, [small, mid], ram=12000, cores=12)
        self.assertEqual((plan.device, plan.gpu_models, plan.prefetch, plan.overlap_cpu),
                         (1, ("ben2", "u2"), 1, True))
        low_ram = plan_inference(keys, [mid], ram=3500, cores=12)
        self.assertEqual(low_ram.gpu_models, ("ben2",))
        self.assertFalse(low_ram.retain_models or low_ram.overlap_cpu or low_ram.prefetch)
        roomy = plan_inference(keys, [small, large], ram=16000, cores=12)
        self.assertEqual(set(roomy.gpu_models), set(keys))
        self.assertEqual(plan_inference(keys, [large], fusion_gpu=False).gpu_models, ())

    def test_vendor_independent_memory_tiers(self):
        keys = MODES[DEFAULT_FUSION_MODE]
        cases = [
            (Adapter(0, "Intel UMA", 128, 12000, 0, 0, device_free_mib=128), ()),
            (Adapter(0, "AMD", 4096, 3600, 0, 0, device_free_mib=4096), ("u2",)),
            (Adapter(0, "AMD", 8192, 7600, 0, 0, device_free_mib=8192), ("ben2", "u2")),
            (Adapter(0, "Intel", 16384, 15300, 0, 0, device_free_mib=16384), ("lite", "ben2", "u2")),
            (Adapter(0, "AMD", 24576, 23000, 0, 0, device_free_mib=24576), ("lite", "ben2", "u2")),
            (Adapter(0, "AMD", 24576, 8000, 1300, 1100, device_free_mib=17000), ()),
            (Adapter(0, "AMD", 24576, 23000, 0, None, device_free_mib=24576), ()),
        ]
        for adapter, expected in cases:
            with self.subTest(adapter=adapter):
                plan = plan_inference(keys, [adapter], ram=12000, cores=12)
                self.assertEqual(plan.gpu_models, expected)
                self.assertEqual(plan.overlap_cpu, bool(expected) and len(expected) < 3 and not plan.rotate_gpu)

    def test_board_headroom_caps_a_large_process_budget(self):
        gpu = Adapter(1, "16 GiB", 16003, 15235, 0, 0, device_free_mib=11435)
        self.assertEqual(gpu.process_free_mib, 15235)
        self.assertEqual(gpu.free_mib, 11435)
        self.assertEqual(plan_inference(("lite",), [gpu]).gpu_models, ())
        self.assertEqual(plan_inference(("ben2",), [gpu]).gpu_models, ("ben2",))
        self.assertEqual(plan_inference(("u2",), [replace(gpu, device_free_mib=None)]).gpu_models, ())
        self.assertEqual(plan_inference(("u2",), [replace(gpu, device_free_mib=1024)]).gpu_models, ())

    def test_calibrated_gpu_budget_is_shared_by_the_display_and_inference(self):
        gpu = Adapter(1, "NVIDIA GeForce RTX 5080 Laptop GPU", 16003, 15235, 0, 0,
                      device_free_mib=7019, pci_id=(0x10DE, 0x2C59, 0x8D41103C))
        client = app.app.test_client()
        with patch("cutout.calibrated_directml_runtime", return_value=True) as calibrated, \
                patch("onnxruntime.get_available_providers", return_value=["DmlExecutionProvider"]), \
                patch.object(app, "adapter_snapshot", return_value=[gpu]) as snapshots:
            self.assertEqual(plan_inference(("ben2",), [gpu]).gpu_models, ("ben2",))
            result = client.get("/api/gpu-budget").get_json()
            self.assertEqual(result["gpu"]["usable_mib"], 4352)
            self.assertEqual(result["methods"]["single_ben2"], {
                "required_mib": 4352, "resident_mib": 4352, "peak_mib": 3642, "status": "ready", "detail": "GPU 可用"})
            self.assertEqual((result["methods"]["single_u2"]["required_mib"], result["methods"]["single_u2"]["peak_mib"]), (512, 355))

            snapshots.return_value = [replace(gpu, device_free_mib=7018)]
            result = client.get("/api/gpu-budget").get_json()
            self.assertEqual(result["methods"]["single_ben2"]["status"], "low")
            self.assertEqual(plan_inference(("ben2",), snapshots.return_value).gpu_models, ())

            snapshots.return_value = [replace(gpu, pci_id=(0x10DE, 0x2C59, 0x1))]
            result = client.get("/api/gpu-budget").get_json()
            self.assertEqual(result["methods"]["single_ben2"]["required_mib"], 5120)
            self.assertIsNone(result["methods"]["single_ben2"]["peak_mib"])

            snapshots.return_value = [gpu]
            calibrated.return_value = False
            self.assertEqual(plan_inference(("ben2",), [gpu]).gpu_models, ())
            result = client.get("/api/gpu-budget").get_json()
            self.assertEqual(result["methods"]["single_ben2"]["required_mib"], 5120)

    def test_ocr_preview_uses_the_batch_limits_even_without_gpu(self):
        client = app.app.test_client()
        with patch.object(app, "adapter_snapshot", return_value=[]), patch.object(app, "load_cfg", return_value={}):
            for free, cores, threads, buffers in ((None,16,2,False), (4095,16,2,False), (4096,16,8,False),
                                                (6143,12,6,False), (6144,16,8,True), (8192,4,2,False)):
                with patch.object(app, "available_ram_mib", return_value=free), patch("os.cpu_count", return_value=cores):
                    data = client.get("/api/gpu-budget").get_json()["fast_ocr"]
                    self.assertEqual(data, dict(ram_mib=free, threads=threads, buffers=buffers))

    def test_gpu_stop_classification_does_not_include_driver_text(self):
        adapter = Adapter(1, "GPU", 16384, 15000, 0, 0, device_free_mib=15000)
        for error, kind in [(RuntimeError("private"), "inference"), (MemoryError("private"), "budget")]:
            engine = Models()
            with patch("cutout.video_adapters", return_value=[adapter]), patch.object(engine, "get"), \
                    patch("cutout.matte", side_effect=[error,object()]):
                engine.predict(None,None,("ben2",))
            self.assertNotIn("private", engine.gpu_error)
            self.assertEqual(engine.gpu_stop, kind)
            self.assertEqual(engine.used_devices, {"cpu"})

    def test_planned_gpu_without_room_to_load_reports_cpu_execution(self):
        roomy = Adapter(1, "GPU", 16384, 15000, 0, 0, device_free_mib=15000)
        tight = replace(roomy, device_free_mib=4000)
        engine = Models()
        with patch("cutout.video_adapters", side_effect=[[roomy], [tight]]), \
                patch.object(engine, "get") as get, patch("cutout.matte", return_value=object()):
            engine.predict(None, None, ("ben2",))
            get.assert_called_once_with("ben2", -1)
            self.assertFalse(engine.gpu_error)
            self.assertTrue(engine.gpu_shortfall)
            self.assertEqual(engine.used_devices, {"cpu"})

    def test_rotation_counts_mixed_devices_and_skipped_gpu_slot(self):
        engine = Models()
        gpu = Adapter(1, "GPU", 16384, 15000, 0, 0, device_free_mib=15000)
        plan = plan_inference(("ben2", "u2"), [gpu], ram=15000, cores=8)
        with patch.object(engine, "plan", return_value=replace(plan, rotate_gpu=True)), \
                patch.object(engine, "_rotation_slot", side_effect=[(None, True), (gpu, True)]), \
                patch.object(engine, "_current_budget", return_value=gpu), patch.object(engine, "get"), \
                patch("cutout.matte", return_value=object()):
            out = engine.predict_rotating([(None, None)], ("ben2", "u2"))
        self.assertEqual(set(out[0]), {"ben2", "u2"})
        self.assertTrue(engine.gpu_shortfall)
        self.assertEqual(engine.used_devices, {"cpu", "gpu"})

    def test_live_gpu_budget_reports_new_task_headroom_and_cpu_fallback(self):
        probe = Adapter(1, "Test GPU", 16384, 15300, 0, 0, device_free_mib=15018)
        unknown = replace(probe, device_free_mib=None)
        large = replace(probe, dedicated_mib=24576, budget_mib=22300, device_free_mib=23800)
        desktop = app.app.test_client()
        with patch("onnxruntime.get_available_providers", return_value=["DmlExecutionProvider"]), \
                patch.object(app, "available_ram_mib", return_value=12000), \
                patch.object(app, "load_cfg", return_value={"parallel3": True}) as config, \
                patch.object(app, "adapter_snapshot", side_effect=[
                    [probe], [replace(probe, device_free_mib=15017)], [unknown],
                    [replace(probe, shared_mib=1024)], [large], [large],
                ]):
            response = desktop.get("/api/gpu-budget")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            result = response.get_json()
            self.assertEqual((result["gpu"]["free_mib"], result["gpu"]["usable_mib"]), (15018, 12288))
            modes = result["methods"]
            self.assertEqual(set(modes), set(MODES) | {"manual"})
            self.assertEqual(modes["single_lite"]["status"], "ready")
            for key in ("manual", ASSISTED_MODE):
                self.assertEqual((modes[key]["required_mib"], modes[key]["status"]), (0, "cpu"))
            for key in ("fuse_union", "fuse_vote", "fuse_smart"):
                self.assertEqual((modes[key]["required_mib"], modes[key]["resident_mib"], modes[key]["status"]),
                                 (12288, 18176, "ready"))
                self.assertIn("分批轮换", modes[key]["detail"])

            result = desktop.get("/api/gpu-budget").get_json()
            self.assertEqual(result["methods"]["single_lite"]["status"], "low")
            self.assertEqual(result["methods"]["single_ben2"]["status"], "ready")
            self.assertEqual(result["methods"]["fuse_union"]["status"], "low")
            self.assertIn("GPU + CPU", result["methods"]["fuse_union"]["detail"])
            result = desktop.get("/api/gpu-budget").get_json()
            self.assertIsNone(result["gpu"])
            self.assertEqual(result["methods"]["single_lite"]["status"], "unknown")
            result = desktop.get("/api/gpu-budget").get_json()
            self.assertIn("共享显存", result["methods"]["single_lite"]["detail"])
            result = desktop.get("/api/gpu-budget").get_json()
            self.assertEqual(result["methods"]["fuse_smart"]["status"], "ready")
            config.return_value = {"parallel3": False}
            result = desktop.get("/api/gpu-budget").get_json()
            self.assertEqual(result["methods"]["fuse_smart"]["status"], "cpu")

        with patch("onnxruntime.get_available_providers", return_value=["CPUExecutionProvider"]), \
                patch.object(app, "adapter_snapshot", return_value=[large]):
            self.assertIn("DirectML 不可用", desktop.get("/api/gpu-budget").get_json()["methods"]["single_lite"]["detail"])

    def test_board_readings_match_luid_and_skip_ambiguous_nvml_ids(self):
        pci_id = (4318, 11353, 42)
        a = Adapter(1, "NVIDIA", 16000, 14000, 0, 0, (-1, 0), pci_id=pci_id)
        b = replace(a, index=2, luid=(2, 0))
        amd = Adapter(3, "AMD", 8000, 7500, 0, 0, (3, 0), pci_id=(4098, 1, 2))
        matched = _with_device_memory([a, amd], {(0xFFFFFFFF, 0): 6200 * MIB, (3, 0): 1200 * MIB + 1},
                                      {pci_id: 10000})
        self.assertEqual([x.device_free_mib for x in matched], [9800, 6799])
        matched = _with_device_memory([a, b], {}, {pci_id: 10000})
        self.assertEqual([x.device_free_mib for x in matched], [None, None])

    def test_external_memory_pressure_rechecks_before_gpu_allocation(self):
        roomy = Adapter(1, "NVIDIA", 16003, 15235, 0, 0, device_free_mib=11500)
        pressured = replace(roomy, device_free_mib=1500)
        engine = Models()
        with patch("cutout.video_adapters", side_effect=[[roomy], [pressured]]), \
                patch.object(engine, "_predict") as infer:
            engine.predict(None, None, ("ben2",))
        infer.assert_called_once_with(None, None, "ben2", -1, 0)

    def test_unreadable_gpu_uses_cpu_without_a_device_guess(self):
        engine = Models()
        for keys in [("ben2",), MODES[DEFAULT_FUSION_MODE]]:
            with self.subTest(keys=keys), patch("cutout.video_adapters", side_effect=OSError("no DXGI")), \
                    patch("cutout.available_ram_mib", return_value=None), patch.object(engine, "_predict") as infer:
                self.assertEqual(tuple(engine.predict(None, None, keys)), keys)
                self.assertEqual([args.args[3] for args in infer.call_args_list], [-1] * len(keys))
                self.assertFalse(engine.can_prefetch())

    def test_memory_pressure_retries_remaining_models_with_all_masks(self):
        keys = MODES[DEFAULT_FUSION_MODE]
        available = Adapter(1, "24 GiB", 24576, 22800, 0, 0, device_free_mib=24576)
        pressured = Adapter(1, "24 GiB", 24576, 22800, 14000, 2000, device_free_mib=10576)
        seen = []

        def infer(_, __, key, device, pad_ratio, loaded_adapter=None):
            seen.append((key, device))
            return SimpleNamespace(provider="DmlExecutionProvider:1" if device != -1 else "CPUExecutionProvider")

        engine = Models()
        with patch("cutout.video_adapters", side_effect=[[available], [available], [pressured]]), \
                patch("cutout.available_ram_mib", return_value=16000), patch.object(engine, "_predict", infer):
            self.assertEqual(tuple(engine.predict(None, None, keys)), keys)
            self.assertFalse(engine.can_prefetch())
        self.assertEqual(seen, [("lite", 1), ("ben2", -1), ("u2", -1)])

    def test_gpu_disappearance_before_first_allocation_uses_only_cpu(self):
        selected = Adapter(1, "AMD", 12288, 11300, 0, 0, (11, 0), device_free_mib=12288)
        replacement = Adapter(1, "Intel", 12288, 11300, 0, 0, (12, 0), device_free_mib=12288)
        engine = Models()
        with patch("cutout.video_adapters", side_effect=[[selected], [replacement]]), \
                patch("cutout.available_ram_mib", return_value=16000), patch.object(engine, "_predict") as infer:
            engine.predict(None, None, ("ben2",))
        infer.assert_called_once_with(None, None, "ben2", -1, 0)
        self.assertTrue(engine.gpu_error)

    def test_cold_gpu_session_is_released_before_run_if_usage_exceeds_reserve(self):
        room = Adapter(1, "AMD", 12288, 11300, 0, 0, device_free_mib=12288)
        pressure = Adapter(1, "AMD", 12288, 11300, 9800, 0, device_free_mib=2488)
        gpu_model, cpu_model = object(), object()
        engine = Models()
        with patch("cutout.video_adapters", side_effect=[[room], [room], [pressure]]), \
                patch("cutout.available_ram_mib", return_value=12000), \
                patch("cutout.BiRefNet", side_effect=[gpu_model, cpu_model]), patch("cutout.matte") as infer:
            engine.predict(None, None, ("ben2",))
        infer.assert_called_once_with(None, None, cpu_model, pad_ratio=0)
        self.assertEqual(engine.devices, {"ben2": -1})
        self.assertIs(engine.cache["ben2"], cpu_model)

    def test_gpu_failure_waits_for_existing_cpu_work_before_retry(self):
        keys = MODES[DEFAULT_FUSION_MODE]
        room = Adapter(1, "6 GiB", 6144, 5600, 0, 0, device_free_mib=6144)
        engine = Models()
        engine.devices["u2"] = 1
        engine.cache["u2"] = object()
        started = threading.Event()
        failed = threading.Event()
        finished = threading.Event()

        def infer(_, __, key, device, pad_ratio, loaded_adapter=None):
            if device == 1:
                self.assertTrue(started.wait(2))
                failed.set()
                raise RuntimeError("injected DirectML failure")
            if key == "ben2":
                started.set()
                self.assertTrue(failed.wait(2))
            elif key == "lite":
                finished.set()
            else:
                self.assertTrue(finished.is_set())
                self.assertNotIn("u2", engine.cache)
            return SimpleNamespace(provider="CPUExecutionProvider")

        with patch("cutout.video_adapters", return_value=[room]), patch("cutout.os.cpu_count", return_value=12), \
                patch("cutout.available_ram_mib", return_value=16000), patch.object(engine, "_predict", infer):
            result = engine.predict(Image.new("RGB", (32, 32)), None, keys)
        self.assertEqual([value.provider for value in result.values()], ["CPUExecutionProvider"] * 3)

    def test_mixed_inference_decodes_shared_input_before_workers_start(self):
        keys = MODES[DEFAULT_FUSION_MODE]
        room = Adapter(1, "6 GiB", 6144, 5600, 0, 0, device_free_mib=6144)
        encoded = io.BytesIO()
        Image.new("RGB", (32, 32), "blue").save(encoded, format="PNG")

        def infer(image, _, key, device, pad_ratio, loaded_adapter=None):
            self.assertIsNone(getattr(image, "fp", None))
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))
            return SimpleNamespace(provider="CPUExecutionProvider")

        engine = Models()
        engine.devices["u2"] = 1
        engine.cache["u2"] = object()
        with Image.open(encoded) as image, patch("cutout.video_adapters", return_value=[room]), \
                patch("cutout.available_ram_mib", return_value=16000), patch("cutout.os.cpu_count", return_value=12), \
                patch.object(engine, "_predict", infer):
            self.assertIsNotNone(image.fp)
            self.assertEqual(tuple(engine.predict(image, None, keys)), keys)

    def test_gpu_rotation_reuses_a_model_across_the_group_and_evicts_before_loading(self):
        keys = MODES[DEFAULT_FUSION_MODE]
        room = Adapter(1, "16 GiB", 16384, 15600, 0, 0, device_free_mib=15500)
        observed = []
        weights = {"ben2": 3600, "lite": 11300, "u2": 355}
        engine = Models()

        def snapshots():
            used = sum(weights[key] for key, device in engine.devices.items() if device != -1)
            return [replace(room, local_mib=used, device_free_mib=15500 - used)]

        def infer(image, _, key, device, pad_ratio, loaded_adapter=None):
            self.assertEqual(device, 1)
            cold = engine.devices.get(key) != device
            if key == "ben2":
                self.assertNotIn("lite", engine.devices)
            engine.devices[key] = device
            observed.append((key, image, cold))
            return SimpleNamespace(provider="DmlExecutionProvider:1")

        with patch("cutout.video_adapters", side_effect=snapshots), \
                patch("cutout.available_ram_mib", return_value=12000), patch.object(engine, "_predict", infer):
            self.assertTrue(engine.plan(keys).rotate_gpu)
            items = engine.predict_rotating([(1, None), (2, None)], keys)
        self.assertEqual([tuple(item) for item in items], [keys, keys])
        self.assertEqual(observed, [(key, i, i == 1) for key in ("lite", "ben2", "u2") for i in (1, 2)])

    def test_cutout_uses_source_alpha_without_a_model(self):
        image = Image.new("RGBA", (60, 50))
        image.paste((220, 100, 30, 128), (15, 10, 43, 39))
        image.paste((220, 100, 30, 255), (23, 16, 30, 25))
        with patch("cutout.matte", side_effect=AssertionError("should not run a model")):
            icon, alpha, metrics = cutout_image(image, "S", None, size=256)
        self.assertEqual(metrics["method"], "source_alpha")
        self.assertAlmostEqual(alpha[12, 18], 128 / 255)
        self.assertEqual(icon.size, (256, 256))

    def test_default_and_supported_output_sizes(self):
        image = Image.new("RGBA", (64, 64))
        image.paste((15, 20, 40, 255), (15, 15, 50, 50))
        self.assertEqual(cutout_image(image, "S", None)[0].size, (512, 512))
        for size in (256, 512, 1024):
            icon, _, report = cutout_image(image, "S", None, size=size)
            self.assertEqual(icon.size, (size, size))
            self.assertEqual(report["size"], size)
            self.assertEqual(icon.getpixel((0, 0))[3], 0)
        with self.assertRaisesRegex(ValueError, "输出尺寸"):
            cutout_image(image, "S", None, size=128)

    def test_museum_retry_expands_only_when_subject_touches_crop(self):
        calls = []

        def predict(img, box, keys):
            calls.append(box)
            crop = np.asarray(img.crop(box).convert("RGB"))
            alpha = np.zeros(crop.shape[:2], dtype=np.float32)
            x = 0 if len(calls) == 1 else 30
            alpha[50:100, x:70] = 1
            return {keys[0]: MatteResult(crop, alpha, box, "test", "float32", 0)}

        img = Image.new("RGB", (960, 540), (40, 170, 220))
        _, _, metrics = cutout_image(img, "D", predict)
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[-1][0], calls[0][0])
        self.assertEqual(metrics["edge_hits"], (0, 0, 0, 0))
        self.assertEqual(recover_box(img, calls[-1], (0, 0, 0, 0)), calls[-1])

    def test_manual_mask_is_mapped_back_to_original_editing_canvas(self):
        img = Image.new("RGBA", (100, 100))
        img.paste((10, 45, 80, 255), (15, 68, 42, 88))
        icon, geom = fit_square(img, 128, return_geometry=True)
        mask = align_icon_alpha(icon.getchannel("A"), {"crop_box": [0, 0, 100, 100], "geometry": geom}, 100)
        self.assertEqual(mask.getpixel((25, 77)), 255)
        self.assertEqual(mask.getpixel((50, 50)), 0)
        alpha = np.ones((64, 64), dtype=np.float32)
        alpha[23:41, 23:41] = 0
        result, _ = app._compose(Image.new("RGB", (64, 64), (165, 70, 50)), alpha)
        self.assertEqual(result.size, (512, 512))
        self.assertEqual(result.getpixel((256, 256))[3], 0)

    def test_legacy_manual_mask_reopens_at_current_edit_resolution(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(dataset, "DATA", Path(folder)):
            old_canvas = Image.new("RGBA", (256, 256))
            old_canvas.paste((15, 20, 40, 255), (38, 85, 65, 110))
            icon, geometry = fit_square(old_canvas, 256, return_geometry=True)
            icon.save(dataset.DATA / "old.png")
            record = {"图标": "old.png", "cutout": {"crop_box": [0, 0, 512, 256],
                                                       "geometry": geometry, "edit_canvas": True}}
            mask = app._prev_alpha(record)
            self.assertEqual(mask.size, (1024, 1024))
            self.assertEqual(mask.getpixel((358, 449)), 255)
            self.assertEqual(mask.getpixel((512, 512)), 0)

    def test_backup_and_proof_resolve_declared_png_and_empty_alpha(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            icon = Image.new("RGBA", (16, 16))
            with patch.multiple(dataset, DATA=data, HIST=data / "history"), patch.object(proofdata, "DATA", data):
                row = {"id": "sample", "名称": "图标", "图标": "actual.png", "版式": "独立素材",
                       "cutout": {"edge_hits": [0, 5, 0, 0]}}
                dataset.write_icon(icon, data / "actual.png")
                dataset.save([row], [])
                old_png = (data / "actual.png").read_bytes()
                saved = dataset.backup()
                dataset.write_icon(Image.new("RGBA", (16, 16), "red"), data / "actual.png")
                with zipfile.ZipFile(dataset.HIST / saved) as archive:
                    self.assertEqual(archive.read("actual.png"), old_png)
                    self.assertEqual(json.loads(archive.read("_raw.json"))["details"][0]["id"], "sample")
                dataset.write_icon(icon, data / "actual.png")
                self.assertIn("空蒙版", proofdata.flags_of(row))
                self.assertIn("前景触及裁框", proofdata.flags_of(row))
                self.assertTrue(proofdata.build_rows()[0]["icon"])

    def test_ocr_route_and_runall_parameters(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "out").mkdir()
            image = root / "fish.png"
            Image.new("RGB", (80, 80), "blue").save(image)
            item = {"file": str(image), "tpl": "single"}
            with app.app.test_client() as client, patch.object(app, "ROOT", root), \
                    patch.object(app, "BY_ID", {"f": item}), patch.object(app, "JOB", {"proc": None, "log": None}), \
                    patch.object(app, "log_line"), patch.object(app, "load_cfg", return_value={}), \
                    patch("subprocess.Popen", return_value=SimpleNamespace(poll=lambda: 0)) as launch:
                self.assertEqual(client.post("/api/ocr", json={"image": "f"}).get_json()["type"], "standalone")
                response = client.post("/api/runall", json={"folder": folder, "model": "fuse_vote", "size": 512})
                self.assertEqual(response.status_code, 200)
                self.assertIn("fuse_vote", launch.call_args.args[0])
                self.assertIn("512", launch.call_args.args[0])
                self.assertEqual(launch.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.assertNotIn("--fast-ocr", launch.call_args.args[0])
                self.assertNotIn("--fast-cpu", launch.call_args.args[0])
                for mode, model, requested, expected in [
                        ("auto", "single_ben2", True, True), ("auto", "single_ben2", "true", False),
                        ("auto", "single_ben2", 1, False), ("auto", "single_ben2", False, False),
                        ("auto", "fuse_vote", True, False), ("assisted", "single_ben2", True, False),
                        ("manual", "single_ben2", True, False)]:
                    response = client.post("/api/runall", json={"folder":folder, "mode":mode,
                                                                 "model":model, "fast_cpu":requested})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual("--fast-cpu" in launch.call_args.args[0], expected)
                    self.assertNotIn("--fast-ocr", launch.call_args.args[0])
                for params,expected in [({},True),({"dual_ocr":1},False),({"fast_ocr":False},False),
                                       ({"model":"single_lite"},False),({"mode":"manual"},False),
                                       ({"defer_pages":True},False),({"reuse_subject":True},False)]:
                    response=client.post("/api/runall",json=dict({"folder":folder,"fast_ocr":True,
                                                                  "dual_ocr":True},**params))
                    self.assertEqual(response.status_code,200)
                    self.assertEqual("--dual-ocr" in launch.call_args.args[0],expected)
                for mode, requested, expected in [("auto",True,True),("manual",True,False),("auto","true",False)]:
                    response = client.post("/api/runall", json={"folder": folder, "mode": mode, "fast_ocr": requested})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual("--fast-ocr" in launch.call_args.args[0], expected)
                response = client.post("/api/runall", json={"folder": folder, "mode": "assisted", "model": "fuse_union", "fast_ocr": True})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("--fast-ocr", launch.call_args.args[0])
                self.assertIn(ASSISTED_MODE, launch.call_args.args[0])
                if app.LOW_PRIORITY:
                    self.assertTrue(launch.call_args.kwargs["creationflags"] & app.LOW_PRIORITY)

    def test_restore_skips_missing_history_and_keeps_real_import_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = [str(root / "旧目录" / f"截图{i}.png") for i in range(46)]
            with app.app.test_client() as client, patch.multiple(
                app, ROOT=root, CONFIG=root / "config.json", IMAGES=[], BY_ID={}
            ):
                app.save_cfg(dict(input_files=missing, count=46, parallel3=True))
                state = client.get("/api/last").get_json()
                self.assertEqual((state["total"], state["errors"]), (0, []))
                self.assertEqual(client.get("/api/images").json, [])
                self.assertEqual(len(client.post("/api/inputs", json={"paths":missing[:1]}).json["errors"]),1)
                kept = root / "仍可读.png"
                Image.new("RGB",(80,90),"blue").save(kept)
                broken = root / "坏图.png"
                broken.write_bytes(b"broken")
                app.save_cfg(dict(input_files=missing+[str(kept),str(broken)],parallel3=True))
                state = client.get("/api/last").json
                self.assertEqual((state["total"],len(state["errors"])),(1,1))
                self.assertIn(broken.name,state["errors"][0])
                self.assertTrue(app.load_cfg()["parallel3"])
                self.assertEqual(app.load_cfg()["input_files"],[str(kept.resolve())])
                kept.unlink()
                self.assertEqual(client.post("/api/inputs/rescan").json["total"],0)
                self.assertFalse(app.BY_ID)
                self.assertEqual(client.get("/api/images").json,[])

    def test_removed_legacy_folder_does_not_trigger_startup_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with app.app.test_client() as client, patch.multiple(
                app, ROOT=root, CONFIG=root/"gui_config.json", IMAGES=[], BY_ID={}
            ):
                app.save_cfg(dict(last_folder=str(root/"已移动")))
                self.assertEqual(client.get("/api/last").json["errors"],[])
                self.assertTrue(client.post("/api/inputs/rescan").json["errors"])

    def test_input_queue_merges_sources_and_runs_exact_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = root / "输入目录" / "子目录" / "同名.png"
            second = root / "单独目录" / "同名.png"
            unreadable = root / "坏图.png"
            for path in (first, second):
                path.parent.mkdir(parents=True)
                Image.new("RGB", (80, 90), "blue").save(path)
            unreadable.write_bytes(b"not an image")
            with app.app.test_client() as client, patch.multiple(
                app, ROOT=root, CONFIG=root / "config.json", IMAGES=[], BY_ID={}, JOB={"proc": None},
            ), patch.object(app, "log_line"), patch("subprocess.Popen", return_value=SimpleNamespace(poll=lambda: 0)) as launch:
                inputs = client.post("/api/inputs", json={"paths": [str(first.parent.parent), str(second), str(unreadable)]}).get_json()
                self.assertEqual((inputs["added"], inputs["total"], len(inputs["errors"])), (2, 2, 1))
                preview = client.get("/api/images").get_json()
                self.assertEqual([item["source"] for item in preview], [str(first.resolve()), str(second.resolve())])
                self.assertEqual(len({item["id"] for item in preview}), 2)
                again = client.post("/api/inputs", json={"paths": [str(second)]}).get_json()
                self.assertEqual((again["added"], again["duplicates"], again["total"]), (0, 1, 2))
                rejected = client.post("/api/inputs", json={"paths": [str(unreadable)], "replace": True}).get_json()
                self.assertEqual(rejected["total"], 2)

                self.assertEqual(client.delete(f"/api/inputs/{preview[0]['id']}").status_code, 200)
                self.assertEqual(client.post("/api/inputs/rescan").get_json()["total"], 1)
                new = first.parent / "后加入.png"
                Image.new("RGB", (80, 90), "green").save(new)
                app.IMAGES.clear()
                app.BY_ID.clear()
                self.assertEqual(client.get("/api/last").get_json()["total"], 1)
                self.assertEqual(client.post("/api/inputs/rescan").get_json()["total"], 2)
                self.assertNotIn(str(first.resolve()), [item["source"] for item in client.get("/api/images").json])
                self.assertEqual(client.post("/api/runall", json={"ids": [preview[0]["id"]]}).status_code, 409)
                self.assertEqual(client.post("/api/runall", json={"ids": [preview[1]["id"]]}).status_code, 200)
                command = launch.call_args.args[0]
                manifest = Path(command[command.index("--input-list") + 1])
                self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")), [str(second.resolve())])

    def test_browser_upload_keeps_same_name_images_and_skips_corrupt_files(self):
        def png(color):
            buffer = io.BytesIO()
            Image.new("RGB", (80, 90), color).save(buffer, "PNG")
            buffer.seek(0)
            return buffer

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with app.app.test_client() as client, patch.multiple(app, CONFIG=root / "config.json", UPLOADS=root / "uploads", IMAGES=[], BY_ID={}):
                r = client.post("/api/upload", data={"files": [
                    (png("red"), "同名.png"), (png("blue"), "同名.png"), (io.BytesIO(b"bad"), "坏图.png"),
                ]}).get_json()
                self.assertEqual((r["added"], len(r["errors"])), (2, 1))
                files = list((root / "uploads").glob("*/*.png"))
                self.assertEqual(sorted(p.name for p in files), ["同名.png", "同名.png"])
                colors = set()
                for path in files:
                    with Image.open(path) as image:
                        colors.add(image.getpixel((0, 0)))
                self.assertEqual(colors, {(255, 0, 0), (0, 0, 255)})

    def test_import_validates_before_writes_and_preserves_colliding_icon(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            with patch.multiple(dataset, DATA=data, HIST=data / "history"), patch.object(app, "log"):
                old = data / "共享图标.png"
                Image.new("RGBA", (16, 16), "red").save(old)
                dataset.save([{"id": "old", "图标": old.name}], [], backup_first=False)
                old_index = (data / "_raw.json").read_bytes()

                def bundle(png):
                    stream = io.BytesIO()
                    with zipfile.ZipFile(stream, "w") as z:
                        z.writestr("_raw.json", json.dumps({"details": [{"id": "new", "图标": old.name}], "captures": []}))
                        z.writestr(f"icons/{old.name}", png)
                    return {"data": base64.b64encode(stream.getvalue()).decode()}

                png = io.BytesIO()
                Image.new("RGBA", (16, 16), "blue").save(png, format="PNG")
                with app.app.test_client() as client:
                    response = client.post("/api/bundle/import", json=bundle(b"bad png"))
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual((data / "_raw.json").read_bytes(), old_index)
                    response = client.post("/api/bundle/import", json=bundle(png.getvalue()))
                    self.assertEqual(response.status_code, 200)
                imported = dataset.load()["details"][0]["图标"]
                self.assertNotEqual(imported, old.name)
                self.assertEqual((data / imported).read_bytes(), png.getvalue())
                with Image.open(old) as image:
                    self.assertEqual(image.getpixel((0, 0)), (255, 0, 0, 255))

    def test_export_download_name_and_missing_icon(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "out" / "wiki_data"
            data.mkdir(parents=True)
            with patch.object(app, "ROOT", root), patch.object(dataset, "DATA", data), patch.object(app, "log"):
                dataset.save([{"图标": "asset.png"}], [], backup_first=False)
                with app.app.test_client() as client:
                    self.assertEqual(client.post("/api/bundle/export", json={}).status_code, 400)
                    Image.new("RGBA", (16, 16), "red").save(data / "asset.png")
                    with client.post("/api/bundle/export", json={}) as result:
                        self.assertEqual(result.status_code, 200)
                        self.assertIn(".zip", result.headers["Content-Disposition"])
                        self.assertNotIn("asset.png", result.headers["Content-Disposition"])
                        with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
                            self.assertEqual(set(archive.namelist()), {"_raw.json", "icons/asset.png"})

    def test_proof_preview_serves_original_png_and_alpha(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            image = Image.new("RGBA", (256, 256))
            image.paste((220, 100, 30, 128), (64, 64, 190, 190))
            path = data / "成品.png"
            image.save(path)
            record = {"id": "preview", "名称": "样图", "图标": path.name, "版式": "独立素材"}
            with patch.object(dataset, "DATA", data), patch.object(proofdata, "DATA", data), \
                    patch.object(app, "_proof_cache", {"rows": None}), app.app.test_client() as client:
                dataset.save([record], [], backup_first=False)
                thumb = client.get("/api/proof").get_json()["rows"][0]["icon"]
                with Image.open(io.BytesIO(base64.b64decode(thumb.split(",", 1)[1]))) as preview:
                    self.assertEqual(preview.mode, "RGBA")
                    self.assertEqual(preview.getpixel((0, 0))[3], 0)
                with client.get("/api/proof/icon/preview") as product:
                    self.assertEqual(product.data, path.read_bytes())
                with client.get("/api/proof/icon/preview?alpha=1") as mask:
                    with Image.open(io.BytesIO(mask.data)) as alpha:
                        self.assertEqual(alpha.mode, "L")
                        self.assertEqual(alpha.tobytes(), image.getchannel("A").tobytes())
                self.assertEqual(client.get("/api/proof/icon/missing").status_code, 404)

    def test_assisted_preview_and_save_keep_the_same_marked_edge(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "输出"
            data.mkdir()
            source = root / "带底色.png"
            image = Image.new("RGB", (160, 128), (62, 145, 194))
            image.paste((225, 110, 90), (28, 20, 118, 105))
            image.save(source)
            draft = image.convert("RGBA")
            alpha = Image.new("L", image.size)
            alpha.paste(255, (28, 20, 118, 105))
            draft.putalpha(alpha)
            icon, geometry = fit_square(draft, 512, 0.07, return_geometry=True)
            path = data / "成品.png"
            icon.save(path)
            record = {"id": "assist-test", "名称": "样图", "图标": path.name, "版式": "独立素材",
                      "源文件": source.name, "源文件路径": str(source),
                      "cutout": {"method": ASSISTED_MODE, "crop_box": [0, 0, 160, 128],
                                 "size": 512, "geometry": geometry}}
            offset_x = (app.EDIT_CANVAS_SIZE - image.width) // 2
            offset_y = (app.EDIT_CANVAS_SIZE - image.height) // 2
            request = {"id": record["id"], "size": 512,
                       "points": [{"x": offset_x + 27, "y": offset_y + 60, "fg": True},
                                  {"x": offset_x + 70, "y": offset_y + 70, "fg": False}]}
            with (patch.object(dataset, "DATA", data), patch.object(dataset, "HIST", data / "_history"),
                  patch.object(app, "log"), app.app.test_client() as client):
                dataset.save([record], [], backup_first=False)
                preview = client.post("/api/fix/preview", json=request)
                self.assertEqual(preview.status_code, 200, preview.get_json())
                saved = client.post("/api/fix/apply", json=request)
                self.assertEqual(saved.status_code, 200, saved.get_json())
                self.assertEqual(base64.b64decode(preview.get_json()["img"].split(",", 1)[1]), path.read_bytes())
                meta = dataset.load()["details"][0]["cutout"]
                self.assertIn("edge_refined_pixels", meta)
                with Image.open(path) as png:
                    recovered = recover_crop_alpha(png.getchannel("A"), meta)
                self.assertGreater(recovered.getpixel((27, 60)), 210)
                self.assertLess(recovered.getpixel((70, 70)), 20)

    def test_manual_graph_cut_is_independent_of_previous_random_calls(self):
        import cv2

        y, x = np.indices((72, 72))
        radius = np.hypot(x - 36, y - 36)
        prior = Image.fromarray((radius < 22).astype(np.uint8) * 255)
        inside = radius < 19
        clusters = (x // 7 + 2 * (y // 7)) % 10
        clusters[inside] = (x[inside] // 8 + 2 * (y[inside] // 9) + 1) % 10
        rng = np.random.default_rng(2)
        palette = rng.integers(35, 210, (10, 3))
        colors = palette[clusters] + rng.integers(-10, 11, (72, 72, 3))
        image = Image.fromarray(np.clip(colors, 0, 255).astype(np.uint8))
        points = [{"x": 36, "y": 36, "fg": True}, {"x": 30, "y": 30, "fg": True}]

        cv2.setRNGSeed(13)
        preview = app._run_grabcut(image, points, 3, prior)
        cv2.setRNGSeed(94)
        saved = app._run_grabcut(image, points, 3, prior)

        np.testing.assert_array_equal(preview, saved)
        self.assertEqual((preview[36, 36], preview[0, 0]), (1, 0))

    def test_folder_picker_hides_shell_console_and_returns_path(self):
        picked = "C:/素材/星布谷地 审核🌊"
        with app.app.test_client() as client, patch("subprocess.run", return_value=SimpleNamespace(stdout=picked + "\n")) as launch:
            response = client.post("/api/pickfolder")
        self.assertEqual(response.get_json(), {"path": picked})
        self.assertIn("$d.ShowDialog()", launch.call_args.args[0][-1])
        self.assertIn("[Console]::OutputEncoding", launch.call_args.args[0][-1])
        self.assertEqual(launch.call_args.kwargs["encoding"], "utf-8")
        self.assertEqual(launch.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_automated_model_launches_hide_console(self):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with patch("subprocess.Popen") as launch, patch("threading.Thread"):
            with app.CutoutWorker(cpu=True):
                self.assertEqual(launch.call_args.kwargs["creationflags"], flags)
                self.assertIn("utf8", launch.call_args.args[0])
                self.assertEqual(launch.call_args.kwargs["env"]["PYTHONIOENCODING"], "utf-8")
        with patch("subprocess.run", return_value=SimpleNamespace(stdout="2048\n4096\n")) as probe:
            self.assertEqual(free_vram_mb(), 4096)
            self.assertEqual(probe.call_args.kwargs["creationflags"], flags)


if __name__ == "__main__":
    unittest.main()
