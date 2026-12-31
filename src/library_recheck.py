"""Read a museum title directly from the original, without a proposed spelling.

The second image ranking is independent of names and colour bins. A transcript
can veto its winner, never select another item from the list.
"""
from __future__ import annotations

import hashlib
import io
import re
from collections import OrderedDict
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

import image_features
import library_match as lm
import title_evidence as te
import title_reread as fonts


# Search and cache clearing run under the same library lock. Only cache
# successful readings, never screenshot bytes, labels from the library or decisions.
_READINGS = OrderedDict()


def clear_cache():
    _READINGS.clear()


@dataclass(frozen=True)
class Reading:
    name: str
    visible: str
    latin: str = ""


def _cell(cell, scores):
    """Compare the entire ink field against each face, with no local warps."""
    positions = np.argpartition(-scores, 23)[:24]
    chars = [chr(0x4e00 + int(pos)) for pos in positions]
    shapes = np.stack([fonts._template(f, c) for f in fonts.FONTS for c in chars])
    confidence = (shapes * fonts._feature(cell)).mean((1, 2)).reshape(len(fonts.FONTS), -1)
    average = confidence.mean(0)
    first, second = np.argsort(-average)[:2]
    votes = np.count_nonzero((confidence.argmax(1) == first) & (confidence[:, first] > 0))
    return chars[first], average[first], average[first] - average[second], votes


def _decode(cells, supported, fragments):
    """A missing glyph must be absent from the actual OCR alphabet.

    Neither a substitution nor two consecutive dropped characters qualify.
    Require the original and contrast-normalized lines to agree exactly.
    """
    if not cells or any(score < .65 for _, score, _, _ in cells):
        return None
    name = "".join(c for c, *_ in cells)
    visible = "".join(c for c in name if c in supported)
    if not visible or len(name) - len(visible) > 1:
        return None
    if len(fragments) != 2 or any(text != visible for text in fragments):
        return None
    for c, score, lead, votes in cells:
        if c not in supported and (lead < .03 or score < .70 or votes < 2):
            return None
        if c in supported and lead < .008:
            return None
    return Reading(name, visible)


def _transcribe(im, glyph):
    import ocr_museum
    region = te.title_region(im)
    alphabet = te._alphabet()
    if region is None or alphabet is None:
        return None
    mask, ratio, (x, y, right, bottom) = region
    count = round(ratio / 1.05)
    if (mask.shape[0] < 40 or not 2 <= count <= 9 or abs(ratio / 1.05 - count) > .24
            or mask.shape[1] < 28 * count or te._pack_glyph(mask, ratio) != glyph):
        return None
    parts = fonts._split(mask, count)
    ranks = np.stack([te._vector(c) for c in parts]) @ alphabet.T
    cells = [_cell(c, rank) for c, rank in zip(parts, ranks)]
    recognizer = ocr_museum.get_ocr().text_recognizer
    supported = set(recognizer.postprocess_op.character_str)
    if len(supported) < 1000:
        return None
    colour = np.asarray(im.crop((x-6, y-7, right+6, bottom+7)).convert("RGB"))
    plain = np.uint8((1 - np.pad(mask, 6)) * 255)
    lines, _ = recognizer([np.ascontiguousarray(colour[:, :, ::-1]), cv2.cvtColor(plain, cv2.COLOR_GRAY2BGR)])
    return _decode(cells, supported, [line[0] for line in lines])


def original(originals, page, header, check_latin=False):
    """Do not accept an imported transcription, bounding box or substitute file."""
    try:
        path = originals.find(page)
        if path is None or te.path_key(path) != page.get("id"):
            return None
        blob = te.file_bytes(path)
        if hashlib.sha256(blob).hexdigest() != header["sha"] or header["sha"] != page.get("原图摘要"):
            return None
        key = (header["sha"], check_latin)
        if key in _READINGS:
            _READINGS.move_to_end(key)
            return _READINGS[key]
        with Image.open(io.BytesIO(blob)) as im:
            if im.width * im.height > 32 * 1024 * 1024 or getattr(im, "is_animated", False):
                return None
            text = _transcribe(im, header["glyph"])
            if text and check_latin:
                import ocr_museum
                details, _ = ocr_museum.parse_edu(im)
                latin = details.get("学名")
                if (details.get("学名初读") or not isinstance(latin, str)
                        or not re.fullmatch(r"[A-Z][a-z]+ [a-z]+", latin)):
                    return None
                text = Reading(text.name, text.visible, latin)
        if text:
            _READINGS[key] = text
            if len(_READINGS) > 256:
                _READINGS.popitem(last=False)
        return text
    except Exception:
        # Fonts, screenshot, decoder or OCR unavailable. Preserve the original refusal.
        return None


def _contrast(patch):
    colours = patch[:, :, :3]
    weights = patch[:, :, 3:]
    weights = weights / max(.001, float(weights.sum()))
    return float((weights * abs(colours - (weights * colours).sum((0, 1)))).sum() / 3)


def spatial(feature, index, *, alternate=False):
    """One global comparison over every active pose. No name-dependent subset.

    Compare the overlapping pixels before and after subtracting a constant
    colour shift. Retaining raw colour penalizes recolours of a shared outline.
    """
    hist, patch = image_features.unpack(feature)
    ranked = {}
    for row, other in zip(index.rows, index.patches):
        shared = np.minimum(patch[:, :, 3], other[:, :, 3])
        total = float(shared.sum())
        if not total:
            continue
        union = float(np.maximum(patch[:, :, 3], other[:, :, 3]).sum())
        weight = shared[:, :, None] / total
        diff = patch[:, :, :3] - other[:, :, :3]
        shift = (weight * diff).sum((0, 1))
        raw = float((weight * abs(diff)).sum() / 3)
        residual = float((weight * abs(diff - shift)).sum() / 3)
        shape = total / union
        score = 1 - shape + 3 * residual + .6 * raw
        key = row["item_id"]
        if key not in ranked or score < ranked[key][0]:
            ranked[key] = (score, row, shape, raw, residual, float(abs(shift).max()))
    ordered = sorted(ranked.values(), key=lambda choice: choice[0])
    if len(ordered) < 2:
        return None
    score, winner, shape, raw, residual, shift = ordered[0]
    runner = ordered[1][0]
    if (score >= .55 * runner or shape < .92 or raw > .10 or residual > .05
            or shift > .15 or score > .25 or winner["feature"]["issues"]):
        return None
    if alternate:
        # Brightness correction must not turn a recolour of a plain silhouette
        # into evidence of an identical surface pattern.
        target = image_features.unpack(winner["feature"])[1]
        contrast = min(_contrast(patch), _contrast(target))
        if contrast < .05 or residual > .70 * contrast:
            return None
    key = winner["item_id"]
    if (index.digest_owners.get(feature["digest"], set()) - {key}
            or index.digest_owners[winner["feature"]["digest"]] != {key}):
        return None
    candidates = []
    for _, row, overlap, error, _, _ in ordered[:3]:
        distance = float(np.square(hist - image_features.unpack(row["feature"])[0]).sum())
        candidates.append(dict(item_id=row["item_id"], sample_id=row["sample_id"],
                               name=row["name"], distance=distance, shape=overlap, texture=error))
    return winner, candidates, score / runner
