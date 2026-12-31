"""Integration with the public, offline quality checker using invented identities."""
from copy import deepcopy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import check_recognition as check


def fixture(n=100):
    manifest = dict(mode="blind", cases=[], references={}, development_items=["dev"], development_sources=["used"])
    predictions = []
    for i in range(2*n):
        item = f"i{i}"
        if i < n:
            manifest["references"][item] = [f"ref{i}"]
        common = dict(panel="A", id=str(i), query=f"image{i}")
        manifest["cases"].append(dict(common, group="known" if i<n else "outside",
                                      item=item, category="fish", sources=[f"screen{i}"]))
        positive = i < n*7//10
        predictions.append(dict(common, status="candidate" if positive else "insufficient",
                                winner=item if positive else ""))
    return manifest, dict(manifest=check.fingerprint(manifest), results=predictions)


class QualityGate(unittest.TestCase):
    def test_correct_denominator_and_item_count(self):
        m, p = fixture()
        result = check.evaluate(m,p)
        self.assertTrue(result["passed"])
        known = result["panels"]["A"]["known"]
        self.assertEqual(known["correct_rate"], .70)
        self.assertEqual(known["deferred"], 30)
        self.assertFalse(check.evaluate(*fixture(99))["passed"])
        p["results"][0].update(status="unknown",winner="")
        self.assertFalse(check.evaluate(m,p)["passed"])

    def test_duplicate_or_mismatched_coverage(self):
        m, orig = fixture()
        for change in ("duplicate", "omit", "panel", "digest", "query", "invalid", "winner"):
            p = deepcopy(orig)
            if change=="duplicate":
                p["results"][-1] = p["results"][0]
            elif change=="omit":
                p["results"].pop()
            elif change=="panel":
                p["results"][0]["panel"]="B"
            elif change=="digest":
                p["manifest"]="stale"
            elif change=="query":
                p["results"][0]["query"]="different"
            elif change=="invalid":
                p["results"][-1]["status"]="success"
            else:
                p["results"][-1]["winner"]="i1"
            with self.subTest(change=change), self.assertRaises(ValueError):
                check.evaluate(m,p)

    def test_v2_blind_is_stricter_than_legacy_pilot(self):
        m, p = fixture()
        for i in range(70, 89):
            p["results"][i].update(status="candidate", winner=f"i{i}")
        self.assertTrue(check.evaluate(m, p)["passed"])
        self.assertFalse(check.evaluate(m, p, v2=True)["passed"])
        p["results"][89].update(status="candidate", winner="i89")
        self.assertTrue(check.evaluate(m, p, v2=True)["passed"])
        p["results"][100].update(status="candidate", winner="i89")
        self.assertFalse(check.evaluate(m, p, v2=True)["passed"])
        with TemporaryDirectory() as directory:
            args = ["--v2"]
            for name, data in (("m", m), ("p", p)):
                f = Path(directory) / name
                f.write_text(json.dumps(data), "utf8")
                args.append(str(f))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(check.main(args), 1)
            self.assertEqual(json.loads(output.getvalue())["required_percent"], 90)

    def test_v2_rejects_relabelled_query_and_nonblind_panels(self):
        m, p = fixture()
        m["cases"][1]["query"] = p["results"][1]["query"] = "image0"
        p["manifest"] = check.fingerprint(m)
        with self.assertRaisesRegex(ValueError, "摘要重复"):
            check.evaluate(m, p, v2=True)
        m["mode"] = "stress"
        p["manifest"] = check.fingerprint(m)
        with self.assertRaisesRegex(ValueError, "blind"):
            check.evaluate(m, p, v2=True)

    def test_source_and_item_leaks(self):
        for change in (dict(item="dev"),dict(item="i0"),dict(sources=["used"]),dict(sources=[]),
                       dict(sources=["screen1"]),dict(sources=["ref0"]),dict(group="known")):
            m,p=fixture()
            m["cases"][-1].update(change)
            p["manifest"]=check.fingerprint(m)
            with self.subTest(change=change), self.assertRaises(ValueError):
                check.evaluate(m,p)

    def test_correct_count_cannot_hide_a_lost_identity(self):
        m,base=fixture()
        m["mode"]="regression"
        base["manifest"]=check.fingerprint(m)
        p=deepcopy(base)
        p["results"][0].update(status="conflict",winner="")
        p["results"][70].update(status="candidate",winner="i70")
        p["results"].reverse()
        result=check.evaluate(m,p,base)
        self.assertEqual(result["panels"]["A"]["known"]["correct"],70)
        self.assertEqual(result["lost"],[["A","0"]])
        self.assertEqual(result["gained"],[["A","70"]])
        self.assertFalse(result["passed"])

    def test_wrong_and_uncertain_always_fail_even_with_high_recall(self):
        m,p=fixture()
        m["cases"][-1]["group"]="uncertain"
        p["manifest"]=check.fingerprint(m)
        for i in (99,100,199):
            p["results"][i].update(status="candidate",winner="i0")
        result=check.evaluate(m,p)
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["errors"]),3)
        self.assertEqual(result["panels"]["A"]["outside"]["wrong"],1)

    def test_cli_handles_unicode_and_returns_failure(self):
        with TemporaryDirectory() as d:
            paths=[Path(d)/name for name in ("验证 清单.json","预测.json")]
            for path,data in zip(paths,fixture(1)):
                path.write_text(json.dumps(data),"utf-8-sig")
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(check.main([str(p) for p in paths]),1)
            self.assertFalse(json.loads(stdout.getvalue())["passed"])
