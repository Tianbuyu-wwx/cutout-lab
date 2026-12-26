"""Verify edge-processing candidates against a saved run of run_edge_samples.py."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

from run_edge_samples import DARK, WHITE, composite, get_font, inspect_edge, inspect_rgb_change


def load_icon(folder, case, suffix=""):
    with Image.open(folder / "png" / f"{case}{suffix}.png") as image:
        return np.array(image.convert("RGBA"))


def limit_color_rewrite(current, source, distance_limit=4):
    assert np.array_equal(current[..., 3], source[..., 3])
    distance = cv2.distanceTransform((current[..., 3] >= 128).astype(np.uint8), cv2.DIST_L2, 5)
    result = current.copy()
    interior = distance >= distance_limit
    result[interior, :3] = source[interior, :3]
    return result


def guarded_white_removal(rgba):
    """Test an RGB-only candidate after verifying that the source background is white."""
    rgb = rgba[..., :3].astype(np.float32)
    alpha = rgba[..., 3].astype(np.float32) / 255
    anchors = alpha >= 0.91
    if not anchors.any():
        return rgba.copy()
    distance, labels = cv2.distanceTransformWithLabels((~anchors).astype(np.uint8), cv2.DIST_L2, 5,
                                                      labelType=cv2.DIST_LABEL_PIXEL)
    colors = np.zeros((labels.max() + 1, 3), dtype=np.float32)
    colors[labels[anchors]] = rgb[anchors]
    foreground = colors[labels]
    to_white = 255 - foreground
    shift = ((rgb - foreground) * to_white).sum(axis=2) / np.maximum((to_white ** 2).sum(axis=2), 1)
    off_direction = np.linalg.norm(rgb - foreground - shift[..., None] * to_white, axis=2)
    use = ((alpha >= 0.14) & (alpha < 0.89) & (distance <= 2.5) & (foreground.mean(axis=2) < 205)
           & (shift > 0.12) & (shift < 0.96) & (off_direction < 24))
    weight = np.minimum(np.maximum(shift, 0), 1 - alpha) * 0.85
    result = rgba.copy()
    result[use, :3] = np.clip(np.round(rgb[use] - weight[use, None] * to_white[use]), 0, 255).astype(np.uint8)
    return result


def known_white_measurement(reference):
    observed = reference.copy()
    observed[..., :3] = np.asarray(composite(Image.fromarray(reference), WHITE))
    corrected = guarded_white_removal(observed)
    assert np.array_equal(corrected[..., 3], reference[..., 3])
    soft = (reference[..., 3] >= 32) & (reference[..., 3] < 230)
    truth = np.asarray(composite(Image.fromarray(reference), DARK), dtype=np.int16)
    before = np.asarray(composite(Image.fromarray(observed), DARK), dtype=np.int16)
    after = np.asarray(composite(Image.fromarray(corrected), DARK), dtype=np.int16)
    pale = soft & (reference[..., :3].min(axis=2) >= 184) & (np.ptp(reference[..., :3], axis=2) <= 42)
    return {"soft_px": int(soft.sum()), "before_mae": round(float(np.abs(before - truth)[soft].mean()), 3),
            "after_mae": round(float(np.abs(after - truth)[soft].mean()), 3),
            "pale_soft_px": int(pale.sum()),
            "pale_before_mae": round(float(np.abs(before - truth)[pale].mean()), 3) if pale.any() else None,
            "pale_after_mae": round(float(np.abs(after - truth)[pale].mean()), 3) if pale.any() else None}


def median_shape_measurement(source):
    alpha = source[..., 3].copy()
    mask = (alpha >= 128).astype(np.uint8)
    neighbors = cv2.filter2D(mask, cv2.CV_8U, np.ones((3, 3), np.uint8))
    tips = (mask > 0) & (neighbors <= 4)
    result = source.copy()
    result[..., 3] = cv2.medianBlur(alpha, 3)
    change = (result[..., 3] >= 128) != mask
    removed = (result[..., 3] < 128) & tips
    return result, removed, {"changed_foreground_px": int(change.sum()), "tip_candidates": int(tips.sum()),
                             "lost_tip_candidates": int(removed.sum())}


def sheet(entries, output, headings):
    font = get_font(17)
    w, h = 208, 198
    image = Image.new("RGB", (w * len(headings), 31 + h * len(entries)), DARK)
    draw = ImageDraw.Draw(image)
    for i, label in enumerate(headings):
        draw.text((w * i + 8, 6), label, fill="white", font=font)
    for i, (name, images, area) in enumerate(entries):
        y = 31 + h * i
        for j, cell in enumerate(images):
            tile = cell.crop(area)
            if area != (0, 0, 256, 256):
                tile = tile.resize((194, 170), Image.NEAREST)
            else:
                tile.thumbnail((194, 170), Image.LANCZOS)
            image.paste(tile, (w * j + 7, y))
        draw.text((8, y + 173), name, fill="white", font=font)
    image.save(output)


def best_region(mark, side=58):
    counts = cv2.boxFilter(mark.astype(np.float32), -1, (side, side), normalize=False)
    y, x = np.unravel_index(np.argmax(counts), counts.shape)
    x, y = [max(0, min(256 - side, int(v) - side // 2)) for v in (x, y)]
    return x, y, x + side, y + side


def verify(saved, output):
    report = json.loads((saved / "metrics.json").read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    color_figures, shape_figures = [], []
    white_cases = {"S01", "C02", "M01", "B02", "H01", "R02"}
    for row in report:
        code = row["id"]
        current = load_icon(saved, code)
        raw = load_icon(saved, code, "-raw-rgb")
        base, _, _ = inspect_edge(Image.fromarray(current))
        rgb_delta = inspect_rgb_change(Image.fromarray(current), Image.fromarray(raw))
        for key in ("bright_candidates_px", "micro_percent_of_band", "interior_rgb_delta30_px"):
            assert (base | rgb_delta)[key] == row[key], (code, key)
        assert np.array_equal(current[..., 3], raw[..., 3]), code
        result = {"id": code, "name": row["name"], "layout": row["layout"],
                  "baseline": base | rgb_delta, "crop": row["crop_box"], "hits": row["edge_hits"],
                  "initial_hits": row["initial_edge_hits"]}

        color = limit_color_rewrite(current, raw)
        assert np.array_equal(color[..., 3], current[..., 3])
        color_stats, _, _ = inspect_edge(Image.fromarray(color))
        result["limited_rgb"] = color_stats | inspect_rgb_change(Image.fromarray(color), Image.fromarray(raw))
        if code in {"H01", "S01", "B01", "C02"}:
            mark = np.any(color[..., :3] != current[..., :3], axis=2)
            views = [composite(Image.fromarray(img), DARK) for img in (raw, current, color)]
            color_figures.append((row["name"], views, best_region(mark)))

        median, lost, changes = median_shape_measurement(current)
        median_stats, _, _ = inspect_edge(Image.fromarray(median))
        resized = Image.fromarray(load_icon(saved, code, "-512")).resize((256, 256), Image.LANCZOS)
        scaled_stats, _, _ = inspect_edge(resized)
        assert scaled_stats["micro_percent_of_band"] == row["from512_micro_percent"], code
        result["median"] = median_stats | changes
        result["512_to_256"] = scaled_stats["micro_percent_of_band"]
        if code in {"L02", "H03", "M03", "B01"} and np.any(lost):
            views = [composite(Image.fromarray(img), DARK) for img in (current, median)]
            marked = np.array(views[0]); marked[lost] = (255, 72, 103)
            shape_figures.append((row["name"], [*views, Image.fromarray(marked)], best_region(lost)))

        if code in white_cases:
            result["known_white"] = known_white_measurement(current)
        if code == "W01":
            corrected = guarded_white_removal(current)
            white_stats, _, _ = inspect_edge(Image.fromarray(corrected))
            result["white_real_model_output"] = {"bright_before": base["bright_candidates_px"],
                                                 "bright_after": white_stats["bright_candidates_px"],
                                                 "changed_rgb_px": int(np.any(corrected[..., :3] != current[..., :3], axis=2).sum()),
                                                 "changed_alpha_px": int((corrected[..., 3] != current[..., 3]).sum())}
        rows.append(result)

    (output / "verification.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    sheet(color_figures, output / "limited-rgb.png", ("原图颜色", "现有去色", "限制处理范围"))
    if shape_figures:
        sheet(shape_figures, output / "median-loss.png", ("现有边缘", "整图中值处理后", "红点为丢失候选"))
    print(f"Verified {len(rows)} saved outputs and wrote verification.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("saved", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    cv2.setNumThreads(1)
    verify(arguments.saved, arguments.output)
