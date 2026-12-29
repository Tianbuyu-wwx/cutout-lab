"""Data-only local calibration. Never rewrite a distributed layout or change its coordinate system."""
import hashlib
import json
import warnings

import game_spaces
from dataset import atomic_path

FIELDS = {"v0": ("crop_box",), "v1": ("icon_box", "desc_box"),
          "v2": ("icon_box", "desc_box"), "v3": ("icon_box",)}


class Conflict(ValueError):
    pass


def _check(boxes, key, size):
    if not isinstance(boxes, dict) or not boxes.keys() <= set(FIELDS[key]):
        raise ValueError("当前版式不支持该区域")
    for box in boxes.values():
        if not isinstance(box, list) or len(box) != 4 or any(type(i) is not int for i in box):
            raise ValueError("请使用完整的整数坐标")
        x, y, right, bottom = box
        if not (0 <= x < right <= size[0] and 0 <= y < bottom <= size[1]):
            raise ValueError("框选超出图片或没有面积，请重新框选")


def _read(root, key):
    if not isinstance(key, str) or key not in FIELDS:
        raise ValueError("请选择已有版式")
    raw = (game_spaces.template_root(root) / "templates" / f"ui0{key[1]}.json").read_bytes()
    base = json.loads(raw)
    path = game_spaces.data_root(root) / "out" / "calib" / (key + ".json")
    data = {"version": 1, "layout": key, "source": hashlib.sha256(raw).hexdigest(),
            "boxes": {}, "previous": None}
    try:
        with path.open("rb") as handle:
            record = handle.read(8193)
    except FileNotFoundError:
        record = b""
    else:
        if len(record) > 8192:
            raise ValueError("校准记录过大")
        saved = json.loads(record)
        if (not isinstance(saved, dict) or saved.keys() != data.keys()
                or type(saved["version"]) is not int or saved["version"] != 1
                or saved["layout"] != key or saved["source"] != data["source"]):
            raise ValueError("校准记录不适用于当前模板")
        _check(saved["boxes"], key, base["ref_size"])
        if saved["previous"] is not None:
            _check(saved["previous"], key, base["ref_size"])
        data = saved
    revision = hashlib.sha256(raw + key.encode() + record).hexdigest()
    return path, base, data, revision


def load(root, key):
    try:
        _, base, data, _ = _read(root, key)
        return base | data["boxes"]
    except (OSError, ValueError, RecursionError):
        if key not in FIELDS:
            raise
        warnings.warn(f"{key} 校准记录不可用，已使用基础模板", RuntimeWarning, stacklevel=2)
        return json.loads((game_spaces.template_root(root) / "templates" / f"ui0{key[1]}.json").read_bytes())


def preview(root, key):
    _, base, data, revision = _read(root, key)
    boxes = {name: base[name] for name in FIELDS[key]}
    return {"revision": revision, "ref_size": base["ref_size"], "defaults": boxes,
            "boxes": boxes | data["boxes"],
            "previous": None if data["previous"] is None else boxes | data["previous"]}


def save(root, payload):
    if set(payload) != {"tpl", "revision", "boxes"}:
        raise ValueError("请重新打开校准页，确认后再保存")
    key = payload["tpl"]
    path, base, data, revision = _read(root, key)
    if revision != payload["revision"]:
        raise Conflict("校准已变更，请重新打开并核对")
    requested = payload["boxes"]
    _check(requested, key, base["ref_size"])
    if set(requested) != set(FIELDS[key]):
        raise ValueError("区域不完整，请重新预览")
    changed = {k: v for k, v in requested.items() if v != base[k]}
    if changed != data["boxes"]:
        data.update(previous=data["boxes"], boxes=changed)
        path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_path(path) as temp:
            temp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf8")
    return base | changed
