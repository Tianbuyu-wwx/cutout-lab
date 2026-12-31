"""全流程（v2）：分类 → 分别处理 → 按时间+名称匹配。

    python pipeline.py <截图目录>

产物：
    out/wiki_data/<源文件名>.json / <名称>.png
    out/wiki_data/_raw.json          供 finalize 生成汇总与核对报告
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import islice
from pathlib import Path
from hashlib import sha256
from uuid import uuid4
from collections import OrderedDict

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

import grid_tiles
import studio
from classify import LABELS, classify  # noqa: E402
import dataset as dataset_mod  # noqa: E402
from cutout import (ASSISTED_MODE, DEFAULT_OUTPUT_SIZE, MODES, OUTPUT_SIZES, TEMPLATES, Models,
                    OCR_BUFFER_MIN_MIB, allow_ocr_buffers, ocr_thread_budget, cutout_image, cutout_images, scale_box)
from ocr_desc import (OcrPair, get_ocr, limit_ocr_cpu, ocr_memory_mode, ocr_fallback_reason,
                      detector_input_stats, parse as parse_desc, parse_category)
import ocr_museum
import info_row
import edu_review
from field_evidence import annotate, possible_gap
import title_reread

TPL = TEMPLATES
MUSEUM = LABELS["D"]
OUT = dataset_mod.DATA
IMG_EXT = dataset_mod.IMG_EXT


def parse_time(name: str):
    m = re.search(r"(\d{4})_(\d{1,2})_(\d{1,2})[\s_]+(\d{1,2})_(\d{2})_(\d{2})", name)
    if not m:
        m = re.search(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})", name)
    if not m:
        m = re.search(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})[\s_]+(\d{2})(\d{2})(\d{2})(?!\d)", name)
    if not m:
        return None
    try:
        return datetime(*map(int, m.groups()))
    except ValueError:
        return None


def parse_capture(img: Image.Image) -> dict:
    w, h = img.size
    tpl0 = TPL["A"]
    rs = tpl0.get("ref_size", [1920, 1080])
    cb = tpl0.get("crop_box") or [192, 778, 1766, 1037]
    cb = (int(cb[0] * w / rs[0]), int(cb[1] * h / rs[1]),
          int(cb[2] * w / rs[0]), int(cb[3] * h / rs[1]))
    crop = img.crop(cb)
    res, _ = get_ocr()(np.asarray(crop.convert("RGB")))
    rows = []
    for box, txt, score in (res or []):
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        t = txt.strip()
        if not t or "测试版本" in t or "最终品质" in t:
            continue
        t = re.sub(r"^[A-Za-z][A-Za-z0-9\.\-_]{2,}\s*", "", t)   # 去掉 LoomixCo 水印前缀
        if not t:
            continue
        rows.append({"text": t, "left": float(min(xs)), "right": float(max(xs)),
                     "top": float(min(ys)), "bottom": float(max(ys)),
                     "h": float(max(ys) - min(ys)), "score": float(score)})
    rows.sort(key=lambda r: r["top"])
    caption = "".join(r["text"] for r in rows)
    scores = [r["score"] for r in rows]
    m = re.search(r"所以叫(.+?)[。，,.！!]", caption)
    return {"caption": caption, "name": (m.group(1).strip() if m else ""),
            "ocr_conf": round(float(np.mean(scores)) if scores else 0.0, 3),
            "crop_box": list(cb),
            "lines": [{"text": r["text"], "left": round(r["left"]), "right": round(r["right"]),
                       "top": round(r["top"]), "h": round(r["h"]), "score": round(r["score"], 3)}
                      for r in rows]}


def resolve_layout(img, layout="auto"):
    if grid_tiles.is_tile(img) or studio.is_subject(img):
        return "S", 1.0, []
    key, conf, features, _ = classify(img)
    return ("D", 1.0, features) if layout == "museum" else (key, conf, features)


def read_detail(img, key):
    tpl = TPL[key]
    box = scale_box(img, tpl["desc_box"], tpl["ref_size"])
    desc = parse_desc(img, box)
    x0, _, x1, y1 = tpl["icon_box"]
    cat = parse_category(img, scale_box(img, (x0 - 10, y1 + 20, x1 + 10, y1 + 300), tpl["ref_size"]))
    return desc, cat, box


def recognize(img, key):
    if key == "A":
        r = parse_capture(img)
        return {"type": "capture", "名称": r["name"], "描述": "", "获得途径": [], "原文": r["caption"]}
    if key == "D":
        return {"type": "museum", **ocr_museum.parse(img)}
    if key == "S":
        return {"type": "standalone", "名称": "", "描述": "", "获得途径": []}
    r, _, _ = read_detail(img, key)
    return {"type": "detail", "名称": r.get("name", ""), "副标题": r.get("subtitle", ""),
            "描述": r.get("desc", ""), "效果": r.get("effect", ""), "获得途径": r.get("sources", [])}


def _join_overlap(a: str, b: str, min_k: int = 8) -> str:
    """拼接两段文字，去掉接缝处重复的部分。"""
    a, b = (a or "").strip(), (b or "").strip()
    if not a:
        return b
    if not b:
        return a
    for k in range(min(len(a), len(b), 40), min_k - 1, -1):
        if a[-k:] == b[:k]:
            return a + b[k:]
    return a + b


def merge_museum_pages(details: list) -> int:
    """同一个生物可能截了好几张（科普长文跨页、基础信息+科普各一张），合成一条。"""
    from journal import join_pages
    return join_pages(details, _join_overlap)


def load_image(path, layout):
    started = time.perf_counter()
    key = "S"
    try:
        # Hash exactly what is decoded, even if the screenshot is replaced during inference.
        blob = path.read_bytes()
        with Image.open(io.BytesIO(blob)) as original:
            image = original.copy()
        digest = sha256(blob).hexdigest()
        key, conf, features = resolve_layout(image, layout)
        return key, started, (image, conf, features, digest), None
    except Exception as exc:
        return key, started, None, str(exc)


def recognize_image(path, item):
    key, started, prepared, error = item
    if error is not None:
        return item
    image, conf, features, digest = prepared
    try:
        if key == "A":
            fields = parse_capture(image)
        elif key == "D":
            fields = ocr_museum.parse(image)
        elif key == "S":
            item=studio.subject(path,digest) if studio.is_subject(image) else {
                "name":path.stem,"grid":grid_tiles.is_tile(image)}
            fields = (item, {}, None)
        else:
            fields = read_detail(image, key)
        return key, started, (image, conf, features, fields, digest), None
    except Exception as exc:
        return key, started, None, str(exc)


def prepare_image(path, layout):
    return recognize_image(path, load_image(path, layout))


def prepared_images(files, layout, prefetch, can_prefetch, prepare=prepare_image, *, inline=None):
    # Only the caller thread may run inference. Never nest GPU work in the reader.
    inline = inline or prepare
    if not prefetch:
        for path in files:
            yield path, inline(path, layout)
        return
    remaining = iter(files)
    with ThreadPoolExecutor(max_workers=1) as reader:
        path = next(remaining, None)
        pending = None
        while path is not None:
            item = pending.result() if pending else inline(path, layout)
            next_path = next(remaining, None)
            pending = (reader.submit(prepare, next_path, layout)
                       if next_path is not None and can_prefetch() else None)
            yield path, item
            path = next_path


def read_with_icon(path, decoded, read, infer):
    """Both readers operate on a fully decoded, read-only image. Commit only after both finish."""
    key, _, prepared, _ = decoded
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(read, path, decoded)
        try:
            icon = infer(prepared[0], key)
        except Exception as exc:
            # The regular per-page error handler keeps any usable OCR and reports the failure.
            icon = exc
        return pending.result(), icon


def can_pair_ocr(args, plan, threads, count, ram):
    """Keep small jobs, low memory, CPU inference and alternative modes unchanged."""
    return bool(args.dual_ocr and args.fast_ocr and threads == 8 and count >= 32
                and (ram or 0) >= 11 * 1024 and args.mode == "auto" and args.model == "single_ben2"
                and not (args.cpu or args.no_prefetch or args.reuse_subject or args.defer_pages)
                and plan and plan.prefetch and plan.gpu_models == ("ben2",) and not plan.rotate_gpu)


def paired_images(files, layout, decode, read, stop_reason, times, pair):
    """Only the caller commits or runs GPU work. Limit lookahead to two pages.

    A rejected page retains its decoded image and its original digest. Drain
    both readers before retrying it or handing off any unscheduled inputs.
    """
    from collections import deque
    waiting = deque()
    drain = []
    submitted = 0

    def prepare(path):
        item = decode(path, layout)
        key, _, data, error = item
        if error is not None:
            return item, None, "input"
        if key != "D" or data[0].width * data[0].height > 3840 * 2160:
            return item, None, "layout"
        result = pair.run(read, path, item)
        return (item, None, "read") if result[3] is not None else (item, result, None)

    def fill(pool):
        nonlocal submitted
        while not times.dual_stop and submitted < len(files) and len(waiting) < 2:
            times.dual_stop = stop_reason()
            if times.dual_stop:
                break
            path = files[submitted]
            waiting.append((path, pool.submit(prepare, path)))
            if submitted:
                times.prefetched += 1
            submitted += 1

    try:
        try:
            pair.start()
        except MemoryError:
            times.dual_stop = "ram"
        except Exception:
            times.dual_stop = "init"
        if not times.dual_stop:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fill(pool)
                while waiting:
                    path, pending = waiting.popleft()
                    item, result, reason = pending.result()
                    # The consumer pulls exactly one result per input. Release the
                    # sessions and merge counters before returning the final page.
                    if reason or drain or not waiting:
                        times.dual_stop = times.dual_stop or reason
                        drain.append((path, item, result))
                        continue
                    times.dual_pages += 1
                    fill(pool)
                    yield path, result, None
    finally:
        pair.close()
    for path, item, result in drain:
        if result is not None:
            times.dual_pages += 1
        else:
            result = read(path, item)
        yield path, result, None


def _merged_spans(spans):
    # Simultaneous OCR calls can complete out of order. Count their union once.
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def overlap_ms(left, right):
    """Intersect two series of possibly overlapping spans on the same clock."""
    left, right = _merged_spans(left), _merged_spans(right)
    i = j = 0
    overlap = 0
    while i < len(left) and j < len(right):
        a, b = left[i]
        c, d = right[j]
        overlap += max(0, min(b, d) - max(a, c))
        if b <= d:
            i += 1
        else:
            j += 1
    return round(1000 * overlap)


def staged_cutouts(images, engine, mode, size, read=recognize_image, infer=cutout_images):
    while group := list(islice(images, engine.rotation_batch_size(MODES[mode]))):
        if len(group) == 1:
            path, prepared = group[0]
            yield path, read(path, prepared), None
            continue
        jobs = {i: (prepared[2][0], prepared[0]) for i, (_, prepared) in enumerate(group)
                if prepared[2] is not None and prepared[0] != "A"}
        if jobs:
            print(f"  · 正在对本组 {len(jobs)} 张轮换推理…", flush=True)
        finished = dict(zip(jobs, infer(list(jobs.values()), engine, mode=mode, size=size))) if jobs else {}
        for i, (path, prepared) in enumerate(group):
            yield path, read(path, prepared), finished.pop(i, None)


def subject_key(img, fields):
    """Never reuse an identity decision. Only the exact model input may share a mask."""
    from cutout import model_box
    identity = tuple(fields.get(k) or "" for k in ("类别","编号","名称","游戏","版本","变体"))
    if not all(identity[:3]) or fields.get("备注") or str(identity[2]).startswith("未命名"):
        return None
    box = tuple(model_box(img, "D"))
    pixels = img.crop(box).convert("RGBA")
    return identity, img.size, box, sha256(pixels.tobytes()).digest()


def page_identity(fields):
    key = tuple(fields.get(k) or "" for k in ("类别","编号","名称","尺寸","游戏","版本","变体"))
    if (not all(key[:4]) or str(key[2]).startswith("未命名") or fields.get("备注") or fields.get("疑点")
            or fields.get("名称来源","OCR")!="OCR" or fields.get("处理错误")):
        return None
    return key


def remember_primary(primaries, row):
    key = page_identity(row)
    metrics = row.get("cutout",{})
    if (key and row.get("标签页")=="基础信息" and row.get("简介") and not row.get("简介补读")
            and row.get("图标")
            and metrics.get("contrast_coverage",1)>=.90 and max(metrics.get("edge_hits") or [0])<3):
        primaries.setdefault(key,row["id"])


class BatchTimes:
    def __init__(self):
        self.start = time.perf_counter()
        self.spans = {}
        self.first = None
        self.prefetched = 0
        self.same_page = 0
        self.dual_pages = 0
        self.dual_stop = None
        self.min_ram = None

    def sample_ram(self, ram):
        if ram is not None:
            self.min_ram = ram if self.min_ram is None else min(self.min_ram, ram)

    def scheduling(self):
        return dict(prefetched=self.prefetched, same_page=self.same_page, min_ram_mib=self.min_ram,
                    overlap_ms=overlap_ms(self.spans.get("ocr", ()), self.spans.get("cutout", ())))

    def run(self, phase, fn, *args, **kwargs):
        start = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            self.spans.setdefault(phase, []).append((start,time.perf_counter()))

    def ms(self):
        return round(1000*(time.perf_counter()-self.start))

    def summary(self):
        result = {}
        for phase, spans in self.spans.items():
            ms = [1000*(b-a) for a,b in spans]
            p95 = sorted(ms)[(95*len(ms)-1)//100]
            result[phase] = dict(n=len(ms), sum_ms=round(sum(ms)), p95_ms=round(p95,2),
                                 span_ms=round(1000*(max(b for a,b in spans)-min(a for a,b in spans))))
        return result


def cutout_threads(requested, model, plan, processors, available_mib):
    """Choose once before loading the model. A GPU fallback keeps its original budget."""
    if model == ASSISTED_MODE or (available_mib or 0) < 4096:
        return 2
    if (requested and model == "single_ben2" and plan is not None and not plan.gpu_models
            and not plan.rotate_gpu and (processors or 0) >= 16 and available_mib >= 8192):
        return 8
    return 4


def prefetch_status(plan, disabled, memory):
    if disabled:
        return "disabled"
    if not plan or not plan.gpu_models:
        return "cpu"
    if memory is None:
        return "unknown"
    if memory < 4096:
        return "ram"
    return "ready" if plan.prefetch else plan.prefetch_block or "unknown"


def can_share_page(args, plan, engine, decoded, ram):
    """Keep the one-page optimization independent of the next-page RAM budget."""
    key, _, data, error = decoded
    return bool(args.fast_ocr and not args.cpu and args.mode == "auto" and args.model == "single_ben2"
                and not (args.no_prefetch or args.defer_pages or args.reuse_subject)
                and key == "D" and not error and data and data[0].width * data[0].height <= 3840 * 2160
                and (ram or 0) >= OCR_BUFFER_MIN_MIB and (os.cpu_count() or 0) >= 8
                and ocr_memory_mode() == "active" and engine.warm_ben2_gpu(plan))


def main():
    global OUT
    times = BatchTimes()
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--input-list", type=Path, help="UTF-8 JSON 图片绝对路径清单")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--mode", default="auto", choices=["auto", "manual"],
                    help="manual=只分类和 OCR，抠图交给用户现场点选")
    ap.add_argument("--layout", default="auto", choices=["auto", "museum"],
                    help="museum=输入全是万象馆图鉴，不做版式判断")
    ap.add_argument("--model", choices=MODES, default="single_ben2")
    ap.add_argument("--size", type=int, choices=OUTPUT_SIZES, default=DEFAULT_OUTPUT_SIZE)
    ap.add_argument("--cpu", action="store_true", help="使用 CPU 推理")
    ap.add_argument("--resident-gpu", action=argparse.BooleanOptionalAction, default=True,
                    help="根据显存与内存为融合分配 GPU 和 CPU")
    ap.add_argument("--output", type=Path, default=OUT)
    ap.add_argument("--resume", action="store_true", help="恢复同一未完成批次")
    ap.add_argument("--reuse-subject", action="store_true", help="万象馆相同主体复用，默认逐页")
    ap.add_argument("--defer-pages", action="store_true", help="BEN2 已有完整基础页时，科普副页仅在检索需要时补算")
    ap.add_argument("--no-ocr-lookup", action="store_true", help="使用原始文字检测像素换算，供兼容性排查")
    ap.add_argument("--no-prefetch", action="store_true", help="停用下一页预读取")
    ap.add_argument("--fast-cpu", action="store_true", help="试用：自动 BEN2 在纯 CPU、至少 16 逻辑处理器和可用 8 GiB 内存时使用 8 线程")
    ap.add_argument("--dual-ocr", action="store_true", help="试用双路文字识别，需同时开启 --fast-ocr，最多 8 线程")
    ap.add_argument("--fast-ocr", action="store_true", help="自动模式最多用 8 个 OCR 线程，超过 2 线程且可用内存至少 6 GiB 时复用推理缓冲区")
    args = ap.parse_args()

    if bool(args.folder) == bool(args.input_list):
        ap.error("请选择一个截图目录或一份图片清单")
    if args.input_list:
        try:
            paths = json.loads(args.input_list.read_text(encoding="utf-8"))
            if not isinstance(paths, list) or not all(isinstance(p, str) and Path(p).is_absolute() for p in paths):
                raise ValueError("清单必须包含图片绝对路径")
            files = dataset_mod.unique_paths(Path(path) for path in paths)
            if any(p.suffix.lower() not in IMG_EXT for p in files):
                raise ValueError("清单中有不支持的图片格式")
        except (OSError, ValueError) as exc:
            ap.error(f"无法读取图片清单：{exc}")
        source = "待处理列表"
    else:
        folder = Path(args.folder)
        if not folder.is_dir():
            ap.error("截图目录不存在")
        files = dataset_mod.unique_paths(dataset_mod.folder_images(folder))
        source = str(folder)
    if args.limit:
        files = files[:args.limit]
    if not files:
        ap.error("没有可处理的图片")
    OUT = args.output.resolve()
    dataset_mod.DATA = OUT
    dataset_mod.HIST = OUT / "_history"
    OUT.mkdir(parents=True, exist_ok=True)
    details, captures = [], []
    # Keep icons from the last committed batch intact if this run is stopped.
    from journal import Journal
    # 同一批次的图片顺序可以改变。模型、模板或识别逻辑变更后应重新计算。
    signature = sha256(json.dumps(sorted(str(f.resolve()) for f in files)).encode())
    signature.update(json.dumps(TPL, sort_keys=True).encode())
    for dep in [Path(__file__), SRC / "calibration.py", SRC / "classify.py", SRC / "ocr_museum.py", SRC / "ocr_desc.py",
                SRC / "cutout.py", SRC / "matting.py", SRC / "field_evidence.py", SRC / "info_row.py", SRC / "journal.py", SRC / "capture_watch.py",
                SRC / "title_evidence.py", SRC / "title_reread.py", SRC / "edu_review.py", SRC / "originals.py",
                *sorted((ROOT / "templates").glob("*.json"))]:
        signature.update(dep.read_bytes())
    from cutout import MODELS
    relevant_models = set(MODES[args.model])
    if args.model=="single_u2":
        relevant_models.add("ben2")
    for key in sorted(relevant_models):
        model_path = ROOT/"models"/MODELS[key][0]
        if model_path.exists():
            stat = model_path.stat()
            signature.update(str((stat.st_size,stat.st_mtime_ns)).encode())
    signature.update(str(dataset_mod.load()["meta"].get("import_id","")).encode())
    batch = signature.hexdigest()
    from hardware import available_ram_mib
    available = available_ram_mib()
    times.sample_ram(available)
    ocr_threads = ocr_thread_budget(args.fast_ocr, args.mode, args.model, os.cpu_count(), available)
    progress = Journal(OUT, [batch, args.mode, args.model, args.size, args.layout, args.reuse_subject,
                              args.cpu, args.defer_pages, ocr_threads, 3] + (["fast_cpu"] if args.fast_cpu else [])
                       + (["no_ocr_lookup"] if args.no_ocr_lookup else [])
                       + (["dual_ocr"] if args.dual_ocr else []))
    pending, ready, keys_by_path = [], {}, {}
    for f in files:
        try:
            keys_by_path[f] = progress.key(f)
        except OSError:
            pass
        entry = progress.get(f) if args.resume and f in keys_by_path else None
        if entry and not entry["row"].get("副页待算"):
            ready[f] = entry
        else:
            pending.append(f)
    if ready:
        print(f"断点恢复 {len(ready)} 张，剩余 {len(pending)} 张", flush=True)
    if progress.rejected:
        print(f"校验未通过，重新处理 {progress.rejected} 张", flush=True)
    limit_ocr_cpu(ocr_threads, reuse_memory=allow_ocr_buffers(ocr_threads, available),
                  pixel_lookup=not args.no_ocr_lookup)
    print(f"OCR 线程上限 {ocr_threads}" + ("（当前条件保持低负载）" if args.fast_ocr and ocr_threads <= 2 else ""), flush=True)
    cv2.setNumThreads(1 if args.model == ASSISTED_MODE else 2)
    used_icons = {(record.get("图标") or "").casefold() for record in dataset_mod.load()["details"]}
    used_icons.update(p.name.casefold() for p in OUT.glob("*.png"))
    assisted = args.mode == "auto" and args.model == ASSISTED_MODE
    memory = available_ram_mib()
    limited = (memory or 0) < 4096
    engine = Models(cpu=args.cpu or assisted, resident_gpu=args.resident_gpu, threads=2 if assisted or limited else 4)
    backup_name = dataset_mod.backup()
    plan = engine.plan(MODES[args.model]) if args.mode == "auto" else None
    # Planning never creates an inference session. Keep its GPU decision intact.
    threads = cutout_threads(args.fast_cpu, args.model, plan, os.cpu_count(), memory)
    engine.threads = threads
    if args.fast_cpu:
        print("CPU 抠图加速已启用（8 线程）" if threads == 8 else "未启用 CPU 抠图加速，沿用原设备和负载设置", flush=True)
    prefetch = plan.prefetch if plan and not args.no_prefetch and not limited else 0
    prefetch_skips = 0
    warned_gpu = False
    reuse = bool(args.reuse_subject and plan and not limited and not plan.rotate_gpu and not assisted)
    subjects = OrderedDict()
    defer = args.defer_pages and args.mode=="auto" and args.model=="single_ben2"
    primaries = {}
    counts = dict(resumed=len(ready), subjects=0, reused=0, deferred=0, retries=0, pages=len(files))

    def make_icon(img, key, name, path, prepared_icon, fields=None):
        nonlocal warned_gpu
        if args.mode == "manual":
            return None, {}
        if isinstance(prepared_icon, Exception):
            raise prepared_icon
        if reuse and (available_ram_mib() or 0)<4096:
            subjects.clear()
        cache_key = subject_key(img, fields) if reuse and fields and engine.can_prefetch() else None
        cached = subjects.get(cache_key)
        if cached:
            counts["reused"] += 1
            saved, meta = cached
            prepared_icon = saved, None, dict(meta, model_ms={}, providers={}, reused=True)
        else:
            counts["subjects"] += 1
        if prepared_icon is None:
            prepared_icon = times.run("cutout",cutout_image,img, key, engine.predict, mode=args.model, size=args.size)
        icon, _, metrics = prepared_icon
        # 高对比主体大面积缺失才重算，显卡探测失败和低内存时保留疑点。
        if (args.model == "single_u2" and key == "D" and metrics.get("contrast_coverage",1) < .78
                and (available_ram_mib() or 0) >= 4096):
            try:
                counts["retries"] += 1
                candidate, _, retry = times.run("retry",cutout_image,img, key, engine.predict, mode="single_ben2", size=args.size)
                if retry.get("contrast_coverage",0) > max(.90,metrics["contrast_coverage"]+.20):
                    retry["retry_from"] = {"method":args.model, "coverage":metrics["contrast_coverage"]}
                    icon,metrics = candidate,retry
            except (RuntimeError,MemoryError,ValueError) as problem:
                metrics["retry_error"] = str(problem)
        if (engine.gpu_error or engine.gpu_shortfall) and not warned_gpu:
            print("  · " + (engine.gpu_error or "加载时显存余量不足，部分推理改用 CPU") + "。", flush=True)
            warned_gpu = True
        safe = re.sub(r'[\\/:*?"<>|]', "_", (name or path.stem).strip()) or path.stem
        target = OUT / f"{safe}.png"
        suffix = 2
        while target.name.casefold() in used_icons:
            target = OUT / f"{safe}_{suffix}.png"
            suffix += 1
        used_icons.add(target.name.casefold())
        times.run("write",dataset_mod.write_icon,icon,target)
        if (cache_key and not cached and tuple(metrics.get("crop_box",()))==cache_key[2]
                and not metrics.get("retry_from") and not metrics.get("retry_error")
                and metrics.get("contrast_coverage",1)>=.78):
            subjects[cache_key] = (icon, metrics)
            if len(subjects)>max(4, 16*512**2//args.size**2):
                subjects.popitem(last=False)
        return target, metrics

    t0 = time.perf_counter()
    print(f"共 {len(files)} 张待处理；首次调用会加载分类/OCR/抠图模型（约 20～40 秒）", flush=True)
    if assisted:
        print("  · 低负载半自动：U²-NetP 粗分割与 GrabCut 均使用 CPU，逐张处理。", flush=True)
    if plan:
        if plan.adapter:
            print(f"  · {plan.adapter.name} 整卡空闲 {plan.adapter.device_free_mib} MiB，"
                  f"进程预算余量 {plan.adapter.process_free_mib} MiB，"
                  f"调度余量 {plan.adapter.free_mib} MiB，"
                  f"计划 GPU 模型：{', '.join(plan.gpu_models)}。"
                  f"{' CPU 与 GPU 可重叠执行。' if plan.overlap_cpu else ''}", flush=True)
        else:
            print(f"  · {plan.reason}，使用 CPU 串行。", flush=True)
        if plan.rotate_gpu:
            print(f"  · 模型分批轮换，每组最多 {engine.rotation_batch_size(MODES[args.model])} 张。", flush=True)
        print(f"  · 每次推理 1 张，计划后台预取 {prefetch} 张。", flush=True)
    def decode(path, layout):
        return times.run("decode_layout",load_image,path,layout)
    def read(path, item):
        return times.run("ocr",recognize_image,path,item)
    def ahead(path, layout):
        times.prefetched += 1
        return decode(path, layout)
    def can_queue():
        nonlocal prefetch_skips
        ram = available_ram_mib()
        times.sample_ram(ram)
        allowed = engine.can_prefetch(ram_mib=ram or 0)
        if not allowed and not engine.gpu_error:
            prefetch_skips += 1
        return allowed
    def inline(path, layout):
        item = decode(path, layout)
        ram = available_ram_mib()
        times.sample_ram(ram)
        if can_share_page(args, plan, engine, item, ram):
            times.same_page += 1
            return read_with_icon(path, item, read, lambda img, key:
                times.run("cutout", cutout_image, img, key, engine.predict, mode=args.model, size=args.size))
        return read(path, item), None
    if args.reuse_subject:
        print("  · 相同主体复用"+("已启用，每页独立 OCR" if reuse else "不可用，按原流程处理"), flush=True)
    if plan and plan.rotate_gpu:
        images = prepared_images(pending, args.layout, prefetch, can_queue, prepare=ahead, inline=decode)
        staged_images = staged_cutouts(images, engine, args.model, args.size, read,
            lambda *a,**kw: times.run("rotate",cutout_images,*a,**kw))
    else:
        def stop_reason():
            ram = available_ram_mib()
            times.sample_ram(ram)
            if engine.gpu_error or engine.gpu_shortfall:
                return "gpu"
            if not engine.can_prefetch(ram_mib=ram or 0):
                return "ram"
            return None

        def scheduled():
            offset = 0
            if can_pair_ocr(args, plan, ocr_threads, len(pending), memory):
                print("双路文字识别试用 · 每路 4 线程，按输入顺序提交", flush=True)
                for page in paired_images(pending, args.layout, decode, read, stop_reason, times, OcrPair()):
                    offset += 1
                    yield page
                if times.dual_stop:
                    print("已恢复单路文字识别，后续任务按原资源预算处理", flush=True)
            elif args.dual_ocr:
                times.dual_stop = "ineligible"
            if offset < len(pending):
                images = prepared_images(pending[offset:], args.layout, prefetch, can_queue,
                                         prepare=lambda p,l:(read(p,ahead(p,l)),None), inline=inline)
                for path, (prepared, icon) in images:
                    yield path, prepared, icon
        staged_images = scheduled()
    def with_history():
        for path in files:
            if path in ready:
                saved = ready.pop(path)
                if defer:
                    remember_primary(primaries,saved["row"])
                (captures if saved["kind"] == "capture" else details).append(saved["row"])
                yield None
            else:
                yield next(staged_images)
    for i, item in enumerate(with_history(), 1):
        if item is None:
            print(f"[{i}/{len(files)}] 断点恢复", flush=True)
            continue
        p, (cls_key, t_item, staged, error), prepared_icon = item
        checkpoint = None
        rid = sha256(str(p.resolve()).casefold().encode("utf-8")).hexdigest()[:24]
        if i == 1:
            print("  · 正在加载模型…", flush=True)
        try:
            if error is not None:
                raise RuntimeError(error)
            checkpoint = keys_by_path.get(p)
            img, conf, feat, fields, digest = staged
            ts = parse_time(p.name)
            if cls_key == "A":
                r = fields
                captures.append({"_ts": ts.isoformat() if ts else None, "_file": p.name, "_path": str(p.resolve()),
                                 **r, "原图摘要": digest, "cls_conf": conf, "feat": [round(x, 2) for x in feat]})
                tag = f"弹窗·{r['name'] or '无名称'}"
                print(f"[{i}/{len(files)}] {int((time.perf_counter()-t_item)*1000)}ms | "
                      f"{p.name} | {tag}", flush=True)
                continue

            if cls_key == "D":
                md = fields
                primary = primaries.get(page_identity(md)) if defer and md.get("标签页")=="万象科普" else None
                if primary:
                    counts["deferred"] += 1
                    icon, metrics = None, {}
                    print(f"  · 已读 {i} 页，已处理主体 {counts['subjects']}，按需补算副页 {counts['deferred']}")
                else:
                    icon, metrics = make_icon(img, cls_key, md.get("名称"), p, prepared_icon, md)
                details.append({
                    "id": rid, "名称": md.get("名称", ""), "版式": MUSEUM,
                    "原始标题": md.get("原始标题", ""),
                    "原图摘要": digest,
                    "编号": md.get("编号", ""), "尺寸": md.get("尺寸", ""),
                    "积分": md.get("积分", ""), "日期": md.get("日期", ""),
                    "标签页": md.get("标签页", ""),
                    "地区": md.get("地区", ""), "出没地": md.get("出没地", ""),
                    "活跃季节": md.get("活跃季节", ""), "出没时间": md.get("出没时间", ""),
                    "活跃天气": md.get("活跃天气", ""),
                    "简介": md.get("简介", ""),
                    "万象馆分区": md.get("万象馆分区", ""), "类别": md.get("类别", ""),
                    "学名": md.get("学名", ""), "科普": md.get("科普", ""),
                    "描述": md.get("简介") or md.get("科普", ""),
                    "图标": icon.name if icon else "", "源文件": p.name,
                    "源文件路径": str(p.resolve()),
                    "cls_conf": 1.0, "名称来源": md.get("名称来源", "OCR"),
                    "_raw": md.get("_lines", []), "desc_box": [0, 0],
                    **annotate(md.get("_lines",[]), img.size),
                    "疑点": [md["备注"]] if md.get("备注") else [],
                    "_ts": ts.isoformat() if ts else None,
                    "cutout": metrics, "首次获得文案": "", "匹配方式": "",
                })
                if md.get("收藏栏"):
                    details[-1]["收藏栏"] = True
                if md.get("标签页") == "基础信息":
                    times.run("info_row", info_row.record, img, details[-1])
                elif md.get("标签页") == "万象科普":
                    times.run("edu_tail", edu_review.record_tail, img, details[-1])
                if md.get("学名初读"):
                    details[-1].update(学名=md["学名初读"], 学名间距复核=md["学名"])
                if md.get("科普页签"):
                    details[-1]["科普页签"] = md["科普页签"]
                if md.get("简介补读"):
                    details[-1]["简介补读"] = True
                reading = times.run("title_reread", title_reread.inspect, img, details[-1])
                if reading:
                    details[-1]["字形复读"] = reading
                elif (md.get("名称来源","OCR")=="OCR" and md.get("原始标题")==md.get("名称")
                        and possible_gap(img,md.get("名称")) is not None):
                    details[-1]["标题估计字数"]=len(md["名称"])+1
                if primary:
                    details[-1]["副页待算"] = dict(primary=primary, size=args.size, cpu=args.cpu)
                elif defer:
                    remember_primary(primaries,details[-1])
                _tot = int((time.perf_counter() - t_item) * 1000)
                print(f"[{i}/{len(files)}] {_tot}ms | {p.name} | "
                      f"{MUSEUM}·{md.get('名称') or '空'}（{md.get('标签页')}）", flush=True)
                print(f"      · 抠图 {metrics.get('model_ms', {})}　执行设备 {metrics.get('providers', {})}　"
                      f"编号 {md.get('编号') or '—'}", flush=True)
                continue

            desc, cat, desc_box = fields
            icon, metrics = make_icon(img, cls_key, p.stem if desc.get("subject") else desc.get("name"), p, prepared_icon)
            dcol = metrics.get("disc_hex")
            rec = {"id": rid, "名称": desc.get("name", ""), "副标题": desc.get("subtitle", ""),
                   "名称来源": ("模板裁图" if desc.get("subject") else "格图位置" if desc.get("grid") else "文件名") if cls_key=="S" else "OCR",
                   "原始标题": "" if cls_key=="S" else desc.get("name", ""),
                   "描述": desc.get("desc", ""), "效果": desc.get("effect", ""),
                   "获得途径": desc.get("sources", []), "圆盘色": dcol or "",
                   "图标": icon.name if icon else "", "源文件": p.name, "源文件路径": str(p.resolve()),
                   "版式": LABELS[cls_key], "cutout": metrics,
                   "大类": cat.get("大类", ""), "小类": cat.get("小类", ""),
                   "持有": cat.get("持有", ""),
                   "标签前缀": desc.get("tag_prefix", ""),
                   "标签": desc.get("tags", []),
                   "cls_conf": conf, "首次获得文案": "", "匹配方式": "",
                   "name_suspect": desc.get("name_suspect", False),
                   "name_ratio": desc.get("name_ratio", 1.0),
                   "desc_box": desc_box,
                   "原图摘要": digest,
                   **annotate(desc.get("raw",[]), img.size, desc_box or (0,0)),
                   "_raw": desc.get("raw", []),
                   "_ts": ts.isoformat() if ts else None}
            details.append(rec)
            _tot = int((time.perf_counter()-t_item)*1000)
            print(f"[{i}/{len(files)}] {_tot}ms | {p.name} | "
                  f"{LABELS[cls_key]}·{rec['名称'] or '空'}", flush=True)
            print(f"      · 分类 {conf:.2f}　抠图 {metrics.get('model_ms', {})}　"
                  f"执行设备 {metrics.get('providers', {})}　OCR {len(desc.get('raw') or [])} 行　圆盘色 {dcol or '—'}", flush=True)
        except Exception as e:
            print(f"[{i}/{len(files)}] 0ms | {p.name} | 失败：{e}", flush=True)
            details.append({"id": rid, "名称": p.stem, "版式": LABELS.get(cls_key, LABELS["S"]),
                            "图标": "", "源文件": p.name, "源文件路径": str(p.resolve()),
                            "首次获得文案": "", "匹配方式": "", "_ts": None, "处理错误": str(e)})

        finally:
            if times.first is None:
                times.first = times.ms()
            if checkpoint is not None:
                try:
                    if captures and captures[-1].get("_path") == str(p.resolve()):
                        progress.put(checkpoint, captures[-1], "capture")
                    elif details and details[-1].get("id") == rid and not details[-1].get("处理错误"):
                        progress.put(checkpoint, details[-1], "detail")
                except OSError as exc:
                    print(f"无法保存进度 {p.name}：{exc}", flush=True)

    # 匹配：先用名称撞文案，命中多个按时间就近；否则用规则抽名；再否则用时间邻近
    names = {r["名称"] for r in details if r["名称"]}

    def dt(s):
        return datetime.fromisoformat(s) if s else None

    for cap in captures:
        cap["match"], cap["match_by"] = "", ""
        cands = [r for r in details if r["名称"] and r["名称"] in cap["caption"]]
        if len(cands) > 1 and cap["_ts"]:
            ct = dt(cap["_ts"])
            cands.sort(key=lambda r: abs((dt(r["_ts"]) - ct).total_seconds()) if r["_ts"] else 1e12)
        if cands:
            cap["match"], cap["match_by"] = cands[0]["名称"], "名称撞文案"
            continue
        if cap["name"] and cap["name"] in names:
            cap["match"], cap["match_by"] = cap["name"], "规则抽名"
            continue
        if cap["_ts"]:
            ct = dt(cap["_ts"])
            near = [r for r in details if r["_ts"] and abs((dt(r["_ts"]) - ct).total_seconds()) <= 600]
            if len(near) == 1:
                cap["match"], cap["match_by"] = near[0]["名称"], "时间邻近"

    for cap in captures:
        if not cap["match"]:
            continue
        for r in details:
            if r["名称"] == cap["match"] and not r["首次获得文案"]:
                r["首次获得文案"] = cap["caption"]
                r["匹配方式"] = cap["match_by"]
                break

    museum = [r for r in details if r["版式"] == MUSEUM]
    if museum:
        n_before = len(museum)
        times.run("merge",merge_museum_pages,museum)
        reserved = {r.get("名称") for r in details if r.get("版式") != MUSEUM}
        reserved.update(c.get(key) for c in captures for key in ("name", "match"))
        title_reread.prefill(museum, reserved)
        ocr_museum.apply_spacing(museum)
        if any(r.get("科普接缝") for r in museum):
            times.run("edu_review", edu_review.prefill, museum)
        details = [r for r in details if r["版式"] != MUSEUM] + museum
        print(f"\n万象馆合并：{n_before} → {len(museum)} 条", flush=True)
    if not captures and all("处理错误" in row for row in details):
        raise SystemExit("所有图片处理失败，已保留上一次成果。请查看上方错误。")
    # Every newly committed job has its own correction namespace, including
    # jobs using previously checkpointed images or reusing the same paths.
    meta = times.run("commit",dataset_mod.save,details, captures, source=source, import_id=uuid4().hex,
                            backup_first=False, backup_name=backup_name)
    for f, key in keys_by_path.items():
        try:
            key.unlink(missing_ok=True)
        except OSError as exc:
            print(f"未清理进度：{exc}", flush=True)
    print(f"已写入（备份上一份：{meta.get('backup_of_previous') or '无'}）")
    print(f"主体处理 {counts['subjects']}，复用 {counts['reused']}，补算 {counts['retries']}，成品记录 {len(details)}")
    try:
        from hardware import process_peak_mib
        resources = dict(start_ram_mib=available, fast_ocr=args.fast_ocr, ocr_fallback=ocr_fallback_reason(),
                         prefetch_status=prefetch_status(plan, args.no_prefetch, memory),
                         prefetch_ram_skips=prefetch_skips, devices=sorted(engine.used_devices),
                         gpu_shortfall=engine.gpu_shortfall, gpu_stop=engine.gpu_stop)
        profile = dict(resources=resources, **counts, **times.scheduling(), batch=meta.get("import_id"), peak_mib=process_peak_mib(),
                       wall_ms=times.ms(), first_ms=times.first, phases=times.summary(),
                       model=args.model, size=args.size, prefetch=prefetch, ocr_threads=ocr_threads, cutout_threads=threads, cpu=args.cpu or assisted,
                       ocr_memory=ocr_memory_mode(), planned_gpu=list(plan.gpu_models) if plan else [], fallback=bool(engine.gpu_error or engine.gpu_shortfall),
                       failed=sum(bool(d.get("处理错误")) for d in details))
        if args.dual_ocr:
            profile["dual_ocr"] = dict(pages=times.dual_pages, stop=times.dual_stop or
                                       (None if times.dual_pages else "ineligible"))
            if times.dual_pages:
                profile["prefetch"] = 2
                if profile["ocr_memory"] == "off":
                    profile["ocr_memory"] = "active"
        pixel_stats = detector_input_stats()
        if pixel_stats is not None:
            profile["ocr_pixels"] = pixel_stats
        with dataset_mod.atomic_path(OUT/"_timing.json") as tmp:
            tmp.write_text(json.dumps(profile,indent=2),encoding="utf-8")
    except Exception:
        print("耗时统计写入失败，成品已保存。")

    matched = sum(1 for c in captures if c["match"])
    print(f"\n详情 {len(details)}，弹窗 {len(captures)}，匹配成功 {matched}，"
          f"用时 {(time.perf_counter()-t0)/60:.1f} 分钟")


if __name__ == "__main__":
    main()
