"""数据集读写：统一入口 + 自动备份，防止试跑覆盖正式成果。"""
from __future__ import annotations

import json
import os
import re
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from uuid import uuid4

import game_spaces

ROOT = game_spaces.HOME
DATA = ROOT / "out" / "wiki_data"
HIST = DATA / "_history"
KEEP = 5
IMG_EXT = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})


def folder_images(folder: Path):
    """The GUI preview and the batch command accept the same image paths."""
    if not game_spaces.allowed(folder, tree=True):
        raise ValueError("请只选择当前游戏空间的目录")
    return [child for child in sorted(folder.rglob("*"))
            if child.suffix.lower() in IMG_EXT and child.is_file()]


def unique_paths(paths):
    """Preserve selection order. Resolve aliases before --limit and resume keys."""
    seen = set()
    result = []
    for path in paths:
        full = path.resolve()
        key = os.path.normcase(str(full))
        if key not in seen:
            seen.add(key)
            result.append(full)
    return result


def backup() -> str:
    """Snapshot the index and its referenced icons before replacing either."""
    src = DATA / "_raw.json"
    if not src.exists():
        return ""
    HIST.mkdir(parents=True, exist_ok=True)
    dst = HIST / f"_raw_{time.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.zip"
    with atomic_path(dst) as tmp:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(src, "_raw.json")
            try:
                index = load()
                rows = index["details"]
            except (ValueError, AttributeError):
                index = None
                rows = []
            rows = rows if isinstance(rows, list) else []
            names = set()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                icon = row.get("图标")
                if is_icon_name(icon):
                    names.add(icon)
                pages = row.get("证据页")
                if isinstance(pages, list):
                    for page in pages:
                        icon = page.get("图标") if isinstance(page, dict) else None
                        if is_icon_name(icon):
                            names.add(icon)
            for name in sorted(names):
                if (DATA / name).is_file():
                    bundle.write(DATA / name, name)
            corr = DATA / "corrections.json"
            try:
                token = index["meta"].get("import_id","") if index is not None else ""
                if isinstance(token,str) and token.isalnum() and len(token)==32:
                    corr = DATA / ("corrections-"+token+".json")
            except (ValueError, AttributeError):
                pass
            if corr.is_file():
                bundle.write(corr, "corrections.json")
    if isinstance(index,dict) and (DATA.parent/"batch_queue"/"tasks.json").is_file():
        from task_queue import remember_review
        try:
            remember_review(index)
        except (OSError,KeyError,ValueError,TypeError,AttributeError):
            # A missing optional queue snapshot must not prevent a normal backup.
            pass
    olds = []
    for p in HIST.glob("_raw_*"):
        if p == dst or not re.fullmatch(r"_raw_[0-9]{8}_[0-9]{6}(?:_[a-fA-F0-9]{8})?\.(?:json|zip)", p.name):
            continue
        try:
            if p.is_symlink() or not p.is_file():
                continue
            olds.append((p.stat().st_mtime_ns, p))
        except OSError:
            pass
    olds.sort(key=lambda item: (-item[0], item[1].name))
    for _, old in olds[max(0, KEEP - 1):]:
        try:
            old.unlink()
        except OSError:
            pass
    return dst.name


