"""只监听指定目录的新增图片。保留所有原件，合并短时间内的相同提示。"""
import hashlib
import json
import uuid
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
        # Compare both ends to the background, then require actual light strokes.
        # A smooth gradient or the edge of the second tab alone is insufficient.
        background = row[:,132:147].mean()
        if (row[:,92:129].mean()+20 < background and row[:,90:119].std()>15
                and min(row[:,i:i+4].mean() for i in range(121,127))+16 < background
                and row[:,103:122].std()>12):
            return "已收基础页 · 可补拍科普"
        return "已收基础页 · 集中校对"
    return "已采集 · 页签待核"


class Inbox:
    """One task per exact pixel digest, with all surviving sources retained."""
    def __init__(self, ledger=None, *, limit=8):
        self.lock = threading.RLock()
        self.seen = {}
        self.unstable = {}
        self.errors = {}
        self.pending = {}
        self.sources = {}
        self.last = {}
        self.root = None
        self.wake = threading.Event()
        self.ready = False
        self.notice = ""
        self.serial = self.backlog = 0
        self.ledger = ledger
        self.session = uuid.uuid4().hex
        self.limit = limit
        self.baseline = set()
        self.warning = ""
        self.muted = False

    def _log(self, event):
        if not self.ledger:
            return
        try:
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a", encoding="utf8") as f:
                f.write(json.dumps(event, ensure_ascii=False)+"\n")
        except OSError:
            self.warning = "记录未保存，原图仍在来源目录"

    def _restore(self, directory):
        if not self.ledger or not self.ledger.is_file():
            return
        try:
            found = {}
            with self.ledger.open(encoding="utf8", errors="replace") as lines:
                for line in lines:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and isinstance(row.get("path"), str):
                            path = Path(row["path"])
                            if path.parent == directory:
                                found[path] = row.get("version")
                    except (ValueError, TypeError):
                        continue
            for p, version in found.items():
                if p in self.seen and list(self.seen[p]) == version:
                    self.baseline.add(p)
                    self.seen.pop(p)
        except OSError:
            self.warning = "无法恢复历史来源，请手动检查目录"

    @staticmethod
    def version(path):
        st = path.stat()
        return st.st_size, st.st_mtime_ns

    def _drop(self, path):
        row = self.sources.pop(path, None)
        if row and self.pending.get(row["pixels"]) == path:
            sig = row["pixels"]
            self.pending.pop(sig)
            for p, r in self.sources.items():
                if r["pixels"] == sig and p.is_file():
                    self.pending[sig] = p
                    break

    def accept(self, path, *, boot=False):
        path = Path(path).absolute()
        version = self.version(path)
        with Image.open(path) as original:
            im = original.convert("RGBA")
        sig = hashlib.sha256(str(im.size).encode()+im.tobytes()).hexdigest()
        # Similarity is used only to quiet bursts of notifications.
        tiny = np.asarray(im.convert("L").resize((32, 18)), dtype=np.int16)
        tip = analyze(im)
        row = dict(session=self.session, time=time.time(), version=version, path=str(path),
                   pixels=sig, file=hashlib.sha256(path.read_bytes()).hexdigest(), tip=tip,
                   source="监听" if path.parent == self.root else "收件箱")
        if version != self.version(path):
            raise OSError("图片仍在写入")
        with self.lock:
            self._drop(path)
            self.sources[path] = row
            duplicate = sig in self.pending
            self.pending.setdefault(sig, path)
            if not boot:
                self._log(row)
            if boot or duplicate:
                return ""
            now = time.monotonic()
            earlier = self.last.get(tip)
            if earlier and now-earlier[0] < 2 and np.abs(tiny-earlier[1]).mean() < 1.5:
                return ""
            self.last[tip] = (now, tiny)
            self.notice = tip
            self.serial += 1
            return tip

    def snapshot(self):
        with self.lock:
            for p in list(self.sources):
                if not p.is_file():
                    self._drop(p)
                    self.seen.pop(p, None)
            return list(self.pending.values()), self.serial, self.notice

    def report(self):
        with self.lock:
            return dict(session=self.session, backlog=self.backlog, warning=self.warning, muted=self.muted,
                        errors=[p.name for p in self.errors], sources=[
                            dict(name=p.name, digest=r["pixels"][:12], tip=r["tip"], source=r["source"],
                                 duplicate=self.pending.get(r["pixels"]) != p) for p,r in self.sources.items()])

    def scan(self, inbox, external):
        inbox = inbox.absolute()
        external = external.absolute() if external else None
        if external == inbox:
            external = None
        if external != self.root:
            with self.lock:
                for p in list(self.sources):
                    if p.parent != inbox:
                        self._drop(p)
                for table in (self.seen, self.unstable, self.errors):
                    for p in list(table):
                        if p.parent != inbox:
                            table.pop(p)
                self.root = external
                if external and external.is_dir():
                    for p in external.iterdir():
                        if p.suffix.lower() in SUFFIXES and p.is_file():
                            self.seen[p] = self.version(p)
                    self._restore(external)
        latest = ""
        remaining, waiting = self.limit, 0
        for folder in dict.fromkeys([inbox, external]):
            if not folder or not folder.is_dir():
                continue
            for path in folder.iterdir():
                if path.suffix.lower() not in SUFFIXES or not path.is_file():
                    continue
                if not self.ready and folder == inbox:
                    self.baseline.add(path)
                try:
                    version = self.version(path)
                    if self.seen.get(path) == version:
                        continue
                    if self.unstable.get(path) != version:
                        with self.lock:
                            self._drop(path)
                            self.unstable[path] = version
                            self.errors.pop(path, None)
                        if folder != inbox:
                            waiting += 1
                            continue
                    if self.errors.get(path,0) > time.monotonic():
                        continue
                    if remaining <= 0:
                        waiting += 1
                        continue
                    remaining -= 1
                    latest = self.accept(path, boot=path in self.baseline) or latest
                    self.baseline.discard(path)
                    with self.lock:
                        self.seen[path] = version
                        self.unstable.pop(path,None)
                        self.errors.pop(path,None)
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    with self.lock:
                        self.errors[path] = time.monotonic()+3
        self.backlog = waiting
        self.ready = True
        return latest


watch = Inbox()


def start(inbox, config, notify):
    watch.ledger = inbox.parents[1] / "out" / "capture-events.jsonl"
    def run():
        while True:
            try:
                cfg = config()
                value = cfg.get("watch_folder")
                watch.muted = bool(cfg.get("mute_tips"))
                tip = watch.scan(inbox,Path(value) if value else None)
                if tip and not watch.muted:
                    notify(tip)
            except (OSError, ValueError, TypeError):
                logging.exception("截图来源暂时不可读")
            watch.wake.wait(.15 if watch.backlog else .35)
            watch.wake.clear()
    threading.Thread(target=run, daemon=True, name="capture-inbox").start()
