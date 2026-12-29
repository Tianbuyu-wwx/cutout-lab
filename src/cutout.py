"""Shared geometry, model selection and finishing for every cutout entry point."""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from calibration import load as load_calibration
from hardware import Adapter, available_ram_mib, video_adapters
from matting import (BiRefNet, _stable_backdrop_rows, border_flood_key, defringe, disc_color, drop_border_blobs,
                     estimate_bg, expand_box, fit_square, flood_disc,
                     fuse_masks, gradient_background, key_gradient_bg, matte, paper_cut,
                     refine_assisted_edges, refine_model_edges, refine_museum_contour,
                     restore_enclosed_museum_detail,
                     restore_museum_broken_edge, tight_box, to_rgba)

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = {key: load_calibration(ROOT, f"v{i}")
             for i, key in enumerate(("A", "C", "B", "D"))}
MODELS = {"ben2": ("ben2.onnx", 1024, False), "lite": ("birefnet_lite_fp16.onnx", 1024, True),
          "u2": ("u2netp.onnx", 320, False)}
SINGLE_MODES = {f"single_{key}": (key,) for key in MODELS}
FUSION_MODES = {f"fuse_{rule}": tuple(MODELS) for rule in ("smart", "vote", "union")}
MODEL_EDGE_MODES = {"single_ben2", "single_lite", *FUSION_MODES}
ASSISTED_MODE = "assist_cpu"
MODES = SINGLE_MODES | FUSION_MODES | {ASSISTED_MODE: ("u2",)}
DEFAULT_FUSION_MODE = "fuse_union"
OUTPUT_SIZES = (256, 512, 1024)
DEFAULT_OUTPUT_SIZE = 512
# DirectML working-set estimates include activations, not just the ONNX weights.
MODEL_BUDGET_MIB = {"ben2": 5120, "lite": 12288, "u2": 768}
# Measured with the shipped models and DirectML on PCI 10DE:2C59:8D41103C.
CALIBRATED_GPU_PCI = (0x10DE, 0x2C59, 0x8D41103C)
CALIBRATED_BUDGET_MIB = {"ben2": 4352, "lite": 12288, "u2": 512}
CALIBRATED_PEAK_MIB = {"single_ben2": 3642, "single_lite": 11336, "single_u2": 355,
                       **dict.fromkeys(FUSION_MODES, 11344)}
GPU_PRIORITY = ("lite", "ben2", "u2")
CPU_CACHE_MIN_MIB = 4096
OCR_BUFFER_MIN_MIB = 6144
PARALLEL_RAM_MIN_MIB = 8192
SHARED_GPU_LIMIT_MIB = 1024
GPU_ROTATION_BATCH = 12


@dataclass(frozen=True)
class InferencePlan:
    gpu_models: tuple[str, ...] = ()
    adapter: Adapter | None = None
    prefetch: int = 0
    overlap_cpu: bool = False
    retain_models: bool = True
    reason: str = ""
    rotate_gpu: bool = False
    prefetch_block: str = ""

    @property
    def device(self):
        return self.adapter.index if self.adapter else None


