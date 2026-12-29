"""Offline suggestions. Never import record IDs, file names, approvals or assets."""
import hashlib
import json
import re
from uuid import uuid4

FORMAT = "cutout-review/1"
MAX_BYTES = 512 * 1024
LIMIT = 500
ICON = "图标"
FIELDS = ("名称", "编号", "尺寸", "学名", "地区", "出没地", "活跃季节", "出没时间",
          "活跃天气", "颜色", "万象馆分区", "副标题", "效果", "首次获得文案", "科普", "简介")
IDENTITY = ("名称", "编号", "尺寸", "学名")
KEY = "__collaboration"
PRIVATE = re.compile(r"[\\/＠@<>]|(?:^|\D)1[3-9]\d{9}(?:\D|$)|"
                     r"[\x00-\x09\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]|"
                     r"(?i:\b(?:https?|file|data|mailto|javascript):|www\.|(?:^|\s)[\w.-]+\.(?:png|jpe?g|zip|webp|exe)\b)")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf8")


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def valid_hash(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def safe_text(value):
    return (isinstance(value, str) and 0 < len(value) <= 4096 and value.strip()
            and value.lstrip()[0] not in "=+-@" and not PRIVATE.search(value))


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def parse(text):
    if not isinstance(text, str) or len(text.encode("utf8")) > MAX_BYTES:
        raise ValueError
    packet = json.loads(text, object_pairs_hook=unique)
    if (type(packet) is not dict or set(packet) != {"format", "base", "source", "changes"}
            or packet["format"] != FORMAT or not valid_hash(packet["base"])
            or not valid_hash(packet["source"]) or type(packet["changes"]) is not list
            or not 0 < len(packet["changes"]) <= LIMIT):
        raise ValueError
    seen = set()
    for entry in packet["changes"]:
        if type(entry) is not dict or set(entry) != {"key", "field", "before", "value", "icon"}:
            raise ValueError
        key, field, value = entry["key"], entry["field"], entry["value"]
        if (not valid_hash(key) or field not in (*FIELDS, ICON) or (key, field) in seen
                or not valid_hash(entry["before"]) or not valid_hash(entry["icon"])
                or (not safe_text(value) if field != ICON else value != entry["icon"])
                or digest(value) == entry["before"]):
            raise ValueError
        seen.add((key, field))
    return packet


def select(rows, indices):
    if (not isinstance(indices, list) or not 1 <= len(indices) <= LIMIT
            or any(type(i) is not int or not 0 <= i < len(rows) for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError
    return [rows[i] for i in sorted(indices)]


def outbound(base, current, protected):
    rows = []
    for key, old in base.items():
        now = current[key]
        for field in (*FIELDS, ICON):
            value = now[field]
            if old[field] == value:
                continue
            status = protected.get(key, "")
            if field != ICON and not safe_text(value):
                status = "空值、非文本、过长或疑似私密"
            elif field != ICON and old[ICON] != now[ICON]:
                status = "图标有改动，文字暂停交换"
            rows.append(dict(key=key, field=field, before=digest(old[field]), icon=now[ICON],
                             value=value, status=status))
    return rows


def make_packet(state, rows, indices):
    changes = []
    for row in select(rows, indices):
        if row["status"]:
            raise ValueError
        changes.append({k: v for k, v in row.items() if k != "status"})
    packet = dict(format=FORMAT, base=state["base"], source=state["source"], changes=changes)
    text = encode(packet).decode()
    parse(text)
    return text


def compare(state, current, protected, packet):
    """Only locally anchored before-values are used for the three-way comparison."""
    base = state.get("snapshot", {})
    matched = packet["base"] == state.get("base") and all(
        c["key"] in base and c["before"] == digest(base[c["key"]][c["field"]])
        for c in packet["changes"])
    consumed = {entry["fingerprint"] for event in state.get("history", []) for entry in event["fields"]}
    changed_identity = {c["key"] for c in packet["changes"] if c["field"] in IDENTITY}
    rows = []
    for change in packet["changes"]:
        key, field, value = change["key"], change["field"], change["value"]
        fingerprint = digest([packet["source"], change])
        status, kind = "基线不同或缺失", "locked"
        if matched:
            old, now = base[key], current[key]
            if field == ICON:
                status = "图标一致" if now[ICON] == value else (
                    "双方都改了图标，须人工比对" if now[ICON] != old[ICON] else "对方改了图标，请另行核对")
            elif packet["source"] == state["source"]:
                status = "本机导出"
            elif fingerprint in consumed:
                status = "已处理过"
            elif key in protected:
                status = protected[key]
            elif change["icon"] != old[ICON] or now[ICON] != old[ICON]:
                status = "图标已变，请另行核对"
            elif now[field] is not None and not isinstance(now[field], str):
                status = "非文本，须在本机核对"
            elif now[field] == value:
                status = "内容相同"
            elif now[field] != old[field]:
                status, kind = "双方都改了此字段", "conflict"
            elif key in changed_identity or any(now[k] != old[k] for k in IDENTITY):
                status, kind = "身份需逐项核对", "conflict"
            else:
                status, kind = "仅对方改动", "safe"
        rows.append(dict(**change, fingerprint=fingerprint, status=status, kind=kind))
    return matched, rows


def invalidate(edits, rid):
    edits.get("__review", {}).pop(rid, None)
    if rid in edits.get("__bulk", {}).get("versions", {}):
        edits.pop("__bulk")
    if any(row["id"] == rid for row in edits.get("__undo_name", [])):
        edits.pop("__undo_name")
    if rid in edits.get("__asset_undo", {}).get("changes", {}):
        edits.pop("__asset_undo")


def receive(edits, ids, changes, indices, conflicts, packet):
    selected = select(changes, indices)
    if (any(row["kind"] == "locked" for row in selected)
            or not isinstance(conflicts, list) or any(type(i) is not int for i in conflicts)
            or sorted(conflicts) != sorted(i for i in indices if changes[i]["kind"] == "conflict")):
        raise ValueError
    event = dict(id=uuid4().hex, source=packet["source"], code=digest(packet)[:10], fields=[])
    history = edits[KEY]["history"]
    owners = {(c["rid"], c["field"]): c for e in history if not e.get("withdrawn")
              for c in e["fields"] if not c.get("superseded")}
    for row in selected:
        rid, field = ids[row["key"]], row["field"]
        local = edits.setdefault(rid, {})
        prior = owners.get((rid, field))
        parent = prior["fingerprint"] if prior and prior["value"] == local.get(field) else None
        event["fields"].append(dict(key=row["key"], rid=rid, field=field, previous=local.get(field),
                                    value=row["value"], fingerprint=row["fingerprint"], parent=parent))
        local[field] = row["value"]
        invalidate(edits, rid)
    edits[KEY]["history"].append(event)
    return len(selected)


def protect_later_edits(edits, previous):
    # A later A -> B -> A must not look like an untouched receipt.
    for event in edits[KEY]["history"]:
        if event.get("withdrawn"):
            continue
        for change in event["fields"]:
            rid, field = change["rid"], change["field"]
            if previous.get(rid, {}).get(field) == change["value"] and edits.get(rid, {}).get(field) != change["value"]:
                change["superseded"] = True


def reversible(change, edits, current, protected):
    key, rid, field = change["key"], change["rid"], change["field"]
    return (not change.get("superseded") and key not in protected
            and edits.get(rid, {}).get(field) == current[key][field] == change["value"])


def withdraw(edits, current, protected, event_id):
    event = next((e for e in edits[KEY]["history"] if e["id"] == event_id and not e.get("withdrawn")), None)
    if not event:
        raise ValueError
    # Splice a withdrawn contribution out of any subsequent receipt's undo chain.
    entries = {c["fingerprint"]: c for e in edits[KEY]["history"] if not e.get("withdrawn")
               for c in e["fields"]}
    children = {c["parent"]: c for c in entries.values() if c["parent"]}
    count = 0
    for change in event["fields"]:
        rid, field = change["rid"], change["field"]
        if change["key"] in protected:
            raise RuntimeError("请先处理相关条目的草稿、暂存或图标问题")
        if not reversible(change, edits, current, protected):
            child = children.get(change["fingerprint"])
            if child:
                child.update(previous=change["previous"], parent=change["parent"])
            continue
        if change["previous"] is None:
            edits[rid].pop(field)
        else:
            edits[rid][field] = change["previous"]
        if change["parent"] in entries:
            entries[change["parent"]].pop("superseded", None)
        invalidate(edits, rid)
        count += 1
    event["withdrawn"] = True
    return count
