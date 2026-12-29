"""描述区 OCR：抽出 名称 / 副标题 / 描述 / 效果 / 获得途径。只识别不推测。"""
from __future__ import annotations

import json
import re
import threading
from queue import SimpleQueue
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]

_ocr = None
_ocr_cpu_threads = None
_detector_input = None
_arena = "off"
_fallback_reason = None
SECTION_WORDS = ("获得途径", "获取途径", "获得方式", "来源")
TAG_WORDS = ("食材", "材料", "调料", "道具", "家具")


def parse_category(img: Image.Image, box) -> dict:
    """图标下方那一列：大类 / 小类 / 持有数。生物类没有标签行，靠这里区分。"""
    try:
        crop = img.crop(box)
        lines = [ln["text"] for ln in _lines(crop) if ln["text"].strip()]
    except Exception:
        return {"大类": "", "小类": "", "持有": "", "raw": []}
    cat, sub, hold = "", "", ""
    SKIP = ("捐赠", "获得途径", "获取途径", "烹饪", "来源", "详情")
    for t in lines:
        if any(w in t for w in SKIP):
            continue
        m = re.search(r"持有\s*(\d+)", t)
        if m:
            hold = m.group(1)
            continue
        if "生物" in t or "材料" in t or "食物" in t or "道具" in t:
            cat = cat or t
        elif not cat:
            cat = t
        elif not sub:
            sub = t
    return {"大类": cat.strip(), "小类": sub.strip(), "持有": hold, "raw": lines}


def split_tags(line: str):
    """把「含鱼食材含水箱含蔬菜」这类合并行拆成 (前缀, [标签...])。"""
    prefix = next((w for w in TAG_WORDS if w in line), "")
    body = line.replace(prefix, "") if prefix else line
    body = re.sub(r"\d+$", "", body)
    parts = [p for p in re.split(r"(?=含)", body) if p.strip()]
    parts = [re.sub(r"\d+$", "", p).strip() for p in parts]
    if len(parts) <= 1 and not prefix:
        return "", []
    return prefix, [p for p in parts if len(p) >= 2]


class _DetectorInput:
    """Fuse the two pixel-local steps of the bundled RapidOCR detector."""

    def __init__(self):
        self.converted = 0
        self.fallback = False

    def _convert(self, image):
        import cv2

        # Keep the channel order. Never keep a reference to a screenshot or
        # reuse an output array that might still be consumed by the model.
        planes = np.empty((3, *image.shape[:2]), dtype=np.float32)
        for src, table, dst in zip(cv2.split(image), self.table, planes, strict=True):
            if cv2.LUT(src, table, dst=dst) is not dst:
                raise ValueError("unexpected lookup output")
        return planes

    def install(self, engine):
        if self.fallback:
            return
        try:
            detector = engine.text_detector
            resize, normalize, transpose, keep = detector.preprocess_op
            # Bind only the known, independent per-channel transforms.
            if (type(normalize).__module__ != "ch_ppocr_v3_det.utils"
                    or type(transpose).__module__ != type(normalize).__module__
                    or type(normalize).__name__ != "NormalizeImage"
                    or type(transpose).__name__ != "ToCHWImage"):
                self.fallback = True
                return
            self.normalize = normalize
            self.transpose = transpose
            # Derive all 768 floats from the original operators, including
            # their exact rounding. Validate on different channel permutations.
            values = np.arange(256, dtype=np.uint8)
            ramp = np.repeat(values[None, :, None], 3, axis=2)
            self.table = transpose(normalize({"image": ramp}))["image"].copy()
            probe = np.stack((values, values[::-1], values ^ 93), axis=1).reshape(8, 32, 3)
            original = transpose(normalize({"image": probe}))["image"]
            actual = self._convert(probe)
            if (original.dtype != actual.dtype or original.shape != actual.shape
                    or original.tobytes() != actual.tobytes()):
                self.fallback = True
                return
            detector.preprocess_op = [resize, self, keep]
        except Exception:
            # Unsupported dependency versions keep their original processing.
            self.fallback = True

    def __call__(self, data):
        image = data["image"]
        if (not self.fallback and isinstance(image, np.ndarray) and image.dtype == np.uint8
                and image.ndim == 3 and image.shape[2] == 3 and image.size):
            try:
                data["image"] = self._convert(image)
            except Exception:
                self.fallback = True
            else:
                self.converted += 1
                return data
        self.fallback = True
        return self.transpose(self.normalize(data))


