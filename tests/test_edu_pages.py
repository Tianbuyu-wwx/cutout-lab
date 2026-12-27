"""Exercise exactly the same adjacent-page comparisons used in the field dialog."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js required for browser logic")
class PagePlanTests(unittest.TestCase):
    def check(self, script):
        source = Path(__file__).resolve().parents[1] / "gui/static/edu-pages.js"
        header = r"""
const assert=require("node:assert/strict");
const {compareSeam, pagePlan}=require(process.argv[1]);
const A="潮水漫过平坦的沙地",B="它们喜欢在浅水中游动",C="天色变暗便不再活动";
const page=(id,text)=>({id,text});
"""
        subprocess.run(["node", "-e", header+script, str(source)], check=True, timeout=12)

    def test_missing_reversed_ambiguous_short_and_duplicate(self):
        self.check(r"""
for(const [left,right] of [
  ["起点"+A,B+"终点"],[A+"终点","起点"+A],["上半段", "下半段"],
  ["前"+A+A,A+"尾"],["前"+A,A+"尾"+A],["起"+A,A], [A,A],
  ["前"+A,B+A+"尾"],["a。。。。。。。。","。。。。。。。。b"],
  ["前"+A+B,B+"后"+A+B],["甲abcdefgh","abcdefgh乙abcdefgh"],
  ["前"+A+B,A+B+"后"+A],["开头甲乙丙丁戊己庚","甲乙丙丁戊己庚结尾"],
  [A+B,B+A],["开头abcdefghabcdefgh","abcdefghabcdefgh结尾"]
]){
  const r=pagePlan()([page("1",left), page("2",right)]);
  assert.equal(r.text,left+"\n"+right,left+" / "+right);
  assert.equal(r.warnings,1);
}
""")

    def test_fix_middle_only_rechecks_two_adjacencies(self):
        self.check(r"""
let calls=0;
const plan=pagePlan((a,b)=>{calls++;return compareSeam(a,b)});
const a=page("a","开头"+A), b=page("b",A+"然后"+B), c=page("c",B+"后来"+C), d=page("d",C+"末尾");
const missing=plan([a,c,d]);
assert.equal(missing.warnings,1);
assert.equal(calls,2);
const complete=plan([a,b,c,d]);
assert.equal(calls,4);
assert.equal(complete.text,"开头"+A+"然后"+B+"后来"+C+"末尾");
assert.equal(complete.warnings,0);
assert.equal(plan([a,b,c,d],new Set(["a:b"])).text,a.text+"\n"+b.text+"后来"+C+"末尾");
assert.equal(calls,4);
assert.equal(plan([a,c,d]).text,missing.text);
assert.equal(plan([a,c,b,d]).warnings,3);
assert.equal(calls,6);
assert.equal(plan([a,b,c,d]).text,complete.text);
assert.equal(calls,6);
""")

    def test_unicode_exact_text_punctuation_and_shared_middle(self):
        self.check(r"""
const run=(a,b,t)=>assert.equal(pagePlan()([page("a",a),page("b",b)]).text,t);
run("头"+A+"，",A+"，尾","头"+A+"，尾");
run("头"+A+"，",A+"。尾","头"+A+"，\n"+A+"。尾");
run("🐟"+A+"𩸽",A+"𩸽。","🐟"+A+"𩸽。");
run("前"+A+" \n",A+"后","前"+A+" \n\n"+A+"后");
const p=pagePlan();
assert.equal(p([]).text,"");
const r=p([page("a","前"+A),page("b",A+B),page("c",B+"后")]);
assert.equal(r.warnings,1);
assert.equal(r.text,"前"+A+B+"\n"+B+"后");
assert.equal(p([page("a","前"+A),page("b","新内容")]).warnings,1);
""")

    def test_every_missing_or_repeated_anchor_is_retained(self):
        self.check(r"""
for(let i=0;i<128;i++){
  const shared=Array.from({length:8+i%32},(_,k)=>String.fromCodePoint(0x4e00+i*40+k)).join("");
  const left="开头"+shared,right=shared+"结尾";
  const complete=pagePlan()([page("a",left),page("b",right)]);
  assert.equal(complete.text,"开头"+shared+"结尾");
  for(const [a,b] of [[right,left],[left,left],[left,shared.slice(-7)+"结尾"],
                       [left+"甲"+shared,right],[left,right+shared],[left,"不同的中段"+right]]){
    const result=pagePlan()([page("a",a),page("b",b)]);
    assert.equal(result.warnings,1);
    assert.equal(result.text,a+"\n"+b);
  }
}
""")
