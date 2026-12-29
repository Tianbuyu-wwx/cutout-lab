"""独立的截图提示窗，复用便携版已有的 WinForms，随热键监听进程退出。"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from queue import Empty, SimpleQueue
from urllib.parse import parse_qs, urlparse

import clr

from config_io import ConfigError, capture_update, read_config, write_config

clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")
from System import ArgumentException
from System.Diagnostics import Process
from System.Drawing import Color, ContentAlignment, Font, Point, Size
from System.Windows.Forms import (Application, Cursor, Form, FormBorderStyle, FormStartPosition,
                                  Label, MouseButtons, Screen, Timer)

ROOT = Path(__file__).resolve().parents[1]
import game_spaces
CFG = game_spaces.HOME / "out" / "notify_config.json"
PORT = 7861
DEFAULTS = {"x": None, "y": None, "alpha": 0.9, "w": 260, "h": 72}


def load_cfg() -> dict:
    try:
        saved = read_config(CFG, capture=True)
        return {**DEFAULTS, **(saved or {})}
    except ConfigError:
        return dict(DEFAULTS)


def save_position(x, y):
    # Do not replace damaged screenshot settings with defaults while dragging.
    try:
        with capture_update(CFG):
            cfg = read_config(CFG, capture=True)
            if cfg is None:
                return False
            cfg.update(x=x, y=y)
            write_config(CFG, cfg, capture=True)
            return True
    except ConfigError:
        return False


class Toast:
    def __init__(self, owner=None):
        self.owner = owner
        self.requests = SimpleQueue()
        self.drag = None
        cfg = load_cfg()
        w, h = cfg["w"], cfg["h"]
        form = self.root = Form()
        form.FormBorderStyle = getattr(FormBorderStyle, "None")
        form.StartPosition = FormStartPosition.Manual
        form.ShowInTaskbar = False
        form.TopMost = True
        form.ClientSize = Size(w, h)
        form.BackColor = Color.FromArgb(31, 35, 41)
        icon = Label()
        icon.Text = "✓"
        icon.SetBounds(0, 0, 48, h)
        icon.TextAlign = ContentAlignment.MiddleCenter
        icon.Font = Font("Microsoft YaHei UI", 16.0)
        icon.ForeColor = Color.FromArgb(127, 209, 139)
        self.txt = Label()
        self.txt.SetBounds(48, 0, w - 56, h)
        self.txt.TextAlign = ContentAlignment.MiddleLeft
        self.txt.Font = Font("Microsoft YaHei UI", 10.0)
        self.txt.ForeColor = Color.FromArgb(232, 234, 237)
        form.Controls.Add(icon)
        form.Controls.Add(self.txt)
        for widget in (form, icon, self.txt):
            widget.MouseDown += self.drag_start
            widget.MouseMove += self.drag_move
            widget.MouseUp += self.drag_end

        api = ctypes.windll.user32
        handle = ctypes.c_void_p(form.Handle.ToInt64())
        api.SetWindowDisplayAffinity(handle, 0x11)  # 不出现在后续截图中
        api.SetWindowLongW(handle, -20, api.GetWindowLongW(handle, -20) | 0x08000000)
        self.timer = Timer()
        self.timer.Interval = 100
        self.timer.Tick += self.tick

    def drag_start(self, _, event):
        if event.Button == MouseButtons.Left:
            pos = Cursor.Position
            self.drag = pos.X - self.root.Left, pos.Y - self.root.Top

    def drag_move(self, *_):
        if self.drag:
            pos = Cursor.Position
            self.base_y = pos.Y - self.drag[1]
            self.root.Location = Point(pos.X - self.drag[0], self.base_y)

    def drag_end(self, *_):
        if self.drag:
            self.drag = None
            if not save_position(self.root.Left, self.root.Top):
                self.txt.Text = "位置未保存\n请检查截图设置及写入权限"

    def show(self, count=1, tip=""):
        cfg = load_cfg()
        area = Screen.PrimaryScreen.WorkingArea
        x = cfg["x"] if cfg["x"] is not None else area.Left + (area.Width - self.root.Width) // 2
        self.base_y = cfg["y"] if cfg["y"] is not None else area.Bottom - self.root.Height - 48
        self.alpha = max(0.1, min(1.0, cfg["alpha"]))
        text = "未截图" if not count else ("已截图" if count == 1 else f"已连拍 {count} 张")
        self.txt.Text = f"{text}\n{tip or '已保存到 inbox'}"
        self.root.Location = Point(x, self.base_y + 26)
        self.root.Opacity = 0.15
        self.start = time.monotonic()
        self.expiry = self.start + 1.85
        self.root.Show()
        self.timer.Interval = 16

    def tick(self, *_):
        if self.owner is not None and self.owner.HasExited:
            Application.ExitThread()
            return
        latest = None
        try:
            while True:
                latest = self.requests.get_nowait()
        except Empty:
            pass
        if latest:
            self.show(*latest)
        if not self.root.Visible:
            return
        now = time.monotonic()
        if self.drag or self.root.Bounds.Contains(Cursor.Position):
            self.expiry = max(self.expiry, now + 0.9)
        if self.drag:
            return
        slide = min(1.0, (now - self.start) / 0.13)
        fade = max(0.0, (now - self.expiry) / 0.20)
        if fade >= 1.0:
            self.root.Hide()
            self.timer.Interval = 100
            return
        self.root.Top = self.base_y + round(26 * (1 - slide) - 15 * fade)
        self.root.Opacity = (0.15 + (self.alpha - 0.15) * slide) * (1 - fade)


def serve(toast: Toast):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlparse(self.path)
            if route.path not in ("/shot", "/preview"):
                self.send_error(404)
                return
            query = parse_qs(route.query) if route.path == "/shot" else {}
            try:
                count = int(query.get("n", ["1"])[0])
            except ValueError:
                count = 1
            toast.requests.put((count, query.get("tip", [""])[0][:24]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_):
            pass

    return HTTPServer(("127.0.0.1", PORT), Handler)


def main():
    try:
        owner = Process.GetProcessById(int(sys.argv[1])) if len(sys.argv) > 1 else None
    except ArgumentException:
        return  # 主窗口在提示窗准备完成前已关闭
    toast = Toast(owner)
    with serve(toast) as server:
        threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
        toast.timer.Start()
        try:
            Application.Run()
        finally:
            server.shutdown()
            toast.timer.Dispose()
            toast.root.Dispose()


if __name__ == "__main__":
    main()
