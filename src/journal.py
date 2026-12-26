"""可中断的批处理。只有未提交批次可以复用结果。"""
import hashlib
import json
from pathlib import Path

from PIL import Image
from dataset import atomic_path, is_icon_name


class Journal:
    def __init__(self, root, options):
        self.root = root
        self.options = options
        self.folder = root / "_pending"
        self.folder.mkdir(exist_ok=True)
        self.hits = 0

    def key(self, path):
        fingerprint = hashlib.sha256()
        fingerprint.update(str(path.resolve()).casefold().encode())
        fingerprint.update(json.dumps(self.options, sort_keys=True).encode())
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 512), b""):
                fingerprint.update(chunk)
        return self.folder / (fingerprint.hexdigest() + ".json")

    def get(self, path):
        try:
            entry = json.loads(self.key(path).read_text(encoding="utf-8"))
            icon = entry["row"].get("图标")
            if entry["kind"] not in ("detail","capture"):
                return None
            if icon:
                if not is_icon_name(icon):
                    return None
                if hashlib.sha256((self.root / icon).read_bytes()).hexdigest()!=entry["png"]:
                    return None
                with Image.open(self.root / icon) as im:
                    im.verify()
            self.hits += 1
            return entry
        except (OSError, ValueError, KeyError, AttributeError, SyntaxError):
            return None

    def put(self, key, row, kind):
        icon = row.get("图标")
        checksum = hashlib.sha256((self.root / icon).read_bytes()).hexdigest() if icon else ""
        with atomic_path(key) as tmp:
            tmp.write_text(json.dumps({"kind":kind,"row":row,"png":checksum}, ensure_ascii=False), encoding="utf-8")


def join_pages(rows, join):
    """保留每张证据，不根据编号单独推断归属。"""
    groups = {}
    identities = {}
    for index, row in enumerate(rows):
        number, name = row.get("编号"), row.get("名称")
        category = row.get("类别") or row.get("大类") or ""
        issues = row.setdefault("疑点", [])
        if not name or not number or name.startswith("未命名") or row.get("处理错误"):
            issues.append("身份待确认")
            key = index
        elif not category and row.get("版式") and row.get("id"):
            issues.append("类别待核，暂不拼页")
            key = index
        else:
            key = category, number, name
            identities.setdefault((category, number), set()).add(name)
        groups.setdefault(key, []).append(row)

    result = []
    for key, pages in groups.items():
        pages.sort(key=lambda r: (r.get("_ts") or "", r.get("源文件") or ""))
        base = max(pages, key=lambda r: (bool(r.get("图标")), bool(r.get("简介")), len(r.get("科普","")))).copy()
        flags = [f for row in pages for f in row.get("疑点", [])]
        if isinstance(key, tuple) and len(identities[key[:2]]) > 1:
            flags.append("同编号名称冲突")
        if len(pages) > 1:
            base["证据页"] = [{k:v for k,v in r.items() if k not in ("cutout", "证据页")} for r in pages]
            base["标签页"] = "+".join(sorted({r["标签页"] for r in pages if r.get("标签页")}))
            base["页数"] = len(pages)
            for field in ("学名","地区","出没地","活跃季节","出没时间","活跃天气","简介","万象馆分区"):
                values = list(dict.fromkeys(r[field] for r in pages if r.get(field)))
                if len(values)>1:
                    flags.append(field+"有冲突")
                if values and not base.get(field):
                    base[field] = values[0]
            text = ""
            for row in pages:
                part = (row.get("科普") or "").strip()
                if not part or part in text:
                    continue
                if text in part:
                    text = part
                    continue
                forward, reverse = join(text,part), join(part,text)
                if len(forward)==len(reverse)==len(text)+len(part):
                    flags.append("科普接缝待核")
                    text += "\n"+part
                else:
                    text = min((forward,reverse), key=len)
            base["科普"] = text
            base["描述"] = text or base.get("简介","")
        if len(pages)>1:
            base["来源标识"] = [p.get("id") for p in pages]
        base["疑点"] = list(dict.fromkeys(flags))
        result.append(base)
    rows[:] = result
    return len(result)
