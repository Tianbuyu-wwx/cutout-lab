"""Read-only comparison of retained review links and frozen project references."""
import hashlib
import json
import re
import zipfile
import zlib
from pathlib import Path

import project_store

# Raw screenshots, paths, manual edits, and source metadata must stay out of previews.
IDENTITY = ("name", "category", "number", "size", "latin", "version", "game")
MAX_CORRECTION_BYTES = 32 * 1024 * 1024


def identity(item):
    return {key: item.get(key, "") for key in IDENTITY}


def _index(items, changed):
    indexed = {}
    for key in changed.intersection(items):
        item = items[key]
        active = [s for s in item["samples"] if s["active"]]
        indexed[key] = (identity(item), {s["id"] for s in active}, {s["sha256"] for s in active})
    return indexed


def _state(index, key, link):
    """Only the library side is knowable for an inactive batch."""
    if key not in index:
        return "物品已移除"
    fields, samples, _ = index[key]
    if fields["name"] != link.get("name"):
        return "名称不符"
    if link.get("identity") and fields != link["identity"]:
        return "资料不符"
    if link.get("source_changed"):
        return "原记录已变"
    bound = link.get("samples")
    if not isinstance(bound, list) or not bound:
        return "旧关联待核"
    if samples.isdisjoint(bound):
        return "无有效绑定图"
    return "匹配" if link.get("identity") else "旧关联待核"


def _compare(old, new, key, link, reference=""):
    def image(index):
        if not reference:
            return ""
        return "可用" if key in index and reference in index[key][2] else "不可用"
    return dict(before=_state(old,key,link), after=_state(new,key,link),
                image_before=image(old), image_after=image(new),
                limited=not link.get("identity") or not link.get("samples"))


def _project_rows(pid, event, changed, old, new):
    body = event["body"]
    for rid, row in body["records"].items():
        link = row.get("binding") or {}
        if not link:
            continue
        key = link["id"]
        if key not in changed:
            continue
        batch = body["batches"][row["batch"]]
        yield dict(kind="项目", project=body["name"], project_id=pid[:8],
                   batch=project_store.label(batch["name"]), batch_id=row["batch"][:8],
                   version=project_store.label(batch.get("version",""),True),
                   record=rid[:8], name=str(row["fields"].get("名称") or link["name"])[:256],
                   item=str(link["name"])[:256], archived_stale=bool(link["stale"]),
                   **_compare(old, new, key, link, row.get("reference")))


def _links(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("无法核对旧校对文件")
    if path.suffix==".zip":
        # Read only the local backup's correction manifest, never icons or originals.
        with zipfile.ZipFile(path) as z:
            if "corrections.json" not in z.namelist():
                return {}
            if z.namelist().count("corrections.json") != 1:
                raise ValueError("备份校对索引不唯一")
            with z.open("corrections.json") as stream:
                data = stream.read(MAX_CORRECTION_BYTES+1)
    else:
        with path.open("rb") as stream:
            data = stream.read(MAX_CORRECTION_BYTES+1)
    if len(data)>MAX_CORRECTION_BYTES:
        raise ValueError("旧校对文件过大")
    links = json.loads(data).get("__links", {})
    if not isinstance(links, dict):
        raise ValueError("关联记录损坏")
    return links


def _retained_rows(path, token, changed, old, new):
    links = _links(path)
    backup = path.suffix==".zip"
    for rid, link in links.items():
        key = link["item_id"]
        if key in changed:
            yield dict(kind="备份" if backup else "校对", project="", project_id="",
                       batch="自动备份" if backup else "留存校对",
                       batch_id=token if backup else token[:8], version="", record=rid[:8],
                       name=str(link["name"])[:256], item=str(link["name"])[:256],
                       **_compare(old, new, key, link))


def history(data, current, old, new, changed):
    """Keep source counts separate. The same batch may have been archived."""
    old, new = _index(old, changed), _index(new, changed)
    projects = project_store.Store(data.parent / "projects")
    result = dict(projects=0, retained=0, backups=0, skipped=[], rows=[])
    errors = (OSError, KeyError, ValueError, TypeError, AttributeError, RecursionError)
    for pid, event in projects.heads(timeout=.12):
        try:
            if not event:
                raise ValueError("项目暂不可读")
            rows = list(_project_rows(pid, event, changed, old, new))
        except errors:
            result["skipped"].append("项目 "+pid[:8])
            continue
        result["projects"] += 1
        result["rows"].extend(rows)
    for path in sorted(Path(data).glob("corrections*.json")):
        match = re.fullmatch(r"corrections(?:-([a-zA-Z0-9]{32}))?\.json",path.name)
        if not match:
            continue
        if path == current:
            try:
                _links(path)
            except errors:
                result["skipped"].append("当前校对")
            continue
        token = match[1] or "旧版"
        try:
            rows = list(_retained_rows(path, token, changed, old, new))
        except errors:
            result["skipped"].append("校对 "+token[:8])
            continue
        result["retained"] += 1
        result["rows"].extend(rows)
    for path in sorted((data / "_history").glob("_raw_*.zip"),reverse=True):
        token = path.stem[5:][:40]
        try:
            rows = list(_retained_rows(path, token, changed, old, new))
        except (*errors, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error):
            result["skipped"].append("自动备份 "+token)
            continue
        result["backups"] += 1
        result["rows"].extend(rows)
    return result


def summary(info):
    rows = info["history"]["rows"]
    projects = sum(r["kind"]=="项目" for r in rows)
    backups = sum(r["kind"]=="备份" for r in rows)
    return (f"本批涉及 {len(info['affected'])} 条，项目 {projects} 条，"
            f"留存校对 {len(rows)-projects-backups} 条，自动备份 {backups} 条，"
            f"未能检查 {len(info['history']['skipped'])} 处")


def stamp(info, request, batch, changed):
    # Compare the preview actually shown, including changes to affected links in
    # another window. The library transaction checks its own revision separately.
    args = {k:v for k,v in request.items() if k not in ("impact", "token", "preview")}
    raw = json.dumps([batch, args, info, changed],sort_keys=True,ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()
