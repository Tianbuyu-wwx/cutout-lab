"""Score frozen, local open-set test panels without loading game images or a model."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

STATES = {"empty", "poor", "insufficient", "unknown", "conflict", "ambiguous", "candidate"}
GROUPS = ("known", "outside", "uncertain")


def label(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("标识必须是非空且无首尾空格的字符串")
    return value


def key(row):
    return label(row["panel"]), label(row["id"])


def unique(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("记录列表不能为空")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("记录格式错误")
        k = key(row)
        if k in result:
            raise ValueError(f"重复记录 {k}")
        result[k] = row
    return result


def fingerprint(manifest):
    raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _set(values):
    if not isinstance(values, list):
        raise ValueError("预期为标识列表")
    items = {label(v) for v in values}
    if len(items) != len(values):
        raise ValueError("标识列表中存在重复项")
    return items


def verify_blind(manifest, cases):
    """Check the declared split. Independent annotation and source provenance still need review."""
    seen = set()
    development = _set(manifest["development_items"])
    used_sources = _set(manifest["development_sources"])
    refs = manifest["references"]
    if not isinstance(refs, dict) or not refs:
        raise ValueError("缺少核准参考")
    known = {label(k) for k in refs}
    for values in refs.values():
        group = _set(values)
        if not group or group & used_sources:
            raise ValueError("空参考或参考来源交叉")
        used_sources.update(group)
    panels = set()
    for case in cases.values():
        panels.add(case["panel"])
        item = label(case["item"])
        if item in seen or item in development:
            raise ValueError("盲测物品重复或曾用于开发")
        seen.add(item)
        if (case["group"] == "known") != (item in known):
            raise ValueError("库内外身份与参考不一致")
        group = _set(case["sources"])
        if not group or group & used_sources:
            raise ValueError("缺少查询来源或查询来源泄漏")
        used_sources.update(group)
    if len(panels) != 1:
        raise ValueError("每份盲测清单只能包含一个配置")


def _results(cases, predictions, digest):
    if predictions["manifest"] != digest:
        raise ValueError("测试清单与预测不匹配")
    rows = unique(predictions["results"])
    if rows.keys() != cases.keys():
        raise ValueError(f"样本集合不同，缺 {len(cases.keys()-rows.keys())}，多 {len(rows.keys()-cases.keys())}")
    outcomes = {}
    for k, row in rows.items():
        status = row["status"]
        if status not in STATES:
            raise ValueError(f"未知状态 {status}")
        case = cases[k]
        if label(row["query"]) != case["query"]:
            raise ValueError(f"查询内容改变 {k}")
        if status == "candidate":
            item = label(row["winner"])
            outcomes[k] = "correct" if case["group"] == "known" and item == case["item"] else "wrong"
        else:
            if row.get("winner"):
                raise ValueError(f"暂缓记录不可填入推荐项 {k}")
            outcomes[k] = "deferred"
    return outcomes


def evaluate(manifest, current, baseline=None, *, v2=False):
    cases = unique(manifest["cases"])
    mode = manifest["mode"]
    if mode not in ("regression", "blind", "stress"):
        raise ValueError("未知测试类型")
    for row in cases.values():
        if row["group"] not in GROUPS:
            raise ValueError("未知身份分组")
        for field in ("query", "item", "category"):
            label(row[field])
    if v2 and mode != "blind":
        raise ValueError("v2.0 独立验收只接收 blind 清单")
    if mode == "blind":
        verify_blind(manifest, cases)
        if v2 and len({row["query"] for row in cases.values()}) != len(cases):
            raise ValueError("盲测查询内容摘要重复")
    if mode == "regression" and baseline is None:
        raise ValueError("回归需要冻结的基线预测")
    digest = fingerprint(manifest)
    now = _results(cases, current, digest)
    before = _results(cases, baseline, digest) if baseline is not None else {}
    report = {"manifest": digest, "mode": mode, "panels": {}, "errors": [],
              "lost": [], "gained": [], "failures": []}
    counts = defaultdict(Counter)
    by_kind = defaultdict(lambda: defaultdict(Counter))
    for k in sorted(cases):
        case, state = cases[k], now[k]
        panel, rid = k
        group = case["group"]
        for tally in (counts[panel, group], by_kind[panel, group][case["category"]]):
            tally["total"] += 1
            tally[state] += 1
        if state == "wrong":
            report["errors"].append([panel, rid])
        if before.get(k) == "correct" and state != "correct":
            report["lost"].append([panel, rid])
        if before and before[k] != "correct" and state == "correct":
            report["gained"].append([panel, rid])
    if report["errors"]:
        report["failures"].append("存在错误推荐")
    if report["lost"]:
        report["failures"].append("原有正确项退回")
    for (panel, group), tally in counts.items():
        row = {s: tally[s] for s in ("total", "correct", "wrong", "deferred")}
        row["categories"] = {name: dict(c) for name, c in by_kind[panel, group].items()}
        if group == "known":
            row["correct_rate"] = row["correct"] / row["total"]
        else:
            row["recommendation_rate"] = row["wrong"] / row["total"]
        report["panels"].setdefault(panel, {})[group] = row
    if mode == "blind":
        data = next(iter(report["panels"].values()))
        for group in ("known", "outside"):
            if data.get(group, {}).get("total", 0) < 100:
                report["failures"].append(f"{group} 物品不足100件")
        threshold = 90 if v2 else 70
        report["required_percent"] = threshold
        known = data.get("known", {})
        if not known or known["correct"] * 100 < threshold * known["total"]:
            report["failures"].append(f"库内正确推荐率低于{threshold}%")
    report["passed"] = not report["failures"]
    return report


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("manifest", type=Path)
    cli.add_argument("current", type=Path)
    cli.add_argument("--baseline", type=Path)
    cli.add_argument("--v2", action="store_true", help="按 v2.0 要求检查独立盲测，库内至少 90%%")
    args = cli.parse_args(argv)

    def read(path):
        return json.loads(path.read_text("utf-8-sig"))

    try:
        report = evaluate(read(args.manifest), read(args.current), read(args.baseline) if args.baseline else None,
                          v2=args.v2)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        cli.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
