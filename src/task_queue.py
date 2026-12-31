"""Persistent, opt-in FIFO. A worker writes only to its own result folder."""
from hashlib import file_digest, sha256
import json
import re
import shutil
from pathlib import Path
from threading import Event, RLock, Thread
from time import monotonic, time
from uuid import uuid4

import dataset
import game_spaces


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def stamp(path):
    file = Path(path)
    if not file.is_absolute() or file.resolve(strict=True) != file or not game_spaces.allowed(file):
        raise ValueError("原图位置不再可用，请重新选择")
    if file.suffix.lower() not in dataset.IMG_EXT:
        raise ValueError("请重新选择图片")
    stat = file.stat()
    return f"{stat.st_mtime_ns}-{stat.st_size}"


def write(path, data):
    with dataset.atomic_path(path) as temp:
        temp.write_text(json.dumps(data, ensure_ascii=False), "utf8")


def check_key(key):
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}",key):
        raise ValueError("任务编号异常")


def result_files(folder):
    index = folder / "_raw.json"
    data = json.loads(index.read_bytes())
    game_spaces.check(data["meta"])
    check_key(data["meta"]["import_id"])
    names = set()
    for row in data["details"]:
        for part in [row, *row.get("证据页",[])]:
            name = part.get("图标")
            if name:
                if not dataset.is_icon_name(name):
                    raise ValueError("结果包含异常图标名")
                names.add(name)
    entries = [index, *(folder/n for n in sorted(names))]
    if any(x.resolve(strict=True) != x for x in entries):
        raise ValueError("结果目录已变动")
    return data, names, sha256("".join(digest(x) for x in entries).encode()).hexdigest()


def review_marker(data):
    """Tie a saved review to all icons and the current batch's private corrections."""
    batch=data["meta"]["import_id"]
    check_key(batch)
    game_spaces.check(data["meta"])
    names=set()
    for row in data["details"]:
        for part in [row,*row.get("证据页",[])]:
            name=part.get("图标")
            if name:
                if not dataset.is_icon_name(name):
                    raise ValueError("请检查图标名称")
                names.add(name)
    paths=[dataset.DATA/name for name in sorted(names)]
    edits=dataset.DATA/("corrections-"+batch+".json")
    if edits.exists():
        paths.append(edits)
    if any(p.resolve()!=p for p in paths):
        raise ValueError("图标或校对文件位置已变动")
    check=sha256(json.dumps(data,sort_keys=True).encode())
    for path in paths:
        check.update(digest(path).encode())
    return check.hexdigest()


def remember_review(data):
    # Called only from the normal dataset backup. No extra copies of icons.
    root=dataset.DATA.parent/"batch_queue"
    tasks=root/"tasks.json"
    batch=(data.get("meta") or {}).get("import_id")
    if not batch or not tasks.is_file() or tasks.resolve()!=tasks:
        return
    rows=json.loads(tasks.read_bytes())["items"]
    for row in rows:
        if row.get("batch")==batch and row["state"] in ("done","opened"):
            check_key(row["key"])
            folder=root/row["key"]
            if not folder.is_dir() or folder.resolve()!=folder:
                return
            write(folder/"review.json",dict(raw=data,signature=review_marker(data)))
            break


def reopen(folder,batch):
    path=folder/"review.json"
    if path.resolve()!=path or not path.exists():
        raise ValueError("没有可恢复的校对快照，请打开已保存的工作包")
    record=json.loads(path.read_bytes())
    raw=record["raw"]
    if raw["meta"]["import_id"]!=batch or record["signature"]!=review_marker(raw):
        raise ValueError("成品或校对记录已变化，不能自动恢复")
    dataset.backup()
    write(dataset.DATA/"_raw.json",raw)
    try:
        timing=json.loads((folder/"_timing.json").read_bytes())
        if timing.get("batch")==batch:
            write(dataset.DATA/"_timing.json",timing)
    except (OSError,ValueError,AttributeError):
        pass