def detector_input_stats():
    if _detector_input is None:
        return None
    return dict(converted=_detector_input.converted, fallback=_detector_input.fallback)


def limit_ocr_cpu(threads, *, reuse_memory=False, pixel_lookup=False):
    """Select CPU session limits before initializing OCR in a batch worker."""
    global _ocr_cpu_threads, _ocr, _arena, _fallback_reason, _detector_input
    _fallback_reason = None
    enabled = bool(reuse_memory and threads and threads > 2)
    if (threads != _ocr_cpu_threads or enabled != (_arena in ("ready", "active"))
            or pixel_lookup != (_detector_input is not None)):
        # A reused worker must not report a limit that differs from its existing sessions.
        _ocr = None
        _ocr_cpu_threads = threads
    if _ocr is None:
        _detector_input = _DetectorInput() if pixel_lookup else None
    elif _detector_input is not None:
        _detector_input.converted = 0
    _arena = ("active" if _ocr is not None else "ready") if enabled else "off"


def ocr_memory_mode():
    """Report only sessions actually initialized. A fully resumed batch may skip OCR."""
    return "off" if _arena == "ready" else _arena


def ocr_fallback_reason():
    return _fallback_reason if _arena == "fallback" else None


def _cpu_engine(threads, reuse):
    # RapidOCR 1.2.3 constructs its own options. Finish ALL initialization
    # synchronously in the batch process before starting either reader.
    from rapidocr_onnxruntime import RapidOCR, utils
    original = utils.InferenceSession

    def limited_session(model, sess_options, providers):
        sess_options.enable_cpu_mem_arena = reuse
        sess_options.intra_op_num_threads = threads
        sess_options.inter_op_num_threads = 1
        sess_options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        return original(model, sess_options=sess_options, providers=["CPUExecutionProvider"])

    try:
        utils.InferenceSession = limited_session
        return RapidOCR()
    finally:
        utils.InferenceSession = original


_reader = threading.local()


class OcrPair:
    """Two private CPU sessions, leased for one complete page at a time."""
    def __init__(self):
        self.engines = SimpleQueue()
        self.pixels = []

    def start(self):
        from hardware import available_ram_mib
        for _ in range(2):
            if (available_ram_mib() or 0) < 8192:
                raise MemoryError()
            engine = _cpu_engine(4, True)
            if _detector_input is not None:
                lookup = _DetectorInput()
                lookup.install(engine)
                self.pixels.append(lookup)
            self.engines.put(engine)

    def run(self, read, path, decoded):
        _reader.engine = self.engines.get()
        try:
            return read(path, decoded)
        finally:
            self.engines.put(_reader.engine)
            del _reader.engine

    def close(self):
        # The caller has joined the worker threads. Preserve only timing counts.
        self.engines = None
        if _detector_input is not None:
            for lookup in self.pixels:
                _detector_input.converted += lookup.converted
                _detector_input.fallback |= lookup.fallback
        self.pixels.clear()


