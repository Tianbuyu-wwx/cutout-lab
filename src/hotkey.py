"""全局快捷键截图：Ctrl+Alt+S 截全屏 → 存 wiki截图/inbox/ → 立刻弹悬浮提示。

提示窗进程跟随热键监听进程退出。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
INBOX = ROOT / "wiki截图" / "inbox"
CFG = ROOT / "out" / "notify_config.json"
NOTIFY_PORT = 7861

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
MODS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN}
WM_HOTKEY = 0x0312

GROUP_WINDOW = 3.0      # 3 秒内连拍算一组


def load_cfg() -> dict:
    try:
        value = json.loads(CFG.read_text(encoding="utf-8"))
        if isinstance(value, dict) and type(value.get("target_only", False)) is bool:
            return value
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    return {"capture_disabled": True}


def parse_hotkey(s: str):
    parts = [p.strip().lower() for p in (s or "ctrl+alt+s").split("+") if p.strip()]
    mods, key = 0, None
    for p in parts:
        if p in MODS:
            mods |= MODS[p]
        else:
            key = p
    key = key or "s"
    vk = ord(key.upper()) if len(key) == 1 else 0x70
    return mods, vk


def notify(n: int = 1, tip="") -> None:
    from urllib.parse import quote
    try:
        urlopen(f"http://127.0.0.1:{NOTIFY_PORT}/shot?n={n}&tip={quote(tip)}", timeout=0.8).read()
    except Exception:
        pass


def ensure_notify() -> None:
    """启动独立提示窗，使用当前监听进程的 PID 标识生命周期。"""
    try:
        with socket.create_connection(("127.0.0.1", NOTIFY_PORT), 0.4):
            return
    except OSError:
        pass
    try:
        subprocess.Popen([sys.executable, "-B", str(ROOT / "src" / "notify.py"), str(os.getpid())],
                         cwd=str(ROOT), creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:
        pass


def grab_and_save(tag: str = "") -> Path | None:
    from PIL import ImageGrab
    from capture_scope import physical_pixels, scope
    cfg = load_cfg()
    if cfg.get("capture_disabled"):
        raise ValueError("截图配置损坏，请在设置中重新保存")
    if cfg.get("target_only"):
        with physical_pixels():
            im = scope.capture(cfg.get("stable"))
        if im is None:
            return None
    else:
        im = ImageGrab.grab(all_screens=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y_%m_%d %H_%M_%S_%f") + (f"_{tag}" if tag else "") + ".png"
    dst = INBOX / name
    temp = dst.with_suffix(".partial")
    im.save(temp, format="PNG")
    temp.replace(dst)
    return dst


def start() -> bool:
    cfg = load_cfg()
    mods, vk = parse_hotkey(cfg.get("hotkey", "ctrl+alt+s"))
    ensure_notify()
    from capture_watch import start as start_watch, watch
    start_watch(INBOX, load_cfg, lambda message: notify(1, message))
    state = {"last": 0.0, "count": 0}

    def run():
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(None, 1, mods, vk):
            return
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY:
                try:
                    now = time.time()
                    if now - state["last"] <= GROUP_WINDOW:
                        state["count"] += 1
                    else:
                        state["count"] = 1
                    state["last"] = now
                    p = grab_and_save()
                    if p:
                        watch.wake.set()
                        watch.warning = ""
                    else:
                        watch.warning = "已锁定窗口，再按一次截图"
                        if not watch.muted:
                            notify(0, watch.warning)
                except Exception as exc:
                    watch.warning = str(exc) if isinstance(exc, ValueError) else "截图失败，请检查权限与窗口"
                    if not watch.muted:
                        notify(0, watch.warning)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    time.sleep(0.25)
    return t.is_alive()


if __name__ == "__main__":
    ok = start()
    print("热键监听中，Ctrl+C 退出" if ok else "热键注册失败（可能被其他程序占用）")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
