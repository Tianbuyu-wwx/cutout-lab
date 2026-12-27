"""Small stand-alone tests of the Release assets. No model weights or downloads."""
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PORTABLE = runpy.run_path(str(ROOT / "packaging" / "portable.py"))
STEM = PORTABLE["STEM"]


def fixture(directory, extra=None):
    archive = directory / (STEM + ".zip")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("CutoutLab.exe", b"test stub")
        z.writestr("先看我.txt", "便携版")
        z.writestr("app/tools/maintenance.ps1", b"# placeholder")
        if extra:
            z.writestr(extra, b"invalid")
    archive.with_suffix(".zip.sha256").write_text(PORTABLE["sha256"](archive), encoding="utf8")
    return archive


class PortableTests(unittest.TestCase):
    def test_invalid_input_is_rejected_before_compilation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bad in ("app/../other", "app/scripts/test.cmd", "app/start.BAT", "app/t:stream"):
                fixture(root, bad)
                with self.assertRaises(ValueError):
                    PORTABLE["build"](root, "1.0.0")
            archive = fixture(root)
            with self.assertRaises(ValueError):
                PORTABLE["build"](root, "../bad")
            archive.write_bytes(b"truncated")
            with self.assertRaises(ValueError):
                PORTABLE["build"](root, "1.0.0")
            self.assertFalse((root / (STEM + ".exe")).exists())

    @unittest.skipUnless(os.name == "nt", "requires .NET Framework")
    def test_staging_length_and_preflight(self):
        for length, code in ((250, 0), (264, 1)):
            with self.subTest(length=length), tempfile.TemporaryDirectory(prefix="校对 ") as tmp:
                root = Path(tmp)
                package = root / "CutoutLab-1.0.0"
                name = "app/licenses/" + "a" * (length - len(str(package/"app/licenses/LICENSE.txt"))) + "LICENSE.txt"
                self.assertEqual(len(str(package/name)), length)
                fixture(root, name)
                PORTABLE["build"](root, "1.0.0")
                files = set(root.iterdir())
                cmd = [root / (STEM + ".exe"), "--extract-only"]
                self.assertEqual(subprocess.run(cmd, timeout=30).returncode, code)
                if code:
                    self.assertEqual(set(root.iterdir()), files)
                else:
                    self.assertEqual((package / name).read_bytes(), b"invalid")

    @unittest.skipUnless(os.name == "nt", "requires .NET Framework")
    def test_unpack_and_keep_work(self):
        with tempfile.TemporaryDirectory(prefix="Cutout 便携 ") as tmp:
            root = Path(tmp)
            fixture(root)
            PORTABLE["build"](root, "1.0.0")
            for row in (root / "SHA256SUMS.txt").read_text().splitlines():
                digest, name = row.split()
                self.assertEqual(digest, hashlib.sha256((root / name).read_bytes()).hexdigest())
            package = root / "CutoutLab-1.0.0"
            cmd = [root / (STEM + ".exe"), "--extract-only"]
            subprocess.run(cmd, check=True, timeout=30)
            self.assertEqual((package / "先看我.txt").read_text(encoding="utf8"), "便携版")
            result = package / "app" / "work.txt"
            result.write_bytes(b"keep")
            subprocess.run(cmd, check=True, timeout=30)
            self.assertEqual(result.read_bytes(), b"keep")
            (package / "app" / ".portable-release").write_bytes(b"unrelated folder")
            self.assertEqual(subprocess.run(cmd, timeout=30).returncode, 1)
            self.assertEqual(result.read_bytes(), b"keep")
