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
        self.rejected = 0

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
            key = self.key(path)
            if not key.exists():
                return None
            entry = json.loads(key.read_text(encoding="utf-8"))
            checksum = entry.pop("checksum")
            if checksum != self.checksum(key, entry):
                raise ValueError("进度校验失败")
            icon = entry["row"].get("图标")
            if entry["kind"] not in ("detail","capture"):
                raise ValueError("未知进度类型")
            if icon:
                if not is_icon_name(icon):
                    raise ValueError("成品路径无效")
                if hashlib.sha256((self.root / icon).read_bytes()).hexdigest()!=entry["png"]:
                    raise ValueError("成品内容已变")
                with Image.open(self.root / icon) as im:
                    im.verify()
            self.hits += 1
            return entry
        except (OSError, ValueError, KeyError, AttributeError, SyntaxError, TypeError):
            self.rejected += 1
            return None

    @staticmethod
    def checksum(key, entry):
        return hashlib.sha256((key.stem+json.dumps(entry,sort_keys=True)).encode()).hexdigest()

    def put(self, key, row, kind):
        icon = row.get("图标")
        checksum = hashlib.sha256((self.root / icon).read_bytes()).hexdigest() if icon else ""
        entry = {"kind":kind,"row":row,"png":checksum}
        entry["checksum"] = self.checksum(key, entry)
        with atomic_path(key) as tmp:
            tmp.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")


def _primary_rank(page):
    # Supplemental OCR improves text only. Changing the primary also changes
    # the record ID, icon and evidence used to search the asset library.
    original_note = bool(page.get("简介")) and not page.get("简介补读")
    original_length = len(page.get("科普", "")) + len(page.get("科普页签", ""))
    return bool(page.get("图标")), original_note, original_length


def join_pages(rows, join):
    """保留每张证据，不根据编号单独推断归属。"""
    groups = {}
    identities = {}
    for index, row in enumerate(rows):
        number, name = row.get("编号"), row.get("名称")
        category = row.get("类别") or row.get("大类") or ""
        issues = row.setdefault("疑点", [])
        if row.get("收藏栏") or row.get("标签页") in ("收藏纪录", "未解锁"):
            # Even a matching name and number cannot turn a non-content page
            # into a source or the primary icon for an encyclopedia entry.
            key = index
        elif not name or not number or name.startswith("未命名") or row.get("处理错误"):
            issues.append("身份待确认")
            key = index
        elif not category and row.get("版式") and row.get("id"):
            issues.append("类别待核，暂不拼页")
            key = index
        else:
            key = (category, number, name, row.get("游戏") or row.get("game",""),
                   row.get("版本") or row.get("version",""), row.get("变体") or row.get("variant",""))
            identities.setdefault((category, number), set()).add(key[2:])
        groups.setdefault(key, []).append(row)

    result = []
    for key, pages in groups.items():
        pages.sort(key=lambda r: (r.get("_ts") or "", r.get("源文件") or ""))
        base = max(pages, key=_primary_rank).copy()
        flags = [f for row in pages for f in row.get("疑点", [])]
        if isinstance(key, tuple) and len(identities[key[:2]]) > 1:
            flags.append("同编号名称冲突" if len({v[0] for v in identities[key[:2]]})>1 else "同编号版本或变体不同")
        if len(pages) > 1:
            base["证据页"] = [{k:v for k,v in r.items() if k not in ("cutout", "证据页")} for r in pages]
            base["标签页"] = "+".join(sorted({r["标签页"] for r in pages if r.get("标签页")}))
            base["页数"] = len(pages)
            base["字段冲突"] = {}
            for field in ("尺寸","学名","地区","出没地","活跃季节","出没时间","活跃天气","简介","万象馆分区"):
                values = list(dict.fromkeys(r[field] for r in pages if r.get(field)))
                if len(values)>1:
                    flags.append(field+"有冲突")
                    base["字段冲突"][field] = [{"值":v,"页":[i for i,p in enumerate(pages) if p.get(field)==v]} for v in values]
                    continue
                if values and not base.get(field):
                    base[field] = values[0]
            text = ""
            base["科普接缝"] = []
            for i,row in enumerate(pages):
                part = (row.get("科普") or "").strip()
                if not part:
                    continue
                if not text:
                    text = part
                    continue
                after = join(text,part)
                k = len(text)+len(part)-len(after)
                unique = (k>=8 and text.find(part[:k])==len(text)-k and part.rfind(part[:k])==0
                          and len(join(part,text))==len(text)+len(part))
                if text == part:
                    state = "重复页"
                    flags.append("科普重复页待核")
                elif unique:
                    state = "连续"
                    text = after
                else:
                    state = "未连接"
                    flags.append("科普接缝待核")
                    text += "\n"+part
                base["科普接缝"].append({"页":i,"状态":state,"重叠":k if state=="连续" else 0,
                                      "位置":len(text)-len(part)})
            base["科普"] = text
            base["描述"] = text or base.get("简介","")
        if len(pages)>1:
            base["来源标识"] = [p.get("id") for p in pages]
        base["疑点"] = list(dict.fromkeys(flags))
        result.append(base)
    rows[:] = result
    return len(result)
