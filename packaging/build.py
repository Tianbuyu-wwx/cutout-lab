"""Build on Windows with the portable Python. No downloads or installed SDK needed."""
from pathlib import Path
import argparse
import hashlib
import os
import struct
import subprocess
import zipfile

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP = ROOT / "CutoutLab.exe"
RUNTIME = HERE / "runtime-files.txt"
FILES = """
CutoutLab.exe README.md 使用手册.md 先看我.txt 更新说明.md
gui/app.py gui/desktop.py gui/one.py gui/processes.py gui/review_api.py
gui/index.html gui/proof.html gui/static/gpu-budget.css gui/static/gpu-budget.js
gui/static/review.js gui/static/studio.js gui/static/studio.css gui/static/cutout.ico
classify.py dataset.py capture_watch.py hotkey.py notify.py journal.py
ocr_desc.py ocr_museum.py pipeline.py proofdata.py review.py
src/cutout.py src/matting.py src/hardware.py
models/ben2.onnx models/birefnet_lite_fp16.onnx models/u2netp.onnx
templates/ui00.json templates/ui01.json templates/ui02.json templates/ui03.json
requirements.txt maintenance.ps1 start.bat install.bat 启动.bat 安装.bat 修复.bat 体检.bat
""".split()


def build_launcher():
    # Crop handles framing a mint diamond, also used in the desktop title bar.
    im = Image.new("RGBA", (512, 512))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((8, 8, 504, 504), 120, fill="#086b60")
    for x, y, dx, dy in ((118,118,1,1),(394,118,-1,1),(118,394,1,-1),(394,394,-1,-1)):
        d.line([(x+dx*83,y),(x,y),(x,y+dy*83)],fill="white",width=33,joint="curve")
        for a,b in ((x,y),(x+dx*83,y),(x,y+dy*83)):
            d.ellipse((a-16,b-16,a+16,b+16),fill="white")
    d.polygon([(256,159),(353,256),(256,353),(159,256)],fill="#93f9d4")
    ico = ROOT / "gui/static/cutout.ico"
    im.save(ico, sizes=[(s,s) for s in (16,20,24,32,40,48,64,128,256)])
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/optimize+", "/platform:anycpu",
                    "/codepage:65001", "/win32icon:"+str(ico), "/out:"+str(APP),
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", str(HERE / "Launcher.cs")], check=True)
    pe = APP.read_bytes()
    assert struct.unpack_from("<H", pe, struct.unpack_from("<I", pe, 60)[0]+24+68)[0] == 2


def build_package(dest):
    if dest.exists():
        raise FileExistsError("请指定新的发行文件名，保留上一版 " + str(dest))
    files = FILES + RUNTIME.read_text(encoding="utf8").splitlines()
    static = set(p.relative_to(ROOT).as_posix() for p in (ROOT/"gui/static").glob("*") if p.is_file())
    if static.difference(files):
        raise RuntimeError("前端资源不在发布清单 " + str(static.difference(files)))
    assert len(set(f.casefold() for f in files))==len(files)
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
            checks[name] = hashlib.sha256(data).hexdigest()
            z.writestr(name, data)
        for name in ("out/.keep", "wiki截图/.keep"):
            z.writestr(name,b"")
    with zipfile.ZipFile(tmp) as z:
        assert len(z.namelist()) == len(checks)+2
        for name,digest in checks.items():
            assert hashlib.sha256(z.read(name)).hexdigest()==digest, name
        assert z.testzip() is None
    tmp.rename(dest)
    print(dest,len(files)+2,dest.stat().st_size)
    with dest.open("rb") as f:
        print(hashlib.file_digest(f,"sha256").hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", type=Path, help="输出到一个新的 ZIP 路径")
    args = parser.parse_args()
    build_launcher()
    if args.zip:
        build_package(args.zip.resolve())