def ocr_thread_budget(requested, mode, model, processors, available_mib):
    """Reserve at least half the logical CPUs. Keep low-load and unknown hosts conservative."""
    half = max(1, (processors or 2) // 2)
    if requested and mode == "auto" and model != ASSISTED_MODE and (available_mib or 0) >= CPU_CACHE_MIN_MIB:
        return min(8, half)
    return min(2, half)


def allow_ocr_buffers(threads, available_mib):
    return threads > 2 and (available_mib or 0) >= OCR_BUFFER_MIN_MIB


def memory_reserve(adapter):
    return max(2048, adapter.dedicated_mib // 6)


def budget_healthy(adapter):
    return (adapter is not None and adapter.free_mib is not None and adapter.shared_mib is not None and
            adapter.shared_mib < SHARED_GPU_LIMIT_MIB and adapter.free_mib >= memory_reserve(adapter))


def adapter_snapshot():
    try:
        return video_adapters()
    except OSError:
        return []


def healthy_inference_adapter(adapters):
    return max((a for a in adapters if budget_healthy(a)),
               key=lambda a: a.free_mib - memory_reserve(a), default=None)


@cache
def calibrated_directml_runtime():
    try:
        import onnxruntime as ort
        return ort.__version__ == "1.20.1" and "DmlExecutionProvider" in ort.get_available_providers()
    except (ImportError, OSError):
        return False


def model_memory_profile(adapter):
    """Return the admission budgets and matching lab measurements for this adapter."""
    if adapter and adapter.pci_id == CALIBRATED_GPU_PCI and adapter.dedicated_mib >= 15000 and calibrated_directml_runtime():
        return CALIBRATED_BUDGET_MIB, CALIBRATED_PEAK_MIB
    return MODEL_BUDGET_MIB, {}


def plan_inference(keys, adapters, *, cpu=False, fusion_gpu=True, ram=None, cores=1):
    retain = len(keys) == 1 or (ram is not None and ram >= CPU_CACHE_MIN_MIB)
    if cpu or (len(keys) > 1 and not fusion_gpu):
        return InferencePlan(retain_models=retain, reason="已指定 CPU 推理")
    if not adapters:
        return InferencePlan(retain_models=retain, reason="无法读取显卡显存预算")
    if not any(a.device_free_mib is not None and a.dedicated_mib >= 2048 for a in adapters):
        return InferencePlan(retain_models=retain, reason="无法读取独立显存的整卡空闲量")
    adapter = healthy_inference_adapter(adapters)
    if adapter is None:
        return InferencePlan(retain_models=retain, reason="没有满足预算及共享内存条件的显卡")
    remaining = adapter.free_mib - memory_reserve(adapter)
    budgets, _ = model_memory_profile(adapter)
    gpu = tuple(key for key in GPU_PRIORITY if key in keys and budgets[key] <= remaining)
    if not retain:
        gpu = gpu[:1]
    if not gpu:
        return InferencePlan(retain_models=retain, reason="可用显存预算不足以加载所选模型")
    # One decoded screenshot ahead is enough to overlap OCR and bound its RAM use.
    block = ("unknown" if ram is None else "ram" if ram < PARALLEL_RAM_MIN_MIB
             else "cores" if cores < 8 else "")
    parallel = not block
    rotate = sum(budgets[key] for key in gpu) > remaining
    return InferencePlan(gpu, adapter, int(parallel), parallel and len(gpu) < len(keys) and not rotate,
                         retain, rotate_gpu=rotate, prefetch_block=block)


def scale_box(img, box, ref_size):
    sx, sy = img.width / ref_size[0], img.height / ref_size[1]
    return tuple(int(v * (sx if i % 2 == 0 else sy)) for i, v in enumerate(box))


def template_box(img, layout):
    tpl = TEMPLATES.get(layout)
    if tpl and "icon_box" in tpl:
        return scale_box(img, tpl["icon_box"], tpl["ref_size"])
    return 0, 0, *img.size


def model_box(img, layout, box=None):
    tpl = TEMPLATES.get(layout, {})
    if box is None:
        box = template_box(img, layout)
        if layout == "D":
            box = tight_box(img, box)
    x0, y0, x1, y1 = expand_box(box, tpl.get("pad", 0.05), *img.size)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁框没有有效面积")
    return x0, y0, x1, y1


def edge_hits(alpha):
    mask = alpha > 0.55
    return tuple(int(edge.sum()) for edge in (mask[:, 0], mask[0, :], mask[:, -1], mask[-1, :]))


def recover_box(img, box, hits):
    """Give a clipped limb room to reappear, keeping the museum UI out of the crop."""
    x0, y0, x1, y1 = box
    dx = max(24, round((x1 - x0) * 0.21))
    dy = max(24, round((y1 - y0) * 0.17))
    left, top, right, bottom = hits
    return (max(int(img.width * 0.20), x0 - dx) if left >= 3 else x0,
            max(0, y0 - dy) if top >= 3 or left >= 3 or right >= 3 else y0,
            min(int(img.width * 0.88), x1 + dx) if right >= 3 else x1,
            min(int(img.height * 0.73), y1 + dy) if bottom >= 3 else y1)


class Models:
    """Cache the models used by a CLI run or an isolated desktop worker."""

    def __init__(self, *, cpu=False, resident_gpu=True, threads=4):
        self.cpu = cpu
        self.resident_gpu = resident_gpu
        self.threads = threads
        self.cache = {}
        self.devices = {}
        self.plans = {}
        self.gpu_disabled = set()
        self.gpu_error = ""
        self.gpu_shortfall = False
        self.gpu_stop = None
        self.used_devices = set()

    def plan(self, keys):
        if keys not in self.plans:
            adapters = adapter_snapshot() if not self.cpu and (len(keys) == 1 or self.resident_gpu) else []
            self.plans[keys] = plan_inference(keys, adapters, cpu=self.cpu, fusion_gpu=self.resident_gpu,
                                              ram=available_ram_mib(), cores=os.cpu_count() or 1)
        return self.plans[keys]

    def _drop(self, key):
        self.cache.pop(key, None)
        self.devices.pop(key, None)

    def get(self, key, device=-1):
        if key not in self.cache or self.devices[key] != device:
            self._drop(key)
            file, size, logits = MODELS[key]
            model = BiRefNet(ROOT / "models" / file, size, threads=self.threads,
                             device_id=device, logits=logits, strict_device=True)
            self.cache[key], self.devices[key] = model, device
        return self.cache[key]

    def _predict(self, img, box, key, device, pad_ratio, loaded_adapter=None):
        model = self.get(key, device)
        if loaded_adapter is not None and not budget_healthy(self._current_budget(loaded_adapter)):
            raise MemoryError("模型加载后显存余量不足")
        result = matte(img, box, model, pad_ratio=pad_ratio)
        self.used_devices.add("cpu" if device == -1 else "gpu")
        return result

    def _current_budget(self, planned):
        return next((a for a in adapter_snapshot() if (a.index, a.luid) == (planned.index, planned.luid)), None)

    def _stop_gpu(self, reason, *, failure=None):
        self.gpu_error = reason
        self.gpu_stop = "inference" if failure is not None and not isinstance(failure, MemoryError) else "budget"
        for key, device in tuple(self.devices.copy().items()):
            if device != -1:
                self._drop(key)

    def can_prefetch(self, *, ram_mib=None):
        if ram_mib is None:
            ram_mib = available_ram_mib()
        return not self.gpu_error and (ram_mib or 0) >= PARALLEL_RAM_MIN_MIB

    def warm_ben2_gpu(self, plan):
        """Same-image OCR may overlap a warm GPU session, never model loading."""
        return bool(not self.cpu and not self.gpu_error and plan and plan.device is not None
                    and plan.gpu_models == ("ben2",) and not plan.rotate_gpu
                    and "ben2" not in self.gpu_disabled and self.devices.get("ben2") == plan.device
                    and budget_healthy(self._current_budget(plan.adapter)))

    def rotation_batch_size(self, keys):
        if not self.plan(keys).rotate_gpu or self.gpu_error:
            return 1
        return GPU_ROTATION_BATCH if (available_ram_mib() or 0) >= PARALLEL_RAM_MIN_MIB else 4

    def _rotation_slot(self, key, adapter, budgets):
        current = self._current_budget(adapter)
        cold = self.devices.get(key) != adapter.index
        if not cold and budget_healthy(current):
            return current, False
        residents = sorted((k for k, device in self.devices.items() if device != -1),
                           key=budgets.__getitem__, reverse=True)
        for resident in residents:
            if budget_healthy(current) and current.free_mib >= budgets[key] + memory_reserve(current):
                break
            self._drop(resident)
            current = self._current_budget(adapter)
        cold = self.devices.get(key) != adapter.index
        if budget_healthy(current) and (not cold or current.free_mib >= budgets[key] + memory_reserve(current)):
            return current, cold
        return None, cold

    def predict_rotating(self, requests, keys, *, pad_ratio=0):
        """Run one model over the current group before making room for the next."""
        if not requests:
            return []
        plan = self.plan(keys)
        budgets, _ = model_memory_profile(plan.adapter)
        results = [{} for _ in requests]
        for key, device in tuple(self.devices.items()):
            if key not in keys or (device != -1 and (key not in plan.gpu_models or device != plan.device)):
                self._drop(key)
        order = sorted(plan.gpu_models, key=lambda key: self.devices.get(key) != plan.device)
        for key in order:
            if self.gpu_error:
                break
            slot, cold = self._rotation_slot(key, plan.adapter, budgets)
            if slot is None:
                self.gpu_shortfall = True
                # Free this job's reservations before handing this model to the CPU.
                self._drop(key)
                continue
            for index, (img, box) in enumerate(requests):
                try:
                    current = self._current_budget(plan.adapter)
                    if not budget_healthy(current):
                        raise MemoryError("运行时显存余量不足")
                    if cold and current.free_mib < budgets[key] + memory_reserve(current):
                        self.gpu_shortfall = True
                        break
                    results[index][key] = self._predict(img, box, key, plan.device, pad_ratio,
                                                        plan.adapter if cold else None)
                    cold = False
                except Exception as exc:
                    self._stop_gpu(f"{key} 的 GPU 推理中断（{type(exc).__name__}），剩余推理改用 CPU", failure=exc)
                    break
                if not budget_healthy(self._current_budget(plan.adapter)):
                    self._stop_gpu("推理后出现显存压力，剩余推理改用 CPU")
                    break
        keep_cpu = (available_ram_mib() or 0) >= CPU_CACHE_MIN_MIB
        for key in keys:
            for index, (img, box) in enumerate(requests):
                if isinstance(results[index], Exception) or key in results[index]:
                    continue
                try:
                    results[index][key] = self._predict(img, box, key, -1, pad_ratio)
                except Exception as exc:
                    results[index] = exc
            if not keep_cpu and self.devices.get(key) == -1:
                self._drop(key)
        return [result if isinstance(result, Exception) else {key: result[key] for key in keys}
                for result in results]

    def predict(self, img, box, keys, *, pad_ratio=0):
        plan = self.plan(keys)
        if plan.rotate_gpu:
            result = self.predict_rotating([(img, box)], keys, pad_ratio=pad_ratio)[0]
            if isinstance(result, Exception):
                raise result
            return result
        budgets, _ = model_memory_profile(plan.adapter)
        gpu = tuple(key for key in plan.gpu_models if not self.gpu_error and key not in self.gpu_disabled)
        cpu = tuple(key for key in keys if key not in gpu)
        ram = available_ram_mib() or 0
        retain = plan.retain_models and (len(keys) == 1 or ram >= CPU_CACHE_MIN_MIB)
        for key, device in tuple(self.devices.items()):
            if not retain or key not in keys or (device != -1 and (key not in gpu or device != plan.device)):
                self._drop(key)

        def run_gpu():
            results = {}
            for key in gpu:
                current = self._current_budget(plan.adapter)
                if not budget_healthy(current):
                    self._stop_gpu("显存预算无法读取或余量不足，剩余模型改用 CPU")
                    break
                cold = self.devices.get(key) != plan.device
                if cold and current.free_mib < budgets[key] + memory_reserve(current):
                    self.gpu_shortfall = True
                    self.gpu_disabled.add(key)
                    continue
                try:
                    results[key] = self._predict(img, box, key, plan.device, pad_ratio,
                                                 plan.adapter if cold else None)
                except Exception as exc:
                    self._stop_gpu(f"{key} 的 DirectML 推理失败（{type(exc).__name__}），改用 CPU", failure=exc)
                    break
                if not budget_healthy(self._current_budget(plan.adapter)):
                    self._stop_gpu("推理后出现显存压力，剩余模型改用 CPU")
                    break
                if not retain:
                    self._drop(key)
            return results

        def run_cpu(selected):
            results = {}
            for key in selected:
                results[key] = self._predict(img, box, key, -1, pad_ratio)
                if not retain:
                    self._drop(key)
            return results

        # ORT may retry provider creation on CPU. Only overlap sessions already initialized on GPU.
        warm_gpu = all(self.devices.get(key) == plan.device for key in gpu)
        if gpu and cpu and warm_gpu and plan.overlap_cpu and ram >= PARALLEL_RAM_MIN_MIB:
            # Decode before either thread can read the same lazy Pillow image.
            img = img.convert("RGB")
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(run_cpu, cpu)
                results = run_gpu() | pending.result()
        else:
            results = run_gpu()
        # Wait for any CPU worker above before redoing skipped or failed GPU work on CPU.
        results.update(run_cpu(key for key in keys if key not in results))
        return {key: results[key] for key in keys}


def _clean(crop, alpha, layout, disc, *, preserve_model_core=False, background=None):
    alpha, _ = drop_border_blobs(alpha)
    if layout == "B":
        alpha, _, _ = flood_disc(crop, alpha, disc)
    cleared, _ = border_flood_key(crop, alpha, estimate_bg(crop))
    if layout == "D":
        cleared = key_gradient_bg(crop, cleared, background=background)
    if layout != "D" or not preserve_model_core:
        return cleared
    # Strong model support can distinguish a same-colored fin from its backdrop.
    # Keep weak background and gap predictions eligible for color cleanup.
    support = np.clip((alpha - 0.78) / 0.08, 0, alpha)
    return np.maximum(cleared, support)


def refine_assisted(crop, prior, points=()):
    """Use a coarse or saved mask as the seed for a bounded CPU graph cut."""
    height, width = prior.shape
    if min(height, width) < 8:
        return prior, "裁剪区域太小，保留原蒙版"
    factor = min(1.0, 1100 / max(height, width))
    w, h = max(8, round(width * factor)), max(8, round(height * factor))
    reduced = (w, h) != (width, height)
    image = cv2.resize(crop, (w, h), interpolation=cv2.INTER_AREA) if reduced else crop
    a = cv2.resize(prior, (w, h), interpolation=cv2.INTER_LINEAR) if reduced else prior
    mask = np.where(a > 0.36, cv2.GC_PR_FGD, cv2.GC_PR_BGD).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    core = cv2.erode((a >= 0.85).astype(np.uint8), kernel) > 0
    mask[core] = cv2.GC_FGD
    mask[[0, -1], :] = cv2.GC_BGD
    mask[:, [0, -1]] = cv2.GC_BGD
    hints = np.zeros_like(mask)
    for x, y, foreground in points:
        if 0 <= x < width and 0 <= y < height:
            px, py = min(w - 1, int(x * w / width)), min(h - 1, int(y * h / height))
            cv2.circle(hints, (px, py), max(2, round(min(w, h) * 0.008)), 1 if foreground else 2, -1)
    mask[hints == 1] = cv2.GC_FGD
    mask[hints == 2] = cv2.GC_BGD
    if not ((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)).any():
        return prior, "没有有效的前景种子，保留原蒙版"
    if not ((mask == cv2.GC_BGD) | (mask == cv2.GC_PR_BGD)).any():
        return prior, "没有有效的背景种子，保留原蒙版"
    try:
        # The GMM initialization must be reproducible between preview and save.
        cv2.setRNGSeed(0)
        cv2.grabCut(np.ascontiguousarray(image), mask, None, np.zeros((1, 65)), np.zeros((1, 65)),
                    2, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return prior, "图割无法收敛，保留原蒙版"
    visible = (mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)
    before = np.count_nonzero(a > 0.5)
    if not visible.any() or (not points and not 0.72 * before <= visible.sum() <= 1.30 * before):
        return prior, "图割轮廓变化较大，保留原蒙版供校对"
    # Keep the original soft opacity on edges that agree with the graph cut.
    near = cv2.dilate(visible.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    edge = near & ~visible & (a < 0.65)
    result = np.where(visible, np.where(a > 0.5, a, 0.96), np.where(edge, np.minimum(a, 0.45), 0))
    result[hints == 1] = np.maximum(result[hints == 1], 0.96)
    result[hints == 2] = 0
    result = result.astype(np.float32, copy=False)
    return (cv2.resize(result, (width, height), interpolation=cv2.INTER_LINEAR) if reduced else result), ""


def restore_museum_u2_detail(crop, raw, alpha):
    """Recover weak U²-NetP details where the museum background is reliably known."""
    core = alpha > 0.5
    area = int(core.sum())
    if area < 128:
        return alpha, 0
    bg = gradient_background(crop)
    diff = np.linalg.norm(crop.astype(np.float32) - bg[:, None, :], axis=2)
    sides = max(4, crop.shape[1] // 12)
    stable = ((diff[:, :sides] < 20).mean(axis=1) > 0.75) & ((diff[:, -sides:] < 20).mean(axis=1) > 0.75)
    if stable.mean() < 0.80:
        return alpha, 0

    # A missing appendage must have strong color separation and join existing foreground.
    strong = (diff >= 78) & stable[:, None]
    _, labels = cv2.connectedComponents(strong.astype(np.uint8), connectivity=8)
    border = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
    anchored = np.setdiff1d(np.unique(labels[core]), np.union1d(border, [0]))
    missing = np.isin(labels, anchored) & ~core
    _, parts, stats, _ = cv2.connectedComponentsWithStats(missing.astype(np.uint8), connectivity=8)
    large = np.flatnonzero(stats[1:, cv2.CC_STAT_AREA] >= max(24, round(area * 0.005))) + 1
    rescued = np.isin(parts, large) & (raw >= 0.04)
    if not 24 <= rescued.sum() <= 0.20 * area:
        rescued.fill(False)
    if rescued.any():
        reach = cv2.distanceTransform((~rescued).astype(np.uint8), cv2.DIST_L2, 5)
        rescued |= ((reach <= max(2, round(min(raw.shape) * 0.024))) & ~core
                    & (raw >= 0.028) & (diff >= 22) & stable[:, None])

    # Recover enclosed material supported by raw alpha, or by a newly recovered
    # part with strong color separation. Keep transparent holes showing the page.
    _, holes, hole_stats, _ = cv2.connectedComponentsWithStats((~(core | rescued)).astype(np.uint8), connectivity=4)
    border = np.unique(np.concatenate((holes[0], holes[-1], holes[:, 0], holes[:, -1])))
    areas = hole_stats[:, cv2.CC_STAT_AREA]
    small = np.flatnonzero((areas >= 4) & (areas <= area * 0.025))
    near_rescue = cv2.dilate(rescued.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    touching_rescue = set(np.unique(holes[near_rescue]))
    out = np.maximum(alpha, np.where(rescued, np.clip((diff - 9) / 24, 0, 0.98), 0))
    for component in np.setdiff1d(small, np.union1d(border, [0])):
        x, y, w, h, _ = hole_stats[component]
        region = np.s_[y:y + h, x:x + w]
        inside = holes[region] == component
        distance = diff[region][inside]
        if component in touching_rescue and np.median(distance) >= 78:
            minimum = 22
        elif np.median(raw[region][inside]) >= 0.60 and np.median(distance) >= 15:
            minimum = 12
        else:
            continue
        out[region][inside & (diff[region] >= minimum) & stable[region[0], None]] = 0.98
    restored = int(((out > 0.5) & ~core).sum())
    return out.astype(np.float32, copy=False), restored


def restore_card_detail(crop, alpha):
    """Recover weak outlines and enclosed opacity dips on pale cards."""
    bg = estimate_bg(crop)
    r, g, b = bg
    if not (r > 215 and g > 210 and b > 170 and abs(r - g) < 18 and 0 <= g - b < 55):
        return alpha, 0
    solid = (alpha > 0.5).astype(np.uint8)
    radius = min(8, max(2, round(min(alpha.shape) * 0.013)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    closed = cv2.morphologyEx(solid, cv2.MORPH_CLOSE, kernel)
    filled = paper_cut(closed, feather=0, fill_holes=True) > 0.5
    diff = np.linalg.norm(crop.astype(np.float32) - bg, axis=2)
    candidates = filled & (solid == 0) & (diff > 24)
    count = int(candidates.sum())
    solid_area = int(solid.sum())
    if not 0 < count <= solid_area * 0.12:
        candidates.fill(False)
        count = 0

    # Repair only small dips surrounded by high alpha. Real holes reach low
    # alpha, and regions showing the page color can belong to translucent items.
    components, labels, stats, _ = cv2.connectedComponentsWithStats((alpha < 0.94).astype(np.uint8))
    min_alpha = np.ones(components, np.float32)
    min_color_distance = np.full(components, np.inf, np.float32)
    np.minimum.at(min_alpha, labels, alpha)
    np.minimum.at(min_color_distance, labels, diff)
    area = stats[:, cv2.CC_STAT_AREA]
    enclosed = (min_alpha >= 0.65) & (min_color_distance >= 36) & (area >= 4) & (area <= solid_area * 0.018)
    enclosed[np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))] = False
    interior = enclosed[labels]
    count += int(interior.sum())
    if not count:
        return alpha, 0
    out = alpha.copy()
    out[candidates] = np.maximum(out[candidates], np.clip(0.35 + (diff[candidates] - 24) / 35, 0, 0.92))
    out[interior] = 1.0
    return out, count


def _source_alpha(img, layout):
    if layout == "S" and ("A" in img.getbands() or "transparency" in img.info):
        alpha = img.convert("RGBA").getchannel("A")
        if alpha.getextrema()[0] < 255:
            return alpha
    return None


def cutout_images(jobs, engine, *, mode, size=DEFAULT_OUTPUT_SIZE):
    """Use the same per-image finish and edge-retry path for a group of fusion jobs."""
    prepared = {}
    results = [None] * len(jobs)
    for index, (img, layout) in enumerate(jobs):
        try:
            if _source_alpha(img, layout) is None:
                prepared[index] = (img, model_box(img, layout))
        except Exception as exc:
            results[index] = exc
    for index, masks in zip(prepared, engine.predict_rotating(list(prepared.values()), MODES[mode])):
        results[index] = masks
    for index, (img, layout) in enumerate(jobs):
        first = results[index]
        if isinstance(first, Exception):
            continue
        initial_box = prepared[index][1] if index in prepared else None

        def predict(image, box, keys):
            return first if box == initial_box else engine.predict(image, box, keys)

        try:
            results[index] = cutout_image(img, layout, predict, mode=mode, size=size)
        except Exception as exc:
            results[index] = exc
    return results


def museum_coverage(crop, alpha, *, background=None):
    """稳定渐变背景上的高对比区域覆盖率，用作复核提示。"""
    import cv2
    bg = (gradient_background(crop) if background is None else background).astype(np.float32, copy=False)
    diff = np.abs(crop[:, :, 0] - bg[:, None, 0])
    for channel in (1, 2):
        np.maximum(diff, np.abs(crop[:, :, channel] - bg[:, None, channel]), out=diff)
    # 两侧都是背景时才评估。前景贴近裁框的情况交给触框检查。
    margin = max(2, crop.shape[1]//28)
    sides = np.concatenate((diff[:,:margin],diff[:,-margin:]),axis=1)
    if np.mean(sides<22)<.92:
        return None
    contrast = (diff>45).astype("uint8")
    count, labels, stats, _ = cv2.connectedComponentsWithStats(contrast)
    if count<2:
        return None
    areas = stats[:,cv2.CC_STAT_AREA]
    strong = (areas>max(14,areas[1:].max()*.02))
    strong[0] = False
    subject = strong[labels]
    if subject.sum()<128:
        return None
    covered = alpha > .25
    ratio = float(covered[subject].mean())
    # 面积统计会漏掉占比很小的长尾。比较连续对比区域与成品的横纵跨度。
    if not covered.any():
        return 0.
    for dim in (0,1):
        visible=np.flatnonzero(covered.sum(axis=dim)>=2)
        expected=np.flatnonzero(subject.sum(axis=dim)>=3)
        if len(expected)>20 and len(visible)>1:
            span=expected[-1]-expected[0]+1
            if span>32:
                fraction=(min(visible[-1],expected[-1])-max(visible[0],expected[0])+1)/span
                ratio=min(ratio,max(0.,fraction))
    return round(ratio,4)


def cutout_image(img, layout, predict, *, box=None, mode="single_ben2", size=DEFAULT_OUTPUT_SIZE,
                 fill_holes=None, feather=0.8):
    if mode not in MODES:
        raise ValueError(f"未知抠图模式：{mode}")
    if size not in OUTPUT_SIZES or not 0 <= feather <= 10:
        raise ValueError("输出尺寸或羽化参数超出范围")
    crop_box = model_box(img, layout, box)
    initial_box = list(map(int, crop_box))
    keys = MODES[mode]
    runs = {}
    first_hits = (0, 0, 0, 0)
    disc = None
    restored = 0
    edge_metrics = {}
    background = None
    source_alpha = _source_alpha(img, layout)
    if source_alpha is not None:
        crop = np.asarray(img.convert("RGB").crop(crop_box))
        alpha = np.asarray(source_alpha.crop(crop_box), dtype=np.float32) / 255
        if not alpha.any():
            raise ValueError("输入图像完全透明")
        first_hits = edge_hits(alpha)
        method = "source_alpha"
    else:
        runs = predict(img, crop_box, keys)
        if set(runs) != set(keys):
            raise RuntimeError("缺少模型结果：" + ", ".join(sorted(set(keys) - set(runs))))
        first_hits = edge_hits(runs[keys[0]].alpha)
        if layout == "D" and box is None and max(first_hits) >= 3:
            expanded = recover_box(img, crop_box, first_hits)
            if expanded != crop_box:
                crop_box = expanded
                runs = predict(img, crop_box, keys)
                if set(runs) != set(keys):
                    raise RuntimeError("扩框重试时缺少模型结果")
        crop = runs[keys[0]].crop
        if layout == "B":
            x0, y0, x1, y1 = box or template_box(img, layout)
            cx, cy = (x0 + x1) // 2 - crop_box[0], (y0 + y1) // 2 - crop_box[1]
            disc = disc_color(crop, cx, cy, min(x1 - x0, y1 - y0) // 2)
        # All masks use the same source crop. Never reuse medians across
        # pages or from a smaller crop before the edge retry.
        if layout == "D":
            background = gradient_background(crop)
        masks = [_clean(crop, runs[key].alpha, layout, disc, preserve_model_core=key in {"ben2", "lite"},
                        background=background)
                 for key in keys]
        base = fuse_masks(masks, mode.removeprefix("fuse_")) if len(keys) > 1 else masks[0]
        if layout == "D" and mode in {"single_u2", ASSISTED_MODE}:
            base, restored = restore_museum_u2_detail(crop, runs["u2"].alpha, base)
        if mode == ASSISTED_MODE:
            if runs["u2"].provider != "CPUExecutionProvider":
                raise RuntimeError("低负载半自动要求使用 CPU 执行粗分割")
            start = time.perf_counter()
            base, note = refine_assisted(crop, base)
            if layout == "D":
                band = max(2, round(max(base.shape) / 1100) + 1)
                base, debris = drop_border_blobs(base, max_share=0.12, edge_margin=band)
                if debris:
                    edge_metrics["assist_border_debris_pixels"] = debris
            edge_metrics.update(grabcut_ms=round((time.perf_counter() - start) * 1000), assist_note=note)
        if layout == "D" and mode == "single_lite":
            base, restored = restore_museum_broken_edge(crop, runs["lite"].alpha, base)
        fill = layout == "B" if fill_holes is None else fill_holes
        alpha = paper_cut(base, keep_ratio=0.12 if layout == "S" else 0.02,
                          feather=feather, fill_holes=fill, preserve_soft=feather > 0)
        if layout == "S" and fill_holes is None and feather > 0:
            alpha, restored = restore_card_detail(crop, alpha)
        if layout == "D" and mode in {"single_ben2", "single_lite"} and fill_holes is None:
            alpha, filled = restore_enclosed_museum_detail(crop, alpha, background=background)
            restored += filled
        method = mode
    rgb = crop
    if method == ASSISTED_MODE:
        start = time.perf_counter()
        rgb, alpha, corrected = refine_assisted_edges(crop, alpha, layout)
        if feather == 0:
            alpha = (alpha > 0.5).astype(np.float32)
        edge_metrics.update(edge_refined_pixels=corrected, edge_refine_ms=round((time.perf_counter() - start) * 1000))
    elif runs and layout in {"B", "D"}:
        rgb = defringe(crop, alpha, background=background)
    if feather > 0 and method in MODEL_EDGE_MODES:
        start = time.perf_counter()
        support = None
        if method in FUSION_MODES:
            cleaned = dict(zip(keys, masks))
            support = np.maximum(cleaned["ben2"], cleaned["lite"])
        stable = _stable_backdrop_rows(crop, background.astype(np.float32)) if background is not None else None
        rgb, alpha, corrected = refine_model_edges(crop, alpha, rgb, strong_support=support, stable_rows=stable)
        if layout == "D" and fill_holes is None:
            rgb, alpha, edge_metrics["contour_pixels"] = refine_museum_contour(
                crop, alpha, rgb, background=background, stable_rows=stable)
        edge_metrics.update(edge_refined_pixels=corrected, edge_refine_ms=round((time.perf_counter() - start) * 1000))
    if method != "source_alpha" and not (alpha > 0.5).any():
        raise ValueError("未检测到主体，请检查版式或重新框选")
    if layout == "D" and method != "source_alpha":
        coverage = museum_coverage(crop, alpha, background=background)
        if coverage is not None:
            edge_metrics["contrast_coverage"] = coverage
    hits = edge_hits(alpha)
    icon, geometry = fit_square(to_rgba(rgb, alpha), size, 0.07, return_geometry=True)
    trace = {"source_size":list(img.size), "initial_box":initial_box, "final_box":list(map(int,crop_box)),
             "initial_hits":first_hits, "model_hits":{k:edge_hits(v.alpha) for k,v in runs.items()},
             "final_hits":hits,"placement":geometry,"output_size":size}
    return icon, alpha, {"crop_box": list(map(int, crop_box)), "geometry": geometry,
                         "trace":trace,
                         "edge_hits": hits, "initial_edge_hits": first_hits,
                         "method": method, "size": size, "disc_hex": disc, "restored_pixels": restored,
                         "model_ms": {k: round(v.infer_ms) for k, v in runs.items()},
                         "providers": {k: v.provider for k, v in runs.items()}, **edge_metrics}


def recover_crop_alpha(alpha, metadata):
    """Undo the export trim and placement, in original crop coordinates."""
    x0, y0, x1, y1 = metadata["crop_box"]
    w, h = x1 - x0, y1 - y0
    trim = tuple(metadata["geometry"]["trim"])
    placed = tuple(metadata["geometry"]["placed"])
    recovered = alpha.crop(placed).resize((trim[2] - trim[0], trim[3] - trim[1]), Image.BILINEAR)
    crop = Image.new("L", (w, h))
    crop.paste(recovered, trim[:2])
    return crop


def align_icon_alpha(alpha, metadata, size=256):
    """Map the trimmed and scaled export back into its crop's editing canvas."""
    crop = recover_crop_alpha(alpha, metadata)
    crop.thumbnail((size, size), Image.LANCZOS)
    canvas = Image.new("L", (size, size))
    canvas.paste(crop, ((size - crop.width) // 2, (size - crop.height) // 2))
    return canvas
