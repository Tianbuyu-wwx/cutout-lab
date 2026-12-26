"""Regression checks for the portable layout, independent of local data and model weights."""
from pathlib import Path
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "packaging" / "build.py"))
EXE = ROOT / "CutoutLab.exe"


class DistributionTests(unittest.TestCase):
    def test_single_entry_layout(self):
        files = BUILD["FILES"] + BUILD["RUNTIME"].read_text(encoding="utf8").splitlines()
        names = [BUILD["package_name"](name) for name in files]
        self.assertEqual({name.split("/")[0] for name in names}, {"CutoutLab.exe", "先看我.txt", "app"})
        self.assertEqual(len(names), len(set(name.casefold() for name in names)))
        self.assertIn("app/tools/maintenance.ps1", names)
        self.assertIn("app/runtime/venv/Scripts/pythonw.exe", names)
        self.assertFalse(any(name.startswith(("app/out/", "app/wiki截图/")) for name in names))
        self.assertNotIn("app/names.json", names)
        for folder in ("src", "gui"):
            for module in (ROOT / folder).glob("*.py"):
                self.assertIn(module.relative_to(ROOT).as_posix(), files)
        for name in BUILD["FILES"]:
            if name != EXE.name and not name.startswith("models/"):
                self.assertTrue((ROOT / name).is_file(), name)

    def test_no_command_scripts_or_unsafe_paths(self):
        for path in ("start.Bat", "runtime/installer.CMD", "../data", "/absolute", "C:/outside",
                     "gui\\a", "gui/./index.html", "src/s.bat. ", "a//b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                BUILD["package_name"](path)
        self.assertFalse([f.name for f in ROOT.iterdir() if f.suffix.lower() in {".bat", ".cmd"}])

    @unittest.skipUnless(os.name == "nt" and EXE.is_file(), "build the Windows EXE first")
    def test_maintenance_detects_incomplete_portable_copy(self):
        # A damaged portable copy must stay offline and never try to install Python.
        with tempfile.TemporaryDirectory(prefix="Cutout 测试 ") as tmp:
            package = Path(tmp) / "portable"
            app = package / "app"
            (app / "tools").mkdir(parents=True)
            shutil.copy2(ROOT / "tools/maintenance.ps1", app / "tools")
            exe = shutil.copy2(EXE, package)
            for args, code in ((["--check", "--repair"], 2), (["--unknown"], 2),
                               (["--check"], 1), (["--install"], 1)):
                with self.subTest(args=args):
                    result = subprocess.run([exe, "--quiet", *args], cwd=tmp, timeout=30)
                    self.assertEqual(result.returncode, code)
            for report in ("checkup", "install"):
                text = (app / "out/reports" / (report + "-report.txt")).read_text(encoding="utf-8-sig")
                self.assertIn("runtime/venv/Scripts/python.exe", text)
                self.assertIn("models/ben2.onnx", text)
            self.assertFalse((app / ".venv").exists())
            self.assertFalse((package / "out").exists())
