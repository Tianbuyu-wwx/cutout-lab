"""Versioned, local descriptors for transparent cutout PNGs."""
from __future__ import annotations

import base64
import hashlib
import io
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


FEATURE_VERSION = 1
PATCH_SIZE = 16
MAX_PIXELS = 4096 * 4096


class QueryCache:
    """Bounded cache of icon descriptors, used under the review lock. No PNGs or decisions."""

    def __init__(self, limit=512):
        self.limit = limit
        self.clear()

    def clear(self):
        self._entries = OrderedDict()
        self.hits = self.misses = 0

    def extract(self, png):
        key = (FEATURE_VERSION, hashlib.sha256(png).digest())
        value = self._entries.get(key)
        if value is None:
            value = extract(png)
            self.misses += 1
            self._entries[key] = value
            if len(self._entries) > self.limit:
                self._entries.popitem(last=False)
        else:
            self.hits += 1
            self._entries.move_to_end(key)
        return {**value, "issues": list(value["issues"]), "hist": list(value["hist"])}


def _rgba(image: Image.Image) -> Image.Image:
    if image.width * image.height > MAX_PIXELS or not min(image.size):
        raise ValueError("请使用不超过 1,677 万像素的静态图标")
    if getattr(image, "is_animated", False):
        raise ValueError("请先选择单帧静态图标")
    return image.convert("RGBA")


def _inspect(alpha: np.ndarray) -> list[str]:
    if not alpha.max():
        return ["空蒙版"]
    if alpha.min() == 255:
        return ["没有透明背景"]
    flags = []
    if min(alpha.shape) < 32:
        flags.append("图像尺寸过小")
    mask = (alpha > 127).astype(np.uint8)
    fraction = mask.mean()
    if fraction < .015:
        flags.append("主体过小或过于透明")
    if fraction > .84:
        flags.append("疑似保留大面积背景")
    if mask[[0, -1]].any() or mask[:, [0, -1]].any():
        flags.append("主体触边，可能截断")
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count > 2 and np.partition(stats[1:, 4], -2)[-2] > max(10, mask.sum() * .008):
        flags.append("有多块前景")
    return flags


def extract(image: bytes | Path | str | Image.Image) -> dict:
    """Return JSON-safe descriptors. Fully transparent RGB does not count as evidence."""
    if isinstance(image, Image.Image):
        rgba = _rgba(image)
    else:
        src = io.BytesIO(image) if isinstance(image, (bytes, bytearray, memoryview)) else image
        with Image.open(src) as original:
            rgba = _rgba(original)
    width, height = rgba.size
    alpha = np.asarray(rgba.getchannel("A"))
    digest = hashlib.sha256(width.to_bytes(4, "big") + height.to_bytes(4, "big"))
    digest.update(rgba.tobytes())
    small = rgba.resize((48, 48), Image.Resampling.LANCZOS)
    scaled = np.asarray(small, dtype=np.float32) / 255
    hist = np.histogramdd(scaled[:, :, :3].reshape(-1, 3), bins=8, range=((0, 1),) * 3,
                          weights=scaled[:, :, 3].ravel())[0].ravel()
    # Squared distance between square roots of normalized histograms ranges from 0 to 2.
    if hist.sum():
        hist = np.sqrt(hist / hist.sum())
    patch = rgba.resize((PATCH_SIZE, PATCH_SIZE), Image.Resampling.LANCZOS)
    return {
        "version": FEATURE_VERSION,
        "digest": digest.hexdigest(),
        "width": width, "height": height,
        "empty": bool(alpha.max() == 0), "opaque": bool(alpha.min() == 255),
        "issues": _inspect(alpha),
        "hist": hist.round(9).tolist(),
        "patch": base64.b64encode(patch.tobytes()).decode("ascii"),
    }


def unpack(feature: dict) -> tuple[np.ndarray, np.ndarray]:
    """Validate cached data before use. An incompatible feature must be rebuilt from its PNG."""
    if feature.get("version") != FEATURE_VERSION:
        raise ValueError("素材特征需要重建")
    hist = np.asarray(feature.get("hist"), dtype=np.float64)
    if (hist.shape != (512,) or not np.isfinite(hist).all() or (hist < 0).any()
            or (not feature.get("empty") and not np.isclose(np.dot(hist, hist), 1))):
        raise ValueError("素材颜色特征无效")
    patch = base64.b64decode(feature.get("patch", ""), validate=True)
    patch = np.frombuffer(patch, dtype=np.uint8).reshape(PATCH_SIZE, PATCH_SIZE, 4)
    return hist, patch.astype(np.float32) / 255