def get_ocr():
    global _ocr, _arena, _fallback_reason
    if hasattr(_reader, "engine"):
        from hardware import available_ram_mib
        if (available_ram_mib() or 0) < 4096:
            # Re-read this exact decoded page outside the pool with normal fallback.
            raise MemoryError("OCR 缓冲内存不足")
        return _reader.engine
    if _arena in ("ready", "active"):
        from hardware import available_ram_mib
        remaining = available_ram_mib()
        if (remaining or 0) < 4096:
            _fallback_reason = "unknown" if remaining is None else "ram"
            # Drop the reusable buffers once, without oscillating on subsequent crops.
            _ocr = None
            _arena = "fallback"
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR

        if _ocr_cpu_threads is None:
            _ocr = RapidOCR()
        else:
            try:
                _ocr = _cpu_engine(_ocr_cpu_threads, _arena == "ready")
            except Exception:
                if _arena != "ready":
                    raise
                _fallback_reason = "init"
                _arena = "fallback"
            # Release partially built sessions before a low-memory retry.
            if _ocr is None:
                _ocr = _cpu_engine(_ocr_cpu_threads, False)
            elif _arena == "ready":
                _arena = "active"
        if _detector_input is not None:
            _detector_input.install(_ocr)
    return _ocr


def _lines(img: Image.Image):
    res, _ = get_ocr()(np.asarray(img.convert("RGB")))
    boxes = []
    for box, txt, score in (res or []):
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        t = txt.strip()
        if not t:
            continue
        boxes.append({"text": t, "top": float(min(ys)), "bottom": float(max(ys)),
                      "left": float(min(xs)), "right": float(max(xs)),
                      "height": float(max(ys) - min(ys)),
                      "score": float(score)})
    boxes.sort(key=lambda x: (x["top"], x["left"]))

    # 同一行的碎片合并：垂直重叠超过较矮者一半即视为同一行
    merged = []
    for b in boxes:
        hit = None
        for m in merged:
            ov = min(m["bottom"], b["bottom"]) - max(m["top"], b["top"])
            if ov > 0.5 * min(m["height"], b["height"]):
                hit = m
                break
        if hit:
            hit["text"] += b["text"]
            hit["top"] = min(hit["top"], b["top"])
            hit["bottom"] = max(hit["bottom"], b["bottom"])
            hit["height"] = max(hit["height"], b["height"])
            hit["left"] = min(hit["left"], b["left"])
            hit["right"] = max(hit.get("right", 0), b["right"])
        else:
            merged.append(dict(b))
    merged.sort(key=lambda x: (x["top"], x["left"]))
    return merged


