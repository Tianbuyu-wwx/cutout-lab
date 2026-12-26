import json
import unittest
import tempfile
import sys
from pathlib import Path
from unittest.mock import patch
from PIL import Image
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app as server
import proofdata, dataset, review
from pipeline import merge_museum_pages
from ocr_museum import infer_kind
from capture_watch import analyze
from cutout import museum_coverage


class WorkflowTests(unittest.TestCase):
    def test_page_combination_remains_reversible(self):
        with tempfile.TemporaryDirectory() as f:
            root=Path(f)
            with patch.object(dataset,"DATA",root),patch.object(dataset,"HIST",root/'hist'),patch.object(proofdata,"DATA",root),patch.object(proofdata,"CORR",root/"local.json"):
                r={"id":"fish1","名称":"鱼甲","图标":"a.png","编号":"001","标签页":"基础信息",
                   "源文件":"1.png","简介":"测试","类别":"鱼","版式":"万象馆图鉴"}
                rows=[r,dict(r,id="fish2",标签页="万象科普",科普="科普正文",源文件="2.png",图标="b.png")]
                for item in rows:
                    Image.new("RGBA",(64,64),"blue").save(root/item["图标"])
                self.assertEqual(merge_museum_pages(rows),1)
                dataset.save(rows,[],backup_first=False)
                c=server.app.test_client()
                obj=c.get("/api/review").json[0]
                self.assertEqual(len(obj["pages"]),2)
                self.assertEqual(c.post("/api/review/split",json=dict(id=obj["id"],rev="bad")).status_code,409)
                resp=c.post("/api/review/split",json=dict(id=obj["id"],rev=obj["rev"]))
                self.assertEqual(resp.status_code,200,resp.data)
                self.assertEqual(len(c.get("/api/review").json),2)
                self.assertEqual(c.post("/api/review/split",json=dict(id=obj["id"],rev=obj["rev"])).status_code,409)

    def test_scientific_name_uncertain(self):
        row={"名称":"鱼","类别":"鱼","图标":"","版式":"万象馆图鉴","学名":"Genussp.Test"}
        self.assertTrue(any("学名" in x for x in review.card(row,Path('.'),[])['flags']))

    def test_coverage_measures_fine_tail(self):
        a=np.zeros((100,200,3),dtype='uint8')
        a[18:82,40:105]=150
        a[46:53,105:166]=125
        coat=np.zeros(a.shape[:2],dtype=np.float32)
        coat[18:82,40:105]=1
        self.assertLess(museum_coverage(a,coat),.78)
        coat[46:53,105:166]=1
        self.assertEqual(museum_coverage(a,coat),1.)

    def test_new_subject_or_theme(self):
        self.assertEqual(infer_kind(Image.new("RGB",(960,540),"gray")),"")
        self.assertIn("待核",analyze(Image.new("RGB",(960,540),"#eee")))

    def test_overlap_without_shared_evidence(self):
        base=dict(类别='鱼',名称='甲',编号='002',标签页='科普')
        pages=[dict(base,id='a',科普='第一段'),dict(base,id='b',科普='后段')]
        merge_museum_pages(pages)
        self.assertTrue(pages[0]["疑点"])
        self.assertIn("后段",pages[0]["科普"])

    def test_unknown_confirmation(self):
        saved={"details":[],"captures":[]}
        with patch.object(dataset,"load",return_value=saved),patch.object(proofdata,"load_corr",return_value={}):
            client=server.app.test_client()
            self.assertEqual(client.post('/api/review/confirm',json=dict(versions={"g":"fake"})).status_code,409)
            self.assertEqual(client.post('/api/review/confirm',json=dict(versions={"g":None})).status_code,400)
