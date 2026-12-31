"""Local library and delivery routes. Retrieval never mutates review data."""
from __future__ import annotations

from functools import wraps
from contextlib import ExitStack
from pathlib import Path
import hashlib
import csv
import io
import sqlite3
import subprocess
import time
from time import perf_counter
import zipfile
from uuid import uuid4

from flask import jsonify, request, send_file

import dataset
import delivery
import game_spaces
import image_features
import library
import library_import
import library_match
import library_recheck
import library_verify
import title_evidence
import proofdata
import review
from gui import library_impact, review_api

LOCK = review_api.LOCK
# A preview is a snapshot. Don't reread a possibly changed file on approval.
_PENDING = {}
_RESTORES = {}
_FEATURES = image_features.QueryCache()
_FIELDS = ("name", "category", "number", "size", "latin", "version")


def db():
    return library.Library(dataset.DATA.parent / "library" / "library.sqlite3")


def downloads():
    out = Path.home() / "Downloads"
    if not out.is_dir():
        out = dataset.DATA.parent
        out.mkdir(parents=True, exist_ok=True)
    return out


def picker(kind):
    if kind in ("folder","titles","read_titles"):
        prompt = "选择万象馆原始截图文件夹" if kind != "folder" else "选择透明 PNG 素材文件夹"
        dialog = ("$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                  f"$d.Description='{prompt}';$d.ShowNewFolderButton=$false;")
        field = "SelectedPath"
    elif kind in ("file", "restore", "title","update"):
        filters = "素材库备份|*.zip" if kind == "restore" else "透明图片、工作包或素材库备份|*.png;*.zip"
        if kind == "update":
            filters = "项目版本包|*.zip"
        if kind == "title":
            filters = "万象馆截图|*.png;*.jpg;*.jpeg;*.webp;*.bmp"
        dialog = ("$d=New-Object System.Windows.Forms.OpenFileDialog;"
                  "$d.CheckFileExists=$true;$d.Filter='" + filters + "';")
        field = "FileName"
    else:
        raise ValueError("请指定导入来源")
    script = ("[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
              "Add-Type -AssemblyName System.Windows.Forms;" + dialog +
              "if($d.ShowDialog() -eq 'OK'){[Console]::WriteLine($d." + field + ")}")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-Command", script],
                            capture_output=True, encoding="utf-8", check=True, timeout=300,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    answer = result.stdout.rstrip("\r\n")
    if not answer:
        return None
    path = Path(answer)
    if not game_spaces.allowed(path, tree=path.is_dir()):
        raise ValueError("请选择当前空间内或独立保存的文件和目录")
    return path


def request_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("请检查请求参数")
    return data


def guarded(view):
    @wraps(view)
    def run(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except library.StaleRevision as e:
            return jsonify(error=str(e) or "内容已更新，请刷新后再操作"), 409
        except (OSError, sqlite3.Error, subprocess.SubprocessError, zipfile.BadZipFile,
                ValueError, RuntimeError, KeyError, TypeError, OverflowError) as e:
            return jsonify(error=str(e) or "素材不可用，请检查后重试"), 400
    return run


def batch_id():
    raw = dataset.load()
    token = raw.get("meta", {}).get("import_id")
    if token:
        return token
    # Legacy projects have no immutable batch ID.
    index = dataset.DATA / "_raw.json"
    return hashlib.sha256(index.read_bytes()).hexdigest() if index.exists() else ""


def check_revision(snap, data):
    if snap["revision"] != data.get("revision"):
        raise library.StaleRevision("素材库已更新，请重新查看建议")


def selected(spec, *, confirmed=False):
    if not isinstance(spec, list) or not spec:
        raise ValueError("请先勾选条目")
    if not all(isinstance(r, dict) and isinstance(r.get("id"), str)
               and r["id"] and not r["id"].startswith("__") for r in spec):
        raise ValueError("条目标识无效")
    wanted = {r["id"]:r.get("rev") for r in spec}
    if len(wanted) != len(spec):
        raise ValueError("请勿重复选择同一条目")
    saved = proofdata.load_corr().get("__review", {})
    rows = {}
    for r in review_api.current_rows():
        rid = proofdata.record_id(r)
        if rid not in wanted:
            continue
        rev = review.revision(r, dataset.DATA)
        if rid in rows or rev != wanted[rid]:
            raise library.StaleRevision("条目已变化，请重新核对")
        if confirmed and saved.get(rid) != rev:
            raise library.StaleRevision("只能使用已在本机确认且未变化的成品")
        rows[rid] = r
    if len(rows) != len(wanted):
        raise library.StaleRevision("批次已更新，请刷新")
    return [rows[key] for key in wanted]


def _identity(item):
    return library_impact.identity(item)


def _stale(link, rev, item):
    return (rev != link["rev"] or not item or item["name"] != link["name"]
            or ("identity" in link and link["identity"] != _identity(item))
            or not any(s["active"] and s["id"] in link.get("samples", []) for s in item["samples"]))


def add_bindings(cards, edits):
    links = edits.get("__links", {})
    if not links:
        return
    try:
        current = {item["id"]:item for item in db().snapshot()["items"]}
    except (OSError, ValueError, sqlite3.Error, RuntimeError):
        current = {}
    for card in cards:
        link = links.get(card["id"])
        if link:
            item = current.get(link["item_id"])
            card["binding"] = {**link, "stale": bool(_stale(link,card["rev"],item))}


def action_impact(data):
    before, after, action, detail = db().preview_action(data.get("op"), data, data.get("revision"))
    return compare_impact(before, after, action, detail, data)


def compare_impact(before, after, action, detail, data):
    old, new = ({i["id"]:i for i in s["items"]} for s in (before, after))
    changed = {iid for iid in old.keys() | new.keys() if old.get(iid) != new.get(iid)}
    links = proofdata.load_corr().get("__links", {})
    affected = []
    if links:
        for r in review_api.current_rows():
            rid = proofdata.record_id(r)
            link = links.get(rid)
            if not link or link["item_id"] not in changed:
                continue
            iid = link["item_id"]
            rev = review.revision(r, dataset.DATA)
            was, will = (_stale(link, rev, items.get(iid)) for items in (old, new))
            affected.append(dict(id=rid, name=r.get("名称") or "未命名", was_stale=was, stale=will))
    def active(item):
        return sum(s["active"] for s in item.get("samples",[]))
    history = library_impact.history(dataset.DATA, proofdata.correction_path(), old, new, changed)
    info = dict(action=action, detail=detail, revision=before["revision"],
                affected=affected, history=history, items=len(changed),
                active_before=sum(map(active,old.values())), active_after=sum(map(active,new.values())),
                titles_removed=sum(bool(old[i].get("title_sample") and not new.get(i,{}).get("title_sample"))
                                   for i in old))
    changes = []
    for key in sorted(changed):
        a, b = old.get(key,{}), new.get(key,{})
        changes.append(dict(id=key[:8], name=a.get("name",""), next_name=b.get("name",""),
                            before=active(a), after=active(b),
                            title_before=bool(a.get("title_sample")),title_after=bool(b.get("title_sample"))))
    info["changes"] = changes
    if data.get("op")=="toggle":
        info["sample"] = data["sample_id"]
    involved = {k:v for k,v in links.items() if v.get("item_id") in changed}
    info["impact"] = library_impact.stamp(info, data, batch_id(), [sorted(changed),involved])
    return info


def restore_impact(store, path, revision, saved, signature):
    before = store.snapshot()
    check_revision(before, {"revision": revision})
    args = dict(op="restore", revision=revision, signature=signature)
    return compare_impact(before, saved, "恢复备份", path.name, args)


def check_impact(data, info):
    if data.get("impact") != info["impact"]:
        raise library.StaleRevision("受影响的关联已变化，请重新预览后再确认")
    return library_impact.summary(info)


def icon(row):
    name = row.get("图标")
    if not dataset.is_icon_name(name):
        raise ValueError("缺少有效 PNG")
    return (dataset.DATA / name).read_bytes()


class EvidenceIcons:
    """Compute a deferred secondary page only when the verifier requests its visual vote."""
    def __init__(self, stack):
        self.workers = {}
        self.stack = stack
        self.rendered = self.failed = 0

    def __call__(self, row):
        plan = row.get("副页待算")
        if not plan or row.get("图标"):
            return icon(row)
        from gui import app as studio
        try:
            if (not isinstance(plan,dict) or plan.get("size") not in (256,512,1024)
                    or type(plan.get("cpu")) is not bool or row.get("标签页")!="万象科普"):
                raise ValueError("副页参数无效")
            path = title_evidence.Originals([row]).find(row)
            if (not path or title_evidence.path_key(path)!=row.get("id")
                    or hashlib.sha256(path.read_bytes()).hexdigest()!=row.get("原图摘要")):
                raise ValueError("副页原件缺失或已改变")
            cpu = plan["cpu"]
            if cpu not in self.workers:
                self.workers[cpu] = self.stack.enter_context(studio.CutoutWorker(cpu=cpu))
            image,_,_ = studio.compute(dict(file=str(path),tpl="v3"),None,"single_ben2",None,
                                         .8,plan["size"],worker=self.workers[cpu])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=row.get("原图摘要"):
                raise ValueError("副页已变化")
            stream=io.BytesIO()
            image.save(stream,format="PNG")
            self.rendered += 1
            return stream.getvalue()
        except (OSError,ValueError,RuntimeError,KeyError,TypeError) as exc:
            self.failed += 1
            raise ValueError("副页补算失败，请检查原件或单独重跑") from exc


def search(data):
    with ExitStack() as stack:
        return _search(data, EvidenceIcons(stack))


def _search(data, evidence_icons):
    started = perf_counter()
    hits, misses = _FEATURES.hits, _FEATURES.misses
    requested = data.get("ids")
    if not isinstance(requested, list) or not requested or not all(isinstance(s, str) for s in requested):
        raise ValueError("请先选择要查找的图片")
    ids = set(requested)
    cat = data.get("category")
    store = db()
    snap = store.snapshot()
    refs = store.references(revision=snap["revision"])
    index = library_match.prepare_references(refs)
    indexed = perf_counter()
    edits = proofdata.load_corr()
    original = dataset.load()
    verifier = library_verify.Verifier(original["details"], index, evidence_icons, _FEATURES.extract)
    before = {proofdata.record_id(r):r for r in original["details"]}
    results, unassigned = [], []
    feature_time = verify_time = 0.
    for row in review_api.current_rows():
        rid = proofdata.record_id(row)
        if rid not in ids:
            continue
        rev = review.revision(row, dataset.DATA)
        if review.legacy_misreads(before[rid], row):
            results.append(dict(id=rid, rev=rev, status="insufficient", candidates=[], ratio=None,
                                reason="旧版疑似误填，请先核对基础信息", issues=[]))
            continue
        if library_match.has_collection(row):
            results.append(dict(id=rid, rev=rev, status="insufficient", candidates=[], ratio=None,
                                reason="个人纪录不参与推荐，请改用基础信息或万象科普页", issues=[]))
            continue
        try:
            tick = perf_counter()
            feature = _FEATURES.extract(icon(row))
            feature_time += perf_counter() - tick
        except (OSError, SyntaxError, ValueError):
            results.append(dict(id=rid, rev=rev, status="poor", reason="图标缺失或损坏，请重抠",
                                candidates=[], ratio=None, issues=["图标不可用"]))
            continue
        source = before[rid]
        evidence = {k:source.get(k) for k in ("版式","名称来源","编号","尺寸","类别","学名","疑点",
                                                "name_suspect","处理错误","version","学名初读")}
        if library_match.has_reread(source):
            evidence["字形复读"] = True
        elif (source.get("名称来源") == "OCR" and source.get("版式") != "独立素材"
                and "名称" not in edits.get(rid, {}) and not str(source.get("名称","")).startswith("未命名")):
            evidence["名称"] = source.get("名称")
        result = library_match.match(feature, index, evidence)
        # An edit may rule a match out, but can never serve as its original evidence.
        edited = (source.get("身份字段已修订") or "名称" in edits.get(rid,{}) or any(
                  row.get(k) != source.get(k) for k in library_verify.IDENTITY))
        tick = perf_counter()
        failed = evidence_icons.failed
        result = verifier.verify(source, feature, result, edited=edited)
        if evidence_icons.failed!=failed:
            result.update(status="insufficient",reason="副页补算失败，请核对原件或拆分后单独重跑")
        verify_time += perf_counter() - tick
        if result["status"] == "candidate" and edited:
            result.update(status="insufficient", reason="身份字段已修订，请对照原图和修订内容")
        # Filtering must never remove a competitor from the veto checks.
        if cat:
            choices = result["candidates"]
            matches = [c for c in choices if verifier.by_item[c["item_id"]].get("category")==cat]
            if choices and choices[:1]!=matches[:1]:
                result.update(status="insufficient", reason="首选不在筛选类别中，请核对")
            result["candidates"] = matches
        result["original_title"] = source.get("原始标题", source.get("名称") if evidence.get("名称") else "")
        result["title_source"] = source.get("名称来源", "")
        result.update(id=rid, rev=rev)
        denied = edits.get("__rejected", {}).get(rid, {})
        if denied.get("rev")==rev:
            choices = result["candidates"]
            if any(c["item_id"] in denied["items"] for c in choices):
                result["candidates"] = [c for c in choices if c["item_id"] not in denied["items"]]
                result.update(status="insufficient", reason="已排除手动拒绝的候选，请重新核对")
        if result["status"] != "candidate" and rid not in edits.get("__links", {}):
            unassigned.append(dict(id=rid, feature=feature))
        results.append(result)
    if len(results)!=len(ids):
        raise library.StaleRevision("待查条目已变化，请重新打开工作台")
    add_bindings(results, edits)
    tick = perf_counter()
    groups = library_match.group_queries(unassigned)
    end = perf_counter()
    metrics = dict(elapsed_ms=round((end-started)*1000), index_ms=round((indexed-started)*1000),
                   feature_ms=round(feature_time*1000), verify_ms=round(verify_time*1000),
                   group_ms=round((end-tick)*1000), feature_hits=_FEATURES.hits-hits,
                   feature_misses=_FEATURES.misses-misses, supplementary=evidence_icons.rendered,
                   supplementary_failed=evidence_icons.failed)
    return dict(revision=snap["revision"], batch_id=batch_id(), results=results,
                groups=groups, metrics=metrics)


def _title_target(reading, item, owners):
    """Check an explicit gallery target without using edits or rule-based completions."""
    if (not item or owners.get(library_match._text(item["name"])) != {item["id"]}
            or item.get("version") or not any(s["active"] for s in item["samples"])
            or any(s["shared"] and s["active"] for s in item["samples"])):
        raise ValueError("名称、版本或样图需单独核对")
    if item.get("title_sample"):
        raise ValueError("已有标题样本，请到物品详情单独更换")
    sample = title_evidence.as_template(reading, item["name"])
    fields = dict(类别=sample["category"], 编号=sample["number"], 尺寸=sample["size"])
    conflicts = library_match._conflicts(fields, item)
    if conflicts:
        raise ValueError("、".join(conflicts))
    if title_evidence.contradicts(reading, item["name"]):
        raise ValueError("笔画与物品名不一致，请逐字核对")
    return sample


def _name_owners(items):
    owners = {}
    for item in items:
        for alias in library_match._names(item):
            owners.setdefault(alias, set()).add(item["id"])
    return owners


def focus_clues(focus, snap, titles):
    """Revalidate a previous scan in this workspace without trusting browser results."""
    if not isinstance(focus, dict) or not focus.get("batch_id") or focus["batch_id"] != batch_id():
        raise library.StaleRevision("批次已变化，请重新检索")
    check_revision(snap, focus)
    selected(focus.get("rows"))
    ids = [r["id"] for r in focus["rows"]]
    raw = dataset.load()["details"]
    before = {proofdata.record_id(r):r for r in raw}
    edits = proofdata.load_corr()
    scan = search({"ids": ids})
    if scan["revision"] != snap["revision"] or scan["batch_id"] != focus["batch_id"]:
        raise library.StaleRevision("检索范围已变化，请重新检索")
    originals = title_evidence.Originals(raw)
    sources = {p["原图摘要"] for r in raw for p in [r, *(r.get("证据页") or [])] if p.get("原图摘要")}
    keys, eligible, prints = {}, {}, {}
    if not titles:
        owners = _name_owners(snap["items"])
        refs = db().references(revision=snap["revision"])
        templates = title_evidence.Titles(library_match.prepare_references(refs))
    for result in scan["results"]:
        rid = result["id"]
        row = before[rid]
        if (result["status"] in ("candidate", "empty", "poor") or result.get("binding")
                or rid in edits.get("__rejected", {}) or row.get("版式") != library_verify.MUSEUM
                or row.get("version") or row.get("身份字段已修订") or not row.get("原图摘要")
                or any(k in edits.get(rid, {}) for k in library_verify.IDENTITY)):
            continue
        reading = originals.inspect(row)
        key = library_import.focus_key(reading or {})
        if not key or key != tuple(row.get(k) for k in ("类别", "编号", "尺寸")):
            continue
        glyph = reading.get("glyph")
        if not glyph:
            continue
        if key in prints and not title_evidence.same_print(prints[key], glyph):
            # More than one distinct title owns this key in the pending batch.
            prints[key] = None
            continue
        prints[key] = glyph
        name = reading.get("title") or ""
        if (row.get("名称来源") != "OCR" or name != row.get("名称") or name != row.get("原始标题")
                or library_match.has_reread(row) or row.get("name_suspect")):
            name = ""
        if not titles:
            # OCR may omit a rare character. Use independent, approved lettering
            # only to choose which files to inspect. Never nominate a query item.
            verified = templates.identify(reading)
            if verified:
                item = templates.items[verified][0]
                if (templates.conflicting_source(reading, verified)
                        or any(owners.get(library_match._text(text), set()) - {verified}
                               for text in (reading.get("title"), row.get("原始标题")))):
                    continue
                name = item["name"]
            elif len(templates.items) >= 2:
                continue
        keys.setdefault(key, set()).add(name)
        eligible[rid] = key
    usable = {rid for rid, key in eligible.items() if prints[key] and len(keys[key]) == 1}
    return keys, sources, usable, prints


def title_rows(path, snap, item_id=None, *, read_titles=False):
    """Use exactly one pairing method. Never follow paths from a CSV."""
    items = {}
    owners = _name_owners(snap["items"])
    for item in snap["items"]:
        items.setdefault(library_match._text(item["name"]), []).append(item)
    names = {}
    if item_id:
        target = next((i for i in snap["items"] if i["id"]==item_id), None)
        if not target or not path.is_file():
            raise ValueError("请选择已有物品和一张原图")
        files = [path]
    else:
        files = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in title_evidence.SUFFIXES)
        manifest = path / "names.csv"
        if manifest.exists() and not read_titles:
            if manifest.is_symlink() or manifest.stat().st_size > library_import.MAX_META:
                raise ValueError("请检查名称清单")
            with manifest.open("r",encoding="utf-8-sig",newline="") as reader:
                for line in csv.DictReader(reader):
                    filename = line["文件名"].strip()
                    if filename in names:
                        raise ValueError("名称清单中有重复文件名")
                    names[filename] = line["名称"].strip()
    if not files or len(files)>library_import.MAX_IMAGES:
        raise ValueError("请选择含 1 到 4096 张万象馆截图的文件夹")
    rows = []
    for file in files:
        name = target["name"] if item_id else names.get(file.name,file.stem)
        row = dict(title_mode=True, file=file.name, name=name, invalid=True)
        rows.append(row)
        try:
            if read_titles:
                row["name"] = "待核对"
                reading = title_evidence.read(file)
                name = reading["title"]
                key = library_match._text(name)
                choices = items.get(key, [])
                if not choices and not owners.get(key):
                    glyph = reading.get("glyph")
                    fields = [reading.get(k) for k in ("category", "number", "size")]
                    if not glyph or not all(fields):
                        raise ValueError("原图标题、编号、类别或尺寸不完整")
                    row.update(invalid=False, manual=True, reading=reading, raw=name,
                               png=title_evidence.preview(glyph), width=glyph["width"],
                               metadata=" · ".join(fields))
                    continue
                if len(choices) != 1 or choices[0]["name"] != name:
                    raise ValueError("名称或别名有冲突，请单独核对")
                item = choices[0]
                sample = _title_target(reading, item, owners)
            else:
                choices = [target] if item_id else items.get(library_match._text(name), [])
                if len(choices) != 1:
                    raise ValueError("无唯一同名物品，请到物品详情单独添加")
                item = choices[0]
                reading = title_evidence.read(file)
                sample = title_evidence.as_template(reading, item["name"])
                fields = dict(类别=sample["category"], 编号=sample["number"], 尺寸=sample["size"])
                conflicts = library_match._conflicts(fields, item)
                if conflicts:
                    raise ValueError("、".join(conflicts))
            row.update(invalid=False, item_id=item["id"], name=item["name"], title_sample=sample,
                       png=title_evidence.preview(sample), raw=reading["title"],
                       metadata=" · ".join(sample[k] for k in ("category","number","size")), width=sample["width"],
                       replace=bool(item.get("title_sample")))
        except ValueError as e:
            row["error"] = str(e)
        except Exception:
            row["error"] = "无法读取原图标题"
    return rows


def approved_operations(entries, chosen, snap):
    if not isinstance(chosen, list) or not chosen:
        raise ValueError("请选择已经核对过的参考图")
    selected_rows, used = [], set()
    title_ops, targets = [], set()
    manual_targets = owners = None
    for spec in chosen:
        pos = spec.get("index") if isinstance(spec, dict) else None
        if type(pos) is not int or pos in used or not 0<=pos<len(entries):
            raise ValueError("请核对导入行号")
        used.add(pos)
        row = entries[pos]
        if "focus_target" in row:
            if spec != dict(index=pos, op="sample", reviewed=True, item_id=row["focus_target"]) or spec["reviewed"] is not True:
                raise ValueError("请手动指定同名物品，逐张核准样图")
        if row.get("title_mode"):
            if row["invalid"] or spec.get("op") != "title" or spec.get("reviewed") is not True:
                raise ValueError("请逐项核准有效标题")
            target = spec.get("item_id", row.get("item_id"))
            if row.get("manual"):
                if manual_targets is None:
                    manual_targets = {item["id"]: item for item in snap["items"]}
                    owners = _name_owners(snap["items"])
                try:
                    sample = _title_target(row["reading"], manual_targets.get(target), owners)
                except ValueError as exc:
                    raise ValueError(f"第 {pos+1} 张未通过核对，{exc}。本次未保存。") from exc
            elif target != row["item_id"]:
                raise ValueError("标题对应的物品已变化，请重新预览")
            else:
                sample = row["title_sample"]
            if target in targets:
                raise ValueError("每个物品只能勾选一个已核对的标题样本")
            targets.add(target)
            title_ops.append(("title", dict(item_id=target, title_sample=sample)))
            continue
        if row.get("invalid") or spec.get("op") not in ("new", "sample", "alias"):
            raise ValueError("无效图片或操作")
        out = {**row, "issues":list(row["issues"])}
        for k in _FIELDS:
            if k in spec:
                if not isinstance(spec[k], str):
                    raise ValueError("请检查字段格式")
                out[k] = spec[k].strip()
        selected_rows.append(out)
    if title_ops:
        return title_ops
    library_import.flag_conflicts(selected_rows, snap["items"])
    ops = []
    for row, spec in zip(selected_rows, chosen):
        if row.get("issues") and spec.get("reviewed") is not True:
            raise ValueError("存在疑点，请逐项核准后再提交")
        op = spec["op"]
        params = {k:row.get(k,"") for k in _FIELDS}
        params.update(item_id=spec.get("item_id"), source=row["source"], png=row["png"])
        if op == "alias":
            params = dict(item_id=spec.get("item_id"), alias=spec.get("alias") or row["name"])
        if op == "new" and delivery.PLACEHOLDER.match(row["name"]):
            raise ValueError("请把临时名称改为物品名称后再入库")
        ops.append((op, params))
    return ops

def decision(data, invalidate):
    store = db()
    snap = store.snapshot()
    check_revision(snap, data)
    batch = batch_id()
    if not batch or data.get("batch_id") != batch:
        raise library.StaleRevision("已切换批次，请重新查看")
    op = data.get("op")
    edits = proofdata.load_corr()
    if op == "undo_name":
        undo = edits.get("__undo_name", [])
        if not undo:
            raise ValueError("暂无可撤销的素材库命名")
        selected(undo)
        for change in undo:
            rid = change["id"]
            if change["before"] is not None:
                edits[rid]["名称"] = change["before"]
            else:
                edits[rid].pop("名称", None)
        edits.pop("__undo_name")
        proofdata.save_corr(edits)
        invalidate()
        return {"ok":True}
    rows = selected(data.get("rows"), confirmed=op in ("new","sample"))
    if op in ("new", "sample", "bind", "name"):
        if any(map(library_match.has_collection, rows)):
            raise ValueError("个人纪录不能作为素材依据，请另用基础信息或万象科普页")
        originals = review.original_rows(dataset.load())
        if any(review.legacy_misreads(originals.get(proofdata.record_id(r)), r) for r in rows):
            raise ValueError("旧版疑似误填，请先核对基础信息")
    if len(rows) != 1 and op != "name":
        raise ValueError("请一次只操作一个物品")
    row = rows[0]
    rid = proofdata.record_id(row)
    rev = review.revision(row, dataset.DATA)
    item = next((i for i in snap["items"] if i["id"]==data.get("item_id")), None)
    if op in ("bind","sample","reject") and not item:
        raise ValueError("请先选择已有物品")
    if op in ("new","sample"):
        params = {k:data.get(k,"") for k in _FIELDS}
        if op == "new" and (not isinstance(params["name"],str) or delivery.PLACEHOLDER.match(params["name"].strip())):
            raise ValueError("请先为新物品填写正式名称")
        original = next(r for r in dataset.load()["details"] if proofdata.record_id(r)==rid)
        params.update(item_id=data.get("item_id"), png=icon(row),
                      source={"batch": batch, "record": rid, "rev": rev, "page":rid,
                              "title":str(original.get("原始标题",""))[:150],
                              "origin":str(original.get("名称来源",""))[:50]})
        return dict(ok=True, **store.apply(op, params, snap["revision"]))
    if op=="name":
        name = data.get("name")
        if not isinstance(name, str) or not name.strip() or len(name)>150:
            raise ValueError("请填写有效名称")
        if item and name.strip()!=item["name"]:
            raise library.StaleRevision("候选名已变化，请重选")
        history = []
        for entry in rows:
            key = proofdata.record_id(entry)
            before = edits.setdefault(key,{}).get("名称")
            edits[key]["名称"] = name.strip()
            history.append(dict(id=key, before=before, rev=review.revision(
                dict(entry, 名称=name.strip()),dataset.DATA)))
        edits["__undo_name"] = history
    elif op=="reject":
        denials = edits.setdefault("__rejected", {})
        if denials.get(rid,{}).get("rev")!=rev:
            denials[rid] = {"rev": rev, "items":[]}
        if item["id"] not in denials[rid]["items"]:
            denials[rid]["items"].append(item["id"])
    elif op=="unbind":
        edits.get("__links", {}).pop(rid,None)
    elif op=="bind":
        samples = [s["id"] for s in item["samples"] if s["active"]]
        if not samples:
            raise ValueError("该物品没有启用的样图")
        edits.setdefault("__links", {})[rid] = dict(item_id=item["id"], name=item["name"],
                                                  rev=rev, samples=samples, identity=_identity(item))
    else:
        raise ValueError("未知操作")
    event = {"op":op,"at":int(time.time()), "library":snap["revision"],
             "item":data.get("item_id"), "rows":data["rows"]}
    edits["__decisions"] = (edits.get("__decisions",[])+[event])[-150:]
    proofdata.save_corr(edits)
    invalidate()
    return {"ok":True}


def preview_rows(token):
    stamp, entries, rev, scope = _PENDING.get(token, (0,[],None,None))
    if not stamp or time.monotonic()-stamp>3600:
        _PENDING.pop(token, None)
        raise library.StaleRevision("导入预览已过期，请重新选择文件")
    return entries, rev, scope


def pose_operations(entries, pairs, chosen):
    if not isinstance(chosen, list) or not chosen:
        raise ValueError("请先逐张对照并勾选要追加的样图")
    available = {pair["index"]: pair for pair in pairs}
    remaining, ops = {}, []
    for spec in chosen:
        index = spec.get("index") if isinstance(spec, dict) else None
        pair = available.pop(index, None) if type(index) is int else None
        if not pair or spec != {**pair, "reviewed": True} or spec["reviewed"] is not True:
            raise ValueError("对照项重复或不符，请逐张重新核对")
        target = pair["item_id"]
        remaining[target] = remaining.get(target, pair["slots"]) - 1
        if remaining[target] < 0:
            raise ValueError("选择过多，请按各物品的剩余样图数量勾选")
        row = entries[index]
        ops.append(("sample", dict(item_id=target, png=row["png"], source=row["source"])))
    return ops


def register(app, exclusive, invalidate):
    @app.get("/api/library")
    @guarded
    def library_list():
        return jsonify(db().snapshot())

    @app.get("/api/library/png/<sid>")
    @guarded
    def library_png(sid):
        return send_file(io.BytesIO(db().png(sid)), mimetype="image/png")

    @app.get("/api/library/title/<iid>")
    @guarded
    def library_title(iid):
        sample = next((i.get("title_sample") for i in db().snapshot()["items"] if i["id"]==iid),None)
        if not sample:
            return "",404
        return send_file(io.BytesIO(title_evidence.preview(sample)), mimetype="image/png")

    @app.post("/api/library/diagnostics")
    @guarded
    def library_diagnostics():
        with LOCK:
            store = db()
            data = request_body()
            snap = store.snapshot()
            check_revision(snap, data)
            refs = store.references(revision=snap["revision"])
            return jsonify(revision=snap["revision"], samples=library_match.inspect_references(refs),
                           limit=library_match.MAX_POSES)

    @app.post("/api/library/evidence")
    @guarded
    def library_evidence():
        data = request_body()
        with LOCK:
            if not data.get("batch_id") or data["batch_id"] != batch_id():
                raise library.StaleRevision("批次已变化，请重新检索")
            rid = proofdata.record_id(selected([data])[0])
            records = dataset.load()["details"]
            source = next(r for r in records if proofdata.record_id(r) == rid)
            if source.get("版式") != library_verify.MUSEUM:
                raise ValueError("仅支持万象馆原图")
            pages = source.get("证据页") or [source]
            i = data.get("page",0)
            if type(i) is not int or not 0 <= i < len(pages):
                raise ValueError("无效的证据页")
            page = pages[i]
            try:
                original = title_evidence.Originals(records).find(page)
                if not original:
                    raise ValueError("未找到可核实的原图，请检查原始截图路径")
                result = title_evidence.panel_preview(title_evidence.file_bytes(original), page.get("原图摘要",""))
            except (ValueError, OSError, SyntaxError) as exc:
                # Other pages and the recorded transcript remain accessible.
                result = dict(unavailable=str(exc) if isinstance(exc, ValueError) else "原图读取失败")
            values = {k:page.get(k,"") for k in ("标签页","原始标题","名称","名称来源","类别","编号","尺寸","version")}
            return jsonify(**result,fields=values,number=i+1,count=len(pages))

    @app.post("/api/library/impact")
    @guarded
    def library_impact():
        with LOCK:
            return jsonify(action_impact(request_body()))

    @app.post("/api/library/action")
    @guarded
    def library_action():
        data = request_body()
        if data.get("op") not in ("alias","edit","toggle","undo","clear_title"):
            raise ValueError("未知操作")
        with LOCK:
            impact = check_impact(data, action_impact(data)) if "impact" in data else ""
            return jsonify(ok=True, **db().apply(data["op"], data, data.get("revision"), impact=impact))

    @app.post("/api/library/preview")
    @exclusive
    @guarded
    def library_preview():
        data = request_body()
        kind = data.get("picker")
        titles = kind in ("title","titles","read_titles")
        if kind=="title" and not data.get("item_id"):
            raise ValueError("请指定物品")
        scoped = "focus" in data
        if scoped and kind not in ("read_titles", "folder"):
            raise ValueError("仅支持按需筛选原图标题或 PNG 文件夹")
        path = picker(kind)
        if path is None:
            return jsonify(cancelled=True)
        snap = db().snapshot()
        if scoped:
            with LOCK:
                clues = focus_clues(data["focus"], snap, titles)
            if not clues[2]:
                raise ValueError("没有可核实类别、编号和尺寸的待核项，请在导入建库中逐项查看")
        rows = (title_rows(path, snap, data.get("item_id") if kind=="title" else None,
                           read_titles=kind=="read_titles")
                if titles else library_import.preview(path))
        if not rows:
            raise ValueError("未找到可导入的 PNG")
        with LOCK:
            check_revision(db().snapshot(),snap)
            if not titles:
                library_import.flag_conflicts(rows, snap["items"])
            scope, summary = None, {}
            if scoped:
                if data["focus"]["batch_id"] != batch_id():
                    raise library.StaleRevision("批次已变化，请重新检索")
                selected(data["focus"]["rows"])
                keys, sources, usable, prints = clues
                scope = data["focus"], clues, titles
                summary["focus"] = dict(total=len(rows), usable=len(usable), requested=len(data["focus"]["rows"]))
                rows = library_import.focus_rows(rows, snap["items"], keys, sources, titles, prints)
            token = uuid4().hex
            _PENDING.clear()
            _PENDING[token] = time.monotonic(), rows, snap["revision"], scope
        private = {"png", "source", "title_sample", "reading", "focus_target"}
        return jsonify(token=token,revision=snap["revision"],**summary,rows=[
            {**{k:v for k,v in row.items() if k not in private}, "index":i}
            for i,row in enumerate(rows)])

    @app.get("/api/library/preview/<token>/<int:index>")
    @guarded
    def preview_image(token,index):
        rows, _, _ = preview_rows(token)
        if index>=len(rows) or rows[index].get("invalid"):
            return "",404
        return send_file(io.BytesIO(rows[index]["png"]), mimetype="image/png")

    @app.post("/api/library/import")
    @guarded
    def library_import_selected():
        data = request_body()
        with LOCK:
            entries, revision, scope = preview_rows(data.get("token"))
            store = db()
            snap = store.snapshot()
            check_revision(snap, data)
            if scope and focus_clues(scope[0], snap, scope[2]) != scope[1]:
                raise library.StaleRevision("待核项目或原图已变化，请重新检索")
            if revision!=snap["revision"]:
                raise library.StaleRevision("预览内容已过期，请重新核准")
            ops = approved_operations(entries,data.get("rows"),snap)
            result = store.apply_many(ops,revision)
            _PENDING.pop(data["token"],None)
            return jsonify(ok=True,**result)

    @app.post("/api/library/poses")
    @guarded
    def library_poses():
        data = request_body()
        with LOCK:
            entries, revision, scope = preview_rows(data.get("token"))
            if scope:
                raise ValueError("按需筛选的图片需要手动指定物品")
            store = db()
            snap = store.snapshot()
            check_revision(snap, data)
            if revision != snap["revision"]:
                raise library.StaleRevision("预览内容已过期，请重新核准")
            # Rebuild from the original bytes and the entire current library on
            # both requests. A client cannot nominate a different destination.
            pairs = library_import.pose_comparisons(
                entries, snap["items"], store.references(revision=revision), _FEATURES.extract)
            if "rows" not in data:
                return jsonify(**pairs)
            ops = pose_operations(entries, pairs["rows"], data["rows"])
            result = store.apply_many(ops, revision)
            _PENDING.pop(data["token"], None)
            return jsonify(ok=True, **result)

    @app.post("/api/library/backup")
    @guarded
    def library_backup():
        request_body()
        dest = downloads() / (time.strftime("素材库备份_%Y%m%d_%H%M%S_")+uuid4().hex[:8]+".zip")
        return jsonify(ok=True, **db().backup(dest))

    @app.post("/api/library/restore")
    @guarded
    def library_restore():
        data = request_body()
        rev = data.get("revision")
        # The browser never supplies a path. Keep only a short-lived, local
        # selection and verify the sealed contents again before replacing data.
        if "token" in data:
            with LOCK:
                pending = _RESTORES.pop(data["token"], None)
                if not pending or time.monotonic()-pending[0]>900 or pending[2]!=rev:
                    raise library.StaleRevision("备份预览已过期，请重新选择")
                _, path, _, saved, signature = pending
                store = db()
                info = restore_impact(store, path, rev, saved, signature)
                impact = check_impact(data, info)
                result = store.restore(path,rev,expected=signature,impact=impact)
                _PENDING.clear()
                _RESTORES.clear()
                return jsonify(ok=True,**result)
        path = picker("restore")
        if path is None:
            return jsonify(cancelled=True)
        with LOCK:
            if data.get("preview") is True:
                store = db()
                saved, signature = store.preview_restore(path)
                info = restore_impact(store, path, rev, saved, signature)
                _RESTORES.clear()
                token = uuid4().hex
                _RESTORES[token] = (time.monotonic(),path,rev,saved,signature)
                return jsonify(token=token,**info)
            result = db().restore(path,rev)
            _PENDING.clear()
            _RESTORES.clear()
            return jsonify(ok=True,**result)

    @app.post("/api/library/search")
    @exclusive
    @guarded
    def library_search():
        with LOCK:
            return jsonify(search(request_body()))

    @app.post("/api/library/clear-cache")
    @exclusive
    @guarded
    def clear_search_cache():
        with LOCK:
            _FEATURES.clear()
            title_evidence.clear_cache()
            library_recheck.clear_cache()
            return jsonify(ok=True)

    @app.post("/api/library/decision")
    @exclusive
    @guarded
    def library_decision():
        with LOCK:
            return jsonify(decision(request_body(), invalidate))

    @app.post("/api/delivery")
    @exclusive
    @guarded
    def deliver():
        data = request_body()
        with LOCK:
            rows = selected(data.get("rows"), confirmed=True)
            if data.get("kind") == "wiki" and not data.get("preview"):
                cards = [dict(id=r["id"], rev=r["rev"]) for r in data["rows"]]
                add_bindings(cards, proofdata.load_corr())
                if any(r.get("binding", {}).get("stale") for r in cards):
                    raise library.StaleRevision("有关联已失效，请重新核对或解除关联")
            from gui.asset_api import dispatch_delivery
            return jsonify(dispatch_delivery(data,rows,downloads()))
