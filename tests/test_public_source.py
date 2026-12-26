"""Offline checks for the source distribution and model installer."""
import hashlib
from html.parser import HTMLParser
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import fetch_models as weights

ROOT = Path(__file__).resolve().parents[1]


class SelectDefaults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.current = None
        self.defaults = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select":
            self.current = attrs.get("id")
        if tag == "option" and self.current and "selected" in attrs:
            self.defaults[self.current] = attrs.get("value")

    def handle_endtag(self, tag):
        if tag == "select":
            self.current = None


class PublicSourceTests(unittest.TestCase):
    def test_output_defaults_match_cli(self):
        from gui import app
        DEFAULT_OUTPUT_SIZE = app.DEFAULT_OUTPUT_SIZE
        parser = SelectDefaults()
        for name in ("index.html", "proof.html"):
            parser.feed((ROOT / "gui" / name).read_text(encoding="utf-8"))
        self.assertEqual(DEFAULT_OUTPUT_SIZE, 512)
        for control in ("size", "pickSize", "fxSize"):
            self.assertEqual(parser.defaults[control], str(DEFAULT_OUTPUT_SIZE))

    def test_model_digests_match_maintenance(self):
        source = (ROOT / "tools" / "maintenance.ps1").read_text(encoding="utf-8-sig")
        for name, url, expected in weights.MODELS.values():
            self.assertIn(f"'models/{name}' = '{expected.upper()}'", source)
            self.assertTrue(url.startswith("https://"))

    def test_installer_never_accepts_damaged_weights(self):
        valid = b"test fixture"
        model = ("check.onnx", "https://example.invalid/model", hashlib.sha256(valid).hexdigest())
        with TemporaryDirectory() as folder, patch.object(weights, "DIRECTORY", Path(folder)), \
                patch.dict(weights.MODELS, {"test": model}), \
                patch.object(weights.urllib.request, "urlopen") as download:
            path = Path(folder) / model[0]
            with self.assertRaises(FileNotFoundError):
                weights.prepare("test", check=True)
            download.assert_not_called()
            download.return_value = io.BytesIO(b"partial")
            with self.assertRaises(ValueError):
                weights.prepare("test", check=False)
            self.assertEqual(list(Path(folder).iterdir()), [])
            download.return_value = io.BytesIO(valid)
            weights.prepare("test", check=False)
            self.assertEqual(path.read_bytes(), valid)
            download.reset_mock()
            weights.prepare("test", check=True)
            weights.prepare("test", check=False)
            path.write_bytes(b"keep my own file")
            with self.assertRaises(ValueError):
                weights.prepare("test", check=False)
            self.assertEqual(path.read_bytes(), b"keep my own file")
            download.assert_not_called()