def parse(img: Image.Image, box) -> dict:
    crop = img.convert("RGB").crop(tuple(int(v) for v in box))
    lines = _lines(crop)
    if not lines:
        return {"name": "", "subtitle": "", "desc": "", "effect": "",
                "sources": [], "raw": []}

    def junk_name(t: str) -> bool:
        t = t.strip()
        if not t or any(b in t for b in ("详情", "获得途径", "获取途径", "丢在地上", "展示")):
            return True
        if "生物·" in t or re.search(r"\d+(\.\d+)?\s*厘", t):
            return True
        if re.match(r"^[A-Za-z]{3,}", t):      # 水印，如 LoomixCo
            return True
        return False

    head = [ln for ln in lines if not junk_name(ln["text"])][:3]
    if not head:
        return {"name": "", "subtitle": "", "desc": "", "effect": "",
                "sources": [], "raw": [dict(ln, h=ln["height"]) for ln in lines]}
    name_line = max(head, key=lambda x: x["height"])
    name_line["field"] = "名称"
    name = re.sub(r"^[·•\-\s]+", "", name_line["text"]).strip()
    name = re.sub(r"[。，、·•\s]+$", "", name)      # 名称框偶尔会吃进下一个字的标点

    # 副标题：必须紧贴名称下方、短、且不以句末标点结尾
    # （游戏正文每行都以「·」开头，早期版本会把描述误判成副标题）
    subtitle = ""
    for ln in lines:
        t = ln["text"].strip()
        if ln["top"] <= name_line["bottom"] - name_line["height"] * 0.2:
            continue
        if any(w in t for w in ("途径", "详情")):
            continue
        if len(re.sub(r"^[·•.\-\s]+", "", t)) <= 12 and not re.search(r"[。！？…]$", t):
            subtitle = t
            ln["field"] = "副标题"
            break

    def junk_body(t: str) -> bool:
        return ("详情" in t or "·" in t
                or bool(re.search(r"\d+(\.\d+)?\s*厘", t)) or "丢在地上" in t
                or bool(re.match(r"^[A-Za-z]{3,}", t)))

    body = [ln for ln in lines
            if ln["top"] > name_line["bottom"] - name_line["height"] * 0.2
            and not junk_body(ln["text"])]

    sec_top = None
    for ln in lines:
        if any(w in ln["text"] for w in SECTION_WORDS):
            sec_top = ln["top"]
            break

    if sec_top is None:
        desc_lines = [ln["text"] for ln in body]
        src_lines = []
    else:
        desc_lines = [ln["text"] for ln in body if ln["top"] < sec_top]
        src_lines = [ln["text"] for ln in body if ln["top"] > sec_top]

    def is_stat(t: str) -> bool:
        return bool(re.match(r"^增加\s*\d+\s*力气", t)) or "风味" in t

    def is_tag(t: str) -> bool:
        return any(w in t for w in TAG_WORDS) and ("含" in t or "食材" in t)

    tag_prefix, tag_list = "", []
    for t in [x for x in desc_lines if is_tag(x)]:
        pfx, lst = split_tags(t)
        tag_prefix = tag_prefix or pfx
        tag_list += lst

    effect = [t for t in desc_lines if is_stat(t) and not is_tag(t)]
    desc = "".join(t for t in desc_lines if not is_stat(t) and not is_tag(t)).strip()
    sources = [re.sub(r"^[·•.\-\s]+", "", s).strip() for s in src_lines if s.strip()]
    for ln in body:
        if sec_top is not None and ln["top"] >= sec_top:
            if ln["top"] > sec_top:
                ln["field"] = "获得途径"
            continue
        t = ln["text"]
        field = "标签" if is_tag(t) else "效果" if is_stat(t) else "描述"
        ln.setdefault("field",field)

    # 兜底：描述为空但副标题很长/带句号 → 那其实是描述
    if not desc and len(re.sub(r"^[·•.\-\s]+", "", subtitle)) > 12:
        desc = re.sub(r"^[·•.\-\s]+", "", subtitle).strip()
        subtitle = ""

    # 标题漏字检测：中文字宽约等于字高，实际框宽远超"字数×字高"说明有字被吞
    w = name_line.get("right", 0) - name_line.get("left", 0)
    expect = max(1, len(name)) * name_line["height"] * 0.92
    missing = round(w / expect, 2) if expect > 0 else 1.0

    return {"name": name, "subtitle": subtitle, "desc": desc,
            "effect": " ".join(effect), "sources": sources,
            "tag_prefix": tag_prefix, "tags": tag_list,
            "name_ratio": missing,
            "name_suspect": bool(missing > 1.65),
            "raw": [{"text": ln["text"], "field":ln.get("field",""), "top": round(ln["top"]),
                     "h": round(ln["bottom"])-round(ln["top"]),
                     "left": round(ln["left"]), "right": round(ln.get("right", ln["left"]))}
                    for ln in lines]}


if __name__ == "__main__":
    tpls = {
        "v2": json.loads((ROOT / "templates/ui02.json").read_text(encoding="utf-8")),
        "v1": json.loads((ROOT / "templates/ui01.json").read_text(encoding="utf-8")),
    }
    cases = [(ROOT / "samples/v2" / f"{i:02d}.png", "v2") for i in range(1, 10)]
    cases.append((ROOT / "samples/v1/10.png", "v1"))
    for p, k in cases:
        if not p.exists():
            continue
        r = parse(Image.open(p), tpls[k]["desc_box"])
        print(f'{p.stem}: {r["name"]} | {r["desc"][:26]} | {r["sources"]}')