@contextmanager
def atomic_path(path):
    with NamedTemporaryFile(dir=path.parent, suffix=path.suffix, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        yield tmp
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_icon(icon, path):
    from PIL import Image
    with atomic_path(path) as tmp:
        icon.save(tmp, format="PNG")
        with Image.open(tmp) as check:
            if check.format != "PNG" or check.size != icon.size:
                raise ValueError("图标写入校验失败")
            check.verify()


def is_icon_name(name):
    return (isinstance(name, str) and name.lower().endswith(".png")
            and PureWindowsPath(name).name == name and not any(c in name for c in '<>:"|?*\0'))


def strip_source_paths(raw):
    """Paths belong to the local installation, never to an exchanged work bundle."""
    raw["meta"]["source"] = "成果包"
    for row in raw["details"]:
        for item in (row, *row.get("证据页", [])):
            item.pop("源文件路径", None)
            item.pop("_path", None)
    for capture in raw["captures"]:
        capture.pop("_path", None)
        capture.pop("源文件路径", None)


def import_bundle(stream, *, allow_unmarked=False):
    """Validate the entire archive, then commit its index after its new icons."""
    from io import BytesIO

    from PIL import Image

    with zipfile.ZipFile(stream) as archive:
        entries = archive.namelist()
        if entries.count("_raw.json") != 1:
            raise ValueError("成果包必须含有一份 _raw.json")
        try:
            raw = json.loads(archive.read("_raw.json").decode("utf-8-sig"))
        except ValueError as exc:
            raise ValueError("成果索引 _raw.json 无法解析") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("details"), list):
            raise ValueError("成果索引缺少有效的详情列表")
        captures = raw.setdefault("captures", [])
        if (not isinstance(captures, list) or not all(isinstance(row, dict) for row in raw["details"] + captures)
                or not isinstance(raw.setdefault("meta", {}), dict)):
            raise ValueError("成果索引中的记录或元数据格式无效")
        game_spaces.check(raw["meta"], allow_unmarked=allow_unmarked)
        game_spaces.stamp(raw["meta"])
        icons = {}
        for member in entries:
            if not member.startswith("icons/") or not member.lower().endswith(".png"):
                continue
            name = member.removeprefix("icons/")
            if not is_icon_name(name) or name.casefold() in icons:
                raise ValueError("成果包包含无效或重复的图标文件名")
            try:
                with Image.open(BytesIO(archive.read(member))) as image:
                    if image.format != "PNG":
                        raise ValueError("格式不是 PNG")
                    image.verify()
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                raise ValueError(f"图标无法读取：{name}") from exc
            icons[name.casefold()] = name
        used_ids = set()
        for row in raw["details"]:
            # Legacy bundles sometimes keyed rows by name. Two identical names
            # must never share an edit, a confirmation or a library association.
            rid = row.get("id")
            if not isinstance(rid, str) or not rid.strip() or rid.startswith("__") or rid in used_ids:
                row["id"] = uuid4().hex
            used_ids.add(row["id"])
            pages=row.get("证据页",[])
            if not isinstance(pages,list) or not all(isinstance(page,dict) for page in pages):
                raise ValueError("来源页无效")
            for page in pages:
                icon=page.get("图标")
                if icon and (not is_icon_name(icon) or icon.casefold() not in icons):
                    page["图标"]=""
            name = row.get("图标")
            if name and (not is_icon_name(name) or name.casefold() not in icons):
                raise ValueError(f"成果包缺少有效图标：{name}")

        strip_source_paths(raw)
        raw["meta"]["import_id"] = uuid4().hex
        DATA.mkdir(parents=True, exist_ok=True)
        backup()
        used = {path.name.casefold() for path in DATA.iterdir()}
        written = []
        try:
            final_names = {}
            for key, name in icons.items():
                destination = name if key not in used else f"导入-{uuid4().hex}.png"
                target = DATA / destination
                with atomic_path(target) as temp:
                    temp.write_bytes(archive.read(f"icons/{name}"))
                written.append(target)
                final_names[key] = destination
            for row in raw["details"]:
                for item in [row,*row.get("证据页",[])]:
                    if item.get("图标"):
                        item["图标"] = final_names[item["图标"].casefold()]
            with atomic_path(DATA / "_raw.json") as temp:
                temp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            for target in written:
                target.unlink(missing_ok=True)
            raise
    return len(icons)


def save(details: list, captures: list, source: str = "", backup_first: bool = True,
         backup_name: str = "", import_id: str = "") -> dict:
    DATA.mkdir(parents=True, exist_ok=True)
    saved = backup() if backup_first else backup_name
    meta = {
        "source": source,
        "details": len(details),
        "captures": len(captures),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backup_of_previous": saved,
    }
    game_spaces.stamp(meta)
    if import_id:
        meta["import_id"] = import_id
    with atomic_path(DATA / "_raw.json") as tmp:
        tmp.write_text(json.dumps({"meta": meta, "details": details, "captures": captures},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def load() -> dict:
    p = DATA / "_raw.json"
    if not p.exists():
        return {"meta": {}, "details": [], "captures": []}
    d = json.loads(p.read_text(encoding="utf-8"))
    d.setdefault("meta", {})
    d.setdefault("details", [])
    d.setdefault("captures", [])
    return d


def history() -> list:
    if not HIST.exists():
        return []
    return [p.name for p in sorted(HIST.glob("_raw_*"), reverse=True) if p.suffix in {".json", ".zip"}]
