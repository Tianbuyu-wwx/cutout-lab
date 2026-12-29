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


def fixture(directory, extra=None, *, files=0):
    archive = directory / (STEM + ".zip")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("CutoutLab.exe", b"test stub")
        z.writestr("先看我.txt", "便携版")
        z.writestr("app/tools/maintenance.ps1", b"# placeholder")
        for i in range(files):
            z.writestr(f"app/samples/{i}.txt", b"padding")
        if extra:
            z.writestr(extra, b"invalid")
    archive.with_suffix(".zip.sha256").write_text(PORTABLE["sha256"](archive), encoding="utf8")
    return archive


def extract_while_locked(root, cmd, *, release=True):
    """Hold the staging directory open without FILE_SHARE_DELETE until the first rename."""
    import ctypes as c
    import time
    from ctypes import wintypes as w

    dll = c.WinDLL("kernel32", use_last_error=True)
    open_dir = dll.CreateFileW
    open_dir.restype = w.HANDLE
    open_dir.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE)
    dll.CloseHandle.argtypes = (w.HANDLE,)
    with subprocess.Popen(cmd) as child:
        handle = None
        until = time.monotonic() + 30
        try:
            while child.poll() is None and time.monotonic() < until:
                staging = next(root.glob("cl-????????????"), None)
                if staging:
                    handle = open_dir(str(staging), 0x80000000, 3, None, 3, 0x02000000, None)
                    if handle == c.c_void_p(-1).value:
                        handle = None
                        raise c.WinError(c.get_last_error())
                    break
                time.sleep(0.002)
            assert handle, "missed staging"
            marker = staging/"app/.portable-release"
            while not marker.exists() and child.poll() is None and time.monotonic() < until:
                time.sleep(0.01)
            assert marker.exists(), "did not reach commit"
            if not release:
                return child.wait(timeout=10)
            time.sleep(0.4)
        finally:
            if handle:
                dll.CloseHandle(handle)
            if child.poll() is None:
                child.wait(timeout=15)
    return child.returncode


class PortableTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "requires Windows file sharing")
    def test_final_rename_retries_only_transient_locks(self):
        for release in (True, False):
            with self.subTest(release=release), tempfile.TemporaryDirectory(prefix="解压占用 ") as tmp:
                root = Path(tmp)
                fixture(root, files=512)
                PORTABLE["build"](root, "1.0.0")
                cmd = [root / (STEM + ".exe"), "--extract-only"]
                result = extract_while_locked(root, cmd, release=release)
                self.assertEqual(result, 0 if release else 1)
                dest = root / "CutoutLab-1.0.0"
                self.assertEqual(dest.exists(), release)
                self.assertEqual(len(list(root.glob("cl-*"))), 0 if release else 1)
                if release:
                    self.assertEqual((dest/"app/samples/511.txt").read_bytes(), b"padding")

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
