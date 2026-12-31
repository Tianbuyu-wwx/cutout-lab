"""Build the Windows launcher with the standard library and .NET Framework."""
from pathlib import Path
import argparse
import hashlib
import os
import struct
import subprocess
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP = ROOT / "CutoutLab.exe"
RUNTIME = HERE / "runtime-files.txt"
FILES = """
CutoutLab.exe docs/先看我.txt docs/使用手册.md docs/更新说明.md LICENSE
docs/licenses/SOURCES.md docs/licenses/BEN2.txt docs/licenses/BiRefNet.txt docs/licenses/U2Net.txt docs/licenses/rembg.txt
gui/space_api.py src/game_spaces.py gui/static/spaces.js gui/static/spaces.css
gui/app.py gui/desktop.py gui/one.py gui/processes.py gui/review_api.py
src/calibration.py gui/static/calibration.js gui/static/calibration.css
src/grid_tiles.py gui/static/grid-tiles.js gui/static/grid-geometry.js gui/static/grid-tiles.css
gui/static/recording-samples.js gui/static/recording.js gui/static/recording.css
gui/index.html gui/proof.html gui/static/gpu-budget.css gui/static/gpu-budget.js
gui/library_api.py gui/library_impact.py gui/static/library.css gui/static/library.js
gui/field_api.py src/field_evidence.py src/info_row.py gui/static/field.js gui/static/field.css gui/static/review-timing.js gui/static/edu-pages.js
src/icon_repair.py gui/mask_api.py src/mask_edit.py gui/static/mask.js gui/static/mask.css
gui/static/catalog-map.js gui/static/catalog-map.css
gui/project_api.py src/project_store.py gui/static/projects.js gui/static/projects.css
src/capture_scope.py src/config_io.py src/originals.py
src/version_store.py gui/static/versions.js gui/static/versions.css
gui/asset_api.py src/asset_tools.py gui/static/assets.js gui/static/assets.css
src/library.py src/library_import.py src/image_features.py src/library_match.py src/delivery.py
gui/change_history.py src/task_queue.py gui/static/workspace.css gui/static/workspace.js
src/studio.py gui/static/recipes.js gui/static/recipes.css
src/local_preferences.py gui/static/local-preferences.js gui/static/local-preferences.css
src/title_evidence.py src/title_reread.py src/library_recheck.py src/library_verify.py src/edu_review.py
gui/static/copy-flow.js gui/static/copy-flow.css
src/collaboration.py gui/collaboration_api.py gui/static/collaboration.js gui/static/collaboration.css
gui/static/review.js gui/static/review-guide.js gui/static/studio.js gui/static/studio.css gui/static/cutout.ico
src/classify.py src/dataset.py src/capture_watch.py src/hotkey.py src/notify.py src/journal.py
src/ocr_desc.py src/ocr_museum.py pipeline.py src/proofdata.py src/review.py
src/cutout.py src/matting.py src/hardware.py
models/ben2.onnx models/birefnet_lite_fp16.onnx models/u2netp.onnx
templates/ui00.json templates/ui01.json templates/ui02.json templates/ui03.json
requirements.txt tools/maintenance.ps1
""".split()


def build_launcher():
    ico = ROOT / "gui/static/cutout.ico"
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/optimize+", "/platform:anycpu",
                    "/codepage:65001", "/win32icon:"+str(ico), "/out:"+str(APP),
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", str(HERE / "Launcher.cs")], check=True)
    pe = APP.read_bytes()
    if struct.unpack_from("<H", pe, struct.unpack_from("<I", pe, 60)[0]+24+68)[0] != 2:
        raise ValueError("启动器必须是 Windows 图形程序")


def package_name(name):
    if (not name or name.startswith("/") or ":" in name or "\\" in name
            or any(part in ("", ".", "..") or part.endswith((" ", ".")) for part in name.split("/"))
            or name.lower().endswith((".bat", ".cmd"))):
        raise ValueError(f"无效的发布路径 {name!r}")
    if name == APP.name or name == "docs/先看我.txt":
        return Path(name).name
    return "app/" + name


def build_package(dest):
    checksum = dest.with_suffix(dest.suffix + ".sha256")
    if dest.exists() or checksum.exists():
        raise FileExistsError("请指定新的发行文件名，保留上一版 " + str(dest))
    files = FILES + RUNTIME.read_text(encoding="utf8").splitlines()
    required = {p.relative_to(ROOT).as_posix() for pattern in ("gui/static/*", "gui/*.py", "gui/*.html", "src/*.py")
                for p in ROOT.glob(pattern) if p.is_file()}
    if required.difference(files):
        raise RuntimeError("发布清单缺少文件 " + str(sorted(required.difference(files))))
    if len({package_name(f).casefold() for f in files}) != len(files):
        raise ValueError("发布清单包含重复路径")
    dest.parent.mkdir(exist_ok=True, parents=True)
    tmp = dest.with_suffix(dest.suffix+".part")
    checks = {}
    with zipfile.ZipFile(tmp, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as z:
        for name in files:
            path = (ROOT/name).resolve()
            if not path.is_relative_to(ROOT) or not path.is_file():
                raise ValueError(name)
            if name == "runtime/venv/pyvenv.cfg":
                data = b"home = .\\runtime\\python\r\ninclude-system-site-packages = false\r\nexecutable = .\\runtime\\python\\python.exe\r\n"
            else:
                data = path.read_bytes()
            target = package_name(name)
            checks[target] = hashlib.sha256(data).hexdigest()
            z.writestr(target, data)
        for name in ("out/.keep", "wiki截图/.keep"):
            checks[package_name(name)] = hashlib.sha256(b"").hexdigest()
            z.writestr(package_name(name), b"")
    with zipfile.ZipFile(tmp) as z:
        if z.namelist() != list(checks):
            raise ValueError("压缩包与发布清单不符")
        # Reading each file also checks its ZIP CRC.
        for name, digest in checks.items():
            if hashlib.sha256(z.read(name)).hexdigest() != digest:
                raise ValueError(f"压缩内容校验失败 {name}")
    tmp.rename(dest)
    print(dest,len(files)+2,dest.stat().st_size)
    with dest.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    checksum.write_text(f"{digest}  {dest.name}\n", encoding="utf8")
    print(digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", type=Path, help="输出到一个新的 ZIP 路径")
    args = parser.parse_args()
    build_launcher()
    if args.zip:
        build_package(args.zip.resolve())