def activate(folder, expected):
    """Commit a result once, preserving page references and original source links."""
    data, names, fingerprint = result_files(folder)
    if expected != fingerprint:
        raise ValueError("结果已变化，无法载入")
    target = dataset.DATA
    target.mkdir(parents=True,exist_ok=True)
    moved = []
    renamed = {}
    try:
        for name in names:
            src = folder/name
            new = target/("queue-"+uuid4().hex+".png")
            with dataset.atomic_path(new) as temp:
                shutil.copyfile(src,temp)
                if digest(temp) != digest(src):
                    raise OSError("copy failed")
            moved.append(new)
            renamed[name] = new.name
        for row in data["details"]:
            for part in [row, *row.get("证据页",[])]:
                if part.get("图标"):
                    part["图标"] = renamed[part["图标"]]
        dataset.save(data["details"],data["captures"],source=data["meta"].get("source",""),
                     import_id=data["meta"]["import_id"])
    except Exception:
        for f in moved:
            f.unlink(missing_ok=True)
        raise
    try:
        timing = json.loads((folder/"_timing.json").read_bytes())
        if timing.get("batch") == data["meta"]["import_id"]:
            write(target/"_timing.json",timing)
    except (OSError, ValueError, AttributeError):
        pass


class TaskQueue:
    def __init__(self, root, execute):
        self.root = root
        self.execute = execute
        self.lock = RLock()
        self.stop = Event()
        self.busy = False
        self.child = None
        self.current = None
        self.started = None
        self.warning = ""

    def directory(self,key):
        check_key(key)
        p = self.root/key
        if p.resolve() != p:
            raise ValueError("请检查队列目录")
        return p

    def load(self):
        path = self.root/"tasks.json"
        if path.resolve() != path:
            raise ValueError("请检查队列路径")
        if not path.exists():
            return dict(version="empty",items=[])
        body = json.loads(path.read_bytes())
        check_key(body["version"])
        keys = set()
        for item in body["items"]:
            key = item["key"]
            check_key(key)
            if key in keys or item["state"] not in ("ready","active","failed","done","opened","paused"):
                raise ValueError("请检查任务清单")
            keys.add(key)
            if item["state"]=="active" and self.current!=key:
                item.update(state="paused",reason="上次中断，可以从检查点继续")
        return body

    def save(self,data):
        self.root.mkdir(parents=True,exist_ok=True)
        data["version"] = uuid4().hex
        write(self.root/"tasks.json",data)

    def snapshot(self):
        with self.lock:
            body=self.load()
            items=[]
            for item in body["items"]:
                row = {k:item[k] for k in ("key","state","reason","count","created","settings","seconds","failed") if k in item}
                row["sample"] = Path(item["files"][0]).name
                if item["key"]==self.current:
                    row["elapsed"]=int(monotonic()-self.started)
                    report=self.directory(item["key"])/"run.log"
                    if report.is_file():
                        try:
                            with report.open("rb") as f:
                                f.seek(max(0,report.stat().st_size-32768))
                                matches=re.findall(rb"(?m)^\[(\d+)/(\d+)\]\s+\d+ms",f.read())
                                if matches:
                                    row["progress"],row["total"]=map(int,matches[-1])
                        except OSError:
                            pass
                items.append(row)
            return dict(version=body["version"],busy=self.busy,stopping=self.busy and self.stop.is_set(),
                        warning=self.warning,items=items)

    def change(self,op,version,*,key=None,selection=None,settings=None):
        with self.lock:
            body=self.load()
            rows=body["items"]
            if body["version"]!=version or self.busy:
                raise RuntimeError("队列已更新或正在运行，请刷新后操作")
            if op=="add":
                if not selection or len(rows)>=12:
                    raise ValueError("请先选图，队列最多保留 12 批")
                files=[r["file"] for r in selection]
                stamps=[stamp(p) for p in files]
                if any(r.get("v")!=v for r,v in zip(selection,stamps)):
                    raise ValueError("原图已变化，请刷新待处理列表")
                if any(r["files"]==files and r["settings"]==settings and r["stamps"]==stamps
                       and r["state"]!="opened" for r in rows):
                    raise ValueError("相同任务已在队列中")
                rows.append(dict(key=uuid4().hex,state="ready",created=int(time()),settings=settings,
                                 count=len(files),files=files,stamps=stamps,reason=""))
            elif op=="start":
                todo=[r["key"] for r in rows if r["state"] in ("ready","paused")]
                if not todo:
                    raise ValueError("请先添加任务，或把失败的任务重新排队")
                self.warning=""
                self.stop.clear()
                self.busy=True
                try:
                    Thread(target=self.work,args=(todo,),daemon=True).start()
                except Exception:
                    self.busy=False
                    raise
                return
            else:
                row=next((r for r in rows if r["key"]==key),None)
                if not row:
                    raise RuntimeError("任务已移除")
                if op=="remove":
                    folder=self.directory(key)
                    if folder.exists():
                        # Refuse redirected folders, including nested Windows junctions.
                        if any(p.resolve()!=p or p.is_symlink() for p in folder.rglob("*")):
                            raise ValueError("队列目录含重定向，请检查")
                        shutil.rmtree(folder)
                    rows.remove(row)
                elif op=="retry" and row["state"]=="failed":
                    self.check_sources(row)
                    row.update(state="ready",reason="")
                elif op=="open" and row["state"] in ("done","opened"):
                    self.check_sources(row)
                    folder=self.directory(key)
                    live=dataset.DATA/"_raw.json"
                    if not live.exists() or dataset.load()["meta"].get("import_id")!=row["batch"]:
                        if row["state"]=="opened" or (folder/"review.json").exists():
                            reopen(folder,row["batch"])
                        else:
                            activate(folder,row["signature"])
                    row.update(state="opened")
                else:
                    raise ValueError("请选择可用的任务操作")
            try:
                self.save(body)
            except OSError:
                if op!="open":
                    raise
                # The dataset was committed. Re-selecting it must not duplicate it.
                self.warning="校对记录已载入，队列状态未写入。请清理磁盘后再打开队列。"

    @staticmethod
    def check_sources(row):
        if [stamp(p) for p in row["files"]]!=row["stamps"]:
            raise ValueError("源图已变化，请重新加入这一批")

    def pause(self):
        with self.lock:
            if self.busy:
                self.stop.set()
                if self.child and self.child.poll() is None:
                    self.child.kill()
            return self.busy

    def work(self,todo):
        try:
            for key in todo:
                with self.lock:
                    if self.stop.is_set():
                        break
                    body=self.load()
                    row=next(r for r in body["items"] if r["key"]==key)
                    self.current=key
                    self.started=monotonic()
                    row.update(state="active",reason="")
                    self.save(body)
                try:
                    self.check_sources(row)
                    folder=self.directory(key)
                    folder.mkdir(exist_ok=True)
                    if any(p.resolve()!=p or p.is_symlink() for p in folder.rglob("*")):
                        raise ValueError("异常任务文件夹")
                    write(folder/"inputs.json",row["files"])
                    with (folder/"run.log").open("w",encoding="utf8") as log:
                        with self.lock:
                            if self.stop.is_set():
                                raise InterruptedError
                            self.child=self.execute(folder,log,row["settings"])
                        code=self.child.wait()
                    if code:
                        raise OSError("batch failed")
                    self.check_sources(row)
                    raw,_,signature=result_files(folder)
                    row.update(state="done",batch=raw["meta"]["import_id"],signature=signature,
                               failed=sum(bool(r.get("处理错误")) for r in raw["details"]))
                except Exception:
                    if self.stop.is_set():
                        row.update(state="paused",reason="已暂停，可继续未完成的图片")
                    else:
                        row.update(state="failed",reason="请检查输入位置、模型和磁盘空间，再点击重新排队")
                with self.lock:
                    self.child=None
                    self.current=None
                    row["seconds"]=round(monotonic()-self.started,1)
                    self.save(body)
                    if row["state"]=="failed":
                        break
        except Exception:
            self.warning="任务记录保存失败，请检查磁盘空间后刷新。未开始的任务仍保留。"
        finally:
            with self.lock:
                self.current=self.child=None
                self.busy=False
