"""Fetch only the three supported model files. No third-party Python packages required."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import sys
import tempfile
import urllib.request

MODELS = {
    "ben2": (
        "ben2.onnx",
        "https://huggingface.co/PramaLLC/BEN2/resolve/e48a20765fb421d19dcdb0bf3cc61e802ca5ec8f/BEN2_Base.onnx",
        "22cea62108ff53b7ccc20f7a008bf30494228d84b1687f29ecbe76936a998101",
    ),
    "lite": (
        "birefnet_lite_fp16.onnx",
        "https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/resolve/de15b22ba131738a16dff04aab8bdf8dc32e3ac1/onnx/model_fp16.onnx",
        "d39b897ceb16ae654c1731f3dba0cf9b368d9cae74b5a57459b455cc8bfec402",
    ),
    "u2": (
        "u2netp.onnx",
        "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
        "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8",
    ),
}
DIRECTORY = Path(__file__).resolve().parents[1] / "models"


def verify(path: Path, digest: str) -> None:
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != digest:
        raise ValueError(f"SHA-256 不匹配，实际值 {actual}。已有文件不会被替换。")


def prepare(key: str, check: bool) -> None:
    filename, url, digest = MODELS[key]
    dest = DIRECTORY / filename
    if dest.exists() or check:
        verify(dest, digest)
        return
    DIRECTORY.mkdir(exist_ok=True)
    print(f"下载 {filename}…", flush=True)
    with tempfile.TemporaryDirectory(dir=DIRECTORY) as temp:
        partial = Path(temp) / filename
        with urllib.request.urlopen(url, timeout=120) as response, partial.open("xb") as output:
            shutil.copyfileobj(response, output, 1024 * 1024)
        verify(partial, digest)
        if dest.exists():
            verify(dest, digest)
        else:
            partial.rename(dest)


def main() -> int:
    parser = argparse.ArgumentParser(description="下载并校验抠图权重，模型来源与使用条件见 docs/models.md")
    parser.add_argument("--check", action="store_true", help="仅检查本地文件，全程离线")
    parser.add_argument("--only", choices=MODELS, help="只处理指定模型")
    args = parser.parse_args()
    errors = 0
    for key in ([args.only] if args.only else MODELS):
        try:
            prepare(key, args.check)
        except (OSError, ValueError) as exc:
            print(f"{key} 校验失败，{exc}", file=sys.stderr)
            errors += 1
        else:
            print(f"{key} 校验通过")
    return int(errors > 0)


if __name__ == "__main__":
    sys.exit(main())
