"""Run the application cutout path against the extended archive fixtures."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from classify import classify
from cutout import MODES, Models, cutout_image
from matting import defringe, fit_square, to_rgba

FIXTURES = Path(__file__).with_name("fixtures") / "edge_samples.json"
DARK = (28, 31, 42)
WHITE = (255, 255, 255)


def composite(icon, color):
    return Image.alpha_composite(Image.new("RGBA", icon.size, (*color, 255)), icon).convert("RGB")


def percent(count, total):
    return round(float(100 * count / max(1, total)), 2)


def inspect_edge(icon):
    """Flag candidate pixels for visual review at the actual export resolution."""
    rgba = np.asarray(icon, dtype=np.uint8)
    rgb = rgba[..., :3].astype(np.float32)
    alpha = rgba[..., 3]
    mask = (alpha >= 128).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    band = cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, kernel) > 0
    opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    tiny = (mask != opened) | (mask != closed)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    components = sorted(map(int, stats[1:, cv2.CC_STAT_AREA]), reverse=True)

    bright = np.zeros(alpha.shape, dtype=bool)
    soft = (alpha >= 32) & (alpha < 230)
    opaque = alpha >= 230
    if opaque.any():
        unknown = (~opaque).astype(np.uint8)
        dist, labels = cv2.distanceTransformWithLabels(unknown, cv2.DIST_L2, 5,
                                                      labelType=cv2.DIST_LABEL_PIXEL)
        light = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        references = np.zeros(labels.max() + 1, np.float32)
        references[labels[opaque]] = light[opaque]
        bright = (soft & (dist <= 3) & (rgb.min(axis=2) >= 184) & (rgb.max(axis=2) - rgb.min(axis=2) <= 42) &
                  (light >= 211) & (light - references[labels] >= 24))

    return {"fg_px": int(mask.sum()), "soft_px": int(soft.sum()), "bright_candidates_px": int(bright.sum()),
            "bright_percent_of_soft": percent(bright.sum(), soft.sum()),
            "micro_contour_px": int(tiny.sum()), "micro_percent_of_band": percent((tiny & band).sum(), band.sum()),
            "islands_under_8px": sum(area < 8 for area in components[1:]),
            "components_at_least_8px": sum(area >= 8 for area in components)}, bright, tiny


def inspect_rgb_change(icon, raw_rgb):
    output, source = np.asarray(icon), np.asarray(raw_rgb)
    distance = cv2.distanceTransform((output[..., 3] >= 128).astype(np.uint8), cv2.DIST_L2, 5)
    delta = np.abs(output[..., :3].astype(np.int16) - source[..., :3]).max(axis=2)
    interior = distance >= 4
    return {"interior_rgb_delta30_px": int((interior & (delta >= 30)).sum()),
            "interior_rgb_max_delta": int(delta[interior].max()) if interior.any() else 0}


def get_font(size):
    from os import environ

    fonts = Path(environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for file in (fonts / "msyh.ttc", Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")):
        if file.is_file():
            return ImageFont.truetype(str(file), size)
    return ImageFont.load_default()


def sheet(rows, images, out):
    font = get_font(16)
    for start in range(0, len(rows), 6):
        page = rows[start:start + 6]
        canvas = Image.new("RGB", (1000, 34 + 230 * len(page)), DARK)
        d = ImageDraw.Draw(canvas)
        for x, label in zip((20, 350, 565, 780), ("原图及定位框", "深色底", "白底", "边缘疑点")):
            d.text((x, 8), label, font=font, fill="white")
        for row, y in zip(page, range(34, canvas.height, 230)):
            d.text((16, y + 1), f"{row['id']}  {row['name']} · {row['kind']}", font=font, fill="white")
            origin, icon, marked = images[row["id"]]
            for x, view in zip((12, 346, 561, 776), (origin, composite(icon, DARK), composite(icon, WHITE), marked)):
                view = view.copy()
                view.thumbnail((320 if x == 12 else 206, 198), Image.LANCZOS)
                canvas.paste(view, (x, y + 26))
        canvas.save(out / f"overview-{start // 6 + 1}.jpg", quality=92, subsampling=0)


def annotate(icon, bright, tiny):
    arr = np.asarray(composite(icon, DARK)).copy()
    arr[tiny] = (175, 75, 255)
    arr[bright] = (255, 106, 38)
    return Image.fromarray(arr)


def view_source(img, box):
    view = img.convert("RGB")
    view.thumbnail((640, 420), Image.LANCZOS)
    if box:
        coords = [round(v * (view.width / img.width if i % 2 == 0 else view.height / img.height))
                  for i, v in enumerate(box)]
        ImageDraw.Draw(view).rectangle(coords, outline=(255, 185, 57), width=3)
    return view


def make_white_control(reference):
    reference = reference.convert("RGBA")
    reference.thumbnail((360, 360), Image.LANCZOS)
    base = Image.new("RGBA", (440, 440), (255, 255, 255, 255))
    base.alpha_composite(reference, ((440 - reference.width) // 2, (440 - reference.height) // 2))
    return base.convert("RGB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "audit" / "edge-samples")
    parser.add_argument("--mode", choices=MODES, default="single_ben2")
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--only", nargs="+", help="Fixture IDs to run")
    args = parser.parse_args()
    fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
    chosen = [case for case in fixtures if not args.only or case["id"] in args.only]
    if not chosen or (args.only and set(args.only) != {case["id"] for case in chosen}):
        parser.error("unknown or empty fixture selection")
    for case in chosen:
        if not (args.archive_root / case["file"]).is_file():
            parser.error(f"fixture not found: {case['file']}")

    cv2.setNumThreads(1)
    args.output.mkdir(parents=True, exist_ok=True)
    pngs = args.output / "png"
    pngs.mkdir(exist_ok=True)
    engine = Models(cpu=True, threads=args.threads)
    rows, previews, failures = [], {}, []
    for case in chosen:
        with Image.open(args.archive_root / case["file"]) as source:
            img = make_white_control(source) if case.get("white_control") else source.copy()
        layout = classify(img)[0]
        result = {"id": case["id"], "name": case["name"], "kind": case["kind"],
                  "source_size": list(img.size), "layout": layout, "expected_layout": case["layout"]}
        captured = {}

        def predict(image, box, keys):
            captured.clear()
            captured.update(engine.predict(image, box, keys))
            return captured

        try:
            start = time.perf_counter()
            icon, mask, route = cutout_image(img, layout, predict, mode=args.mode, size=256)
            base, highlight, tiny = inspect_edge(icon)
            case_id = case["id"]
            icon.save(pngs / f"{case_id}.png")
            marked = annotate(icon, highlight, tiny)
            marked.save(pngs / f"{case_id}-marker.png")
            if captured:
                crop = next(iter(captured.values())).crop
                raw_rgb = fit_square(to_rgba(crop, mask), 256, 0.07)
                raw_rgb.save(pngs / f"{case_id}-raw-rgb.png")
                display_rgb = defringe(crop, mask) if layout in {"B", "D"} else crop
                icon512 = fit_square(to_rgba(display_rgb, mask), 512, 0.07)
                icon512.save(pngs / f"{case_id}-512.png")
                m512, _, _ = inspect_edge(icon512.resize((256, 256), Image.LANCZOS))
                raw_metrics, _, _ = inspect_edge(raw_rgb)
                result.update({"raw_rgb_bright_candidate_px": raw_metrics["bright_candidates_px"],
                               "from512_micro_percent": m512["micro_percent_of_band"]})
                result.update(inspect_rgb_change(icon, raw_rgb))
            previews[case_id] = view_source(img, route["crop_box"]), icon, marked
            result.update(base, **route, wall_ms=round((time.perf_counter() - start) * 1000))
            if layout != case["layout"]:
                failures.append(f"{case_id}: layout {layout}, expected {case['layout']}")
            print(case_id, layout, base, "hits", route["initial_edge_hits"], route["edge_hits"], flush=True)
        except Exception as err:
            result["error"] = str(err)
            failures.append(f"{case['id']}: {err}")
            print(f"FAIL {case['id']}: {err}", flush=True)
        rows.append(result)

    (args.output / "metrics.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    with (args.output / "metrics.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        keys = list(dict.fromkeys(key for row in rows for key in row))
        writer = csv.DictWriter(stream, keys)
        writer.writeheader()
        writer.writerows(rows)
    sheet([row for row in rows if row["id"] in previews], previews, args.output)
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
