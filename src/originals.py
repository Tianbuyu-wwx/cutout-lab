"""Read-only source resolution for manual review. Never use these links as library evidence."""
from hashlib import sha256
from pathlib import Path
import re

import dataset
from title_evidence import Originals, file_bytes


class Unavailable(ValueError):
    pass


# Paths are hints, never cached proof. Every consumer checks the same bytes it uses.
_links = {}


def local_path(value):
    if not isinstance(value, str) or not value or value.startswith(("\\\\", "//")) or "\x00" in value:
        return None
    path = Path(value)
    return path if path.is_absolute() else None


def verified_bytes(path, digest):
    blob = file_bytes(path)
    if digest and sha256(blob).hexdigest() != digest:
        raise Unavailable("原图内容已变化，请核对原始截图。")
    return blob


def read(record, *, rows=None):
    """Return a path and immutable bytes. Field reads keep stricter legacy path-ID checks."""
    digest = record.get("原图摘要", "")
    if digest != "" and (not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise Unavailable("原图摘要无效，请重新处理原始截图。")
    name = record.get("源文件") or record.get("_file")
    path = local_path(record.get("源文件路径") or record.get("_path"))
    error = "未定位到这一页原图。请检查原始截图位置。"
    if not isinstance(name, str) or not name or Path(name).name != name or ":" in name:
        raise Unavailable(error)
    if path is not None and path.name != name:
        path = None
    if rows is not None and not digest:
        try:
            path = Originals(rows).find(record)
        except (OSError, ValueError, RuntimeError):
            path = None
    linked = _links.get(digest) if digest else None
    for candidate in dict.fromkeys((path, linked)):
        if candidate is None:
            continue
        try:
            return candidate, verified_bytes(candidate, digest)
        except ValueError as exc:
            error = str(exc)
        except OSError:
            pass
    raise Unavailable(error)


def digests(raw):
    for row in raw["details"]:
        if not row.get("deleted"):
            yield row.get("原图摘要")
            for page in row.get("证据页", []):
                yield page.get("原图摘要")
    for capture in raw["captures"]:
        yield capture.get("原图摘要")


def locate(folder, raw):
    """Hash each candidate at most once, outside the review lock. No persistent index."""
    wanted = {d for d in digests(raw) if isinstance(d, str) and re.fullmatch("[0-9a-f]{64}", d)}
    if not wanted:
        raise ValueError("这批记录没有原图摘要，请恢复原路径或用原图重新处理。")
    matched = {}
    for path in dataset.folder_images(folder):
        try:
            if path.is_symlink() or path.resolve() != path:
                continue
            digest = sha256(file_bytes(path)).hexdigest()
        except (OSError, ValueError, RuntimeError):
            continue
        if digest in wanted:
            matched[digest] = path
            wanted.remove(digest)
            if not wanted:
                break
    return matched


def remember(raw, matched):
    global _links
    # Keep previous selections for the other pages of this batch only.
    current = set(d for d in digests(raw) if isinstance(d, str))
    _links = {k: v for k, v in {**_links, **matched}.items() if k in current}


def available(record):
    try:
        return read(record)[1]
    except Unavailable:
        return None
