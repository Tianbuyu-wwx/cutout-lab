"""Local reference library. Only explicit reviewer commands can change membership."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4
import zipfile

import dataset
import image_features
import title_evidence
import game_spaces
from library_import import FORMAT, MAX_BYTES, MAX_IMAGES, MAX_META, inspect_png, read_backup


_SCHEMA = """
CREATE TABLE IF NOT EXISTS state(revision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS item(id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS image(
    digest TEXT PRIMARY KEY, sha256 TEXT NOT NULL, png BLOB NOT NULL, feature TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sample(
    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES item ON DELETE CASCADE,
    digest TEXT NOT NULL REFERENCES image, source TEXT NOT NULL, at TEXT NOT NULL,
    active INTEGER NOT NULL, UNIQUE(item_id,digest)
);
CREATE INDEX IF NOT EXISTS digest_index ON sample(digest);
CREATE TABLE IF NOT EXISTS history(
    id INTEGER PRIMARY KEY, action TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL,
    inverse TEXT, undone INTEGER NOT NULL DEFAULT 0
);
"""
_FIELDS = ("name", "category", "number", "size", "latin", "version", "game")


class StaleRevision(ValueError):
    """Raised if the UI acted on a stale snapshot, even after an undo or restore."""


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _text(value):
    if not isinstance(value, str) or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise ValueError("素材名称或字段无效，请填写不超过 256 字的单行文本")
    return value.strip()


def _fields(data):
    fields = {key: _text(data.get(key, "")) for key in _FIELDS}
    if not fields["name"]:
        raise ValueError("请输入物品名称")
    fields["game"] = fields["game"] or "星布谷地"
    aliases = data.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 64:
        raise ValueError("别名应为最多 64 项的列表")
    fields["aliases"] = list(dict.fromkeys(v for v in map(_text, aliases)
                                           if v and v != fields["name"]))
    if data.get("title_sample"):
        fields["title_sample"] = title_evidence.checked_template(data["title_sample"], fields["name"])
    return fields


def _protect(data, unlock=False):
    """Windows DPAPI binds a manifest digest to the current local user's profile."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class Blob(ct.Structure):
        _fields_ = [("size", wt.DWORD), ("ptr", ct.c_void_p)]

    crypt = ct.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptUnprotectData if unlock else crypt.CryptProtectData
    fn.argtypes = [ct.POINTER(Blob), ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p,
                   wt.DWORD, ct.POINTER(Blob)]
    fn.restype = wt.BOOL
    buf = ct.create_string_buffer(data)
    source = Blob(len(data), ct.cast(buf, ct.c_void_p))
    result = Blob()
    # CRYPTPROTECT_UI_FORBIDDEN prevents password prompts for untrusted foreign archives.
    if not fn(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
        raise ValueError("当前 Windows 账户无法验证此备份，请用导入预审逐项确认")
    try:
        return ct.string_at(result.ptr, result.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(result.ptr))


def _feature(png, digest):
    feature = image_features.extract(png)
    if feature["digest"] != digest:
        raise ValueError("样图像素校验失败")
    image_features.unpack(feature)
    return feature


def _find(db, item_id):
    row = db.execute("SELECT data FROM item WHERE id=?", (_text(item_id),)).fetchone()
    if not row:
        raise ValueError("未找到该物品")
    return json.loads(row[0])


def _insert_sample(db, item_id, png, source, *, saved=None):
    digest, _ = inspect_png(png)
    if not isinstance(source, dict) or len(_json(source)) > 4096:
        raise ValueError("样图来源记录无效")
    if db.execute("SELECT 1 FROM sample WHERE item_id=? AND digest=?", (item_id, digest)).fetchone():
        raise ValueError("该物品已有相同样图。如已停用，请在样图列表中恢复。")
    if not db.execute("SELECT 1 FROM image WHERE digest=?", (digest,)).fetchone():
        db.execute("INSERT INTO image VALUES(?,?,?,?)",
                   (digest, hashlib.sha256(png).hexdigest(), png, _json(_feature(png, digest))))
    if saved is None:
        sid, active, at = uuid4().hex, True, _now()
    else:
        if digest != saved["digest"] or not isinstance(saved.get("active"), bool):
            raise ValueError("无效的样图记录")
        sid, active, at = _text(saved["id"]), saved["active"], _text(saved["at"])
    db.execute("INSERT INTO sample VALUES(?,?,?,?,?,?)", (sid, item_id, digest, _json(source), at, active))
    return sid


def _operation(db, op, data):
    """Return the public result and minimum inverse for a single explicit command."""
    if not isinstance(data, dict):
        raise ValueError("操作内容无效")
    if op == "toggle":
        sid, active = _text(data.get("sample_id")), data.get("active")
        row = db.execute("SELECT item_id,active FROM sample WHERE id=?", (sid,)).fetchone()
        if not row or not isinstance(active, bool):
            raise ValueError("未找到该样图或状态无效")
        iid, old = row
        if data.get("item_id", iid) != iid:
            raise StaleRevision("样图与物品不对应，请重新核对")
        if bool(old) == active:
            raise ValueError("该样图已是所选状态")
        db.execute("UPDATE sample SET active=? WHERE id=?", (active, sid))
        return dict(item_id=iid, sample_id=sid), ("启用样图" if active else "停用样图"), _find(db, iid)["name"], ["toggle", sid, old]
    if op == "new":
        iid = uuid4().hex
        fields = _fields(data)
        db.execute("INSERT INTO item VALUES(?,?)", (iid, _json(fields)))
        result = {"item_id": iid}
        if data.get("png") is not None:
            result["sample_id"] = _insert_sample(db, iid, data["png"], data.get("source", {}))
        return result, "新建物品", fields["name"], ["item", iid]
    iid = _text(data.get("item_id"))
    old = _find(db, iid)
    if op == "sample":
        sid = _insert_sample(db, iid, data.get("png"), data.get("source", {}))
        return dict(item_id=iid, sample_id=sid), "追加样图", old["name"], ["sample", sid]
    if op in ("title", "clear_title"):
        sample = data["title_sample"] if op == "title" else None
        updated = _fields(dict(old, title_sample=sample))
        action, detail = ("核准标题样本" if sample else "移除标题样本"), old["name"]
    elif op == "alias":
        alias = _text(data.get("alias"))
        if not alias or alias in (old["name"], *old["aliases"]):
            raise ValueError("别名为空或已存在")
        updated = _fields(dict(old, aliases=old["aliases"]+[alias]))
        action, detail = "添加别名", old["name"]+" · "+alias
    elif op == "edit":
        fields = {**old, **data}
        fields["title_sample"] = old.get("title_sample") if all(
            old.get(k)==fields.get(k) for k in _FIELDS) else None
        updated = _fields(fields)
        action, detail = "修改物品", old["name"]
        if updated["name"] != old["name"]:
            detail += " → "+updated["name"]
    else:
        raise ValueError("未知的素材库操作")
    db.execute("UPDATE item SET data=? WHERE id=?", (_json(updated), iid))
    return {"item_id": iid}, action, detail, ["edit", iid, old]


def _undo(db):
    row = db.execute("SELECT id,action,detail,inverse FROM history WHERE undone=0 AND inverse IS NOT NULL "
                     "ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        raise ValueError("没有可撤销的操作")
    for kind, key, *value in reversed(json.loads(row["inverse"])):
        if kind == "edit":
            db.execute("UPDATE item SET data=? WHERE id=?", (_json(value[0]), key))
        elif kind == "toggle":
            db.execute("UPDATE sample SET active=? WHERE id=?", (value[0], key))
        elif kind == "sample":
            db.execute("DELETE FROM sample WHERE id=?", (key,))
        elif kind == "item":
            db.execute("DELETE FROM item WHERE id=?", (key,))
        else:
            raise ValueError("无法撤销未知操作")
    db.execute("DELETE FROM image WHERE NOT EXISTS (SELECT 1 FROM sample WHERE sample.digest=image.digest)")
    db.execute("UPDATE history SET undone=1,inverse=NULL WHERE id=?", (row["id"],))
    return {"undone_id": row["id"]}, "撤销", row["action"]+" · "+row["detail"], None


def _event(db, action, detail, inverse=None):
    revision = uuid4().hex
    db.execute("INSERT INTO history(action,detail,at,inverse) VALUES(?,?,?,?)",
               (action, detail, _now(), _json(inverse) if inverse else None))
    db.execute("UPDATE state SET revision=?", (revision,))
    return revision


def _snapshot(db):
    items = {i: dict(json.loads(s), id=i, samples=[])
             for i, s in db.execute("SELECT id,data FROM item ORDER BY rowid")}
    sql = """SELECT s.id,s.item_id,s.digest,s.at,s.active,s.source,p.sha256,
            EXISTS (SELECT 1 FROM sample x WHERE s.digest=x.digest AND s.item_id<>x.item_id AND x.active)
            AS shared FROM sample s JOIN image p ON s.digest=p.digest ORDER BY s.rowid"""
    for row in db.execute(sql):
        sample = dict(row)
        sample.update(active=bool(row["active"]), shared=bool(row["shared"]), source=json.loads(row["source"]))
        items[sample.pop("item_id")]["samples"].append(sample)
    events = [dict(id=i, action=act, detail=d, at=t, undone=bool(u))
              for i, act, d, t, u in db.execute("SELECT id,action,detail,at,undone FROM history ORDER BY id DESC LIMIT 100")]
    can_undo = db.execute("SELECT 1 FROM history WHERE inverse IS NOT NULL AND undone=0 LIMIT 1").fetchone()
    return {"revision": db.execute("SELECT revision FROM state").fetchone()[0],
            "items": list(items.values()), "history": events, "can_undo": bool(can_undo)}


class Library:
    def __init__(self, path=None):
        self.path = Path(path) if path else dataset.DATA.parent / "library" / "library.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(initial=True) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.executescript("BEGIN IMMEDIATE;"+_SCHEMA)
                db.execute("INSERT INTO state SELECT ? WHERE NOT EXISTS(SELECT 1 FROM state)", (uuid4().hex,))
                db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("无法读取该版本的素材库")

    @contextmanager
    def _connect(self, *, initial=False, write=False, revision=None):
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            if not initial:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if revision is not None and db.execute("SELECT revision FROM state").fetchone()[0] != revision:
                    raise StaleRevision("素材库已变化，刷新后重新确认")
            yield db
            db.commit()
        except sqlite3.DatabaseError as exc:
            raise ValueError("素材库读写失败，请检查文件是否被占用或损坏") from exc
        finally:
            db.close()  # Uncommitted changes roll back, including a partially applied batch.

    def snapshot(self):
        with self._connect() as db:
            return _snapshot(db)

    def preview_action(self, op, data, revision):
        """Run the very same edit in a savepoint; expose neither the inverse nor PNG data."""
        if op not in ("toggle", "edit", "alias", "clear_title", "undo") or not isinstance(revision, str):
            raise ValueError("请指定操作和图库版本")
        with self._connect(write=True, revision=revision) as db:
            before = _snapshot(db)
            db.execute("SAVEPOINT preview")
            try:
                _, action, detail, _ = _undo(db) if op == "undo" else _operation(db, op, data)
                after = _snapshot(db)
            finally:
                db.execute("ROLLBACK TO preview")
                db.execute("RELEASE preview")
        return before, after, action, detail

    def png(self, sample_id):
        with self._connect() as db:
            row = db.execute("SELECT png,sha256 FROM sample JOIN image USING(digest) WHERE sample.id=?",
                             (_text(sample_id),)).fetchone()
        if row is None or hashlib.sha256(row[0]).hexdigest() != row[1]:
            raise ValueError("样图缺失或损坏")
        return row[0]

    def references(self, *, revision=None):
        """Never include disabled samples or suggestions in the search index."""
        records = []
        with self._connect(write=True, revision=revision) as db:
            query = """SELECT s.id,s.item_id,i.data,p.digest,p.feature FROM sample s
                       JOIN item i ON i.id=s.item_id JOIN image p ON p.digest=s.digest
                       WHERE s.active ORDER BY s.rowid"""
            for sid, iid, data, digest, cached in db.execute(query):
                try:
                    feature = json.loads(cached)
                    if not isinstance(feature, dict) or feature.get("digest") != digest:
                        raise ValueError
                    image_features.unpack(feature)
                except (TypeError, ValueError, AttributeError, RecursionError):
                    feature = _feature(self.png(sid), digest)
                    db.execute("UPDATE image SET feature=? WHERE digest=?", (_json(feature), digest))
                records.append(dict(json.loads(data), sample_id=sid, item_id=iid, feature=feature))
        return records

    def apply(self, op, data, revision, *, impact=""):
        result = self.apply_many([(op, data)], revision, impact=impact)
        return dict(result["results"][0], revision=result["revision"])

    def apply_many(self, changes, revision, *, impact=""):
        if not isinstance(revision, str) or not isinstance(changes, (tuple, list)) or not 1 <= len(changes) <= MAX_IMAGES:
            raise ValueError("请先选择要核准的操作并检查版本")
        with self._connect(write=True, revision=revision) as db:
            if len(changes) == 1 and changes[0][0] == "undo":
                result, action, detail, inverse = _undo(db)
                results = [result]
            else:
                results, inverse, names = [], [], []
                for op, data in changes:
                    result, action, detail, change = _operation(db, op, data)
                    results.append(result)
                    names.append(detail)
                    inverse.append(change)
                if len(changes) > 1:
                    action = f"批量核准 {len(changes)} 项"
                    detail = "、".join(names[:3]) + ("…" if len(names) > 3 else "")
            if impact:
                detail += " · " + impact
            return {"revision": _event(db, action, detail, inverse), "results": results}

    def _seal(self, raw, seal=None):
        """Authorize direct restoration. Foreign copies can still enter ordinary review."""
        digest = b"CutoutLab library v1\0"+hashlib.sha256(raw).digest()
        if os.name == "nt":
            if seal is None:
                return _protect(digest)
            verified = hmac.compare_digest(_protect(seal, unlock=True), digest)
        else:
            # Non-Windows source/test runs have no DPAPI. Keep the key outside the ZIP.
            key = self.path.parent / ".library-key"
            if not key.exists() and seal is None:
                with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                    f.write(os.urandom(32))
            if not key.is_file():
                raise ValueError("此备份不是本机生成的，请用导入预审")
            value = hmac.digest(key.read_bytes(), digest, "sha256")
            if seal is None:
                return value
            verified = hmac.compare_digest(value, seal)
        if not verified:
            raise ValueError("此备份的签名不匹配，请用导入预审")

    def _backup(self, db, path):
        if path.suffix.lower() != ".zip" or path.resolve() == self.path.resolve():
            raise ValueError("备份文件必须为 ZIP 格式")
        snapshot = _snapshot(db)
        payload = {"format": FORMAT, "items": snapshot["items"], "history": snapshot["history"]}
        game_spaces.stamp(payload)
        raw = _json(payload).encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        if len(raw) > MAX_META:
            raise ValueError("备份索引超过尺寸限制")
        with dataset.atomic_path(path) as tmp:
            with zipfile.ZipFile(tmp, "w") as z:
                z.writestr("library.json", raw, compress_type=zipfile.ZIP_DEFLATED)
                z.writestr("local.seal", self._seal(raw))
                for digest, image in db.execute("SELECT digest,png FROM image"):
                    z.writestr("icons/"+digest+".png", image)
            with zipfile.ZipFile(tmp) as z:
                saved, _ = read_backup(z)
                self._seal(z.read("library.json"), z.read("local.seal"))
                if saved["items"] != snapshot["items"]:
                    raise ValueError("素材库备份回读失败")
        return {"path": str(path), "items": len(snapshot["items"]), "revision": snapshot["revision"]}

    def backup(self, path):
        with self._connect() as db:
            return self._backup(db, Path(path))

    def _read_restore(self, path):
        try:
            with zipfile.ZipFile(path) as z:
                saved, images = read_backup(z)
                game_spaces.check(saved)
                if z.getinfo("local.seal").file_size > 8192:
                    raise ValueError("备份签名格式错误")
                self._seal(z.read("library.json"), z.read("local.seal"))
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ValueError("不是本机素材库备份。如来自其他设备，请用导入预审") from exc
        return saved, images, hashlib.sha256(_json(saved).encode()).hexdigest()

    def preview_restore(self, path):
        saved, _, signature = self._read_restore(path)
        return saved, signature

    def restore(self, path, revision, *, expected=None, impact=""):
        if not isinstance(revision, str):
            raise ValueError("请先检查素材库版本")
        saved, images, signature = self._read_restore(path)
        if expected is not None and expected != signature:
            raise StaleRevision("备份内容已变化，请重新选择并核对")
        with self._connect(write=True, revision=revision) as db:
            old = self.path.parent / "backups" / f"恢复前_{time.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.zip"
            self._backup(db, old)
            db.execute("DELETE FROM item")
            db.execute("DELETE FROM image")
            db.execute("DELETE FROM history")
            for item in saved["items"]:
                iid = _text(item["id"])
                db.execute("INSERT INTO item VALUES(?,?)", (iid, _json(_fields(item))))
                for s in item["samples"]:
                    _insert_sample(db, iid, images[s["digest"]], s["source"], saved=s)
            # Restored history is read-only. Never replay commands from a portable file.
            for event in reversed(saved["history"]):
                db.execute("INSERT INTO history(id,action,detail,at,undone) VALUES(?,?,?,?,?)",
                           (event["id"], event["action"], event["detail"], event["at"], event["undone"]))
            revision = _event(db, "恢复备份", Path(path).name + (" · "+impact if impact else ""))
            return {"revision": revision, "backup": str(old), "items": len(saved["items"])}
