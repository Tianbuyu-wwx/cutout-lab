"""Crash in a disposable child with fixture OCR, real PNG writes, journal and index."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

CHILD = """
import os,sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/"src"))
import game_spaces
point=sys.argv.pop(1)
destination=Path(sys.argv[sys.argv.index("--output")+1])
game_spaces.HOME=destination/"profile"
if not point and destination.name=="changed-boxes":
    import calibration
    root=Path.cwd()
    base=calibration.preview(root,"v2")
    boxes=dict(base["boxes"])
    left,top,right,bottom=boxes["icon_box"]
    boxes["icon_box"]=[left+1,top,right,bottom]
    calibration.save(root,dict(tpl="v2",revision=base["revision"],boxes=boxes))
import pipeline as p, journal, dataset
from PIL import Image
p.resolve_layout=lambda *_:("D",1.0,[])
p.ocr_museum.parse=lambda im: dict(名称="测试",编号="007",类别="鱼",标签页="基础信息",简介="正文")
p.cutout_image=lambda im,*a,**kw:(im.convert("RGBA"),None,{})
def wrap(target,name,when,n=1):
    old=getattr(target,name)
    count=0
    def call(*args,**kw):
        nonlocal count
        count+=1
        if count==n and when=="before":os._exit(81)
        result=old(*args,**kw)
        if count==n and when=="after":os._exit(81)
        return result
    setattr(target,name,call)
if point=="before-png":wrap(dataset,"write_icon","before")
if point=="after-png":wrap(dataset,"write_icon","after")
if point=="checkpoint":wrap(journal.Journal,"put","after",100)
if point=="join":wrap(p,"merge_museum_pages","after")
if point=="before-index":wrap(dataset,"save","before")
if point=="after-index":wrap(dataset,"save","after")
p.main()
"""


class InterruptTests(unittest.TestCase):
    def test_crash_and_resume(self):
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)/"混合 输入"
            folder.mkdir()
            for n in range(101):
                Image.new("RGB",(16,16),(n,1,2)).save(folder/f"{n:03}.png")

            def run(phase,dest):
                manifest=Path(temp)/"input.json"
                count=101 if dest.name=="checkpoint" else 3
                paths=sorted(folder.glob("*.png"))[:count]
                manifest.write_text(json.dumps(list(map(str,paths))),encoding="utf8")
                result=subprocess.run([sys.executable,"-B","-X","utf8","-c",CHILD,phase,"--input-list",
                    str(manifest),"--cpu","--resume","--output",str(dest)],cwd=root,
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=120)
                self.assertEqual(result.returncode,81 if phase else 0,result.stdout[-480:])
                return count

            for point,expected in (("checkpoint",100),("before-png",0),("after-png",0),
                                   ("join",3),("changed-boxes",0),("before-index",3),("after-index",0)):
                with self.subTest(point=point):
                    out=Path(temp)/point
                    out.mkdir()
                    raw=out/"_raw.json"
                    original=b'{"details":[],"captures":[],"meta":{"import_id":"initial"}}'
                    raw.write_bytes(original)
                    count=run("join" if point=="changed-boxes" else point,out)
                    if point!="after-index":
                        self.assertEqual(raw.read_bytes(),original)
                    else:
                        self.assertEqual(len(json.loads(raw.read_bytes())["details"]),1)
                    run("",out)
                    result=json.loads(raw.read_bytes())["details"]
                    self.assertEqual(len(result),1)
                    self.assertEqual(result[0]["简介"],"正文")
                    pages=result[0]["证据页"]
                    self.assertEqual(len(pages),count)
                    self.assertEqual(len({p["id"] for p in pages}),count)
                    for i,page in enumerate(pages):
                        self.assertEqual(page["源文件"],f"{i:03}.png")
                        self.assertEqual(page["原图摘要"],hashlib.sha256((folder/page["源文件"]).read_bytes()).hexdigest())
                        with Image.open(out/page["图标"]) as im:
                            self.assertEqual(im.convert("RGBA").getpixel((0,0)),(i,1,2,255))
                    profile=json.loads((out/"_timing.json").read_bytes())
                    self.assertEqual(profile["resumed"],expected)
                    self.assertEqual(profile["failed"],0)


if __name__=="__main__":
    unittest.main()
