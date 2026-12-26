"""Foreground-only target selection for the desktop hotkey. No polling or input simulation."""
import ctypes
from ctypes import wintypes as wt
from contextlib import contextmanager
from dataclasses import dataclass
import os
import time

import numpy as np
from PIL import ImageGrab


@dataclass(frozen=True)
class View:
    hwnd: int
    pid: int
    frame: tuple
    client: tuple
    title: str


@contextmanager
def physical_pixels():
    switch = ctypes.windll.user32.SetThreadDpiAwarenessContext
    switch.restype = ctypes.c_void_p
    old = switch(ctypes.c_void_p(-4))
    if not old:
        raise OSError("无法确认屏幕缩放")
    try:
        yield
    finally:
        switch(ctypes.c_void_p(old))


def foreground():
    api = ctypes.windll.user32
    api.GetForegroundWindow.restype = wt.HWND
    handle = api.GetForegroundWindow()
    hwnd = wt.HWND(handle)
    pid = wt.DWORD()
    if not handle or not api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or pid.value == os.getpid():
        raise ValueError("请切到目标窗口")
    frame, rect, origin = wt.RECT(), wt.RECT(), wt.POINT()
    if (api.IsIconic(hwnd) or not api.IsWindowVisible(hwnd)
            or not api.GetClientRect(hwnd, ctypes.byref(rect))
            or not api.ClientToScreen(hwnd, ctypes.byref(origin))
            or not api.GetWindowRect(hwnd, ctypes.byref(frame)) or min(rect.right, rect.bottom) < 32):
        raise ValueError("窗口不可见或尺寸异常")
    x, y = origin.x, origin.y
    client = (x, y, x+rect.right, y+rect.bottom)
    api.GetWindow.restype = wt.HWND
    above = api.GetWindow(hwnd, 3)  # GW_HWNDPREV
    while above:
        other = wt.HWND(above)
        bounds = wt.RECT()
        if (api.IsWindowVisible(other) and not api.IsIconic(other)
                and api.GetWindowRect(other, ctypes.byref(bounds))
                and bounds.left < client[2] and bounds.right > x
                and bounds.top < client[3] and bounds.bottom > y):
            raise ValueError("窗口有遮挡，请移开悬浮窗")
        above = api.GetWindow(other, 3)
    title = ctypes.create_unicode_buffer(96)
    api.GetWindowTextW(hwnd, title, len(title))
    return View(handle, pid.value, (frame.left, frame.top, frame.right, frame.bottom), client, title.value)


def client_image(view, im):
    x, y, r, b = view.client
    left, top, right, bottom = view.frame
    if im.size == (r-x, b-y):
        return im
    if im.size != (right-left, bottom-top) or x < left or y < top or r > right or b > bottom:
        raise ValueError("无法核对客户区尺寸")
    return im.crop((x-left, y-top, r-left, b-top))


def still(a, b):
    def sample(im):
        g = np.asarray(im.convert("L").resize((160, 90)), dtype=np.int16)
        return np.concatenate((g[4:22].flatten(), g[58:78, :78].flatten()))
    delta = abs(sample(a) - sample(b))
    return delta.mean() < 1 and np.count_nonzero(delta > 12) < 8


class Scope:
    def __init__(self):
        self.reset()

    def reset(self):
        self.target = None
        self.label = "未选窗口"

    def capture(self, stable=False):
        view = foreground()
        if self.target is None:
            self.target = (view.hwnd, view.pid)
            self.label = f"{view.title[:45]} · 客户区 {view.client}"
            return None
        if self.target != (view.hwnd, view.pid):
            raise ValueError("请切回已选窗口")
        previous = None
        for _ in range(4):
            im = client_image(view, ImageGrab.grab(window=view.hwnd))
            if foreground() != view or self.target != (view.hwnd, view.pid):
                raise ValueError("窗口已变化，未保存")
            if not stable or previous is not None and still(previous, im):
                return im
            previous = im
            time.sleep(.12)
        raise ValueError("画面尚未稳定，请重拍")


scope = Scope()
