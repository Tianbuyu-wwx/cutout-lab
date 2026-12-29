"""A desktop process owns one data root for its entire lifetime."""
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from config_io import capture_update, read_config, write_config

CODE = Path(__file__).resolve().parents[1]
DEFAULT = "default"
TITLE = "默认空间"
ENV = "CUTOUT_GAME_SPACE"
ID = re.compile("[a-f0-9]{32}")
ERROR = "空间索引或目录异常。请保留原目录并检查 out/game-spaces.json 和 out/spaces。"


def label(text):
    if not isinstance(text, str):
        raise ValueError("请填写空间名")
    value = unicodedata.normalize("NFKC", text).strip()
    if not re.fullmatch(r"[\w\u3400-\u9fff·() -]{1,24}", value) or not any(c.isalnum() for c in value):
        raise ValueError("请使用 1 至 24 个汉字、字母、数字、空格、括号或短横线")
    return value


def identity(title):
    return hashlib.sha256(("cutout-space/1:" + label(title).casefold()).encode()).hexdigest()


def plain(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or path.resolve() != path:
        raise ValueError(ERROR)


class Registry:
    def __init__(self, code):
        self.root = Path(code).resolve()
        self.file = self.root/"out/game-spaces.json"
        self.storage = self.root/"out/spaces"

    def read(self):
        for p in (self.file.parent, self.file, self.storage):
            plain(p)
        if not self.file.exists():
            return dict(active=DEFAULT, names={DEFAULT: TITLE}, revision="initial")
        record = read_config(self.file)
        if not isinstance(record, dict) or set(record) != {"active","revision","names"}:
            raise ValueError(ERROR)
        names = record["names"]
        if (not isinstance(names, dict) or names.get(DEFAULT) != TITLE
                or not isinstance(record["active"], str) or record["active"] not in names
                or not isinstance(record["revision"], str) or not ID.fullmatch(record["revision"])
                or any(not ID.fullmatch(k) for k in names if k != DEFAULT)
                or any(label(n) != n for n in names.values())
                or len(set(n.casefold() for n in names.values())) != len(names)):
            raise ValueError(ERROR)
        return record

    def resolve(self, record, key):
        if key == DEFAULT:
            return self.root
        if not isinstance(key, str) or not ID.fullmatch(key) or key not in record["names"]:
            raise ValueError("空间不存在，请重新打开")
        path = self.storage/key
        marker = path/"owner.json"
        for p in (path, marker, path/"out", path/"wiki截图"):
            plain(p)
        if not path.is_dir() or read_config(marker) != dict(key=key, title=record["names"][key]):
            raise ValueError(ERROR)
        return path

    def change(self, revision, *, target=None, title=None):
        if (target is None) == (title is None):
            raise ValueError("请选择现有空间，或填写新空间名")
        plain(self.file.parent)
        with capture_update(self.file):
            record = self.read()
            if revision != record["revision"]:
                raise RuntimeError("空间列表已变化，请重新打开")
            if title is not None:
                title = label(title)
                if title.casefold() in {n.casefold() for n in record["names"].values()}:
                    raise ValueError("空间名已存在，请直接切换")
                target = uuid4().hex
                folder = self.storage/target
                folder.mkdir(parents=True, exist_ok=False)
                write_config(folder/"owner.json", dict(key=target, title=title))
                record["names"][target] = title
            self.resolve(record, target)
            if target == record["active"]:
                raise ValueError("已在这个空间")
            record.update(active=target, revision=uuid4().hex)
            write_config(self.file, record)
            return record


def boot():
    """Called once before app imports. Subprocesses inherit the pinned identifier."""
    registry = Registry(CODE)
    record = registry.read()
    registry.resolve(record, record["active"])
    os.environ[ENV] = record["active"]
    return record


def selection():
    key = os.environ.get(ENV, DEFAULT)
    if key == DEFAULT:
        return CODE, TITLE
    registry = Registry(CODE)
    record = registry.read()
    return registry.resolve(record, key), record["names"][key]


def initialize():
    global HOME, NAME, TAG
    HOME, NAME = selection()
    TAG = identity(NAME) if HOME != CODE else ""


initialize()


def data_root(root):
    return HOME if root == CODE else root


def template_root(root):
    return CODE if root == HOME else root


def stamp(meta):
    if TAG:
        meta["space"] = TAG
    else:
        meta.pop("space", None)


class LegacyTransfer(ValueError):
    pass


def check(meta, *, allow_unmarked=False):
    if not isinstance(meta, dict):
        raise ValueError("请检查文件的空间信息")
    if "space" in meta:
        if meta["space"] != TAG or not TAG:
            raise ValueError("文件属于其他游戏空间，请切换到对应空间")
    elif TAG and not allow_unmarked:
        raise LegacyTransfer("没有空间标记，请先核对文件来源")


def allowed(path, *, tree=False):
    """Do not let recursive imports rediscover another space inside the install."""
    path = Path(path).resolve()
    spaces = CODE/"out/spaces"
    if HOME != CODE and path.is_relative_to(HOME):
        return True
    if path.is_relative_to(spaces):
        return False
    if HOME != CODE and (path.is_relative_to(CODE/"out") or path.is_relative_to(CODE/"wiki截图")):
        return False
    return not (tree and spaces.is_relative_to(path))
