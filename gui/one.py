"""单模型推理子进程：跑完即退出，确保显存彻底回收。

用法：python gui/one.py <图片路径> "x1,y1,x2,y2" <模型key> <输出目录>
"""
from __future__ import annotations

import json
import base64
import io
import sys
from contextlib import ExitStack, redirect_stdout
from itertools import islice
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from originals import Unavailable, verified_bytes  # noqa: E402
from matting import border_flood_key, drop_border_blobs, estimate_bg  # noqa: E402
from cutout import ASSISTED_MODE, MODES, Models, cutout_image, cutout_images  # noqa: E402


def _run_one(engine, img_path, box, out: Path, key: str):
    with Image.open(img_path) as img:
        res = engine.predict(img, box, (key,), pad_ratio=0.05)[key]
    a = res.alpha
    a, _ = drop_border_blobs(a)
    bg = estimate_bg(res.crop)
    a, _ = border_flood_key(res.crop, a, bg)

    Image.fromarray((a * 255).round().astype(np.uint8), "L").save(out / f"{key}_alpha.png")
    Image.fromarray(res.crop).save(out / f"{key}_crop.png")
    (out / f"{key}.json").write_text(
        json.dumps({"ms": round(res.infer_ms), "provider": res.provider}), encoding="utf-8")


def encode_png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def encode_result(result, engine):
    if isinstance(result, Unavailable):
        return {"error": str(result), "source_unavailable": True}
    if isinstance(result, Exception):
        return {"error": str(result)}
    icon, mask, metrics = result
    if metrics["providers"] and engine.gpu_error:
        metrics["gpu_notice"] = engine.gpu_error
    return {"icon": encode_png(icon), "mask": encode_png(Image.fromarray((mask * 255).round().astype(np.uint8))),
            "metrics": metrics}


def open_request(path, digest):
    if digest:
        try:
            return Image.open(io.BytesIO(verified_bytes(Path(path), digest)))
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise Unavailable("原图已移动或内容有变，已跳过。") from exc
    return Image.open(path)


def serve_batch(engine, jobs, mode, size):
    jobs = iter(jobs)
    responses = []
    while group := list(islice(jobs, engine.rotation_batch_size(MODES[mode]))):
        with ExitStack() as files:
            opened, results = {}, {}
            for i, job in enumerate(group):
                try:
                    image = files.enter_context(open_request(job["file"], job.get("digest")))
                    image.load()
                    opened[i] = (image, job["layout"])
                except Exception as exc:
                    results[i] = exc
            if len(opened) > 1:
                results.update(zip(opened, cutout_images(list(opened.values()), engine, mode=mode, size=size)))
            else:
                for i, (image, layout) in opened.items():
                    try:
                        results[i] = cutout_image(image, layout, engine.predict, mode=mode, size=size)
                    except Exception as exc:
                        results[i] = exc
            responses.extend(encode_result(results[i], engine) for i in range(len(group)))
    return {"items": responses}


def serve_requests():
    engine = Models(cpu="--cpu" in sys.argv, resident_gpu="--no-resident-gpu" not in sys.argv)
    assisted_engine = Models(cpu=True, threads=2)
    replies = sys.stdout
    # ONNX Runtime may emit provider diagnostics on stdout while creating a session.
    with redirect_stdout(sys.stderr):
        for line in sys.stdin:
            original_threads = None
            try:
                request = json.loads(line)
                assisted = request.get("mode") == ASSISTED_MODE
                selected = assisted_engine if assisted else engine
                if assisted:
                    original_threads = cv2.getNumThreads()
                    cv2.setNumThreads(1)
                if "batch" in request:
                    response = serve_batch(selected, request["batch"], request["mode"], request["size"])
                else:
                    with open_request(request.pop("file"), request.pop("digest", None)) as image:
                        response = encode_result(cutout_image(image, request.pop("layout"), selected.predict, **request),
                                                 selected)
            except Exception as exc:
                response = {"error": str(exc)}
            finally:
                if original_threads is not None:
                    cv2.setNumThreads(original_threads)
            print(json.dumps(response), file=replies, flush=True)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--requests":
        serve_requests()
        return
    engine = Models(cpu="--cpu" in sys.argv)
    if len(sys.argv) >= 3 and sys.argv[1] == "--batch":
        # 常驻模式：一次加载模型，连续处理多张，省掉每张重新加载的十几秒
        jobs_path, key = sys.argv[2], sys.argv[3]
        jobs = json.loads(Path(jobs_path).read_text(encoding="utf-8"))
        for i, job in enumerate(jobs, 1):
            out = Path(job["out"])
            out.mkdir(parents=True, exist_ok=True)
            try:
                _run_one(engine, job["file"], tuple(job["box"]), out, key)
                print(f"[{i}/{len(jobs)}] ok {Path(job['file']).name}", flush=True)
            except Exception as e:
                print(f"[{i}/{len(jobs)}] FAIL {job.get('name')} {e}", flush=True)
        print("done", flush=True)
        return

    img_path, box_s, key, outdir = sys.argv[1:5]
    box = tuple(int(float(v)) for v in box_s.split(","))
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)

    _run_one(engine, img_path, box, out, key)
    print("ok")


if __name__ == "__main__":
    main()
