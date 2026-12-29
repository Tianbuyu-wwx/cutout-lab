"""BiRefNet 抠图封装：只产出 alpha，RGB 永远取自原图。

设计约束（不可破坏）：
1. 输入是原图的裁切像素，输出 RGB 与裁切像素逐字节相同；
2. 网络只输出掩码，不存在任何生成/重绘路径；
3. 放大只用于喂模型，alpha 会降采样回原尺寸。
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
_RGB_TABLE = np.ascontiguousarray(((np.arange(256, dtype=np.float32)[:, None] / 255.0 - MEAN) / STD).T)


def _model_input(img, dtype):
    """Normalize each byte exactly as before, writing the model's channel order directly."""
    import cv2

    pixels = np.asarray(img)
    if pixels.dtype == np.uint8 and pixels.ndim == 3 and pixels.shape[2] == 3:
        planes = np.empty((3, *pixels.shape[:2]), np.float32)
        try:
            for src, table, dst in zip(cv2.split(pixels), _RGB_TABLE, planes, strict=True):
                if cv2.LUT(src, table, dst=dst) is not dst:
                    break
            else:
                return planes[None].astype(dtype, copy=False)
        except cv2.error:
            pass
    x = pixels.astype(np.float32) / 255.0
    return ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(dtype)


def _rgb_crop(img, box):
    # Crop before conversion only for modes where converting the selected
    # pixels is independent of the rest of the image and any palette.
    if img.mode == "RGB":
        return np.asarray(img.crop(box))
    if img.mode in ("RGBA", "L"):
        return np.asarray(img.crop(box).convert("RGB"))
    return np.asarray(img.convert("RGB").crop(box))


@dataclass
class MatteResult:
    crop: np.ndarray          # (h,w,3) uint8，原图像素，未经任何修改
    alpha: np.ndarray         # (h,w) float32 [0,1]
    crop_box: tuple[int, int, int, int]
    provider: str
    dtype: str
    infer_ms: float


def free_vram_mb() -> int | None:
    """查询当前空闲显存（MB）。查不到返回 None（非 N 卡或无驱动）。"""
    import subprocess

    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        vals = [int(v) for v in out.stdout.replace(",", " ").split() if v.strip().isdigit()]
        return max(vals) if vals else None
    except Exception:
        return None


class VramGuard:
    """显存看门狗：后台盯空闲显存，被游戏/浏览器挤占时让批处理自己停下。

    为什么需要：DirectML 不会在显存不足时体面报错，Windows 直接开始把显存换页到内存，
    表现就是整机卡死。所以在每张图之前主动检查，而不是等它崩。
    """

    def __init__(self, need_mb: int, interval: float = 1.5, floor_ratio: float = 1.05):
        self.need_mb = int(need_mb * floor_ratio)
        self.interval = interval
        self.ok = True
        self.reason = ""
        self._stop = False
        self._thread = None

    def check(self) -> bool:
        free = free_vram_mb()
        if free is None:
            return True
        if free < self.need_mb:
            self.ok = False
            self.reason = f"空闲显存 {free} MB < 需要 {self.need_mb} MB"
            return False
        return True

    def start(self):
        import threading

        def loop():
            while not self._stop:
                if not self.check():
                    return
                time.sleep(self.interval)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop = True


