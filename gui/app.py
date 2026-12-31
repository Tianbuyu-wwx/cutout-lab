"""抠图工具本地界面（Flask + 浏览器）。

桌面服务由 CutoutLab.exe 启动。
"""
from __future__ import annotations

import base64
import hashlib
import queue
import subprocess
import io
import json
import os
import re
import sys
import threading
import time
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from flask import Flask, jsonify, request, send_file
import numpy as np
from PIL import Image

CODE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CODE))
sys.path.insert(0, str(CODE / "src"))
import game_spaces
from gui.space_api import Window

ROOT = game_spaces.HOME
SPACE = Window(CODE)
INSTANCE_ID = hashlib.sha256(os.path.normcase(str(ROOT)).encode("utf-8")).hexdigest()
PYTHONW = Path(sys.executable).with_name("pythonw.exe")
# The Windows venv Python launcher can spawn a second process without the creation flags.
PYTHON = str(PYTHONW) if os.name == "nt" and PYTHONW.is_file() else sys.executable
BACKGROUND_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOW_PRIORITY = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
from classify import LABELS, classify
from dataset import IMG_EXT, folder_images
import originals
from config_io import ConfigError, capture_update, read_config, write_config
from cutout import (ASSISTED_MODE, DEFAULT_FUSION_MODE, DEFAULT_OUTPUT_SIZE, GPU_ROTATION_BATCH, MODES, OUTPUT_SIZES,
                    SHARED_GPU_LIMIT_MIB, TEMPLATES, adapter_snapshot, align_icon_alpha,
                    ocr_thread_budget, allow_ocr_buffers,
                    healthy_inference_adapter, memory_reserve, model_box, model_memory_profile, plan_inference,
                    recover_crop_alpha, refine_assisted, template_box)
from gui import processes
from hardware import available_ram_mib
from matting import fit_square, paper_cut, refine_assisted_edges, to_rgba

def safe_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", (s or "").strip()) or "未命名"

app = Flask(__name__)


