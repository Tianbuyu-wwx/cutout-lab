"""Persist settings only on success. Exercise both config files with isolated app state."""
import errno
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app
from capture_scope import scope


class SettingsIO(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="只读 配置 ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.gui = self.root / "gui_config.json"
        self.notify = self.root / "notify_config.json"
        self.gui.write_text('{"museum_default":false,"parallel3":true,"review_view":"desk","extra":13}')
        self.notify.write_text('{"hotkey":"ctrl+alt+m","x":19,"y":42,"target_only":true,"extra":23}')
        self.item = dict(id="old", file=str(self.root / "old.png"))
        state = patch.multiple(app, ROOT=self.root, CONFIG=self.gui, NCFG=self.notify,
                               IMAGES=[self.item], BY_ID={"old": self.item})
        state.start()
        self.addCleanup(state.stop)
        self.client = app.app.test_client()

    def test_failed_writes_are_actionable_and_never_mutate_state(self):
        operations = [
            ("layout", {"museum": True}), ("parallel", {"parallel3": False}),
            ("review-view", {"view": "grid"}), ("settings", {"hotkey": "ctrl+alt+t"}),
            ("settings", {"x": None, "y": None}), ("settings", {"reset_target": True}),
            ("settings", {"target_only": False}), ("settings", {"watch_folder": ""}),
            ("settings", {"watch_folder": str(self.root)}), ("reset", {})]
        previous = {p: p.read_bytes() for p in [self.gui, self.notify]}
        with patch.object(scope, "reset") as reset, patch("os.replace", side_effect=PermissionError("private-location")):
            for route, value in operations:
                with self.subTest(route=route, value=value):
                    r = self.client.post("/api/" + route, json=value)
                    self.assertEqual(r.status_code, 403)
                    self.assertIn("只读", r.json["error"])
                    self.assertNotIn("private-location", r.get_data(as_text=True))
                    self.assertNotIn(str(self.root), r.json["error"])
                    self.assertFalse(r.json["ok"])
            reset.assert_not_called()
        self.assertEqual(previous, {p: p.read_bytes() for p in previous})
        self.assertEqual([self.item], app.IMAGES)
        self.assertEqual({"old": self.item}, app.BY_ID)
        self.assertFalse(list(self.root.glob("tmp*")))
        with patch.object(scope, "reset") as reset:
            self.assertTrue(self.client.post("/api/settings", json={"target_only": False}).json["ok"])
            reset.assert_called_once()
        self.assertEqual(json.loads(self.notify.read_bytes())["extra"], 23)

    def test_full_disk_busy_and_read_denial_are_distinct(self):
        for cause, status, hint in [(OSError(errno.ENOSPC, "secret"), 507, "空间"),
                                    (OSError(errno.EBUSY, "secret"), 409, "占用"),
                                    (OSError(errno.EIO, "secret"), 503, "重试")]:
            with patch("os.replace", side_effect=cause):
                r = self.client.post("/api/layout", json={"museum": True})
                self.assertEqual(r.status_code, status)
                self.assertIn(hint, r.json["error"])
                self.assertNotIn("secret", r.json["error"])
        with patch.object(Path, "read_text", side_effect=PermissionError("secret")), patch("os.replace") as save:
            for path in ("layout", "parallel", "settings", "review-view"):
                r = self.client.get("/api/" + path)
                self.assertEqual(r.status_code, 403)
                self.assertIn("读取", r.json["error"])
            self.assertEqual(self.client.post("/api/layout", json={"museum": True}).status_code, 403)
            save.assert_not_called()

    def test_invalid_or_ambiguous_updates_do_not_touch_files(self):
        before = (self.gui.read_bytes(), self.notify.read_bytes())
        for path, body in [("layout", {}), ("layout", {"museum": "false"}),
                           ("layout", {"museum": True, "unknown": 1}), ("parallel", {"parallel3": 0}),
                           ("parallel", {"parallel3": None}), ("review-view", {"view": "grid", "extra": 1}),
                           ("settings", {}), ("settings", {"watch_folder": []}),
                           ("settings", {"watch_folder": False}), ("settings", {"watch_folder": None})]:
            with self.subTest(path=path, body=body):
                self.assertEqual(self.client.post("/api/" + path, json=body).status_code, 400)
        for path in ("settings", "layout", "parallel", "review-view"):
            r = self.client.post("/api/" + path, data="not-json")
            self.assertEqual(r.status_code, 400)
            self.assertTrue(r.is_json)
        self.assertEqual(before, (self.gui.read_bytes(), self.notify.read_bytes()))

    def test_stale_windows_do_not_overwrite_new_settings(self):
        for path, update, stale in [
            ("layout", {"museum": True}, {"museum": False}),
            ("parallel", {"parallel3": False}, {"parallel3": True}),
            ("review-view", {"view": "grid"}, {"view": "desk"}),
            ("settings", {"hotkey": "alt+x"}, {"hotkey": "alt+q"})]:
            with self.subTest(path=path):
                url = "/api/" + path
                old = self.client.get(url)
                headers = {"If-Match": old.headers["ETag"]}
                first = self.client.post(url, json=update, headers=headers)
                self.assertEqual(first.status_code, 200)
                self.assertNotEqual(first.headers["ETag"], old.headers["ETag"])
                second = self.client.post(url, json=stale, headers=headers)
                self.assertEqual(second.status_code, 412)
                self.assertIn("重新", second.json["error"])
                self.assertEqual(self.client.get(url).headers["ETag"], first.headers["ETag"])
        self.assertEqual(json.loads(self.gui.read_bytes())["extra"], 13)
        self.assertNotIn("extra", self.client.get("/api/settings").json)

    def test_damaged_file_is_backed_up_before_replacement(self):
        for file, key, path, body in [(self.gui, "museum_default", "layout", {"museum": True}),
                                     (self.notify, "stable", "settings", {"stable": True})]:
            original = b'{"truncated":'
            file.write_bytes(original)
            self.assertTrue(self.client.get("/api/" + path).json["damaged"])
            with patch("os.replace", side_effect=PermissionError):
                self.assertEqual(self.client.post("/api/" + path, json=body).status_code, 403)
            self.assertEqual(original, file.read_bytes())
            result = self.client.post("/api/" + path, json=body)
            self.assertTrue(result.json["backup"])
            self.assertTrue(json.loads(file.read_bytes())[key])
            self.assertEqual(next(file.parent.glob(file.stem + ".broken-*.json")).read_bytes(), original)
        self.assertTrue(json.loads(self.notify.read_bytes())["target_only"])

    def test_startup_recovers_usable_files_but_cannot_change_the_queue_if_read_only(self):
        from PIL import Image
        image = self.root / "图片.png"
        Image.new("RGB", (80, 90), "royalblue").save(image)
        app.IMAGES.clear()
        app.BY_ID.clear()
        app.save_cfg(dict(input_files=[str(image), str(self.root / "gone.png")], input_folders=None,
                          input_excluded=[False], parallel3="false"))
        before = self.gui.read_bytes()
        with patch("os.replace", side_effect=PermissionError):
            restored = self.client.get("/api/last").json
            self.assertEqual(restored["total"], 1)
            self.assertIn("已恢复", restored["errors"][0])
            self.assertEqual(self.client.post("/api/reset", json={}).status_code, 403)
            self.assertEqual(self.client.post("/api/inputs/rescan").status_code, 403)
            self.assertEqual([x["file"] for x in app.IMAGES], [str(image.resolve())])
            self.assertEqual(self.gui.read_bytes(), before)
        self.assertEqual(self.client.post("/api/inputs/rescan").json["total"], 1)
        self.assertEqual(app.load_cfg()["input_files"], [str(image.resolve())])

    def test_unrelated_preferences_can_save_in_either_order(self):
        version = self.client.get("/api/layout").headers["ETag"]
        self.client.post("/api/parallel", json={"parallel3": False})
        updated = self.client.post("/api/layout", json={"museum": True}, headers={"If-Match": version})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(app.load_cfg(), dict(museum_default=True, parallel3=False, review_view="desk", extra=13))

    def test_busy_capture_guard_keeps_the_other_writers_data(self):
        import config_io
        before = self.notify.read_bytes()
        guard = self.notify.with_suffix(".writing")
        with config_io.capture_update(self.notify), patch("config_io.time.sleep"):
            r = self.client.post("/api/settings", json={"x": 100})
            self.assertIn(r.status_code, (403, 409))
            self.assertEqual(self.notify.read_bytes(), before)
            self.assertTrue(guard.exists())
        self.assertFalse(guard.exists())
        self.assertEqual(self.client.post("/api/settings", json={"x": 100}).status_code, 200)

    @unittest.skipUnless(sys.platform == "win32", "Uses the Windows notification process")
    def test_dragging_does_not_repair_damaged_config_or_unblock_capture(self):
        import hotkey
        import notify
        with patch.object(hotkey, "CFG", self.notify), patch.object(notify, "CFG", self.notify):
            stale = self.client.get("/api/settings").headers["ETag"]
            self.assertTrue(notify.save_position(34, 55))
            self.assertEqual(self.client.post("/api/settings", json={"x": None, "y": None},
                                              headers={"If-Match": stale}).status_code, 412)
            self.assertEqual(hotkey.load_cfg()["x"], 34)
            self.assertEqual(hotkey.load_cfg()["hotkey"], "ctrl+alt+m")
            for original in [b'{"broken":', b'{"target_only":"yes"}', b'{"hotkey":{}}']:
                self.notify.write_bytes(original)
                self.assertFalse(notify.save_position(2, 3))
                self.assertEqual(self.notify.read_bytes(), original)
                self.assertTrue(hotkey.load_cfg()["capture_disabled"])

    def test_log_export_write_error_is_sanitized(self):
        (self.root / "out").mkdir()
        (self.root / "out/gui.log").write_text("private source")
        with patch.object(Path, "home", return_value=self.root), patch("os.replace", side_effect=OSError("secret")):
            r = self.client.post("/api/log/export")
            self.assertEqual(r.status_code, 503)
            self.assertIn("导出失败", r.json["error"])
            self.assertNotIn("secret", r.json["error"])
            self.assertFalse(list((self.root / "Downloads").glob("*")))

    def test_ports_reject_other_instances_and_skip_notification_server(self):
        with patch.dict(sys.modules, {"app": app}):
            from gui import desktop
        with patch.multiple(desktop, PORT=7860, PORT_MAX=7862), \
             patch.object(desktop, "port_busy", side_effect=lambda n: n == 7860), \
             patch.object(desktop, "is_ours", return_value=False):
            self.assertEqual(desktop.pick_port(), (7862, True))
        with patch.multiple(desktop, PORT=7860, PORT_MAX=7862), \
             patch.object(desktop, "port_busy", return_value=True), \
             patch.object(desktop, "is_ours", return_value=False) as ours:
            with self.assertRaises(desktop.NoFreePort):
                desktop.pick_port()
            ours.return_value = True
            self.assertEqual(desktop.pick_port(), (7860, False))

    def test_window_geometry_damage_is_not_a_startup_failure(self):
        from types import SimpleNamespace
        with patch.dict(sys.modules, {"app": app}):
            from gui import desktop
        path = self.root / "window.json"
        with patch.object(desktop, "GEOM", path):
            for raw in (b'[]', b'{"w":"no","h":-11}', b'{"w":'):
                path.write_bytes(raw)
                self.assertEqual(desktop.load_geom(), {})
            win = SimpleNamespace(width=1080, height=720)
            desktop.save_geom(win)
            self.assertEqual(desktop.load_geom(), {"w": 1080, "h": 720})
            self.assertEqual(next(self.root.glob("window.broken-*.json")).read_bytes(), raw)
            with patch("os.replace", side_effect=PermissionError):
                desktop.save_geom(SimpleNamespace(width=1440, height=900))
            self.assertEqual(desktop.load_geom()["w"], 1080)

    def test_diagnostics_normalizes_root_but_rejects_redirected_log_directory(self):
        out = self.root / "out"
        out.mkdir()
        (out / "gui.log").write_text("[1/1] 9ms | private path", encoding="utf8")
        alias = out / ".."
        self.assertTrue(alias.samefile(self.root))
        with patch.object(Path, "home", return_value=self.root), patch.object(app, "ROOT", alias):
            response = self.client.post("/api/log/export")
            self.assertEqual(response.status_code, 200)
            Path(response.json["path"]).unlink()
            with patch.object(Path, "is_junction", return_value=True):
                self.assertEqual(self.client.post("/api/log/export").status_code, 403)
            self.assertFalse(list((self.root / "Downloads").iterdir()))
