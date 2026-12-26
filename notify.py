"""独立的悬浮截图提示窗：置顶、半透明、可拖动、从下滑入再淡出。

与 GUI 无关，GUI 没开也能提示。热键进程通过 HTTP 触发它。
"""
from __future__ import annotations

import json
import threading
import time
import tkinter as tk
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
CFG = ROOT / "out" / "notify_config.json"
PORT = 7861

DEFAULTS = {"x": None, "y": None, "alpha": 0.9, "w": 260, "h": 72}


def load_cfg() -> dict:
    try:
        return {**DEFAULTS, **json.loads(CFG.read_text(encoding="utf-8"))}
    except Exception:
        return dict(DEFAULTS)


def save_cfg(d: dict) -> None:
    try:
        CFG.parent.mkdir(parents=True, exist_ok=True)
        CFG.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


class Toast:
    def __init__(self):
        self.cfg = load_cfg()
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.0)
        self.root.configure(bg="#1f2329")

        w, h = self.cfg["w"], self.cfg["h"]
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = self.cfg["x"] if self.cfg["x"] is not None else (sw - w) // 2
        y = self.cfg["y"] if self.cfg["y"] is not None else sh - h - 90
        self.base_y = y
        self.root.geometry(f"{w}x{h}+{x}+{y}")

        wrap = tk.Frame(self.root, bg="#1f2329", highlightthickness=1,
                        highlightbackground="#3a4049")
        wrap.pack(fill="both", expand=True)
        self.icon = tk.Label(wrap, text="✓", bg="#1f2329", fg="#7fd18b",
                             font=("Microsoft YaHei", 16, "bold"))
        self.icon.pack(side="left", padx=(14, 8))
        self.txt = tk.Label(wrap, text="已截图", bg="#1f2329", fg="#e8eaed",
                            font=("Microsoft YaHei", 10), anchor="w", justify="left")
        self.txt.pack(side="left", fill="both", expand=True)

        for wdg in (wrap, self.icon, self.txt):
            wdg.bind("<Button-1>", self.drag_start)
            wdg.bind("<B1-Motion>", self.drag_move)
            wdg.bind("<ButtonRelease-1>", self.drag_end)

        # 鼠标停在提示窗上时不要消失，方便慢慢拖动
        for wdg in (wrap, self.icon, self.txt):
            wdg.bind("<Enter>", self.on_enter)
            wdg.bind("<Leave>", self.on_leave)
        self.hovering = False

        self.cur_x = x
        self.hide_job = None
        self.root.withdraw()

    # ---- 拖动 ----
    def drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def drag_move(self, e):
        x, y = e.x_root - self._dx, e.y_root - self._dy
        self.cur_x = x
        self.root.geometry(f"+{x}+{y}")

    def drag_end(self, _e):
        self.cfg["x"] = self.root.winfo_x()
        self.cfg["y"] = self.root.winfo_y()
        self.base_y = self.cfg["y"]
        save_cfg(self.cfg)

    # ---- 悬停 ----
    def on_enter(self, _e):
        self.hovering = True
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
            self.hide_job = None

    def on_leave(self, _e):
        self.hovering = False
        if self.root.state() != "withdrawn":
            self.hide_job = self.root.after(900, lambda: self.fade_out(0))

    # ---- 动画 ----
    def show(self, count=1, tip=""):
        text = "已截图" if count <= 1 else f"已连拍 {count} 张"
        self.txt.config(text=f"{text}\n{tip or '已保存到 inbox'}")
        self.root.deiconify()
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
        self.slide_in(0)

    def slide_in(self, step):
        h = self.cfg["h"]
        if step <= 8:
            ratio = step / 8
            y = int(self.base_y + (1 - ratio) * 26)
            self.root.geometry(f"+{self.cur_x}+{y}")
            self.root.attributes("-alpha", 0.15 + ratio * (self.cfg["alpha"] - 0.15))
            self.root.after(16, lambda: self.slide_in(step + 1))
        else:
            self.root.attributes("-alpha", self.cfg["alpha"])
            self.hide_job = self.root.after(1700, lambda: self.fade_out(0))

    def fade_out(self, step):
        total = 10
        if step <= total:
            a = self.cfg["alpha"] * (1 - step / total)
            self.root.attributes("-alpha", max(0.0, a))
            y = int(self.base_y - step * 1.5)
            self.root.geometry(f"+{self.cur_x}+{y}")
            self.root.after(20, lambda: self.fade_out(step + 1))
        else:
            self.root.withdraw()
            self.root.attributes("-alpha", 0.0)
            self.hide_job = None


def serve(toast: Toast):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if self.path.startswith("/shot"):
                try:
                    n = int(q.get("n", ["1"])[0])
                except ValueError:
                    n = 1
                tip = q.get("tip", [""])[0][:24]
                toast.root.after(0, lambda: toast.show(n, tip))
            elif self.path.startswith("/preview"):
                toast.root.after(0, lambda: toast.show(1))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_a):
            pass

    HTTPServer(("127.0.0.1", PORT), H).serve_forever()


def main():
    t = Toast()
    if __import__("sys").platform == "win32":
        import ctypes
        t.root.update_idletasks()
        api = ctypes.windll.user32
        window = api.GetParent(t.root.winfo_id()) or t.root.winfo_id()
        api.SetWindowDisplayAffinity(window, 0x11)
        api.SetWindowLongW(window, -20, api.GetWindowLongW(window, -20) | 0x08000000)
    threading.Thread(target=serve, args=(t,), daemon=True).start()
    t.root.mainloop()


if __name__ == "__main__":
    main()
