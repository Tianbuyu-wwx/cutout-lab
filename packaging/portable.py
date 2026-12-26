"""Wrap the exact release ZIP in a Windows self-extracting executable."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
STEM = "CutoutLab-Windows-x64"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(directory, version):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("请输入三段式版本号，如 1.0.0")
    archive = directory / (STEM + ".zip")
    exe = directory / (STEM + ".exe")
    checks = directory / "SHA256SUMS.txt"
    if exe.exists() or checks.exists():
        raise FileExistsError("请使用新的发行目录")
    digest = sha256(archive)
    if archive.with_suffix(".zip.sha256").read_text(encoding="utf8").split()[0] != digest:
        raise ValueError("发布包与校验文件不一致")
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        allowed = {"CutoutLab.exe", "先看我.txt"}
        if not allowed.union({"app/tools/maintenance.ps1"}).issubset(names):
            raise ValueError("缺失启动器或维护组件")
        if any((name not in allowed and not name.startswith("app/")) or
               name.lower().endswith((".bat", ".cmd")) or ":" in name or "\\" in name or
               any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in name.split("/")) for name in names):
            raise ValueError("ZIP 路径无效")
        if len(names) != len({s.casefold() for s in names}):
            raise ValueError("ZIP 路径重复")
        launcher_hash = hashlib.sha256(z.read("CutoutLab.exe")).hexdigest()
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        info = Path(tmp) / "ReleaseInfo.cs"
        info.write_text(
            'internal static class ReleaseInfo {\n'
            f'    internal const string Version = "{version}";\n'
            f'    internal const string ZipHash = "{digest}";\n'
            f'    internal const string LauncherHash = "{launcher_hash}";\n'
            '}\n', encoding="ascii")
        output = Path(tmp) / exe.name
        subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                        "/codepage:65001", "/out:" + str(output),
                        "/win32icon:" + str(HERE.parent / "gui/static/cutout.ico"),
                        "/resource:" + str(archive) + ",CutoutLab.zip",
                        "/r:System.IO.Compression.dll", "/r:System.Windows.Forms.dll",
                        "/r:System.Drawing.dll", str(HERE / "Portable.cs"), str(info)], check=True)
        output.rename(exe)
    checks.write_text(f"{sha256(exe)}  {exe.name}\n{digest}  {archive.name}\n", encoding="ascii", newline="\n")
    print(checks.read_text(encoding="ascii"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    build(args.directory.resolve(), args.version)