@app.before_request
def local_only():
    if request.host.split(":")[0] not in ("localhost", "127.0.0.1"):
        return jsonify(error="只接受本机访问"), 403
    if request.headers.get("Origin") not in (None, request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
        return jsonify(error="请在当前本机窗口操作"), 403
    if request.endpoint == "extra_page" and (not request.content_length or request.content_length > 17 * 1024 * 1024):
        return jsonify(error="请选择不超过 12 MiB 的完整截图"), 413
    if request.is_json and not isinstance(request.get_json(silent=True), dict):
        return jsonify(error="请求内容应为对象"), 400


import grid_tiles
import calibration
from gui import review_api, library_api, mask_api, project_api
TPL_KEYS = {"v0": "A", "v1": "C", "v2": "B", "v3": "D", "single": "S"}
LAYOUT_TPL = {LABELS[key]: tpl for tpl, key in TPL_KEYS.items()}
MODELS = {"ben2": "BEN2", "lite": "BiRefNet-lite", "u2": "U²-NetP"}


def parse_output_size(data, field="size"):
    value = data.get(field, DEFAULT_OUTPUT_SIZE)
    if str(value) not in {str(size) for size in OUTPUT_SIZES}:
        raise ValueError("输出尺寸仅支持 256×256、512×512 和 1024×1024")
    return int(value)


def tpl_key_of(rec):
    return LAYOUT_TPL.get(rec.get("版式", ""), "v2")


SAVED = ROOT / "out" / "gui"
UPLOADS = ROOT / "out" / "uploads"
for d in (SAVED, UPLOADS):
    d.mkdir(parents=True, exist_ok=True)

IMAGES: list[dict] = []
BY_ID: dict[str, dict] = {}
INPUT_LOCK = threading.RLock()


def image_item(path: Path) -> dict:
    with Image.open(path) as image:
        image.load()
        w, h = image.size
        layout = "S" if grid_tiles.is_tile(image) else classify(image)[0]
    stat = path.stat()
    key = os.path.normcase(str(path))
    iid = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return {"id": f"ext/{iid}", "file": str(path), "tpl": LAYOUT_TPL[LABELS[layout]],
            "name": path.stem, "kind": "外部", "w": w, "h": h,
            "v": f"{stat.st_mtime_ns}-{stat.st_size}"}


def b64_png(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class CutoutWorker:
    """Cache models in an isolated child. Transfer masks and icons over pipes."""

    def __init__(self, resident_gpu=True, cpu=False, low_priority=False):
        self.options = ([] if resident_gpu else ["--no-resident-gpu"]) + (["--cpu"] if cpu else [])
        self.priority = LOW_PRIORITY if low_priority else 0
        self.cpu_percent = processes.GAME_CPU_PERCENT if low_priority else None
        self.lines = queue.Queue()

    def __enter__(self):
        self.child = processes.launch(PYTHON, Path(__file__).with_name("one.py"),
                                      "--requests", *self.options, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      text=True, encoding="utf-8", creationflags=self.priority,
                                      cpu_percent=self.cpu_percent)
        self.proc = self.child.process
        threading.Thread(target=self._read, daemon=True).start()
        return self

    def _read(self):
        try:
            with self.proc.stdout:
                for line in self.proc.stdout:
                    self.lines.put(line)
        finally:
            self.lines.put(None)

    def request(self, parameters):
        try:
            self.proc.stdin.write(json.dumps(parameters, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            line = self.lines.get(timeout=900)
        except (OSError, queue.Empty) as exc:
            raise RuntimeError("模型子进程停止响应") from exc
        if line is None:
            raise RuntimeError(f"模型子进程已退出（{self.proc.poll()}）")
        result = json.loads(line)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def __exit__(self, *_):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()


def compute(item, box, mode, fill_holes, feather, out_size, *, worker=None):
    if worker is None:
        with CutoutWorker(resident_gpu=bool(load_cfg().get("parallel3", True)),
                          low_priority=mode == ASSISTED_MODE) as child:
            return compute(item, box, mode, fill_holes, feather, out_size, worker=child)
    t0 = time.perf_counter()
    layout = TPL_KEYS[item["tpl"]]
    if layout == "A":
        raise ValueError("初见弹窗仅识别文案")
    result = worker.request({"file": item["file"], "digest": item.get("digest"), "layout": layout, "box": box, "mode": mode,
                             "fill_holes": fill_holes, "feather": feather, "size": out_size})
    return decode_cutout(result, round((time.perf_counter() - t0) * 1000))


def decode_cutout(result, total_ms=None):
    if "error" in result:
        raise RuntimeError(result["error"])
    with Image.open(io.BytesIO(base64.b64decode(result["icon"]))) as image:
        icon = image.copy()
    with Image.open(io.BytesIO(base64.b64decode(result["mask"]))) as image:
        alpha = np.asarray(image, dtype=np.float32) / 255
    from matting import mask_metrics
    metrics = {**mask_metrics(alpha), **result["metrics"]}
    if total_ms is not None:
        metrics["total_ms"] = total_ms
    return icon, alpha, metrics


@app.get("/")
def index():
    return SPACE.page("index.html")


@app.get("/api/images")
def api_images():
    out = []
    with INPUT_LOCK:
        for item in IMAGES:
            w, h = item["w"], item["h"]
            layout = TPL_KEYS[item["tpl"]]
            out.append({**{key: item[key] for key in ("id", "name", "kind", "tpl", "v", "w", "h")},
                        "source": item["file"], "box": template_box(SimpleNamespace(width=w, height=h, size=(w, h)), layout),
                        "pad": TEMPLATES.get(layout, {}).get("pad", 0.05)})
    return jsonify(out)


THUMB_LOCK = threading.RLock()


def _plain(path):
    return not path.is_symlink() and not getattr(path,"is_junction",lambda:False)()


def _managed_cache():
    base = ROOT/"out"
    folder = base/"thumbs"
    if not _plain(base) or not _plain(folder) or folder.resolve()!=ROOT.resolve()/"out"/"thumbs":
        raise ValueError("缓存目录需为本机普通目录")
    return folder


def cache_inventory():
    folder = _managed_cache()
    candidates = []
    skipped = 0
    for jpg in folder.glob("*.jpg"):
        stamp = jpg.with_suffix(".owned")
        try:
            if (not re.fullmatch(r"[a-f0-9]{24}\.jpg",jpg.name) or not _plain(jpg) or not _plain(stamp)
                    or not stamp.is_file() or stamp.stat().st_size!=64 or jpg.stat().st_size>8*1024*1024):
                skipped += 1
                continue
            sha = hashlib.sha256(jpg.read_bytes()).hexdigest()
            if sha!=stamp.read_text("ascii"):
                skipped += 1
                continue
            stat = jpg.stat()
            candidates.append((jpg.name,stat.st_size,stat.st_mtime_ns,sha))
        except (OSError,ValueError):
            skipped += 1
    return sorted(candidates),skipped


@app.post("/api/local-preferences")
def private_preferences():
    import local_preferences
    params=request.get_json(silent=True)
    if not isinstance(params,dict):
        return jsonify(error="请检查偏好设置"),400
    try:
        data=local_preferences.preferences(ROOT,params.get("scope"),params.get("op","read"),
                                           settings=params.get("settings"),revision=params.get("revision"))
        return jsonify(**data,suggestion=local_preferences.suggestion(data))
    except RuntimeError as exc:
        return jsonify(error=str(exc)),409
    except (OSError,ValueError,TypeError) as exc:
        return jsonify(error=str(exc) if isinstance(exc,ValueError) else "本机偏好不可用"),400


@app.post("/api/cache")
def api_cache():
    data = request.get_json(silent=True) or {}
    with THUMB_LOCK:
        try:
            files,skipped = cache_inventory()
            token = hashlib.sha256(json.dumps(files).encode()).hexdigest()
            if data.get("clean") is True:
                if data.get("token")!=token:
                    return jsonify(error="缓存已变化，请重新预览"),409
                freed = 0
                for name,size,mtime,sha in files:
                    path = _managed_cache()/name
                    try:
                        if (not _plain(path) or not _plain(path.with_suffix(".owned"))
                                or path.stat().st_mtime_ns!=mtime or hashlib.sha256(path.read_bytes()).hexdigest()!=sha):
                            skipped += 1
                            continue
                        path.unlink()
                        freed += size
                        path.with_suffix(".owned").unlink()
                    except OSError:
                        skipped += 1
                return jsonify(freed=freed,skipped=skipped)
            protected = {}
            for label,folder in (("工作区",ROOT/"out/wiki_data"),("断点",ROOT/"out/wiki_data/_pending"),
                                  ("备份",ROOT/"out/wiki_data/_history"),("项目",ROOT/"out/projects")):
                if _plain(folder) and _plain(folder.parent):
                    protected[label] = sum(p.stat().st_size for p in folder.glob("*") if _plain(p) and p.is_file())
            return jsonify(token=token,count=len(files),bytes=sum(f[1] for f in files),skipped=skipped,protected=protected)
        except (ValueError,OSError):
            return jsonify(error="目录不可用或存在链接，未清理异常路径"),400


@app.get("/api/thumb/<path:img_id>")
def api_thumb(img_id):
    with THUMB_LOCK:
        return _thumbnail(img_id)


def _thumbnail(img_id):
    it = BY_ID.get(img_id)
    if not it:
        return "not found", 404
    src = Path(it["file"])
    try:
        cache = _managed_cache()
        cache.mkdir(parents=True, exist_ok=True)
        stat = src.stat()
        edge = request.args.get("size", default=512, type=int)
        edge = 320 if edge <= 320 else 512 if edge <= 512 else 768
        version = f"hd1\0{edge}\0{src}\0{stat.st_mtime_ns}\0{stat.st_size}"
        key = hashlib.sha256(version.encode("utf-8")).hexdigest()[:24]
        dst = cache / f"{key}.jpg"
        if not _plain(dst):
            return "not found",404
        if not dst.is_file():
            from dataset import atomic_path
            with Image.open(src) as original:
                im = original.convert("RGB")
            im.thumbnail((edge, edge), Image.LANCZOS)
            with atomic_path(dst) as temp:
                im.save(temp, format="JPEG", quality=93, subsampling=0)
            with atomic_path(dst.with_suffix(".owned")) as temp:
                temp.write_text(hashlib.sha256(dst.read_bytes()).hexdigest(),encoding="ascii")
        content = dst.read_bytes()
    except (OSError, ValueError, Image.DecompressionBombError):
        return "not found", 404
    resp = send_file(io.BytesIO(content), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/reset")
def api_reset():
    with INPUT_LOCK:
        commit_inputs([], [], [])
    return jsonify({"ok": True})


@app.get("/api/status")
def api_status():
    with INPUT_LOCK:
        cfg = load_cfg()
        return jsonify({"loaded": [], "models": MODELS, "count": len(IMAGES),
                        "folder": cfg.get("last_folder", ""), "folders": cfg.get("input_folders", []),
                        "has_proof": (ROOT / "out" / "wiki_data" / "_raw.json").exists()})


@app.get("/api/template")
def api_template():
    tpl_key = request.args.get("tpl", "B")
    return jsonify(TEMPLATES["B" if tpl_key == "B" else "C"])


_proof_cache = {"rows": None, "ts": 0}


@app.get("/proof")
def proof_page():
    return SPACE.page("proof.html")


@app.get("/api/proof")
def api_proof():
    """校对环节的数据，分页返回，避免一次塞 16MB。"""
    import time as _t
    if _proof_cache["rows"] is None:
        import proofdata
        try:
            _proof_cache["rows"] = proofdata.build_rows()
            _proof_cache["meta"] = proofdata.current_meta()
        except FileNotFoundError:
            return jsonify({"error": "请先处理一批图片"}), 404
        _proof_cache["ts"] = _t.time()
    rows = _proof_cache["rows"]
    off = int(request.args.get("offset", 0))
    lim = int(request.args.get("limit", 30))
    if request.args.get("badonly"):
        ids = [r["id"] for r in rows if r["flags"]]
        return jsonify({"bad": len(ids), "ids": ids, "total": len(rows)})

    if request.args.get("light"):
        # 多选小窗只要图标和名称，别把正文和原文条也传过去
        light = [{"id": r["id"], "名称": r["名称"], "icon": r["icon"],
                  "flags": r["flags"], "max_done": r["max_done"]} for r in rows]
        return jsonify({"total": len(light), "rows": light,
                        "bad": sum(1 for r in rows if r["flags"])})
    return jsonify({"total": len(rows), "offset": off,
                    "rows": rows[off:off + lim],
                    "bad": sum(1 for r in rows if r["flags"]),
                    "meta": _proof_cache.get("meta", {})})


@app.post("/api/proof/save")
def api_proof_save():
    with review_api.LOCK:
        return save_proof_field()


def save_proof_field():
    """人工修改落盘到 corrections.json，下次生成自动覆盖 OCR 结果。"""
    import proofdata, dataset
    d = request.json or {}
    rid, field, value = d.get("id"), d.get("field"), d.get("value")
    if not isinstance(rid,str) or not isinstance(value,str) or rid.startswith("__") or not rid:
        return jsonify(error="请检查条目与字段"), 400
    if field == "类别" and value not in ("",*review_api.review.ORDERS):
        return jsonify(error="请使用鱼、昆虫或海岸生物"),400
    corr = proofdata.load_corr()
    if not any(proofdata.record_id(r)==rid for r in dataset.load()["details"]):
        return jsonify(error="批次已切换，请重新打开校对页"),409
    if field == "__line":
        try:
            i = str(int(d.get("index",0)))
        except (ValueError, TypeError):
            return jsonify(error="行号无效"),400
        corr.setdefault(rid, {}).setdefault("__lines", {})[i] = value
    elif field in proofdata.FIELDS:
        corr.setdefault(rid, {})[field] = value
    else:
        return jsonify({"error": "参数不对"}), 400
    change_history.save(corr,"逐行校对")
    _proof_cache["rows"] = None
    return jsonify({"ok": True, "saved": f"{rid}.{field}"})


@app.post("/api/proof/delete")
def api_proof_delete():
    """软删除一张可疑卡片（截图识别错、重复项等）。"""
    with review_api.LOCK:
        return delete_proof_record()


def delete_proof_record():
    d = request.json or {}
    name = d.get("id")
    import dataset
    raw = dataset.load()
    hit = 0
    for r in raw["details"]:
        if record_id(r) == name:
            r["deleted"] = True
            hit += 1
    if not hit:
        return jsonify({"error": "没找到这一项"}), 404
    dataset.save(raw["details"], raw["captures"], import_id=raw.get("meta",{}).get("import_id",""),
                 source=raw.get("meta", {}).get("source", ""), backup_first=False)
    _proof_cache["rows"] = None
    return jsonify({"ok": True, "deleted": hit})


@app.post("/api/proof/reload")
def api_proof_reload():
    _proof_cache["rows"] = None
    return jsonify({"ok": True})


@app.get("/api/proof/icon/<path:rid>")
def api_proof_icon(rid):
    import dataset
    from proofdata import icon_name

    _, record = _row_of(rid)
    filename = icon_name(record) if record else ""
    path = dataset.DATA / filename
    if not filename or not path.is_file():
        return "not found", 404
    if request.args.get("alpha") != "1":
        return send_file(path, mimetype="image/png", max_age=0)

    buf = io.BytesIO()
    try:
        with Image.open(path) as image:
            image.convert("RGBA").getchannel("A").save(buf, format="PNG")
    except OSError:
        return "not found", 404
    buf.seek(0)
    return send_file(buf, mimetype="image/png")


@app.get("/api/orig/<path:name>")
def api_orig(name):
    """Old links do not identify the record. Refuse an ambiguous basename."""
    import dataset
    rows = [r for r in dataset.load()["details"] if r.get("源文件") == name]
    return send_original(originals.available(rows[0]) if len(rows) == 1 else None)


@app.post("/api/proof/locate")
def api_proof_locate():
    import dataset
    data = request.get_json(silent=True)
    folder = originals.local_path(data.get("folder")) if isinstance(data, dict) else None
    try:
        valid = folder and folder.is_dir() and folder.resolve() == folder and game_spaces.allowed(folder, tree=True)
    except (OSError, ValueError, RuntimeError):
        valid = False
    if not valid:
        return jsonify(error="请选择本机的原图文件夹。"), 400
    with review_api.LOCK:
        raw = dataset.load()
    try:
        matched = originals.locate(folder, raw)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except OSError:
        return jsonify(error="无法读取所选目录，请检查文件权限。"), 400
    with review_api.LOCK:
        if raw != dataset.load():
            return jsonify(error="当前批次已变化，请刷新后再找回原图。"), 409
        originals.remember(raw, matched)
        _proof_cache["rows"] = None
    return jsonify(matched=len(matched))


from gui import change_history
change_history.register(app,review_api.LOCK,lambda: _proof_cache.update(rows=None),lambda: ROOT)
review_api.register(app, lambda path: send_original(path), lambda: _proof_cache.update(rows=None))


@app.get("/api/proof/source/<path:rid>")
def api_proof_source(rid):
    _, record = _row_of(rid)
    if not record:
        return "not found", 404
    return send_original(originals.available(record))


@app.get("/api/proof/capture/<capture_id>")
def api_proof_capture(capture_id):
    import dataset
    import proofdata
    matches = [cap for cap in dataset.load()["captures"] if proofdata.capture_source_id(cap) == capture_id]
    return send_original(originals.available(matches[0]) if len(matches) == 1 else None)


def send_original(src):
    if not src:
        return "not found", 404
    buf = io.BytesIO()
    try:
        full = request.args.get("full") == "1"
        blob = src if isinstance(src, bytes) else Path(src).read_bytes()
        with Image.open(io.BytesIO(blob)) as origin:
            if full and origin.format in {"JPEG", "PNG", "WEBP"}:
                return send_file(io.BytesIO(blob), mimetype=Image.MIME[origin.format], max_age=0)
            im = origin.convert("RGBA" if full and "A" in origin.getbands() else "RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return "not found", 404
    if not full:
        im.thumbnail((1400, 1400), Image.LANCZOS)
    im.save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png", max_age=0)


CONFIG = ROOT / "out" / "gui_config.json"


@app.errorhandler(ConfigError)
def config_failure(error):
    return jsonify(ok=False, error=str(error)), error.status


def load_cfg() -> dict:
    cfg = read_config(CONFIG) or {}
    # Ignore malformed legacy values in memory. Keep other preferences and paths.
    for field in ("input_files", "input_folders", "input_excluded"):
        if field in cfg:
            values = cfg[field] if isinstance(cfg[field], list) else []
            cfg[field] = [s for s in values if isinstance(s, str) and s and "\x00" not in s]
    if not isinstance(cfg.get("last_folder"), str):
        cfg.pop("last_folder", None)
    for key in ("museum_default", "parallel3"):
        if key in cfg and type(cfg[key]) is not bool:
            del cfg[key]
    return cfg


def save_cfg(d: dict) -> bool:
    return write_config(CONFIG, d)


def commit_inputs(images, folders, excluded):
    cfg = load_cfg()
    cfg.update(input_files=[it["file"] for it in images], input_folders=folders, input_excluded=excluded,
               last_folder=folders[0] if folders else "", count=len(images))
    save_cfg(cfg)
    publish_inputs(images)


def publish_inputs(images):
    IMAGES[:] = images
    BY_ID.clear()
    BY_ID.update((it["id"], it) for it in images)


def collect_inputs(sources, *, existing=(), folders=(), excluded=(), rescan=False, restoring=False):
    images = {os.path.normcase(it["file"]): it for it in existing}
    excluded = set(excluded)
    selected_folders = {os.path.normcase(path): path for path in folders}
    errors, visited = [], set()
    added = duplicates = 0

    def collect(path):
        nonlocal added, duplicates
        try:
            path = path.resolve(strict=True)
            if not game_spaces.allowed(path):
                raise ValueError("请只选择当前空间的图片")
            key = os.path.normcase(str(path))
            if key in visited:
                if key in images and not rescan:
                    duplicates += 1
                return key in images
            visited.add(key)
            if rescan and key in excluded:
                return
            if key in images:
                duplicates += 1
                return True
            if not path.is_file() or path.suffix.lower() not in IMG_EXT:
                errors.append(f"{path.name}：不支持此文件格式")
                return
            images[key] = image_item(path)
            excluded.discard(key)
            added += 1
            return True
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            # 自动恢复跳过已移走的旧图片。主动选择时仍须解释缺失、坏图及权限问题。
            if restoring and isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                return
            errors.append(f"{path.name}：无法读取图片（{exc}）")

    for raw in sources:
        path = Path(raw)
        if path.is_dir():
            try:
                path = path.resolve(strict=True)
                candidates = folder_images(path)
            except (OSError, ValueError) as exc:
                errors.append(f"{path.name}：无法读取文件夹（{exc}）")
                continue
            if not candidates:
                errors.append(f"{path.name}：没有可处理的图片")
            loaded = [collect(child) for child in candidates]
            if any(loaded):
                selected_folders[os.path.normcase(str(path))] = str(path)
        else:
            collect(path)
    return list(images.values()), list(selected_folders.values()), sorted(excluded), {
        "added": added, "duplicates": duplicates, "errors": errors,
    }


def import_inputs(sources, *, replace=False, errors=()):
    with INPUT_LOCK:
        cfg = load_cfg()
        images, folders, excluded, info = collect_inputs(
            sources, existing=[] if replace else IMAGES, folders=[] if replace else cfg.get("input_folders", []),
            excluded=[] if replace else cfg.get("input_excluded", []),
        )
        info["errors"][:0] = errors
        if images:
            commit_inputs(images, folders, excluded)
        return {**info, "total": len(IMAGES)}


def rescan_inputs(*, discover=True):
    with INPUT_LOCK:
        cfg = load_cfg()
        folders = cfg.get("input_folders", [cfg["last_folder"]] if cfg.get("last_folder") else [])
        sources = cfg.get("input_files", [])
        if discover or "input_files" not in cfg:
            # 兼容仅保存 last_folder 的旧版，离线目录留给下一次手动扫描。
            if not discover:
                folders = [path for path in folders if Path(path).is_dir()]
            sources = sources + folders
        images, folders, excluded, info = collect_inputs(
            sources, folders=folders, excluded=cfg.get("input_excluded", []),
            rescan=True, restoring=not discover,
        )
        if images:
            try:
                commit_inputs(images, folders, excluded)
            except ConfigError as exc:
                if discover:
                    raise
                # Startup only restores files from the last saved selection. A failed
                # manual import, rescan or reset must never replace the active queue.
                publish_inputs(images)
                info["errors"].insert(0, f"已恢复可读图片，未更新原列表。{exc}")
        elif discover and IMAGES:
            # 全部原图移走后同步清空预览和 ID，保留文件夹以供重新扫描。
            commit_inputs([], folders, excluded)
        return {**info, "total": len(IMAGES)}


@app.get("/api/ping")
def api_ping():
    """给桌面端确认这个端口上跑的是不是自己，避免复用到别人的服务。"""
    return jsonify({"app": "cutout-lab", "ok": True, "instance": INSTANCE_ID})


@app.get("/api/last")
def api_last():
    with INPUT_LOCK:
        if IMAGES:
            return jsonify({"added": 0, "total": len(IMAGES)})
        return jsonify(rescan_inputs(discover=False))


@app.post("/api/find_folder")
def api_find_folder():
    """浏览器拖入的文件夹拿不到真实路径，用文件夹名在本机常见位置反查。"""
    d = request.json or {}
    name = (d.get("name") or "").strip()
    if not name:
        return jsonify({"candidates": []}), 400
    home = Path.home()
    roots = [home, home / "Desktop", home / "Documents", home / "Downloads",
             Path("C:/Captures"), ROOT]
    hits, visited = [], 0
    for r in roots:
        if not r.is_dir():
            continue
        for cur, dirs, _files in os.walk(r):
            dirs[:] = [d for d in dirs if game_spaces.allowed(Path(cur) / d)]
            visited += 1
            if visited > 4000:
                break
            depth = len(Path(cur).relative_to(r).parts)
            if depth >= 3:
                dirs[:] = []
            for dname in list(dirs):
                if dname == name:
                    hits.append(str(Path(cur) / dname))
            if len(hits) >= 5:
                break
        if len(hits) >= 5:
            break
    # 去重保序
    seen, uniq = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return jsonify({"candidates": uniq})


JOB = {"proc": None, "log": None, "cancelled": False}
PROCESS_LOCK = threading.Lock()
ON_DEMAND = threading.Lock()


def batch_arguments(source_args,d,cfg,mode,model,layout,size):
    args = [*source_args, "--mode", mode, "--layout", layout, "--model", model, "--size", str(size)]
    if d.get("resume"):
        args.append("--resume")
    if d.get("reuse_subject") is True:
        args.append("--reuse-subject")
    if d.get("defer_pages") is True:
        args.append("--defer-pages")
    if d.get("fast_ocr") is True and mode == "auto" and model != ASSISTED_MODE:
        args.append("--fast-ocr")
        if (d.get("dual_ocr") is True and model == "single_ben2"
                and not d.get("reuse_subject") and not d.get("defer_pages")):
            args.append("--dual-ocr")
    if d.get("fast_cpu") is True and mode == "auto" and model == "single_ben2":
        args.append("--fast-cpu")
    if not cfg.get("parallel3", True):
        args.append("--no-resident-gpu")
    return args


def scheduled_settings(data, cfg):
    mode = data.get("mode","auto")
    model = data.get("model","single_ben2")
    if mode == "assisted":
        mode, model = "auto", ASSISTED_MODE
    layout = data.get("layout") or ("museum" if cfg.get("museum_default",False) else "auto")
    if mode not in ("auto","manual") or model not in MODES or layout not in ("auto","museum"):
        raise ValueError("请检查模式、模型和版式")
    settings = dict(mode=mode,model=model,layout=layout,size=parse_output_size(data),parallel3=cfg.get("parallel3",True))
    for name in ("reuse_subject","defer_pages","fast_ocr","dual_ocr","fast_cpu"):
        settings[name] = data.get(name) is True
    return settings


def execute_queued(folder,stream,settings):
    checked = scheduled_settings(settings,settings)
    args = batch_arguments(["--input-list",str(folder/"inputs.json"),"--output",str(folder)],
                           dict(checked,resume=True),checked,checked["mode"],checked["model"],
                           checked["layout"],checked["size"])
    assisted = checked["model"] == ASSISTED_MODE
    return processes.launch(PYTHON,CODE/"pipeline.py",*args,stdout=stream,stderr=subprocess.STDOUT,
                            cwd=str(CODE),creationflags=LOW_PRIORITY if assisted else 0,
                            cpu_percent=processes.GAME_CPU_PERCENT if assisted else None)


from task_queue import TaskQueue
TASKS = TaskQueue(ROOT/"out"/"batch_queue",execute_queued)


def batch_revision():
    import proofdata, dataset
    token = hashlib.sha256()
    for f in (dataset.DATA/"_raw.json",proofdata.correction_path(),dataset.DATA/"_review-private.json"):
        if f.is_file():
            st=f.stat()
            token.update(f"{f.name}:{st.st_mtime_ns}:{st.st_size}".encode())
    return token.hexdigest()


@app.route("/api/tasks",methods=["POST","GET"])
def tasks_api():
    try:
        if request.method=="POST":
            d=request.get_json(silent=True)
            if not isinstance(d,dict):
                raise ValueError("请检查任务")
            op=d.get("op")
            selection=settings=None
            if op=="pause":
                TASKS.pause()
            else:
                if op=="add":
                    ids=d.get("ids")
                    if not isinstance(ids,list) or not ids or not all(isinstance(i,str) for i in ids):
                        raise ValueError("请先选择要处理的图片")
                    with INPUT_LOCK:
                        if any(i not in BY_ID for i in ids):
                            raise RuntimeError("请重新查看待处理列表")
                        selection=[BY_ID[i] for i in dict.fromkeys(ids)]
                    settings=scheduled_settings(d,load_cfg())
                with PROCESS_LOCK:
                    if inference_busy():
                        raise RuntimeError("有任务正在处理，请稍后重试")
                    with review_api.LOCK:
                        if op=="open" and d.get("revision")!=batch_revision():
                            raise RuntimeError("当前成果已变化，请重新核对后切换")
                        TASKS.change(op,d.get("version"),key=d.get("key"),selection=selection,settings=settings)
                        if op=="open":
                            _proof_cache.update(rows=None)
        snapshot=TASKS.snapshot()
        return jsonify(**snapshot,revision="" if snapshot["busy"] else batch_revision())
    except RuntimeError as exc:
        return jsonify(error=str(exc)),409
    except (ValueError,TypeError,OSError,KeyError,AttributeError,IndexError) as exc:
        message=str(exc) if type(exc) is ValueError else "请检查任务清单、磁盘空间和原图位置"
        return jsonify(error=message),400


def inference_busy():
    return TASKS.busy or ON_DEMAND.locked() or REFUSE["running"] or (JOB["proc"] and JOB["proc"].poll() is None)


def exclusive_inference(view):
    @wraps(view)
    def run():
        with PROCESS_LOCK:
            if inference_busy():
                return jsonify({"error": "正在处理中，请稍候"}), 409
            ON_DEMAND.acquire()
        try:
            return view()
        finally:
            ON_DEMAND.release()
    return run


SPACE.register(app, exclusive_inference)
library_api.register(app, exclusive_inference, lambda: _proof_cache.update(rows=None))
project_api.register(app, exclusive_inference)
from gui import asset_api, collaboration_api
collaboration_api.register(app, exclusive_inference, lambda: _proof_cache.update(rows=None))
asset_api.register(app, exclusive_inference, lambda: _proof_cache.update(rows=None))
mask_api.register(app, compute, tpl_key_of, exclusive_inference, lambda: _proof_cache.update(rows=None))


@app.post("/api/calibrate")
@exclusive_inference
def api_calibrate():
    """Only existing layouts and their editable boxes can be changed."""
    try:
        d = request.get_json(silent=True) or {}
        template = calibration.save(ROOT, d)
        key = d["tpl"]
        TEMPLATES[TPL_KEYS[key]] = template
        _proof_cache.update(rows=None)
        return jsonify(saved=True, **calibration.preview(ROOT, key))
    except calibration.Conflict as exc:
        return jsonify(error=str(exc)), 409
    except (ValueError, RecursionError) as exc:
        return jsonify(error=str(exc) if type(exc) is ValueError else "校准记录无效，请检查本地副本"), 400
    except OSError:
        return jsonify(error="无法保存校准，请检查可用空间和目录权限"), 503


@app.post("/api/runall")
def api_runall():
    """Run a snapshot of the preview, with folder requests supported for older callers."""
    d = request.json or {}
    cfg = load_cfg()
    folder = d.get("folder") or cfg.get("last_folder")
    mode = d.get("mode") or "auto"
    layout = d.get("layout")
    if not layout:
        layout = "museum" if cfg.get("museum_default", False) else "auto"
    model = d.get("model") or "single_ben2"
    if mode == "assisted":
        mode, model = "auto", ASSISTED_MODE
    try:
        size = parse_output_size(d)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if model not in MODES or mode not in ("auto", "manual") or layout not in ("auto", "museum"):
        return jsonify({"error": "抠图参数无效"}), 400
    with PROCESS_LOCK:
        if inference_busy():
            return jsonify({"error": "正在处理中，请稍候"}), 409
        log = ROOT / "out" / "gui_run.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        if "ids" in d:
            ids = d["ids"]
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
                return jsonify({"error": "请先选择或拖入图片"}), 400
            with INPUT_LOCK:
                if any(i not in BY_ID for i in ids):
                    return jsonify({"error": "待处理列表已更新，请重新查看后再开始"}), 409
                files = [BY_ID[i]["file"] for i in dict.fromkeys(ids)]
            from dataset import atomic_path
            manifest = log.with_name("gui_job_inputs.json")
            with atomic_path(manifest) as temp:
                temp.write_text(json.dumps(files, ensure_ascii=False), encoding="utf-8")
            source_args = ["--input-list", str(manifest)]
            source = f"待处理列表（{len(files)} 张）"
        else:
            if not folder or not Path(folder).is_dir() or not game_spaces.allowed(folder, tree=True):
                return jsonify({"error": "还没有选定文件夹"}), 400
            source_args = [folder]
            source = folder
        args = batch_arguments(source_args,d,cfg,mode,model,layout,size)
        with log.open("w", encoding="utf-8", errors="ignore") as stream:
            JOB["proc"] = processes.launch(PYTHON, CODE / "pipeline.py", *args, stdout=stream,
                                           stderr=subprocess.STDOUT, cwd=str(CODE),
                                           creationflags=LOW_PRIORITY if model == ASSISTED_MODE else 0,
                                           cpu_percent=processes.GAME_CPU_PERCENT if model == ASSISTED_MODE else None)
        _proof_cache["rows"] = None
        JOB["log"] = log
        JOB["folder"] = source
        JOB["t0"] = time.time()
        JOB["cancelled"] = False
        log_line(f"runall 启动：{source}")
    return jsonify({"ok": True, "folder": source})


def log_line(msg: str) -> None:
    log(msg)


def cancel_batch():
    with PROCESS_LOCK:
        child = JOB["proc"]
        if child and child.poll() is None:
            JOB["cancelled"] = True
            child.kill()
            return True
    return False


@app.post("/api/job/cancel")
def api_job_cancel():
    return jsonify({"ok": True, "cancelled": cancel_batch()})


@app.get("/api/job")
def api_job():
    p = JOB["proc"]
    running = bool(p and p.poll() is None)
    done = total = 0
    cur_file, cur_ms, cur_tag = "", 0, ""
    tail = ""
    if JOB["log"] and Path(JOB["log"]).exists():
        try:
            lines = Path(JOB["log"]).read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-6:])
            import re as _re
            for ln in reversed(lines):
                m = _re.match(r"\[(\d+)/(\d+)\]\s+(\d+)ms\s+\|\s+(.+?)\s+\|\s*(.*)$", ln)
                if m:
                    done, total = int(m.group(1)), int(m.group(2))
                    cur_ms, cur_file, cur_tag = int(m.group(3)), m.group(4), m.group(5)
                    break
        except Exception:
            pass
    elapsed = round(time.time() - JOB["t0"], 1) if JOB.get("t0") else 0
    speed = round(done / elapsed, 2) if elapsed > 2 and done else 0
    eta = round((total - done) / speed) if speed and total > done else 0
    return jsonify({"running": running, "done": done, "total": total,
                    "cur_file": cur_file, "cur_ms": cur_ms, "cur_tag": cur_tag,
                    "elapsed": elapsed, "speed": speed, "eta": eta,
                    "tail": tail, "code": (p.poll() if p else None),
                    "cancelled": bool(JOB.get("cancelled"))})


REFUSE = {"running": False, "done": 0, "total": 0, "cur": "", "items": [], "error": "",
          "events": [], "t0": 0, "cancelled": False}
REFUSE_CANCEL = threading.Event()
REFUSE_CHILD = None


def _ev(text, kind="info"):
    REFUSE["events"].append({"t": time.strftime("%H:%M:%S"), "text": text, "kind": kind})
    if len(REFUSE["events"]) > 200:
        REFUSE["events"] = REFUSE["events"][-200:]


def record_id(record):
    from proofdata import record_id as get_record_id
    return get_record_id(record)


def icon_name(record):
    from proofdata import icon_name as recorded_name
    return recorded_name(record) or f"{safe_name(record.get('名称') or record_id(record))}.png"


def _max_results(ids, by_id, mode, size, worker, batch_size):
    for offset in range(0, len(ids), batch_size):
        if REFUSE_CANCEL.is_set():
            return
        group = ids[offset:offset + batch_size]
        jobs, results = {}, {}
        for i, entry_id in enumerate(group):
            record = by_id.get(entry_id)
            if not record:
                results[i] = {"error": "数据中没有这一项"}
                continue
            try:
                source, blob = originals.read(record)
            except originals.Unavailable as exc:
                results[i] = {"error": str(exc), "source_unavailable": True}
                continue
            layout = TPL_KEYS[tpl_key_of(record)]
            if layout == "A":
                results[i] = {"error": "初见弹窗仅识别文案"}
            else:
                jobs[i] = {"file": str(source), "layout": layout,
                           "digest": record.get("原图摘要") or hashlib.sha256(blob).hexdigest()}
        if jobs:
            REFUSE["cur"] = group[next(iter(jobs))]
            try:
                batch = worker.request({"batch": list(jobs.values()), "mode": mode, "size": size})["items"]
                results.update(zip(jobs, batch, strict=True))
            except Exception as exc:
                results.update((i, {"error": str(exc)}) for i in jobs)
        for i, entry_id in enumerate(group):
            yield offset + i + 1, entry_id, results[i]


def _refuse_worker(ids, mode=DEFAULT_FUSION_MODE, size=DEFAULT_OUTPUT_SIZE):
    global REFUSE_CHILD
    import dataset
    try:
        raw = dataset.load()
        by_id = {record_id(r): r for r in raw["details"]}
        backup_name = None
        failures = []
        parallel = bool(load_cfg().get("parallel3", True))
        keys = MODES[mode]
        plan = plan_inference(keys, adapter_snapshot(), ram=available_ram_mib()) if parallel and len(keys) > 1 else None
        batch_size = GPU_ROTATION_BATCH if plan and plan.rotate_gpu else 1
        with CutoutWorker(resident_gpu=parallel,
                          low_priority=mode == ASSISTED_MODE) as worker:
            with PROCESS_LOCK:
                REFUSE_CHILD = worker.child
                if REFUSE_CANCEL.is_set():
                    worker.child.kill()
            for i, entry_id, result in _max_results(ids, by_id, mode, size, worker, batch_size):
                if REFUSE_CANCEL.is_set():
                    break
                REFUSE["cur"] = entry_id
                r = by_id.get(entry_id)
                if result.get("source_unavailable"):
                    failures.append(result["error"])
                    _ev(f"{entry_id}：{result['error']}", "warn")
                    REFUSE["done"] = i
                    continue
                if backup_name is None:
                    backup_name = dataset.backup()
                try:
                    icon, _, m = decode_cutout(result)
                    file = icon_name(r)
                    if REFUSE_CANCEL.is_set():
                        break
                    dataset.write_icon(icon, dataset.DATA / file)
                    r.update({"图标": file, "cutout": m, "refused_at": time.time(),
                              "max_done": m["method"] == mode and mode.startswith("fuse_")})
                    r.pop("处理错误", None)
                    if m.get("disc_hex"):
                        r["圆盘色"] = m["disc_hex"]
                    REFUSE["items"].append(entry_id)
                    _ev(f"{r.get('名称') or entry_id} 完成 · {m['model_ms']} · {m['providers']}", "ok")
                except Exception as exc:
                    if REFUSE_CANCEL.is_set():
                        break
                    failures.append(str(exc))
                    if r:
                        r["处理错误"] = str(exc)
                    _ev(f"{entry_id}：{exc}", "warn")
                REFUSE["done"] = i
        if backup_name is not None and (REFUSE["done"] or not REFUSE_CANCEL.is_set()):
            dataset.save(raw["details"], raw["captures"], import_id=raw.get("meta",{}).get("import_id",""), source=raw["meta"].get("source", ""),
                         backup_first=False, backup_name=backup_name)
        if REFUSE_CANCEL.is_set():
            _ev("已结束重跑任务", "done")
            return
        if failures:
            REFUSE["error"] = f"{len(failures)} 项失败，已完成 {len(REFUSE['items'])} 项。{failures[0]}"
        _ev(f"完成 {len(REFUSE['items'])} 项，失败 {len(failures)} 项", "done")
    except Exception as exc:
        if not REFUSE_CANCEL.is_set():
            REFUSE["error"] = str(exc)
            _ev(str(exc), "err")
    finally:
        with PROCESS_LOCK:
            REFUSE_CHILD = None
            REFUSE["running"] = False
            REFUSE["cur"] = ""
            _proof_cache["rows"] = None


@app.post("/api/refuse")
def api_refuse():
    d = request.json or {}
    ids = list(dict.fromkeys(d.get("ids") or []))
    mode = d.get("mode") or DEFAULT_FUSION_MODE
    try:
        size = parse_output_size(d)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not ids or mode not in MODES:
        return jsonify({"error": "请选择项目和有效的抠图模式"}), 400
    with PROCESS_LOCK:
        if inference_busy():
            return jsonify({"error": "上一批还在跑"}), 409
        REFUSE_CANCEL.clear()
        REFUSE.update(running=True, done=0, total=len(ids), items=[], error="",
                      events=[], t0=time.time(), cur="", cancelled=False)
        threading.Thread(target=_refuse_worker, args=(ids, mode, size), daemon=True).start()
    return jsonify({"ok": True, "total": len(ids)})


def cancel_refuse():
    with PROCESS_LOCK:
        if not REFUSE["running"]:
            return False
        REFUSE_CANCEL.set()
        REFUSE["cancelled"] = True
        if REFUSE_CHILD:
            REFUSE_CHILD.kill()
        return True


@app.post("/api/refuse/cancel")
def api_refuse_cancel():
    return jsonify({"ok": True, "cancelled": cancel_refuse()})


@app.get("/api/refuse/status")
def api_refuse_status():
    p = REFUSE
    elapsed = round(time.time() - p["t0"], 1) if p.get("t0") else 0
    speed = round(p["done"] / elapsed, 2) if elapsed > 1 and p["done"] else 0
    eta = round((p["total"] - p["done"]) / speed) if speed and p["total"] > p["done"] else 0
    return jsonify({**p, "elapsed": elapsed, "speed": speed, "eta": eta})


EDIT_CANVAS_SIZE = max(OUTPUT_SIZES)


def _row_of(name: str):
    import dataset
    raw = dataset.load()
    for r in raw["details"]:
        if record_id(r) == name:
            return raw, r
    return raw, None


def _fix_source(record):
    _, blob = originals.read(record)
    with Image.open(io.BytesIO(blob)) as original:
        image = original.convert("RGB")
    box = record.get("cutout", {}).get("crop_box") or model_box(image, TPL_KEYS[tpl_key_of(record)])
    return image, box


def _edit_canvas(crop, fill):
    crop.thumbnail((EDIT_CANVAS_SIZE, EDIT_CANVAS_SIZE), Image.LANCZOS)
    canvas = Image.new(crop.mode, (EDIT_CANVAS_SIZE, EDIT_CANVAS_SIZE), fill)
    canvas.paste(crop, ((EDIT_CANVAS_SIZE - crop.width) // 2, (EDIT_CANVAS_SIZE - crop.height) // 2))
    return canvas


def _run_grabcut(crop: Image.Image, points, iters=5, prev_alpha=None):
    """正负点 + GrabCut 重算 alpha，点坐标与编辑画布一致。

    有旧 alpha 时以它为初值（通常已对 95%），点只负责纠正错的地方；
    没有旧 alpha 时才用"整块都可能是主体"的粗暴初值。
    """
    import cv2
    rgb = np.asarray(crop.convert("RGB"))
    h, w = rgb.shape[:2]
    bgr = rgb[:, :, ::-1].copy()

    if prev_alpha is not None:
        pa = np.asarray(prev_alpha.resize((w, h), Image.LANCZOS), np.float32) / 255.0
        mask = np.where(pa > 0.5, cv2.GC_PR_FGD, cv2.GC_PR_BGD).astype(np.uint8)
        mask[0:3, :] = cv2.GC_BGD
        mask[-3:, :] = cv2.GC_BGD
        mask[:, 0:3] = cv2.GC_BGD
        mask[:, -3:] = cv2.GC_BGD
        rect = (3, 3, w - 6, h - 6)
    else:
        # 没有旧 alpha（手动模式）：用前景点的包围盒当 rect，盒内可能是前景、盒外背景
        fgs = [(int(p.get("x", 0)), int(p.get("y", 0))) for p in (points or []) if p.get("fg")]
        if fgs:
            xs, ys = [p[0] for p in fgs], [p[1] for p in fgs]
            mx, my = int(w * 0.12), int(h * 0.12)
            rect = (max(2, min(xs) - mx), max(2, min(ys) - my),
                    min(w - 2, max(xs) + mx), min(h - 2, max(ys) + my))
        else:
            rect = (3, 3, w - 3, h - 3)
        mask = np.full((h, w), cv2.GC_BGD, np.uint8)
        mask[rect[1]:rect[3], rect[0]:rect[2]] = cv2.GC_PR_FGD

    for p in points or []:
        x, y = int(p.get("x", 0)), int(p.get("y", 0))
        x = max(0, min(w - 1, x))
        y = max(0, min(h - 1, y))
        # A finer correction on zoomed-in details should not erase adjacent pixels.
        zoom = p.get("zoom", 1)
        zoom = zoom if zoom in (1, 2, 4, 8) else 1
        radius = max(1, round(w * (5 if p.get("fg") else 7) / (256 * zoom)))
        cv2.circle(mask, (x, y), radius, int(cv2.GC_FGD if p.get("fg") else cv2.GC_BGD), -1)

    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    # Use the same GMM initialization when previewing and saving a manual edit.
    cv2.setRNGSeed(0)
    cv2.grabCut(bgr, mask, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    alpha = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 1.0, 0.0).astype(np.float32)
    return alpha


def _compose(crop, alpha, size=DEFAULT_OUTPUT_SIZE):
    clean = paper_cut(alpha, feather=0.8, fill_holes=False)
    rgba = to_rgba(np.asarray(crop), clean)
    return fit_square(rgba, size, 0.07, return_geometry=True)


def _prev_alpha(record):
    import dataset
    if not record.get("图标"):
        return None
    p = dataset.DATA / icon_name(record)
    meta = record.get("cutout") or {}
    if not p.is_file() or "geometry" not in meta or "crop_box" not in meta:
        return None
    with Image.open(p) as image:
        alpha = image.convert("RGBA").getchannel("A")
    if not meta.get("edit_canvas"):
        return align_icon_alpha(alpha, meta, EDIT_CANVAS_SIZE)
    old_size = meta.get("edit_canvas_size", 256)
    mask = align_icon_alpha(alpha, {**meta, "crop_box": [0, 0, old_size, old_size]}, old_size)
    if old_size == EDIT_CANVAS_SIZE:
        return mask
    x0, y0, x1, y1 = meta["crop_box"]
    source_size = x1 - x0, y1 - y0
    footprint = Image.new("L", source_size)
    footprint.thumbnail((old_size, old_size), Image.LANCZOS)
    x, y = (old_size - footprint.width) // 2, (old_size - footprint.height) // 2
    area = mask.crop((x, y, x + footprint.width, y + footprint.height))
    return _edit_canvas(area.resize(source_size, Image.BILINEAR), 0)


def _render_fix(record, points, iters, size):
    image, box = _fix_source(record)
    crop = image.crop(box)
    previous = record.get("cutout") or {}
    metadata = {"crop_box": list(map(int, box)), "size": size}
    if previous.get("method") != ASSISTED_MODE:
        canvas = _edit_canvas(crop, (128, 128, 128))
        alpha = _run_grabcut(canvas, points, iters, _prev_alpha(record))
        icon, geometry = _compose(canvas, alpha, size)
        return icon, metadata | {"geometry": geometry, "edit_canvas": True, "edit_canvas_size": EDIT_CANVAS_SIZE}

    import dataset
    with Image.open(dataset.DATA / icon_name(record)) as draft:
        recovered = recover_crop_alpha(draft.convert("RGBA").getchannel("A"), previous)
    prior = np.asarray(recovered, dtype=np.float32) / 255.0
    footprint = Image.new("L", crop.size)
    footprint.thumbnail((EDIT_CANVAS_SIZE, EDIT_CANVAS_SIZE), Image.LANCZOS)
    offset_x = (EDIT_CANVAS_SIZE - footprint.width) // 2
    offset_y = (EDIT_CANVAS_SIZE - footprint.height) // 2
    original_points = [
        ((int(p["x"]) - offset_x) * crop.width / footprint.width,
         (int(p["y"]) - offset_y) * crop.height / footprint.height, bool(p.get("fg")))
        for p in points
    ]
    rgb = np.asarray(crop)
    if original_points:
        alpha, note = refine_assisted(rgb, prior, original_points)
        if note:
            raise ValueError(note)
    else:
        alpha = prior
    layout = TPL_KEYS[tpl_key_of(record)]
    rgb, alpha, corrected = refine_assisted_edges(rgb, alpha, layout, original_points)
    if not (alpha > 0.5).any():
        raise ValueError("精修后没有有效主体，请撤销部分剔除点")
    icon, geometry = fit_square(to_rgba(rgb, alpha), size, 0.07, return_geometry=True)
    return icon, metadata | {"geometry": geometry, "method": ASSISTED_MODE, "providers": {},
                             "refinement": "CPU GrabCut", "edge_refined_pixels": corrected}


@app.get("/api/fix/base/<path:name>")
def api_fix_base(name):
    _raw, r = _row_of(name)
    if not r:
        return "not found", 404
    buf = io.BytesIO()
    try:
        image, box = _fix_source(r)
    except (originals.Unavailable, OSError, Image.DecompressionBombError):
        return "原图不可用，请核对原图或从文件夹找回。", 404
    _edit_canvas(image.crop(box), (128, 128, 128)).save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png")


@app.post("/api/fix/preview")
def api_fix_preview():
    d = request.json or {}
    try:
        size = parse_output_size(d)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    name, pts = d.get("id"), d.get("points") or []
    _raw, r = _row_of(name)
    if not r:
        return jsonify({"error": "找不到这一项"}), 404
    try:
        existing = r.get("cutout") or {}
        if existing.get("method") == ASSISTED_MODE and not pts and existing.get("size") == size:
            import dataset
            return jsonify({"img": "data:image/png;base64," +
                            base64.b64encode((dataset.DATA / icon_name(r)).read_bytes()).decode()})
        icon, _ = _render_fix(r, pts, int(d.get("iters", 5)), size)
        buf = io.BytesIO()
        icon.save(buf, format="PNG")
        return jsonify({"img": "data:image/png;base64,"
                               + base64.b64encode(buf.getvalue()).decode()})
    except originals.Unavailable as exc:
        return jsonify(error=str(exc)), 404
    except Exception as e:
        return jsonify({"error": f"重算失败：{e}"}), 500


@app.post("/api/fix/apply")
def api_fix_apply():
    if REFUSE["running"] or (JOB["proc"] and JOB["proc"].poll() is None):
        return jsonify({"error": "批处理运行中，请稍后应用精修"}), 409
    d = request.json or {}
    try:
        size = parse_output_size(d)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    name, pts = d.get("id"), d.get("points") or []
    raw, r = _row_of(name)
    if not r:
        return jsonify({"error": "找不到这一项"}), 404
    try:
        import dataset
        existing = r.get("cutout") or {}
        if existing.get("method") == ASSISTED_MODE and not pts and existing.get("size") == size:
            icon, metadata = None, existing
        else:
            icon, metadata = _render_fix(r, pts, int(d.get("iters", 5)), size)
        backup_name = dataset.backup()
        filename = icon_name(r)
        dataset.DATA.mkdir(parents=True, exist_ok=True)
        if icon is not None:
            dataset.write_icon(icon, dataset.DATA / filename)
        elif not (dataset.DATA / filename).is_file():
            raise ValueError("找不到半自动草稿，请重新处理")
        new_name = (d.get("new_name") or "").strip()
        r["id"] = record_id(r)
        if new_name:
            r["名称"] = new_name
        r.update({"fixed": True, "图标": filename, "refused_at": time.time(),
                  "cutout": metadata})
        r.pop("处理错误", None)
        dataset.save(raw["details"], raw["captures"], import_id=raw.get("meta",{}).get("import_id",""), source=raw["meta"].get("source", ""),
                     backup_first=False, backup_name=backup_name)
        _proof_cache["rows"] = None
        log(f"人工修 {name} 已保存")
        return jsonify({"ok": True})
    except originals.Unavailable as exc:
        return jsonify(error=str(exc)), 404
    except Exception as e:
        return jsonify({"error": f"保存失败：{e}"}), 500


@app.get("/api/runlog")
def api_runlog():
    n = int(request.args.get("lines", 300))
    p = JOB.get("log")
    if not p or not Path(p).exists():
        return jsonify({"lines": []})
    txt = Path(p).read_text(encoding="utf-8", errors="replace").splitlines()
    return jsonify({"lines": txt[-n:]})


INBOX = ROOT / "wiki截图" / "inbox"


@app.get("/api/inbox")
def api_inbox():
    from capture_watch import watch
    from capture_scope import scope
    paths, serial, message = inbox_files()
    info = watch.report() if request.args.get("details") else dict(muted=watch.muted)
    return jsonify(count=len(paths),serial=serial,message=message,target=scope.label,**info,
                   files=[{"name":p.name,"mtime":int(p.stat().st_mtime)} for p in paths if p.exists()])


def inbox_files():
    from capture_watch import watch
    if watch.ready:
        return watch.snapshot()
    paths = [p for p in INBOX.glob("*") if p.is_file() and p.suffix.lower() in IMG_EXT]
    return sorted(paths,key=lambda p:p.stat().st_mtime),0,""


@app.post("/api/inbox/import")
def api_inbox_import():
    paths, _, _ = inbox_files()
    return jsonify(import_inputs(paths) if paths else {"added":0})


@app.post("/api/bundle/export")
@exclusive_inference
def api_bundle_export():
    """把当前成果打成一个 zip。save=1 时直接存到系统下载目录并返回路径。"""
    import zipfile
    DATA = ROOT / "out" / "wiki_data"
    if not (DATA / "_raw.json").exists():
        return jsonify({"error": "还没有成果可以导出"}), 400
    name = f"wiki成果_{time.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}.zip"
    want_save = bool((request.json or {}).get("save"))
    if want_save:
        dl = Path.home() / "Downloads"
        if not dl.is_dir():
            dl = ROOT / "out"
        out = dl / name
    else:
        out = ROOT / "out" / name
    # 只打当前数据里引用到的图标，别把历史残留一起塞进去
    import dataset
    try:
        import review, proofdata
        with review_api.LOCK:
            edits = proofdata.load_corr()
            raw = review.effective(dataset.load(), edits, proofdata.FIELDS)
            raw["details"] = [r for r in raw["details"] if not r.get("deleted")]
            raw["meta"]["details"] = len(raw["details"])
            raw["meta"]["work_format"] = "1.1"
            game_spaces.stamp(raw["meta"])
            for r in raw["details"]:
                # Informational provenance only. Imports always start a new local review.
                rid = proofdata.record_id(r)
                verified = edits.get("__review", {}).get(rid) == review.revision(r, DATA)
                r.pop("来源已核", None)
                if verified:
                    r["来源已核"] = True
                if "名称" in edits.get(rid, {}):
                    r["名称来源"] = "人工修订"
                if any(k in edits.get(rid, {}) for k in ("类别","学名","尺寸","编号","名称")):
                    r["身份字段已修订"] = True
        dataset.strip_source_paths(raw)
        used = {r["图标"] for r in raw["details"] if r.get("图标")}
        used.update(p["图标"] for row in raw["details"] for p in row.get("证据页",[])
                    if isinstance(p,dict) and dataset.is_icon_name(p.get("图标")) and (DATA/p["图标"]).is_file())
    except (ValueError, TypeError, AttributeError, OSError):
        return jsonify({"error": "成果索引无法读取，请先检查 _raw.json"}), 400
    for icon in used:
        if not dataset.is_icon_name(icon) or not (DATA / icon).is_file():
            return jsonify({"error": f"缺少有效的图标文件：{icon}"}), 400
    try:
        with dataset.atomic_path(out) as temp, zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("_raw.json", json.dumps(raw, ensure_ascii=False, indent=2).encode("utf-8"))
            for icon in sorted(used):
                z.write(DATA / icon, f"icons/{icon}")
    except OSError as exc:
        return jsonify({"error": f"无法写入成果包：{exc}"}), 400
    log(f"导出成果包 {name}（{out.stat().st_size // 1024} KB）")
    if want_save:
        return jsonify({"ok": True, "path": str(out), "size": out.stat().st_size})
    return send_file(out, as_attachment=True, download_name=name)


@app.post("/api/reveal")
def api_reveal():
    """在资源管理器里定位到某个文件。"""
    d = request.json or {}
    p = Path(d.get("path", ""))
    if not p.exists():
        return jsonify({"error": "文件不存在"}), 404
    try:
        import subprocess
        subprocess.Popen(["explorer", "/select,", str(p)])
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/bundle/import")
@exclusive_inference
def api_bundle_import():
    """导入成果包：解压到 out/wiki_data，旧数据先备份。"""
    import zipfile
    import dataset
    d = request.json or {}
    enc = d.get("data") or ""
    if not enc:
        return jsonify({"error": "没有文件"}), 400
    try:
        blob = base64.b64decode(enc.split(",")[-1], validate=True)
        n = dataset.import_bundle(io.BytesIO(blob), allow_unmarked=d.get("claim") is True)
    except game_spaces.LegacyTransfer as exc:
        return jsonify(error=str(exc), unmarked=True), 409
    except zipfile.BadZipFile:
        return jsonify({"error": "成果包不是有效的 ZIP，或压缩内容已损坏"}), 400
    except (ValueError, OSError, TypeError, AttributeError, RuntimeError) as exc:
        return jsonify({"error": f"成果包导入失败：{exc}"}), 400
    _proof_cache["rows"] = None
    log(f"导入成果包：{n} 张图标")
    return jsonify({"ok": True, "icons": n})


NCFG = ROOT / "out" / "notify_config.json"


@app.get("/api/gpu-budget")
def api_gpu_budget():
    adapters = [a for a in adapter_snapshot() if a.dedicated_mib >= 2048 and a.free_mib is not None]
    selected = healthy_inference_adapter(adapters)
    adapter = selected or max(adapters, key=lambda a: a.free_mib - memory_reserve(a), default=None)
    gpu = None
    if adapter is not None:
        reserve = memory_reserve(adapter)
        gpu = {"name": adapter.name, "free_mib": adapter.device_free_mib, "total_mib": adapter.dedicated_mib,
               "reserve_mib": reserve, "usable_mib": max(0, adapter.free_mib - reserve),
               "shared_mib": adapter.shared_mib}

    try:
        import onnxruntime as ort
        directml = "DmlExecutionProvider" in ort.get_available_providers()
    except (ImportError, OSError):
        directml = False

    parallel = bool(load_cfg().get("parallel3", True))
    ram = available_ram_mib()
    model_budgets, model_peaks = model_memory_profile(adapter)
    methods = {}
    for mode, keys in (MODES | {"manual": ()}).items():
        cpu_only = mode in (ASSISTED_MODE, "manual")
        budgets = [] if cpu_only else [model_budgets[key] for key in keys]
        needed = max(budgets, default=0)
        if cpu_only:
            status, detail = "cpu", "CPU"
        elif len(keys) > 1 and not parallel:
            status, detail = "cpu", "融合已设为 CPU"
        elif not directml:
            status, detail = "unknown", "DirectML 不可用，走 CPU"
        elif adapter is None:
            status, detail = "unknown", "无法读取显存余量，走 CPU"
        else:
            plan = plan_inference(keys, [adapter], ram=ram)
            if len(plan.gpu_models) == len(keys):
                status = "ready"
                detail = "GPU 全程 · 模型分批轮换" if plan.rotate_gpu else "GPU 可用"
            else:
                detail = "GPU + CPU" if plan.gpu_models else "走 CPU"
                if gpu["usable_mib"] < needed:
                    status, detail = "low", f"显存不足 · {detail}"
                elif adapter.shared_mib is None:
                    status, detail = "unknown", "无法读取共享显存，走 CPU"
                elif adapter.shared_mib >= SHARED_GPU_LIMIT_MIB:
                    status, detail = "low", "共享显存占用过高，走 CPU"
                else:
                    status, detail = "cpu", f"系统内存限制 · {detail}"
        methods[mode] = {"required_mib": needed, "resident_mib": sum(budgets), "peak_mib": model_peaks.get(mode),
                         "status": status, "detail": detail}

    threads = ocr_thread_budget(True, "auto", "single_ben2", os.cpu_count(), ram)
    response = jsonify({"gpu": gpu, "methods": methods,
                        "fast_ocr": {"ram_mib": ram, "threads": threads,
                                     "buffers": allow_ocr_buffers(threads, ram)}})
    response.headers["Cache-Control"] = "no-store"
    return response


def config_revision(value):
    data = json.dumps(value, sort_keys=True).encode("utf8")
    return hashlib.sha256(data).hexdigest()


def config_reply(payload, state):
    response = jsonify(payload)
    response.set_etag(config_revision(state))
    response.cache_control.no_store = True
    return response


def stale_config(state):
    # Older callers do not send a precondition. The two settings panels always do.
    return "If-Match" in request.headers and not request.if_match.contains(config_revision(state))


def config_conflict():
    return jsonify(ok=False, error="设置已在其他窗口更改。请重新打开设置核对后再试。"), 412


def preference(key, field, default):
    with INPUT_LOCK:
        current = read_config(CONFIG)
        cfg = current or {}
        value = cfg.get(key, default)
        if type(value) is not type(default) or (field == "view" and value not in ("desk", "grid")):
            value = default
        state = {field: value}
        if current is None:
            state["damaged"] = True
        if request.method == "GET":
            return config_reply(state, state)
        body = request.get_json(silent=True) or {}
        if set(body) != {field} or type(body[field]) is not type(default):
            return jsonify(ok=False, error="设置格式无效"), 400
        if field == "view" and body[field] not in ("desk", "grid"):
            return jsonify(ok=False, error="请选择三栏工作台或整批缩略图"), 400
        if stale_config(state):
            return config_conflict()
        cfg[key] = body[field]
        backup = save_cfg(cfg)
        state = {field: body[field]}
        return config_reply(dict(state, ok=True, backup=backup), state)


@app.route("/api/review-view", methods=["GET", "POST"])
def review_view():
    return preference("review_view", "view", "desk")


@app.route("/api/parallel", methods=["GET", "POST"])
def api_parallel():
    return preference("parallel3", "parallel3", True)


@app.route("/api/layout", methods=["GET", "POST"])
def api_layout():
    return preference("museum_default", "museum", False)


@app.post("/api/log/export")
def api_log_export():
    """Only numeric diagnostics. Neither local paths nor raw exception text are shareable."""
    try:
        return export_diagnostics()
    except OSError:
        return jsonify(ok=False, error="日志导出失败。请检查日志读取权限、下载目录和可用空间后重试。"), 503


def export_diagnostics():
    import zipfile
    from dataset import atomic_path
    # Resolve the base as well as the file: Windows TEMP may use a short 8.3 name.
    out = ROOT / "out"
    if out.is_symlink() or out.is_junction():
        return jsonify(ok=False, error="日志目录是链接，已取消导出"), 403
    directory = out.resolve()
    files = [directory / name for name in ("gui.log", "gui_run.log")]
    files = [f for f in files if not f.is_symlink() and f.is_file() and f.resolve().parent == directory]
    if not files:
        return jsonify({"error": "还没有日志文件"}), 404
    dst = Path.home() / "Downloads" / ("cutout-log_"+uuid4().hex[:12]+".zip")
    dst.parent.mkdir(exist_ok=True)
    diagnostics = {}
    for path in files:
        with path.open("rb") as f:
            f.seek(max(0,path.stat().st_size-4*1024*1024))
            lines = f.read().decode("utf-8","replace").splitlines()
        diagnostics[path.name] = dict(bytes=path.stat().st_size, tail_lines=len(lines),
            failures=sum("失败" in s or "ERROR" in s for s in lines),
            elapsed_ms=[int(m[1]) for s in lines if (m:=re.match(r"^\[\d+/\d+\] (\d{1,9})ms ",s))][-1000:])
    with atomic_path(dst) as tmp, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("diagnostics.json", json.dumps(diagnostics))
    return jsonify({"ok": True, "path": str(dst),
                    "size": dst.stat().st_size})


CAPTURE_FIELDS = {"hotkey", "x", "y", "watch_folder", "target_only", "stable", "mute_tips"}


def capture_fields(value):
    if value is None:
        return dict(damaged=True, target_only=True)
    return {k: value[k] for k in CAPTURE_FIELDS if k in value}


@app.get("/api/settings")
def api_settings_get():
    settings = capture_fields(read_config(NCFG, capture=True))
    return config_reply(settings, settings)


@app.post("/api/settings")
def api_settings_set():
    from capture_scope import scope
    d = request.get_json(silent=True)
    if not d or set(d) - CAPTURE_FIELDS - {"reset_target"} or any(
            type(d[k]) is not bool for k in ("stable", "mute_tips", "target_only", "reset_target") if k in d):
        return jsonify(error="截图设置格式无效"), 400
    if any(d.get(k) is not None and (type(d[k]) is not int or not -2**31 <= d[k] < 2**31) for k in ("x", "y")):
        return jsonify(error="提示窗位置无效"), 400
    if "hotkey" in d and (not isinstance(d["hotkey"], str) or not re.fullmatch(
            r"(?i)(?:(?:ctrl|alt|win|shift)\+)*[a-z0-9]", d["hotkey"])):
        return jsonify(error="请使用组合键加单个字母或数字"), 400
    if "watch_folder" in d:
        path = d["watch_folder"]
        if not isinstance(path, str) or "\x00" in path:
            return jsonify(error="目录格式无效"), 400
        if path and not (Path(path).is_absolute() and Path(path).is_dir() and game_spaces.allowed(path, tree=True)):
            return jsonify(error="请选择有效的本地图片目录"), 400
    with capture_update(NCFG):
        cur = read_config(NCFG, capture=True)
        if stale_config(capture_fields(cur)):
            return config_conflict()
        if cur is None:
            cur = dict(target_only=True)
        reset = d.get("reset_target") or ("target_only" in d and d["target_only"] != cur.get("target_only", False))
        cur.update({k: v for k, v in d.items() if k in CAPTURE_FIELDS})
        backup = write_config(NCFG, cur, capture=True)
        if reset:
            scope.reset()
        settings = capture_fields(cur)
        return config_reply(dict(ok=True, config=settings, backup=backup), settings)


@app.post("/api/notify/preview")
def api_notify_preview():
    """让悬浮提示窗弹一次，方便现场调位置/看效果。"""
    try:
        from urllib.request import urlopen
        urlopen("http://127.0.0.1:7861/preview", timeout=1.0).read()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": f"提示窗没启动：{e}"}), 500


@app.post("/api/inbox/open")
def api_inbox_open():
    try:
        INBOX.mkdir(parents=True, exist_ok=True)
        os.startfile(str(INBOX))       # 打开资源管理器，方便清理截图
        return jsonify({"ok": True, "path": str(INBOX)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/calib/base")
def api_calib_base():
    """Prefer the user-selected queue item. The client also accepts an unsaved local image."""
    key = request.args.get("tpl", "v2")
    try:
        info = calibration.preview(ROOT, key)
    except (OSError, ValueError, RecursionError):
        return jsonify(error="版式或校准记录无效，未修改文件。请检查 out/calib 中的副本"), 400
    with INPUT_LOCK:
        src = Path(IMAGES[0]["file"]) if IMAGES else None
    if src is not None:
        try:
            with Image.open(src) as original:
                w, h = original.size
                original.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                original.convert("RGB").save(buf, format="PNG")
                info.update(w=w, h=h, img="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return jsonify(info)


@app.post("/api/pickfolder")
def api_pickfolder():
    """弹出系统原生文件夹选择框。"""
    ps = ("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
          "Add-Type -AssemblyName System.Windows.Forms; "
          "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
          "$d.Description = '选择截图文件夹'; $d.ShowNewFolderButton = $false; "
          "if ($d.ShowDialog() -eq 'OK') { [Console]::WriteLine($d.SelectedPath) }")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-Command", ps],
                           capture_output=True, encoding="utf-8", check=True, timeout=300,
                           creationflags=BACKGROUND_CREATION_FLAGS)
        return jsonify({"path": r.stdout.rstrip("\r\n")})
    except (OSError, UnicodeError, subprocess.SubprocessError) as e:
        return jsonify({"error": f"打开对话框失败：{e}"}), 500


LOGFILE = ROOT / "out" / "gui.log"


def log(msg: str) -> None:
    try:
        LOGFILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except Exception:
        pass


@app.get("/api/devlog")
def api_devlog():
    n = int(request.args.get("lines", 120))
    if not LOGFILE.exists():
        return jsonify({"lines": []})
    txt = LOGFILE.read_text(encoding="utf-8", errors="ignore").splitlines()
    return jsonify({"lines": txt[-n:]})


@app.post("/api/folder")
def api_folder():
    d = request.json or {}
    raw = (d.get("path") or "").strip().strip('"')
    p = Path(raw)
    if not raw or not p.exists() or not p.is_dir():
        log(f"folder 失败：{raw}")
        return jsonify({"error": f"目录不存在：{raw}"}), 400
    return jsonify({**import_inputs([p], replace=True), "folder": str(p)})


def valid_input_paths(paths):
    return isinstance(paths, list) and all(isinstance(path, str) and Path(path).is_absolute() for path in paths)


@app.post("/api/inputs")
def api_inputs():
    d = request.json or {}
    paths = d.get("paths")
    if not valid_input_paths(paths):
        return jsonify({"error": "请输入有效的图片或文件夹路径"}), 400
    return jsonify(import_inputs(paths, replace=bool(d.get("replace"))))


@app.post("/api/inputs/rescan")
def api_inputs_rescan():
    return jsonify(rescan_inputs())


@app.delete("/api/inputs/<path:image_id>")
def api_input_remove(image_id):
    with INPUT_LOCK:
        item = BY_ID.get(image_id)
        if not item:
            return jsonify({"error": "图片已不在待处理列表"}), 404
        cfg = load_cfg()
        excluded = set(cfg.get("input_excluded", [])) | {os.path.normcase(item["file"])}
        commit_inputs([it for it in IMAGES if it["id"] != image_id], cfg.get("input_folders", []), sorted(excluded))
        return jsonify({"total": len(IMAGES)})


@app.post("/api/studio/profile")
def studio_profile():
    import studio
    if not request.content_length or request.content_length>65536:
        return jsonify(error="工作流内容过长"),413
    try:
        return jsonify(studio.profiles(ROOT,request.get_json(silent=True)))
    except RuntimeError as exc:
        return jsonify(error=str(exc)),409
    except (ValueError,KeyError,TypeError,RecursionError,OSError):
        return jsonify(error="请检查工作流名称、选区、设置和游戏空间"),400


@app.post("/api/studio/read")
def studio_read():
    from gui import field_api
    import studio
    if not request.content_length or request.content_length>24*1024*1024:
        return jsonify(error="请缩小文字选区"),413
    try:
        with PROCESS_LOCK:
            if inference_busy():
                return jsonify(error="正在处理，请稍后再试"),409
            with field_api.OCR_LOCK:
                return jsonify(studio.read_text(request.files))
    except (ValueError,TypeError,SyntaxError,OSError,RuntimeError,MemoryError,Image.DecompressionBombError):
        return jsonify(error="未读出文字，请手动填写或重新框选"),400


@app.post("/api/studio/import")
def studio_import():
    import studio
    if not request.content_length or request.content_length>studio.LIMIT:
        return jsonify(error="单批上限 64 MiB，请分批加入"),413
    try:
        meta=json.loads(request.form["selection"])
        files=request.files.getlist("subjects")
        if not _plain(UPLOADS):
            raise ValueError("无效的导入目录")
        with PROCESS_LOCK, INPUT_LOCK:
            if inference_busy():
                return jsonify(error="正在处理，请稍后再试"),409
            with studio.stage(meta,files,UPLOADS) as paths:
                cfg=load_cfg()
                images,folders,excluded,info=collect_inputs(
                    paths,existing=IMAGES,folders=cfg.get("input_folders",[]),
                    excluded=cfg.get("input_excluded",[]))
                if info["added"]!=len(paths) or info["errors"]:
                    raise ValueError("不能完整导入")
                commit_inputs(images,folders,excluded)
        return jsonify(**info,total=len(images))
    except FileExistsError:
        return jsonify(error="这批已加入，请核对待处理列表"),409
    except (KeyError,TypeError,ValueError,OSError,RecursionError,SyntaxError,Image.DecompressionBombError):
        return jsonify(error="导入失败，请检查图片和选区、文字长度及可用空间"),400


@app.post("/api/grid/import")
def grid_import():
    if not request.content_length or request.content_length > grid_tiles.MAX_BODY:
        return jsonify(error="单批上限 64 MiB，请分批导入"), 413
    try:
        plan = json.loads(request.form["grid"])
        files = request.files.getlist("tiles")
        if not _plain(UPLOADS):
            return jsonify(error="请检查导入目录"), 400
        with PROCESS_LOCK, INPUT_LOCK:
            if inference_busy():
                return jsonify(error="正在处理，请稍后再试"), 409
            with grid_tiles.stage(plan, files, UPLOADS) as paths:
                cfg = load_cfg()
                images, folders, excluded, info = collect_inputs(
                    paths, existing=IMAGES, folders=cfg.get("input_folders", []),
                    excluded=cfg.get("input_excluded", []))
                if info["added"] != len(paths) or info["errors"]:
                    raise ValueError("未能完整读取所选格子")
                commit_inputs(images, folders, excluded)
        return jsonify(**info, total=len(images))
    except (KeyError, TypeError, ValueError, RecursionError, SyntaxError, Image.DecompressionBombError):
        return jsonify(error="请核对框选、行列和所选格图，排除空白或损坏的图片"), 400
    except FileExistsError:
        return jsonify(error="该批格图已保存，请先检查待处理列表"), 409
    except OSError:
        return jsonify(error="本批未导入，请检查格图、存储空间与写入权限"), 400


@app.post("/api/upload")
def api_upload():
    try:
        paths = json.loads(request.form.get("paths", "[]"))
    except ValueError:
        paths = None
    if not valid_input_paths(paths):
        return jsonify({"error": "导入路径无效"}), 400
    uploads, errors, retained = [], [], set()
    try:
        for f in request.files.getlist("files"):
            if not f.filename:
                continue
            name = safe_name(Path(f.filename).name)
            if Path(name).suffix.lower() not in IMG_EXT:
                errors.append(f"{name}：不支持此文件格式")
                continue
            parent = UPLOADS / uuid4().hex
            try:
                parent.mkdir(parents=True)
                dst = parent / name
                uploads.append(dst)
                f.save(dst)
                paths.append(str(dst))
            except (OSError, ValueError) as exc:
                errors.append(f"{name}：保存失败（{exc}）")
        with INPUT_LOCK:
            reply = import_inputs(paths, replace=request.form.get("replace") == "1", errors=errors)
            retained = {it["file"] for it in IMAGES}
    finally:
        for path in uploads:
            if str(path.resolve()) not in retained:
                try:
                    path.unlink(missing_ok=True)
                    path.parent.rmdir()
                except OSError as exc:
                    log(f"清理导入失败的图片：{exc}")
    return jsonify(reply)


@app.post("/api/run")
@exclusive_inference
def api_run():
    d = request.json or {}
    it = BY_ID.get(d.get("image"))
    if not it:
        return jsonify({"error": "未知图片"}), 400
    box = d.get("box")
    try:
        size = parse_output_size(d, "out_size")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        icon, alpha, m = compute(it, [int(round(v)) for v in box] if box else None,
                                 d.get("mode", DEFAULT_FUSION_MODE), d.get("fill_holes"),
                                 float(d.get("feather", 0.8)), size)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"icon": b64_png(icon),
                    "alpha": b64_png(Image.fromarray((alpha * 255).round().astype(np.uint8), "L")),
                    "metrics": m})


@app.post("/api/ocr")
def api_ocr():
    """识别当前截图的文案（详情面板或首次获得弹窗都能处理）。"""
    d = request.json or {}
    it = BY_ID.get(d.get("image"))
    if not it:
        return jsonify({"error": "未知图片"}), 400
    try:
        import pipeline as PL
        with Image.open(it["file"]) as img:
            return jsonify(PL.recognize(img, TPL_KEYS[it["tpl"]]))
    except Exception as e:
        return jsonify({"error": f"识别失败：{e}"}), 500


@app.post("/api/batch")
@exclusive_inference
def api_batch():
    d = request.json or {}
    ids = d.get("ids") or [x["id"] for x in IMAGES]
    mode = d.get("mode", DEFAULT_FUSION_MODE)
    fill_holes = d.get("fill_holes")
    feather = float(d.get("feather", 0.8))
    try:
        out_size = parse_output_size(d, "out_size")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    skip_existing = bool(d.get("skip_existing", True))

    SAVED.mkdir(parents=True, exist_ok=True)
    ok, fail, skip = 0, [], 0
    with CutoutWorker(resident_gpu=bool(load_cfg().get("parallel3", True)),
                      low_priority=mode == ASSISTED_MODE) as worker:
        for iid in ids:
            it = BY_ID.get(iid)
            if not it:
                continue
            target = SAVED / f"{safe_name(it['name'])}.png"
            if skip_existing and target.exists():
                skip += 1
                continue
            try:
                icon, _, _ = compute(it, None, mode, fill_holes, feather, out_size, worker=worker)
                icon.save(target)
                ok += 1
            except Exception as e:
                fail.append(f"{it['name']}: {e}")
    return jsonify({"ok": ok, "skip": skip, "fail": fail[:5], "saved_to": str(SAVED)})


@app.post("/api/save")
def api_save():
    d = request.json or {}
    name = safe_name(d.get("name"))
    data = d.get("png", "")
    if "," not in data:
        return jsonify({"error": "无图像数据"}), 400
    try:
        png = base64.b64decode(data.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(png)) as image:
            if image.format != "PNG" or image.width != image.height or image.width not in OUTPUT_SIZES:
                return jsonify({"error": "请使用 256×256、512×512 或 1024×1024 的 PNG 成品"}), 400
            image.verify()
    except (OSError, ValueError):
        return jsonify({"error": "PNG 图像数据无效"}), 400
    (SAVED / f"{name}.png").write_bytes(png)
    return jsonify({"saved": str(SAVED / f'{name}.png')})
