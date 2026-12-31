"""桌面版入口：内置浏览器窗口，不依赖外部浏览器。

由 CutoutLab.exe 启动桌面窗口。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE / "src"))
sys.path.insert(0, str(CODE / "gui"))
import game_spaces
from config_io import ConfigError

if __name__ == "__main__":
    try:
        boot_record = game_spaces.boot()
        game_spaces.initialize()
    except (OSError, ValueError, RuntimeError, ConfigError):
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, game_spaces.ERROR, "Cutout Lab · 空间无法打开", 0x10)
        raise SystemExit(23)

# Set the process mode before importing GUI libraries that create HWNDs.
if __name__ == "__main__" and sys.platform == "win32":
    import ctypes
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # Per-monitor V2
    except AttributeError:
        ctypes.windll.user32.SetProcessDPIAware()

import app as A  # noqa: E402
import webview  # noqa: E402
from waitress import serve  # noqa: E402

PORT = 7860
PORT_MAX = 7880
GEOM = game_spaces.HOME / "out" / "window.json"
IMAGE_FILTER = ("图片文件 (*.png;*.jpg;*.jpeg;*.webp;*.bmp)",)


class DesktopInputs:
    def __init__(self):
        self._window = None

    def pick_images(self):
        return self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=IMAGE_FILTER) or []


def bind_input_drop(window):
    native = getattr(window.native, "webview", None)
    if native is None:
        return
    from System import Action

    def receive(_, args):
        message = json.loads(args.get_WebMessageAsJson())
        if not isinstance(message, list) or len(message) != 3 or message[2] != "cutoutInputDrop":
            return
        stamp = json.loads(message[1])["stamp"]
        paths = []
        for item in (args.get_AdditionalObjects() or []):
            raw = getattr(item, "Path", None)
            paths.append(raw or None)
        native.ExecuteScriptAsync(f"window.receiveDesktopDrop?.({json.dumps(stamp)}, {json.dumps(paths)});")

    def attach():
        if not hasattr(native, "CoreWebView2"):
            return
        if not getattr(window, "_cutout_drop_bound", False):
            native.WebMessageReceived += receive
            window._cutout_drop_bound = True
        native.ExecuteScriptAsync("window.desktopDropReady = typeof window.chrome?.webview?.postMessageWithAdditionalObjects === 'function';")

    native.BeginInvoke(Action(attach))


def load_geom() -> dict:
    from config_io import ConfigError, read_config
    try:
        saved = read_config(GEOM) or {}
    except ConfigError:
        return {}
    return {k: saved[k] for k in ("w", "h") if type(saved.get(k)) is int and saved[k] > 0}


def save_geom(win) -> None:
    """只记尺寸；位置每次启动都居中。"""
    from config_io import ConfigError, write_config
    try:
        write_config(GEOM, {"w": int(win.width), "h": int(win.height)})
    except (ConfigError, TypeError, ValueError):
        pass


def work_area():
    """WinForms scales our window bounds by DPI, so pass logical coordinates."""
    try:
        import ctypes
        from ctypes.wintypes import RECT
        u = ctypes.windll.user32
        rect = RECT()
        if not u.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            rect = RECT(0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1))
        dpi = getattr(u, "GetDpiForSystem", lambda: 96)() or 96
        return tuple(round(v * 96 / dpi) for v in
                     (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
    except (AttributeError, OSError):
        return 0, 0, 1920, 1080


def run_server():
    serve(A.app, host="127.0.0.1", port=PORT, threads=8, channel_timeout=1800)


def wait_ready(timeout: float = 60.0) -> bool:
    """等端口真正可连再开窗口，否则会显示一片空白。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if is_ours(PORT):
            return True
        time.sleep(0.15)
    return False


def port_busy(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.4):
            return True
    except OSError:
        return False