class BiRefNet:
    def __init__(self, model_path: str | Path, size: int = 1024, threads: int = 4,
                 device_id: int | None = None, *, logits: bool | None = None, strict_device=False):
        """device_id: None=自动挑选独显；0/1 强制指定；-1 强制 CPU。

        注意：笔记本常带虚拟显示适配器，DXGI 0 号不一定是独显，
        所以默认先试 1 号再回退 0 号，避免跑到虚拟/核显上。
        """
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.intra_op_num_threads = threads
        so.log_severity_level = 3
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

        path = str(model_path)
        if device_id == -1:
            cands = [["CPUExecutionProvider"]]
        elif device_id is not None:
            if strict_device and "DmlExecutionProvider" not in ort.get_available_providers():
                raise RuntimeError("DirectML 后端不可用")
            cands = [[("DmlExecutionProvider", {"device_id": int(device_id)})]]
            if not strict_device:
                cands.append(["CPUExecutionProvider"])
        else:
            cands = [
                [("DmlExecutionProvider", {"device_id": 1})],
                [("DmlExecutionProvider", {"device_id": 0})],
                [("DmlExecutionProvider", {})],
                ["CPUExecutionProvider"],
            ]

        last = None
        for prov in cands:
            try:
                self.sess = ort.InferenceSession(path, so, providers=prov)
                break
            except Exception as e:  # 该后端不可用，换下一个
                last = e
        else:
            raise RuntimeError(f"无法创建推理会话：{last}")

        self.inp = self.sess.get_inputs()[0]
        self.size = size
        self.dtype = np.float16 if "float16" in self.inp.type else np.float32
        self.logits = logits
        self.adapter = self.sess.get_providers()[0]
        if strict_device:
            if device_id != -1 and self.adapter != "DmlExecutionProvider":
                raise RuntimeError("无法使用所选显卡的 DirectML 后端")
            self.sess.disable_fallback()
        if not isinstance(prov[0], str) and prov[0][0] == self.adapter and "device_id" in prov[0][1]:
            self.adapter += f":{prov[0][1]['device_id']}"

    @property
    def provider(self) -> str:
        return self.adapter

    def warmup(self, rounds: int = 1) -> float:
        dummy = np.zeros((self.size, self.size, 3), np.uint8)
        for _ in range(rounds):
            self.predict(dummy)
        t0 = time.perf_counter()
        self.predict(dummy)
        return (time.perf_counter() - t0) * 1000

    def predict(self, rgb: np.ndarray) -> tuple[np.ndarray, float]:
        """rgb:(h,w,3) uint8 -> alpha:(h,w) float32"""
        h, w = rgb.shape[:2]
        s = max(h, w)
        pad_h, pad_w = s - h, s - w
        padded = np.pad(
            rgb,
            ((pad_h // 2, pad_h - pad_h // 2), (pad_w // 2, pad_w - pad_w // 2), (0, 0)),
            mode="reflect",
        )

        img = Image.fromarray(padded).resize((self.size, self.size), Image.LANCZOS)
        x = _model_input(img, self.dtype)

        t0 = time.perf_counter()
        outs = self.sess.run(None, {self.inp.name: x})
        ms = (time.perf_counter() - t0) * 1000

        best = None
        for o in outs:
            a = np.asarray(o)
            if a.ndim == 4 and a.shape[1] == 1:
                if best is None or a.shape[2] * a.shape[3] > best.shape[2] * best.shape[3]:
                    best = a
        if best is None:
            best = np.asarray(outs[-1])
            if best.ndim == 4 and best.shape[0] == 1:
                best = best[None]

        a = best.reshape(best.shape[-2], best.shape[-1]).astype(np.float32)
        if self.logits is True or (self.logits is None and (a.min() < 0.0 or a.max() > 1.0)):
            a = 1.0 / (1.0 + np.exp(-np.clip(a, -80, 80)))
        a = np.clip(a, 0.0, 1.0)

        a_back = np.asarray(
            Image.fromarray(a).resize((s, s), Image.BILINEAR), np.float32
        )
        a_out = a_back[pad_h // 2: pad_h // 2 + h, pad_w // 2: pad_w // 2 + w]
        return np.clip(a_out, 0.0, 1.0), ms


def expand_box(box, pad_ratio: float, width: int, height: int):
    x0, y0, x1, y1 = [int(v) for v in box]
    px = int((x1 - x0) * pad_ratio)
    py = int((y1 - y0) * pad_ratio)
    return (
        max(0, x0 - px),
        max(0, y0 - py),
        min(width, x1 + px),
        min(height, y1 + py),
    )


def _erode(mask: np.ndarray, r: int = 1) -> np.ndarray:
    out = mask.copy()
    for _ in range(r):
        m = out
        e = m.copy()
        e[1:, :] &= m[:-1, :]; e[:-1, :] &= m[1:, :]
        e[:, 1:] &= m[:, :-1]; e[:, :-1] &= m[:, 1:]
        out = e
    return out


def neutralize_disc(crop: np.ndarray, disc, thresh: float = 20, erode: int = 1):
    """把圆盘底色在"模型输入"里替换成中性灰，输出像素仍取原图。

    思路：模型见过的训练分布是"主体 + 灰底"，而我们这里是"主体 + 彩色圆盘"，
    所以它会把整个盘子当成主体。把盘子换成灰，等于先把规则告诉模型。
    只替换"颜色接近盘色且成片"的区域，细线描边因为有腐蚀保护不会被吃掉。
    """
    if not disc:
        return crop, 0
    cx, cy, r = disc
    h, w = crop.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    d2 = (xx - cx) ** 2 + (yy - cy) ** 2
    inside = d2 <= r * r
    ring = (d2 <= (0.93 * r) ** 2) & (d2 >= (0.70 * r) ** 2)
    if ring.sum() < 80 or inside.sum() < 100:
        return crop, 0

    vals = crop[ring].astype(np.int32)
    q = vals // 8
    keys = q[:, 0] * 4096 + q[:, 1] * 64 + q[:, 2]
    u, c = np.unique(keys, return_counts=True)
    bg = np.median(vals[keys == u[c.argmax()]], axis=0)

    dist = np.linalg.norm(crop.astype(np.float32) - bg, axis=2)
    hit = _erode(inside & (dist < thresh), erode)
    if hit.sum() < 40:
        return crop, 0

    out = crop.copy()
    out[hit] = (128, 128, 128)
    return out, int(hit.sum())


def matte(img: Image.Image, box, model: "BiRefNet", pad_ratio: float = 0.12,
          disc=None, disc_thresh: float = 20) -> MatteResult:
    cb = expand_box(box, pad_ratio, *img.size)
    crop = _rgb_crop(img, cb)

    feed = crop
    n_hit = 0
    if disc:
        cx, cy, r = disc
        feed, n_hit = neutralize_disc(
            crop, (cx - cb[0], cy - cb[1], r), thresh=disc_thresh
        )

    alpha, ms = model.predict(feed)
    res = MatteResult(crop, alpha, cb, model.provider, str(model.dtype), ms)
    res.disc_pixels = n_hit
    return res


def to_rgba(crop: np.ndarray, alpha: np.ndarray) -> Image.Image:
    a8 = (alpha * 255).round().astype(np.uint8)
    return Image.fromarray(np.dstack([crop, a8]), "RGBA")


def rgb_identity_maxdiff(src_rgb: np.ndarray, out: Image.Image) -> int:
    """导出物的 RGB 与原始裁切像素的最大差异，必须为 0。"""
    back = np.asarray(out.convert("RGBA"))
    return int(np.abs(back[..., :3].astype(np.int16) - src_rgb.astype(np.int16)).max())


def rgb_diff(src_rgb: np.ndarray, out: Image.Image, alpha: np.ndarray):
    """返回 (主体内部最大色差, 被改动像素数)。

    反解开在边缘过渡带上，所以主体内部必须仍是 0 差异；
    边缘改动像素数用来衡量"动了多少"。
    """
    back = np.asarray(out.convert("RGBA"))
    diff = np.abs(back[..., :3].astype(np.int16) - src_rgb.astype(np.int16)).max(axis=2)
    solid = alpha >= 0.999
    inner = int(diff[solid].max()) if solid.any() else 0
    return inner, int((diff > 0).sum())


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def drop_border_blobs(alpha: np.ndarray, thresh: float = 0.5, max_share: float = 0.25, *, edge_margin=1):
    """Remove small components that touch an edge of the crop."""
    import cv2

    m = (alpha > thresh).astype(np.uint8)
    total = int(m.sum())
    if not total:
        return alpha, 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    ids = np.unique(np.concatenate((labels[:edge_margin].ravel(), labels[-edge_margin:].ravel(),
                                    labels[:, :edge_margin].ravel(), labels[:, -edge_margin:].ravel())))
    ids = ids[(ids != 0) & (stats[ids, cv2.CC_STAT_AREA] < total * max_share)]
    removed = int(stats[ids, cv2.CC_STAT_AREA].sum())
    if not 0 < removed < total * 0.8:
        return alpha, 0
    return np.where(np.isin(labels, ids), 0, alpha), removed

def sharpen_alpha(alpha: np.ndarray, t0: float = 0.15, t1: float = 0.75) -> np.ndarray:
    """对比拉伸 alpha，把被"半透明化"的细描边推回实心。

    小画布模型的过渡带明显更宽（实测 2284 vs 1555 像素），
    直接合成会让 1–2 px 的深色描边淡到看不见；这里用 smoothstep 收窄过渡带。
    """
    x = np.clip((alpha - t0) / max(1e-6, t1 - t0), 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def paper_cut(alpha: np.ndarray, thresh: float = 0.5, keep_ratio: float = 0.02,
              feather: float = 0.8, fill_holes: bool = True, *, preserve_soft: bool = False) -> np.ndarray:
    """剪纸：取一条闭合外轮廓，轮廓外全透明、轮廓内全部保留。

    步骤 = 取足够大的连通块 -> 填补所有内部空洞 -> 轻微羽化得到 1px 过渡。
    用 OpenCV 实现（纯 Python 的 BFS 在 1000×1000 上要 3 秒）。
    """
    import cv2

    m = (alpha > thresh).astype(np.uint8)
    if not m.any():
        return alpha.copy() if preserve_soft else np.zeros_like(alpha)

    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n <= 1:
        return alpha
    areas = stats[1:, cv2.CC_STAT_AREA]
    biggest = int(areas.max())
    keep = np.zeros(m.shape, np.uint8)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= biggest * keep_ratio:
            keep[lab == i] = 1

    holes = np.zeros_like(keep)
    if fill_holes:
        # 从边框泛洪"非前景"，淹不到的就是内部空洞
        inv = (1 - keep).astype(np.uint8)
        h, w = inv.shape
        pad = np.pad(inv, 1, constant_values=1)
        ff = pad.copy()
        cv2.floodFill(ff, np.zeros((ff.shape[0] + 2, ff.shape[1] + 2), np.uint8), (0, 0), 2)
        holes = (ff[1:-1, 1:-1] == 1).astype(np.uint8)
        keep |= holes

    if preserve_soft:
        # Soft coverage belongs to the original silhouette. Limit it to the
        # neighborhood of retained components so faint detached haze stays out.
        radius = max(1, round(feather * 4))
        near = cv2.dilate(keep, np.ones((2 * radius + 1, 2 * radius + 1), np.uint8))
        out = np.where((near > 0) & (alpha >= 0.025), alpha, 0).astype(np.float32)
        out[holes > 0] = 1.0
        return out

    if feather <= 0:
        return keep.astype(np.float32)

    k = int(max(1, round(feather * 3))) * 2 + 1
    a = cv2.GaussianBlur(keep.astype(np.float32), (k, k), feather,
                         borderType=cv2.BORDER_REPLICATE)
    return np.clip(a, 0.0, 1.0)


def cut_with_contour(inner: np.ndarray, contour: np.ndarray, feather: float = 0.8):
    """轮廓用融合结果定，内部 alpha 用单个模型的原始值。

    这样既能去掉轮廓外的灰雾/重影，又保住了半透明部件（如昆虫翅膀）的通透感。
    """
    region = paper_cut(contour, feather=0.0) > 0.5
    if feather > 0:
        k = int(max(1, round(feather * 3))) * 2 + 1
        xs = np.arange(k) - k // 2
        g = np.exp(-(xs ** 2) / (2 * feather ** 2)); g /= g.sum()
        r = region.astype(np.float32)
        r = np.apply_along_axis(lambda v: np.convolve(v, g, mode="same"), 1, r)
        r = np.apply_along_axis(lambda v: np.convolve(v, g, mode="same"), 0, r)
    else:
        r = region.astype(np.float32)
    r = np.clip(r, 0, 1)
    return np.clip(inner * r, 0, 1)


def fuse_masks(alpha_list, rule: str = "vote"):
    """保留软 Alpha。规则在 0.5 处仍分别对应并集、多数和交集。"""
    st = np.stack(alpha_list)
    if rule == "union":
        return st.max(0)
    if rule == "inter":
        return st.min(0)
    if rule == "vote":
        return np.sort(st, axis=0)[(len(st) - 1) // 2]
    if rule == "smart":
        import cv2

        base = st[0]
        near = cv2.dilate((base > 0.5).astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
        agreement = np.sort(st, axis=0)[(len(st) - 1) // 2]
        return np.maximum(base, np.where(near, agreement, 0))
    raise ValueError(f"未知融合规则：{rule}")


def grow_limited(base: np.ndarray, extra: np.ndarray, max_px: int = 2,
                 thresh: float = 0.5) -> np.ndarray:
    """以 base 为准，只允许在 max_px 像素范围内接收 extra 的补充。

    这样既能补回别的模型看到的触角/翅膀尖，又不会把远处的白边、阴影拖进来。
    """
    b = base > thresh
    e = extra > thresh
    allow = b.copy()
    for _ in range(max_px):
        a = allow.copy()
        a[1:, :] |= allow[:-1, :]; a[:-1, :] |= allow[1:, :]
        a[:, 1:] |= allow[:, :-1]; a[:, :-1] |= allow[:, 1:]
        a[1:, 1:] |= allow[:-1, :-1]; a[:-1, :-1] |= allow[1:, 1:]
        a[1:, :-1] |= allow[:-1, 1:]; a[:-1, 1:] |= allow[1:, :-1]
        allow = a
    return (b | (e & allow)).astype(np.float32)


def mask_metrics(alpha: np.ndarray, thresh: float = 0.5) -> dict:
    import cv2

    m = (alpha > thresh).astype(np.uint8)
    _, _, fg, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    _, labels, bg, _ = cv2.connectedComponentsWithStats(1 - m, connectivity=8)
    connected_to_edge = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
    enclosed = np.setdiff1d(np.arange(1, len(bg)), connected_to_edge)
    return {"band": int(((alpha > 0.05) & (alpha < 0.95)).sum()),
            "blobs": int((fg[1:, cv2.CC_STAT_AREA] >= 15).sum()),
            "holes": int((bg[enclosed, cv2.CC_STAT_AREA] >= 15).sum()),
            "coverage": round(float(m.mean()), 4)}

def disc_color(crop: np.ndarray, cx: int, cy: int, r: int) -> str | None:
    """在圆盘外圈环带取底色，用于给 wiki 输出"等级/品类"字段。"""
    h, w = crop.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    d2 = (xx - cx) ** 2 + (yy - cy) ** 2
    ring = (d2 <= (0.93 * r) ** 2) & (d2 >= (0.70 * r) ** 2)
    if ring.sum() < 80:
        return None
    vals = crop[ring].astype(np.int32)
    q = vals // 8
    k = q[:, 0] * 4096 + q[:, 1] * 64 + q[:, 2]
    u, c = np.unique(k, return_counts=True)
    col = np.median(vals[k == u[c.argmax()]], axis=0).astype(int)
    return "#%02X%02X%02X" % tuple(col)


def flood_disc(crop: np.ndarray, alpha: np.ndarray, hex_color: str,
               tol: float = 38.0, max_ratio: float = 0.72):
    """按圆盘底色从边缘洪水填充剔除圆盘，比让模型自己分可靠得多。

    只在"剔除比例不超过 max_ratio"时生效，防止把同色主体一起删掉。
    返回 (新 alpha, 剔除比例)。
    """
    import cv2
    if not hex_color:
        return alpha, 0.0, np.zeros(alpha.shape, bool)
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return alpha, 0.0, np.zeros(alpha.shape, bool)
    disc = np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], np.float32)

    diff = np.linalg.norm(crop.astype(np.float32) - disc, axis=2)
    near = (diff < tol).astype(np.uint8)
    if near.mean() < 0.03:
        return alpha, 0.0, np.zeros(alpha.shape, bool)

    ff = near.copy()
    hh, ww = near.shape
    mask = np.zeros((hh + 2, ww + 2), np.uint8)
    for x in range(ww):                      # 从四条边往里灌
        for y in (0, hh - 1):
            if ff[y, x] == 1:
                cv2.floodFill(ff, mask, (x, y), 2)
    for y in range(hh):
        for x in (0, ww - 1):
            if ff[y, x] == 1:
                cv2.floodFill(ff, mask, (x, y), 2)

    removed = ff == 2
    ratio = float(removed.mean())
    if ratio > max_ratio:                    # 删太多说明主体和底色同色，放弃
        return alpha, 0.0, np.zeros_like(removed)

    out = alpha.copy()
    out[removed] = 0.0
    return out, ratio, removed


def solidify_outline(crop: np.ndarray, alpha: np.ndarray,
                     dark: int = 145, dilate: int = 2, min_frac: float = 0.02,
                     exclude=None):
    """把物体自带的深色描边补成实心：透明杯子这类，模型常把黑边切成虚线。"""
    import cv2
    gray = crop.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    line = (gray < dark).astype(np.uint8)
    if line.mean() < min_frac:          # 没有明显描边就别动
        return alpha, 0.0
    keep = (alpha > 0.15).astype(np.uint8)
    # 只保留靠近已识别主体的描边，避免把画面里别处的黑线也拉进来
    near = cv2.dilate(keep, np.ones((9, 9), np.uint8))
    line = line & near
    if exclude is not None and exclude.any():
        # 已经被判为"圆盘底色"的区域不能当描边补回来，否则圆盘会复活
        ex = cv2.dilate(exclude.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
        line = line & (~ex)
    if dilate:
        line = cv2.dilate(line, np.ones((dilate * 2 + 1,) * 2, np.uint8))
    out = np.maximum(alpha, line.astype(np.float32))
    return out, float(line.mean())


def defringe(crop: np.ndarray, alpha: np.ndarray, *, background=None):
    """Remove plausible background color from the two-pixel outer transition."""
    import cv2

    a = np.asarray(alpha, np.float32)
    opaque = a >= 0.98
    if opaque.sum() < 10:
        return crop
    visible = (a > 0.025).astype(np.uint8)
    outer = cv2.distanceTransform(visible, cv2.DIST_L2, 5)
    y, x = np.where((visible > 0) & (outer <= 2) & ~opaque)
    if not len(y):
        return crop

    distance, labels = cv2.distanceTransformWithLabels(
        (~opaque).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    fy, fx = np.where(opaque)
    label = labels[y, x] - 1
    valid = (label >= 0) & (label < len(fy)) & (distance[y, x] <= 4)
    y, x, label = y[valid], x[valid], label[valid]
    foreground = crop[fy[label], fx[label]].astype(np.float32)
    observed = crop[y, x].astype(np.float32)
    bg = estimate_bg(crop) if background is None else np.asarray(background, np.float32)
    direction = np.broadcast_to(bg, (crop.shape[0], 3))[y] - foreground
    color_gap = np.sum(direction ** 2, axis=1)
    delta = observed - foreground
    mix = np.sum(delta * direction, axis=1) / np.maximum(color_gap, 1)
    residual = delta - direction * mix[:, None]
    mixed = ((color_gap >= 24 ** 2) & (mix >= 0.08) & (mix <= 1.0) &
             (np.sum(residual ** 2, axis=1) <= np.maximum(8 ** 2, color_gap * 0.12 ** 2)))
    if not mixed.any():
        return crop

    # Subtract the background component while keeping the pixel's other color detail.
    correction = 0.75 * np.minimum(mix, 1 - a[y, x])
    clean = observed[mixed] - direction[mixed] * correction[mixed, None]
    out = crop.copy()
    out[y[mixed], x[mixed]] = np.clip(clean.round(), 0, 255).astype(crop.dtype)
    return out


def _stable_backdrop_rows(crop, row_bg):
    margin = max(2, int(crop.shape[1] * 0.06))
    side_pixels = np.concatenate((crop[:, :margin], crop[:, -margin:]), axis=1)
    error = np.sum((side_pixels - row_bg[:, None, :]) ** 2, axis=2)
    return ((error[:, :margin] <= 16 ** 2).mean(axis=1) >= 0.75) & (
        (error[:, margin:] <= 16 ** 2).mean(axis=1) >= 0.75)


def restore_enclosed_museum_detail(crop: np.ndarray, alpha: np.ndarray, *, background=None):
    """Repair small internal matte holes when they do not show the museum backdrop."""
    import cv2

    subject_area = np.count_nonzero(alpha > 0.5)
    if subject_area < 128:
        return alpha, 0
    if background is None:
        background = gradient_background(crop)
    stable = _stable_backdrop_rows(crop, background)
    if stable.mean() < 0.60:
        return alpha, 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats((alpha < 0.94).astype(np.uint8), connectivity=4)
    border = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
    sizes = stats[:, cv2.CC_STAT_AREA]
    candidates = np.setdiff1d(np.flatnonzero((sizes >= 4) & (sizes <= subject_area * 0.045)),
                              np.union1d(border, [0]))
    recovered = np.zeros_like(alpha, dtype=bool)
    for component in candidates:
        x, y, w, h, _ = stats[component]
        region = np.s_[y:y + h, x:x + w]
        inside = labels[region] == component
        if not stable[y:y + h].all() or alpha[region][inside].min() >= 0.65:
            continue
        error = crop[region] - background[y:y + h, None]
        distance = np.linalg.norm(error[inside], axis=1)
        if distance.min() >= 32 and np.median(distance) >= 54:
            recovered[region] |= inside
    count = int(recovered.sum())
    if not count:
        return alpha, 0
    out = alpha.copy()
    out[recovered] = 1.0
    return out, count


def restore_museum_broken_edge(crop: np.ndarray, raw: np.ndarray, alpha: np.ndarray):
    """Recover a missing strong-color section that joins the museum subject."""
    import cv2

    core = alpha > 0.5
    area = int(core.sum())
    if area < 128:
        return alpha, 0
    background = gradient_background(crop)
    stable = _stable_backdrop_rows(crop, background)
    if stable.mean() < 0.80:
        return alpha, 0
    distance = np.linalg.norm(crop - background[:, None], axis=2)
    strong = (distance >= 72) & stable[:, None]
    _, colors = cv2.connectedComponents(strong.astype(np.uint8), connectivity=8)
    frame = np.unique(np.concatenate((colors[0], colors[-1], colors[:, 0], colors[:, -1], [0])))
    anchored = np.setdiff1d(np.unique(colors[core]), frame)
    missing = np.isin(colors, anchored) & ~core
    _, parts, stats, _ = cv2.connectedComponentsWithStats(missing.astype(np.uint8), connectivity=8)
    size = stats[1:, cv2.CC_STAT_AREA]
    candidates = np.flatnonzero((size >= max(24, 0.012 * area)) & (size <= 0.13 * area)) + 1
    restored = np.zeros_like(core)
    for part in candidates:
        x, y, w, h, _ = stats[part]
        roi = np.s_[y:y + h, x:x + w]
        region = parts[roi] == part
        if (raw[roi][region] >= 0.08).mean() >= 0.16:
            restored[roi] |= region
    if not restored.any() or restored.sum() > 0.13 * area:
        return alpha, 0
    # After confirming the missing section, its darker shading can still be
    # genuine surface. Grow only a few source pixels into contrasting color.
    radius = max(2, min(4, round(min(alpha.shape) / 130)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
    near = cv2.dilate(restored.astype(np.uint8), kernel) > 0
    restored_alpha = np.clip((distance - 36) / 24, 0, 1) * near * stable[:, None]
    result = np.maximum(alpha, restored_alpha).astype(np.float32)
    return result, int(((result > 0.5) & ~core).sum())


def refine_assisted_edges(crop: np.ndarray, alpha: np.ndarray, layout: str, points=()):
    """Correct alpha and foreground color where the edge is mixed with a known backdrop."""
    import cv2

    height, width = alpha.shape
    row_bg = gradient_background(crop).astype(np.float32)
    rgb = defringe(crop, alpha, background=row_bg if layout == "D" else None) if layout in {"B", "D"} else crop
    if min(height, width) < 16:
        return rgb, alpha, 0
    stable = _stable_backdrop_rows(crop, row_bg)
    if stable.mean() < 0.60:
        return rgb, alpha, 0

    # Measured in source pixels, before the result is fitted to the output square.
    radius = float(np.clip(min(height, width) / 175, 4.0, 6.0))
    visible = alpha > 0.025
    outer = cv2.distanceTransform(visible.astype(np.uint8), cv2.DIST_L2, 5)
    foreground_depth = cv2.distanceTransform((alpha >= 0.5).astype(np.uint8), cv2.DIST_L2, 5)
    foreground = (alpha >= 0.90) & (foreground_depth >= radius + 1)
    clear = ~visible & stable[:, None]
    if not foreground.any() or not clear.any():
        return rgb, alpha, 0

    band = visible & (outer <= radius) & stable[:, None]
    if points:
        hints = np.zeros_like(alpha, dtype=np.uint8)
        for x, y, keep in points:
            if 0 <= x < width and 0 <= y < height:
                cv2.circle(hints, (int(x), int(y)), max(4, round(min(height, width) * 0.008) + 2),
                           1 if keep else 0, -1)
        band &= hints == 0
    y, x = np.where(band)
    if not len(y):
        return rgb, alpha, 0

    # Verify the backdrop next to the edge as well as at the sides of the crop.
    # This rejects features next to an unrelated local background, such as a plate.
    bg_distance, bg_labels = cv2.distanceTransformWithLabels(
        (~clear).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    local_bg = crop[clear][bg_labels[y, x] - 1].astype(np.float32)
    verified = (bg_distance[y, x] <= radius + 1) & (
        np.sum((local_bg - row_bg[y]) ** 2, axis=1) <= 30 ** 2)
    y, x, local_bg = y[verified], x[verified], local_bg[verified]
    if not len(y):
        return rgb, alpha, 0

    fg_distance, fg_labels = cv2.distanceTransformWithLabels(
        (~foreground).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    inner = crop[foreground][fg_labels[y, x] - 1].astype(np.float32)
    observed = crop[y, x].astype(np.float32)
    # The page also varies across a row. Use the nearby clear pixel for compositing.
    direction = inner - local_bg
    delta = observed - local_bg
    gap = np.sum(direction ** 2, axis=1)
    coverage = np.sum(delta * direction, axis=1) / np.maximum(gap, 1)
    residual = delta - coverage[:, None] * direction
    mixed = ((fg_distance[y, x] <= 2 * radius + 2) & (gap >= 36 ** 2) &
             (coverage >= -0.06) & (coverage < 0.91) &
             (np.sum(residual ** 2, axis=1) <= np.clip(gap * 0.10 ** 2, 5 ** 2, 13 ** 2)))
    if not mixed.any():
        return rgb, alpha, 0

    # Keep the original contour if color cannot explain the pixel as a mixture.
    y, x = y[mixed], x[mixed]
    coverage = np.clip(coverage[mixed], 0, 1)
    out_alpha = alpha.copy()
    out_alpha[y, x] = np.minimum(alpha[y, x], np.where(coverage < 0.035, 0, coverage))
    clean = observed[mixed] + (1 - coverage[:, None]) * direction[mixed]
    out_rgb = rgb.copy()
    out_rgb[y, x] = np.clip(clean.round(), 0, 255).astype(crop.dtype)
    return out_rgb, out_alpha, len(y)


def refine_model_edges(crop: np.ndarray, alpha: np.ndarray, rgb: np.ndarray, *, strong_support=None,
                       stable_rows=None):
    """Remove locally verified backdrop spill from a model's antialiased contour."""
    import cv2

    height, width = alpha.shape
    if min(height, width) < 16:
        return rgb, alpha, 0
    # Isolated flat patches in a textured backdrop can mimic a color mixture
    # and turn an otherwise smooth model contour into short, uneven notches.
    if stable_rows is None:
        stable_rows = _stable_backdrop_rows(crop, gradient_background(crop).astype(np.float32))
    if stable_rows.mean() < 0.60:
        return rgb, alpha, 0
    radius = float(np.clip(min(height, width) / 180, 3.0, 6.0))
    visible = alpha > 0.025
    depth = cv2.distanceTransform(visible.astype(np.uint8), cv2.DIST_L2, 5)
    hard_depth = cv2.distanceTransform((alpha >= 0.5).astype(np.uint8), cv2.DIST_L2, 5)
    inside = (alpha >= 0.90) & (hard_depth >= radius + 1)
    clear = cv2.erode((~visible & stable_rows[:, None]).astype(np.uint8), np.ones((3, 3), np.uint8),
                      borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    if not inside.any() or not clear.any():
        return rgb, alpha, 0

    # Work with small patches of confirmed transparent pixels. The backdrop can
    # contain several colors across the image, provided the local patch is stable.
    core = alpha >= 0.98
    y, x = np.where(visible & stable_rows[:, None] & (depth <= radius) & (~core | (hard_depth <= 2)))
    if not len(y):
        return rgb, alpha, 0
    distances, labels = cv2.distanceTransformWithLabels(
        (~clear).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    near = distances[y, x] <= radius + 2
    y, x = y[near], x[near]
    by, bx = np.divmod(np.flatnonzero(clear)[labels[y, x] - 1], width)
    del distances, labels
    centers = crop[by, bx].astype(np.float32)
    local_spread = np.maximum.reduce([
        np.sum((crop[by + dy, bx + dx] - centers) ** 2, axis=1)
        for dy, dx in ((-1, -1), (-1, 1), (1, -1), (1, 1))
    ])
    stable = local_spread <= 14 ** 2
    y, x, backdrop = y[stable], x[stable], centers[stable]
    if not len(y):
        return rgb, alpha, 0

    distances, labels = cv2.distanceTransformWithLabels(
        (~inside).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    foreground = crop[inside][labels[y, x] - 1].astype(np.float32)
    observed = crop[y, x].astype(np.float32)
    current = alpha[y, x]
    direction = foreground - backdrop
    delta = observed - backdrop
    gap = np.sum(direction ** 2, axis=1)
    coverage = np.sum(delta * direction, axis=1) / np.maximum(gap, 1)
    residual = delta - coverage[:, None] * direction
    color_match = np.sum(residual ** 2, axis=1) <= np.clip(gap * 0.08 ** 2, 4 ** 2, 12 ** 2)
    if strong_support is not None:
        # An extension added by U²-NetP can be discarded when its source color
        # also matches the adjacent backdrop. Keep contrasting fine details.
        unsupported = strong_support[y, x] < 0.30
        color_match |= unsupported & (np.sum(delta ** 2, axis=1) <= 12 ** 2)
    reliable = ((distances[y, x] <= 2 * radius + 2) & (gap >= 32 ** 2) &
                (coverage >= -0.06) & (coverage < 0.90) & color_match)
    overfilled = reliable & (coverage <= current - 0.06)
    soft = reliable & (current <= 0.55) & (coverage >= 0.12) & (np.abs(coverage - current) <= 0.10)
    if not overfilled.any() and not soft.any():
        return rgb, alpha, 0

    # Smooth the correction rather than the matte. Limit RGB changes to chroma
    # so a mismatched foreground sample cannot brighten the contour.
    y0, x0, y1, x1 = y.min(), x.min(), y.max() + 1, x.max() + 1
    yy, xx = y - y0, x - x0
    field = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.float32)
    estimated = np.clip(coverage, 0, 1)
    field[yy[overfilled], xx[overfilled], 0] = current[overfilled] - estimated[overfilled]
    tinted = (overfilled | soft) & (estimated >= 0.12)
    correction = (1 - estimated[tinted, None]) * direction[tinted]
    luma = correction @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    chroma = (correction - luma[:, None]) * 0.45
    scale = np.maximum(1, np.max(np.abs(chroma), axis=1) / 16)
    field[yy[tinted], xx[tinted], 1:] = chroma / scale[:, None]
    correction = cv2.GaussianBlur(field, (3, 3), 0.72, borderType=cv2.BORDER_CONSTANT)[yy, xx]
    removal = correction[:, 0]
    color_change = correction[:, 1:]
    supported = (removal >= 0.02) | (np.max(np.abs(color_change), axis=1) >= 1)
    if not supported.any():
        return rgb, alpha, 0

    out_alpha = alpha.copy()
    out_alpha[y[supported], x[supported]] = np.maximum(0, current[supported] - removal[supported])
    clean = rgb[y, x].astype(np.float32) + color_change
    out_rgb = rgb.copy()
    out_rgb[y[supported], x[supported]] = np.clip(clean[supported].round(), 0, 255).astype(crop.dtype)
    return out_rgb, out_alpha, int(supported.sum())


def refine_museum_contour(crop, alpha, rgb, *, background=None, stable_rows=None):
    """Estimate subpixel coverage on a clean museum gradient, in source coordinates."""
    import cv2

    if min(alpha.shape) < 32:
        return rgb, alpha, 0
    bg = (gradient_background(crop) if background is None else background).astype(np.float32, copy=False)
    stable = _stable_backdrop_rows(crop, bg) if stable_rows is None else stable_rows
    if stable.mean() < 0.80:
        return rgb, alpha, 0

    # Restrict the search to the existing silhouette. A detached label must
    # never become an object just because it contrasts with the background.
    kernel = np.ones((3, 3), np.uint8)
    hard = (alpha >= 0.5).astype(np.uint8)
    inner = cv2.erode(hard, kernel)
    seeds = (inner > 0) & (alpha >= 0.93)
    if seeds.sum() < 64:
        return rgb, alpha, 0
    band = (cv2.dilate(hard, kernel, iterations=3) > 0) & (inner == 0)
    delta = crop.astype(np.float32) - bg[:, None]
    gap = np.einsum("ijk,ijk->ij", delta, delta)
    clear = (gap <= 8 ** 2) & (alpha < 0.03) & stable[:, None]
    # A patch of matching background on the outer side protects internal
    # highlights, translucent wings and colors shared with the backdrop.
    nearby = cv2.dilate(cv2.erode(clear.astype(np.uint8), kernel), kernel, iterations=5)
    eligible = band & stable[:, None] & (nearby > 0) & (alpha < 0.999)
    if not eligible.any():
        return rgb, alpha, 0
    n, labels = cv2.connectedComponents(((gap >= 16 ** 2) & stable[:, None]).astype(np.uint8))
    attached = np.zeros(n, dtype=bool)
    attached[labels[seeds]] = True
    attached[0] = False
    y, x = np.where(eligible & ((alpha > 0) | attached[labels]))
    if not len(y):
        return rgb, alpha, 0

    attached_label = attached[labels[y, x]]
    # Project C - B onto the nearest interior F - B. Only use the estimate
    # when the observed pixel is consistent with this two-color mixture.
    distance, labels = cv2.distanceTransformWithLabels(
        (~seeds).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    fy, fx = np.where(seeds)
    idx = labels[y, x] - 1
    direction = crop[fy[idx], fx[idx]] - bg[y]
    contrast = np.sum(direction ** 2, axis=1)
    observed = delta[y, x]
    estimate = np.clip(np.sum(observed * direction, axis=1) / np.maximum(contrast, 1), 0, 1)
    error = np.sum((observed - estimate[:, None] * direction) ** 2, axis=1)
    old = alpha[y, x]
    reliable = ((contrast >= 48 ** 2) & (distance[y, x] <= 4.5) &
                (error <= np.clip(contrast * 0.16 ** 2, 7 ** 2, 23 ** 2)))
    # A contrasting rim can have a different color from its interior, e.g.
    # a highlight along a fin. Use local contrast only as a lower bound.
    peak = cv2.dilate(gap, kernel, iterations=2)[y, x]
    rim = attached_label & (gap[y, x] >= 38 ** 2) & (distance[y, x] <= 4.5)
    lower = np.sqrt(gap[y, x] / np.maximum(peak, 1))
    target = np.where(reliable, estimate, old)
    target = np.where(rim, np.maximum(target, lower * 0.86), target)
    target = np.where(gap[y, x] <= 8 ** 2, 0, target)
    # Suppress JPEG ringing. Smooth the change in coverage rather than
    # blurring the original matte, so the interior stays untouched.
    change = np.zeros_like(alpha)
    change[y, x] = np.where((old == 0) & (target < 0.18), 0, target - old)
    smooth = cv2.GaussianBlur(change, (5, 5), 0.90)[y, x]
    adjusted = np.clip(old + smooth, 0, 1)
    # Do not let a neighbor's positive correction bleed across a real gap.
    adjusted = np.where(gap[y, x] <= 8 ** 2, np.minimum(old, adjusted), adjusted)
    adjusted = np.where((old == 0) & (target < 0.12), 0, adjusted)
    changed = (np.abs(adjusted - old) >= 0.015) & ((old > 0) | (adjusted >= 0.06))
    if not changed.any():
        return rgb, alpha, 0
    result = alpha.copy()
    result[y[changed], x[changed]] = adjusted[changed]
    # Reject newly formed islands, including JPEG ringing parallel to an edge.
    n, labels = cv2.connectedComponents((result > 0).astype(np.uint8))
    kept = np.zeros(n, dtype=bool)
    kept[labels[alpha >= 0.5]] = True
    detached = (old == 0) & ~kept[labels[y, x]]
    result[y[detached], x[detached]] = 0
    changed &= ~detached

    # Start from the source RGB, so the previous spill removal is not
    # applied twice. Cap unmixing on a multicolored or uncertain edge.
    clean = np.where(reliable[:, None],
                     crop[y, x] + (1 - estimate[:, None]) * direction,
                     crop[y, x] + observed * np.minimum(0.5, 1 - np.maximum(adjusted, lower)[:, None]))
    out = rgb.copy()
    # A near-zero color distance can also be a real blue highlight.
    # Keep RGB unchanged there unless a color mixture is well supported.
    color = changed & (gap[y, x] > 8 ** 2) & (adjusted < 0.999)
    out[y[color], x[color]] = np.clip(clean[color].round(), 0, 255).astype(np.uint8)
    return out, result, int(changed.sum())


def _rgb_distance(pixels, background):
    # uint8 samples and their per-channel medians are integers or half integers.
    # The sum of three squared differences is therefore exact even in float32.
    background = np.asarray(background)
    if pixels.dtype != np.uint8 or background.dtype not in (np.float32, np.float64):
        return np.linalg.norm(pixels.astype(np.float32) - background, axis=2)
    delta = pixels - background
    squared = np.einsum("ijk,ijk->ij", delta, delta)
    return np.sqrt(squared, out=squared)


def tight_box(img: "Image.Image", box, margin: float = 0.08, thresh: float = 26.0):
    """在模板框内把主体外接框找出来，加一点边距，返回更紧的框。

    背景是渐变（逐行背景色不同）也能用：按行取中位色当该行背景再算差异。
    目的是别让 1180px 的框里主体只占 300px——那会被缩到 1024 时把细缝压没。
    找不到主体就原样返回，不影响稳定性。
    """
    import cv2
    from PIL import Image
    if not isinstance(img, Image.Image):
        img = Image.fromarray(img)
    x0, y0, x1, y1 = (int(v) for v in box)
    crop = _rgb_crop(img, (x0, y0, x1, y1))
    h, w = crop.shape[:2]
    if h < 16 or w < 16:
        return (x0, y0, x1, y1)
    bg = np.median(crop, axis=1, keepdims=True).astype(np.float32)
    d = _rgb_distance(crop, bg)
    m = (d > thresh).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m)
    if n <= 1:
        return (x0, y0, x1, y1)
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    sx, sy, sw, sh = st[i][:4]
    if sw < 40 or sh < 40:
        return (x0, y0, x1, y1)
    # A small central cluster can contain separate subjects on either side.
    # Require both flanks and vertical overlap to avoid absorbing stray UI.
    if sw <= w * 0.23:
        boxes = st[1:]
        left, top, bw, bh, areas = boxes.T
        centers = left + bw / 2
        offset = centers - (sx + sw / 2)
        overlap = np.minimum(top + bh, sy + sh) - np.maximum(top, sy)
        near = ((np.abs(offset) >= .55 * sw) & (np.abs(offset) <= 1.45 * sw)
                & (areas >= .25 * st[i, cv2.CC_STAT_AREA]) & (bh <= 1.25 * sh)
                & (overlap >= .58 * np.minimum(bh, sh)) & (left > 0) & (left + bw < w)
                & (top > 0) & (top + bh < h))
        if (near & (offset < 0)).any() and (near & (offset > 0)).any():
            joined = boxes[near]
            xx = min(sx, int(joined[:, 0].min()))
            yy = min(sy, int(joined[:, 1].min()))
            sw = max(sx + sw, int((joined[:, 0] + joined[:, 2]).max())) - xx
            sh = max(sy + sh, int((joined[:, 1] + joined[:, 3]).max())) - yy
            sx, sy = xx, yy
    mx, my = int(sw * margin), int(sh * margin)
    nx0 = max(x0, x0 + sx - mx)
    ny0 = max(y0, y0 + sy - my)
    nx1 = min(x1, x0 + sx + sw + mx)
    ny1 = min(y1, y0 + sy + sh + my)
    return (nx0, ny0, nx1, ny1)


def gradient_background(crop: np.ndarray, margin: float = 0.06):
    width = max(2, int(crop.shape[1] * margin))
    edges = np.concatenate([crop[:, :width], crop[:, -width:]], axis=1)
    return np.median(edges, axis=1, overwrite_input=True)


def key_gradient_bg(crop: np.ndarray, alpha: np.ndarray, tol: float = 30.0,
                    margin: float = 0.06, floor: float = 0.12, *, background=None):
    """按"每行背景色"把窄缝里的底色压掉。

    万象馆这类背景是上下渐变，整张取一个背景色是不对的，
    所以按行取左右边缘的中位色当该行背景，颜色接近的像素把 alpha 压到很低。
    只动 alpha<0.95 的边缘/缝隙像素，不碰主体内部（alpha=1）。
    """
    h, w = crop.shape[:2]
    if h < 8 or w < 8:
        return alpha
    bg = gradient_background(crop, margin) if background is None else background
    diff = _rgb_distance(crop, bg[:, None, :])
    kill = (diff < tol) & (alpha < 0.95)
    out = alpha.copy()
    out[kill] = np.minimum(out[kill], floor)
    return out


def estimate_bg(crop: np.ndarray, ring: int = 6) -> np.ndarray:
    """从裁切框外圈取"出现次数最多的颜色"作为底色估计。"""
    edges = np.concatenate([
        crop[:ring].reshape(-1, 3), crop[-ring:].reshape(-1, 3),
        crop[:, :ring].reshape(-1, 3), crop[:, -ring:].reshape(-1, 3),
    ]).astype(np.float32)
    q = (edges // 8).astype(np.int32)
    keys = q[:, 0] * 4096 + q[:, 1] * 64 + q[:, 2]
    u, c = np.unique(keys, return_counts=True)
    return np.median(edges[keys == u[c.argmax()]], axis=0)


def decontaminate(crop: np.ndarray, alpha: np.ndarray, bg: np.ndarray,
                  strength: float = 1.0) -> np.ndarray:
    """前景色反解：C_obs = a*F + (1-a)*B  =>  F = (C_obs - (1-a)B)/a

    只对半透明边缘生效，用来消掉"白边/底色污染"。这是数学反解，不是生成。
    """
    a = alpha.astype(np.float32)[..., None]
    c = crop.astype(np.float32)
    f = (c - (1.0 - a) * bg[None, None, :]) / np.maximum(a, 0.05)
    w = np.clip(a * strength, 0.0, 1.0)
    return np.clip(c * (1.0 - w) + f * w, 0, 255).astype(np.uint8)


def border_flood_key(crop: np.ndarray, alpha: np.ndarray, bg: np.ndarray,
                     thresh: float = 26.0) -> tuple[np.ndarray, int]:
    """Clear background-colored regions connected to the crop edges."""
    import cv2

    near = (_rgb_distance(crop, bg) < thresh).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(near, connectivity=4)
    ids = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
    ids = ids[ids != 0]
    removed = int(stats[ids, cv2.CC_STAT_AREA].sum())
    if not 0 < removed <= alpha.size * 0.85:
        return alpha, 0
    return np.where(np.isin(labels, ids), 0, alpha), removed

def palette_of(crop: np.ndarray, alpha: np.ndarray, k: int = 5) -> list:
    """主体主色板（按占比排序），给 wiki 做配色参考。"""
    m = alpha > 0.5
    if m.sum() < 20:
        return []
    px = crop[m].astype(np.int32)
    q = px // 24
    keys = q[:, 0] * 4096 + q[:, 1] * 64 + q[:, 2]
    u, c = np.unique(keys, return_counts=True)
    order = np.argsort(-c)[:k]
    out = []
    for i in order:
        sel = px[keys == u[i]]
        col = np.median(sel, axis=0).astype(int).tolist()
        out.append({"hex": "#%02X%02X%02X" % tuple(col), "share": round(float(len(sel) / m.sum()), 3)})
    return out


def alpha_box(rgba: Image.Image, thresh: int = 8, pad: int = 2):
    a = np.asarray(rgba)[..., 3]
    ys, xs = np.where(a > thresh)
    if len(xs) == 0:
        return (0, 0, rgba.width, rgba.height)
    x0, x1 = max(0, xs.min() - pad), min(rgba.width, xs.max() + 1 + pad)
    y0, y1 = max(0, ys.min() - pad), min(rgba.height, ys.max() + 1 + pad)
    return tuple(map(int, (x0, y0, x1, y1)))


def trim_to_alpha(rgba: Image.Image, thresh: int = 8, pad: int = 2) -> Image.Image:
    return rgba.crop(alpha_box(rgba, thresh, pad))


def fit_square(rgba: Image.Image, size: int, margin: float = 0.06, *, return_geometry: bool = False):
    """按 alpha 边界裁紧，等比缩放并居中放进正方形透明画布。"""
    trim = alpha_box(rgba, pad=1)
    im = rgba.crop(trim)
    inner = int(round(size * (1 - 2 * margin)))
    s = min(inner / im.width, inner / im.height)
    nw, nh = max(1, int(round(im.width * s))), max(1, int(round(im.height * s)))
    im = im.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    x, y = (size - nw) // 2, (size - nh) // 2
    canvas.paste(im, (x, y))
    if return_geometry:
        return canvas, {"trim": trim, "placed": (x, y, x + nw, y + nh)}
    return canvas


def checkerboard(w: int, h: int, cell: int = 8) -> Image.Image:
    yy, xx = np.mgrid[0:h, 0:w]
    m = ((yy // cell) + (xx // cell)) % 2
    base = np.where(m == 0, 235, 200).astype(np.uint8)
    return Image.fromarray(np.dstack([base, base, base]), "RGB")


def composite(rgba: Image.Image, bg: Image.Image) -> Image.Image:
    out = bg.convert("RGB").copy()
    out.paste(rgba, (0, 0), rgba)
    return out
