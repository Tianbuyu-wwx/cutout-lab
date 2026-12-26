"""只监听指定目录的新增图片。保留所有原件，合并短时间内的相同提示。"""
import hashlib
import logging
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

SUFFIXES = {".png",".jpg",".jpeg",".bmp",".webp"}


def analyze(image):
    gray = np.asarray(image.convert("L").resize((320,180), Image.Resampling.BILINEAR))
    # 只在页签左侧出现浅色胶囊，且第三栏能看到深色入口时提示。
    # 横纵比与窗口标题栏会改变页签位置。按亮色像素面积找选中的胶囊。
    gray = gray.astype(np.float32)
    y = max(range(125,148), key=lambda t: (gray[t-5:t+6,17:132]>221).sum())
    line = gray[y-5:y+6]
    def active(col):
        return (line[:,col:col+33]>220).sum() >= 66
    if active(94) and not active(20) and not active(57):
        return "已收科普 · 长文可继续翻页"
    if active(20) and not active(94) and not active(57):
        row=line[2:9]
        if row[:,92:129].mean()+24<row[:,132:147].mean() and row[:,90:119].std()>15:
            return "已收基础页 · 可补拍科普"
        return "已收基础页 · 集中校对"
    return "已采集 · 页签待核"


class Inbox:
    def __init__(self):
        self.lock = threading.RLock()
        self.seen = {}
        self.unstable = {}
        self.pending = {}
        self.aliases = {}
        self.last = {}
        self.root = None
        self.wake = threading.Event()
        self.ready = False
        self.notice = ""
        self.serial = 0

    def accept(self, path, *, boot=False):
        path = Path(path)
        with Image.open(path) as original:
            original.load()
            im = original.convert("RGB")
        # 确认逐像素相同才共享处理任务，滚动一行也要保留。
        sig = hashlib.sha256(str(im.size).encode()+im.tobytes()).hexdigest()
        with self.lock:
            first = self.pending.get(sig)
            if first and first.exists():
                if first != path:
                    self.aliases.setdefault(first,set()).add(path)
            else:
                self.pending[sig] = path
            now = time.monotonic()
            previous = self.last.get(sig,0)
            self.last[sig] = now
            if boot or (previous and (first and first.is_file() or now-previous < 4)):
                return ""
            self.notice = analyze(im)
            self.serial += 1
            return self.notice

    def snapshot(self):
        with self.lock:
            paths = [p for p in self.pending.values() if p.is_file()]
            return paths, self.serial, self.notice

    def scan(self, inbox, external):
        if external != self.root:
            self.root = external
            if external and external.is_dir():
                for path in external.iterdir():
                    if path.suffix.lower() in SUFFIXES and path.is_file():
                        st = path.stat()
                        self.seen[path] = (st.st_size,st.st_mtime_ns)
        latest = ""
        for folder in dict.fromkeys([inbox,external]):
            if not folder or not folder.is_dir():
                continue
            for path in folder.iterdir():
                if path.suffix.lower() not in SUFFIXES or not path.is_file():
                    continue
                try:
                    stat = path.stat()
                    version = (stat.st_size,stat.st_mtime_ns)
                    if self.seen.get(path) == version:
                        continue
                    if self.unstable.get(path) != version:
                        self.unstable[path] = version
                        if folder != inbox:
                            continue
                    if not self.ready and folder==inbox:
                        self.pending[("legacy",path)] = path
                    else:
                        latest = self.accept(path) or latest
                    self.seen[path] = version
                    self.unstable.pop(path,None)
                except (OSError, ValueError, SyntaxError):
                    continue
        self.ready = True
        return latest


watch = Inbox()


def start(inbox, config, notify):
    def run():
        while True:
            try:
                value = config().get("watch_folder")
                tip = watch.scan(inbox,Path(value) if value else None)
                if tip:
                    notify(tip)
            except (OSError, ValueError, TypeError):
                logging.exception("截图来源暂时不可读")
            watch.wake.wait(.35)
            watch.wake.clear()
    threading.Thread(target=run, daemon=True, name="capture-inbox").start()
