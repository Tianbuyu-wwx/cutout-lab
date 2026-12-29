"""Create selected icon/Wiki deliveries without copying the private work index."""
from __future__ import annotations

import hashlib
import io
import json
import re
import time
import zipfile
from pathlib import Path
from uuid import uuid4

from PIL import Image
import dataset
import review

MUSEUM_FIELDS = ("编号", "类别", "颜色", "学名", *review.BASIC, "万象馆分区", "科普", "简介")
OTHER_FIELDS = ("副标题", "描述", "效果", "获得途径", "首次获得文案")
COLUMNS = ("序号", "名称", "图标", "条目标识", *MUSEUM_FIELDS, *OTHER_FIELDS)
DEVICE = re.compile(r"^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\.|$)", re.I)
PLACEHOLDER = re.compile(r"^(未命名|屏幕截图[\s_-]*\d|screenshot[\s_-]*\d|[0-9a-f]{24,64}$)", re.I)


def text_value(value):
    if isinstance(value, list):
        value = "、".join(str(v) for v in value)
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)):
        raise ValueError("请检查导出字段格式")
    text = str(value).strip()
    if len(text) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise ValueError("字段过长或有不可显示字符，请先检查")
    if re.search(r"[A-Za-z]:[\\/]|\\\\[^\\\s]+\\", text):
        raise ValueError("所选内容含有本机路径，请先检查")
    return text


def file_name(stem, used):
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)[:86].rstrip(". ")
    if not base or DEVICE.match(base):
        base = "_" + base
    name = base + ".png"
    n = 2
    while name.casefold() in used:
        name = f"{base}_{n}.png"
        n += 1
    used.add(name.casefold())
    return name


def workbook(records):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    sheet = book.active
    sheet.title = "Wiki 资料"
    sheet.freeze_panes = "D2"
    sheet.sheet_view.showGridLines = False
    for i, col in enumerate(COLUMNS, 1):
        sheet.column_dimensions[get_column_letter(i)].width = (50 if col in ("科普","简介","描述","首次获得文案")
                                                              else 26 if col in ("名称","图标","学名")
                                                              else 10 if col in ("序号","编号") else 18)
    for n, row in enumerate([dict(zip(COLUMNS, COLUMNS)), *records], 1):
        lines = 1
        for i, key in enumerate(COLUMNS, 1):
            value = row.get(key, "")
            cell = sheet.cell(n, i, value)
            # OCR and user-entered strings must never be interpreted as formulas.
            cell.data_type = "s"
            cell.number_format = "@"
            cell.font = Font(name="微软雅黑", size=10, bold=n == 1, color="FFFFFF" if n == 1 else "203D3C")
            cell.fill = PatternFill("solid", fgColor="006F65" if n == 1 else ("EFF7F5" if n%2 else "FFFFFF"))
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            lines = max(lines, sum(len(s)//22 + 1 for s in value.splitlines()))
        sheet.row_dimensions[n].height = 26 if n == 1 else min(404, max(32, 18*lines))
    sheet.auto_filter.ref = sheet.dimensions
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def source_index(kind):
    """One snapshot per preview. The final archive always reloads its own."""
    raw = dataset.load()
    return raw.get("meta", {}).get("import_id", ""), review.original_rows(raw) if kind == "wiki" else {}


def prepare(rows, kind, naming, *, exemptions=frozenset(), source=None):
    if kind not in ("icons", "wiki") or naming not in ("name", "sequence") or not rows:
        raise ValueError("请选择交付格式、命名方式和已确认条目")
    files, records, used = [], [], set()
    batch, originals = source if source is not None else source_index(kind)
    for i, row in enumerate(rows, 1):
        icon = row.get("图标")
        if not dataset.is_icon_name(icon):
            raise ValueError(f"第 {i} 条缺少图标")
        number = f"{i:04d}"
        name = text_value(row.get("名称")) if naming == "name" or kind == "wiki" else ""
        if (naming == "name" or kind == "wiki") and (not name or PLACEHOLDER.match(name)):
            raise ValueError(f"第 {i} 条请先核对名称，或用序号交付纯图标")
        target = file_name(name if naming == "name" else number, used)
        record = {"序号": number, "图标": "icons/"+target}
        if name:
            record["名称"] = name
        if kind == "wiki":
            # Keep the mapping stable across selections in the same batch.
            # A legacy row's ID may itself be an absolute path.
            rid = str(row.get("id") or icon)
            warning = review.legacy_misreads(originals.get(rid, row), row)
            if warning:
                raise ValueError(f"{name} 仍有旧版疑似误填，请先核对" + "、".join(warning["fields"]))
            record["条目标识"] = hashlib.sha256(f"{batch}/{rid}".encode()).hexdigest()[:20]
            museum = row.get("版式") == "万象馆图鉴"
            record.update({k: text_value(row.get(k)) for k in (MUSEUM_FIELDS if museum else OTHER_FIELDS)})
            required = ("类别", *review.BASIC, "学名", "科普") if museum else ("描述",)
            if museum and record["类别"] and record["类别"] not in review.ORDERS:
                raise ValueError("万象馆类别待核对")
            if museum and rid in exemptions:
                if record.get("科普") or record.get("学名"):
                    raise ValueError("科普入口与已有内容冲突")
                required=tuple(k for k in required if k not in ("科普","学名"))
                record["科普入口"]="人工核准无入口"
            missing = [k for k in required if not record.get(k)]
            if missing:
                raise ValueError(f"{name} 还需补全{'、'.join(missing)}，仅交图片可使用纯图标包")
        files.append(dataset.DATA / icon)
        records.append(record)
    ids = [r["条目标识"] for r in records if "条目标识" in r]
    if len(ids)!=len(set(ids)):
        raise ValueError("条目的匿名标识重复")
    return files,records


def clean_png(source):
    with Image.open(source) as image:
        if image.format!="PNG":
            raise ValueError("成品必须为 PNG")
        rgba=image.convert("RGBA")
        lo,hi=rgba.getchannel("A").getextrema()
        if not hi or lo==255:
            raise ValueError("空白图标或没有透明背景")
        rgba.info.clear()
        buf=io.BytesIO()
        rgba.save(buf, format="PNG")
        return buf.getvalue()


def create(rows, kind, naming, dest: Path, *, exemptions=frozenset()):
    files,records=prepare(rows,kind,naming,exemptions=exemptions)
    path = dest / (("Wiki交付" if kind=="wiki" else "纯图标") +
                   time.strftime("_%Y%m%d_%H%M%S_") + uuid4().hex[:8] + ".zip")
    with dataset.atomic_path(path) as tmp:
        with zipfile.ZipFile(tmp,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for record, source in zip(records, files):
                png=clean_png(source)
                z.writestr(record["图标"],png)
            z.writestr("manifest.json", json.dumps(records, ensure_ascii=False, indent=2))
            if kind == "wiki":
                z.writestr("Wiki资料.xlsx", workbook(records))
        with zipfile.ZipFile(tmp) as check:
            expected={"manifest.json",*(r["图标"] for r in records)}
            if kind=="wiki":
                expected.add("Wiki资料.xlsx")
            if (check.testzip() is not None or set(check.namelist())!=expected or
                    len(expected)!=len(check.namelist()) or json.loads(check.read("manifest.json"))!=records):
                raise ValueError("压缩包校验失败")
    return path