def is_ours(port: int) -> bool:
    """端口通不代表是自己的服务，问一下 /api/ping。"""
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.0) as r:
            ping = json.load(r)
            return ping.get("app") == "cutout-lab" and ping.get("instance") == A.INSTANCE_ID
    except Exception:
        return False


class NoFreePort(RuntimeError):
    pass


def pick_port() -> tuple[int, bool]:
    if not port_busy(PORT):
        return PORT, True
    available = None
    for p in range(PORT, PORT_MAX + 1):
        if p == 7861:
            continue
        if port_busy(p):
            if is_ours(p):
                return p, False
        elif available is None:
            available = p
    if available is None:
        raise NoFreePort("找不到可用于启动抠图窗口的本地端口")
    return available, True


def main():
    global PORT
    PORT, owns_server = pick_port()
    if owns_server:
        A.SPACE.record = boot_record
        threading.Thread(target=run_server, daemon=True).start()
    if not wait_ready():
        raise RuntimeError("本地服务启动超时")
    time.sleep(0.3)
    g = load_geom()
    left, top, sw, sh = work_area()
    w = min(max(1000, int(g.get("w", 1600))), sw - 24)
    h = min(max(680, int(g.get("h", 1050))), sh - 24)
    x, y = left + (sw - w) // 2, top + (sh - h) // 2
    inputs = DesktopInputs()
    title = "星布谷地" if game_spaces.HOME == CODE else game_spaces.NAME
    win = webview.create_window(
        "Cutout Lab · " + title, f"http://127.0.0.1:{PORT}/",
        x=x, y=y, width=w, height=h,
        min_size=(min(w, 1000), min(h, 680)),
        text_select=True,
        js_api=inputs,
    )
    inputs._window = win
    reopening = threading.Event()

    def reopen():
        reopening.set()
        # Deliver the result before shutting down the old loopback service.
        threading.Timer(0.5, win.destroy).start()

    if owns_server:
        A.SPACE.restart = reopen
    signal = os.environ.pop("CUTOUT_START_EVENT", "")
    if signal and sys.platform == "win32":
        def notify_ready():
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.OpenEventW.restype = ctypes.c_void_p
            handle = kernel.OpenEventW(2, False, signal)
            if handle:
                kernel.SetEvent(ctypes.c_void_p(handle))
                kernel.CloseHandle(ctypes.c_void_p(handle))
        win.events.loaded += notify_ready
    win.events.loaded += lambda: bind_input_drop(win)
    win.events.closing += lambda: save_geom(win)

    # 全局快捷键截图（Ctrl+Alt+S），注册失败不影响主流程
    if owns_server:
        try:
            import hotkey
            hotkey.start()
        except Exception:
            pass
    # private_mode=True（默认）会清空 localStorage，深色模式等设置就记不住
    store = game_spaces.HOME / "out" / "webview_data"
    store.mkdir(parents=True, exist_ok=True)
    try:
        icon = Path(__file__).with_name("static") / "cutout.ico"
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.start(private_mode=False, storage_path=str(store), icon=str(icon))
    finally:
        if owns_server:
            A.TASKS.pause()
            A.cancel_batch()
            A.cancel_refuse()
            A.processes.shutdown_processes()
    if reopening.is_set():
        env = os.environ.copy()
        env.pop(game_spaces.ENV, None)
        subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve())],
                         cwd=CODE, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


if __name__ == "__main__":
    try:
        # Keep diagnostics even when launched without a console.
        import faulthandler
        GEOM.parent.mkdir(parents=True, exist_ok=True)
        with GEOM.with_name("desktop-fault.log").open("a", encoding="utf-8") as diagnostic:
            faulthandler.enable(diagnostic)
            try:
                main()
            finally:
                faulthandler.disable()
    except Exception as error:
        import traceback
        try:
            target = GEOM.with_name("startup.log")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass  # A read-only install must not mask the original startup failure.
        if isinstance(error, NoFreePort):
            raise SystemExit(21)
        if isinstance(error, PermissionError):
            raise SystemExit(22)
        raise
