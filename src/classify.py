"""识别截图版式，并为无法套用固定模板的图片提供独立素材入口。"""
from __future__ import annotations

import numpy as np
from PIL import Image

# 相对坐标 (x1, y1, x2, y2)
PROBES = {
    "bottom": (0.30, 0.74, 0.75, 0.93),
    "left": (0.18, 0.24, 0.46, 0.62),
    "right": (0.78, 0.05, 0.98, 0.95),
    "top": (0.30, 0.02, 0.70, 0.20),
}
CREAM = np.array([237, 234, 212], np.int16)
ORDER = ("bottom", "left", "right", "top")

# 三类模板（由样本实测）
CENTROIDS = {
    "A": np.array([0.86, 0.00, 0.00, 0.00]),
    "B": np.array([0.01, 0.63, 0.01, 0.00]),
    "C": np.array([0.13, 0.08, 0.77, 0.22]),
}
LABELS = {"A": "首次获得弹窗", "B": "圆形图标详情", "C": "大图标图鉴",
          "D": "万象馆图鉴", "S": "独立素材"}


def cream_ratio(img: Image.Image, box) -> float:
    w, h = img.size
    x1, y1, x2, y2 = box
    a = np.asarray(img.crop((int(w * x1), int(h * y1), int(w * x2), int(h * y2))).convert("RGB")).astype(np.int16)
    if a.size == 0:
        return 0.0
    return float((np.abs(a - CREAM).max(axis=2) < 30).mean())


def features(img: Image.Image) -> np.ndarray:
    return np.array([cream_ratio(img, PROBES[k]) for k in ORDER], np.float32)


def _museum_buttons(patch):
    import cv2

    count, _, stats, centers = cv2.connectedComponentsWithStats((patch < 100).astype(np.uint8))
    hits = []
    for i in range(1, count):
        x, y, bw, bh, area = stats[i]
        if 12 <= bw <= 30 and 12 <= bh <= 30 and 0.38 <= area / (bw * bh) <= 0.91:
            region = patch[y:y + bh, x:x + bw]
            inner = region[bh // 4:3 * bh // 4, bw // 4:3 * bw // 4]
            if (inner > 165).mean() >= 0.12:
                hits.append(float(centers[i, 1]))
    return hits


def _museum_tabs(img):
    """Check the selected tab and a neighboring tab near the bottom left."""
    import cv2

    thumb = np.asarray(img.convert("RGB").resize((480, 270), Image.Resampling.BILINEAR))
    strip = thumb[183:227, 20:199].astype(np.int16)
    row_bg = np.median(thumb[183:227, 214:310], axis=1)[:, None, :]
    light = ((strip.min(axis=2) >= 155) & ((strip - row_bg).mean(axis=2) >= 24)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(light)
    for x, y, w, h, area in stats[1:]:
        if not (32 <= w <= 63 and 7 <= h <= 17 and area >= 0.48 * w * h):
            continue
        for start in (x - w - 5, x + w + 4):
            if 0 <= start and start + w <= strip.shape[1]:
                neighbor = strip[y:y + h, start:start + w]
                if (((row_bg[y:y + h] - neighbor).mean(axis=2) >= 13).mean() >= 0.33):
                    return True
    return False


def is_museum(img: Image.Image) -> bool:
    """Use paired page arrows or the close button and catalogue tabs."""

    w, h = img.size
    # Wide captures still carry the same paired navigation controls.
    if w < 480 or not 1.30 <= w / h <= 2.40:
        return False
    thumb = np.asarray(img.convert("L").resize((480, 270), Image.Resampling.BILINEAR))
    left = _museum_buttons(thumb[105:167, :48])
    right = _museum_buttons(thumb[105:167, -48:])
    paired = any(abs(a - b) < 4 for a in left for b in right)
    if w / h < 1.49 and not paired:
        return False
    if paired and w / h >= 1.49:
        return True
    return bool(_museum_buttons(thumb[:36, -48:])) and _museum_tabs(img)


def classify(img: Image.Image):
    """返回类别、置信度、探针特征和旧版式距离。"""
    f = features(img)
    d = {k: float(np.linalg.norm(f - v)) for k, v in CENTROIDS.items()}
    order = sorted(d, key=d.get)
    best, second = order[0], order[1]
    gap = d[second] - d[best]
    conf = max(0.0, min(1.0, gap / (d[second] + 1e-6)))
    if is_museum(img):
        return "D", 1.0, f.tolist(), d
    if d[best] > 0.33 or not 1.40 <= img.width / img.height <= 2.15:
        return "S", round(conf, 3), f.tolist(), d
    return best, round(conf, 3), f.tolist(), d


if __name__ == "__main__":
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "wiki截图"
    from collections import Counter
    cnt = Counter()
    low = []
    for p in sorted(folder.rglob("*.png")):
        img = Image.open(p).convert("RGB")
        k, c, f, d = classify(img)
        cnt[k] += 1
        if c < 0.25:
            low.append((p.name, k, c, [round(x, 2) for x in f]))
    print("分类统计:", dict(cnt))
    print("低置信度:", len(low))
    for x in low[:8]:
        print("  ", x)
