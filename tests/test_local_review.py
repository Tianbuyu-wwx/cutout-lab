import base64
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gui import app
import dataset
import proofdata
import review
from capture_watch import Inbox
from journal import Journal
from pipeline import merge_museum_pages


class LocalReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root/"out"/"wiki_data"
        self.data.mkdir(parents=True)
        for obj, attr, value in [(app,"ROOT",self.root),(dataset,"DATA",self.data),
                (dataset,"HIST",self.data/"history"),(proofdata,"DATA",self.data),
                (proofdata,"CORR",self.data/"corrections.json"),(app,"log",lambda msg:None)]:
            ctx = patch.object(obj,attr,value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.c = app.app.test_client()
        self.icon = self.data/"图标.png"
        Image.new("RGBA",(64,64),(159,38,23,255)).save(self.icon)
        self.row = {"id":"abc1","名称":"鱼","类别":"鱼","编号":"001","版式":"万象馆图鉴",
                    "图标":self.icon.name,"学名":"Genus species","简介":"基础","标签页":"基础信息",
                    "源文件":"标题.png","源文件路径":str(self.icon),"cls_conf":1.0}
        dataset.save([self.row],[],backup_first=False)
        app._proof_cache["rows"]=None

    def test_correct_save_reopen_and_copy(self):
        c=self.c
        for k,v in [("名称","鱼甲"),("学名","Latin name"),("科普","第一行\n第二行"),("类别","昆虫")]:
            self.assertEqual(c.post('/api/proof/save',json=dict(id="abc1",field=k,value=v)).status_code,200)
        response=c.get('/api/review')
        self.assertEqual(response.status_code,200,response.data[:150])
        card=response.get_json()[0]
        self.assertEqual(card['kind'],'昆虫')
        self.assertEqual(card['fields'][0][1],"鱼甲")
        reply=c.post('/api/review/confirm',json={"versions":{"abc1":card["rev"]}})
        self.assertEqual(reply.status_code,200,reply.data)
        self.assertEqual(c.get('/api/review').json[0]["status"],"已确认")
        c.post('/api/proof/save',json=dict(id='abc1',field='学名',value='Edited name'))
        self.assertEqual(c.get('/api/review').json[0]['status'],'需重核')
        self.assertEqual(c.post('/api/review/confirm',json={"versions":{"abc1":card["rev"]}}).status_code,409)
        exported=c.post('/api/bundle/export',json={})
        self.assertEqual(exported.status_code,200,exported.data[:128])
        bundle=exported.data
        exported.close()
        with zipfile.ZipFile(io.BytesIO(bundle)) as z:
            rec=json.loads(z.read('_raw.json'))['details'][0]
            self.assertEqual(rec["学名"],"Edited name")
            self.assertEqual(rec["名称"],"鱼甲")
        c.post('/api/proof/save',json=dict(id="abc1",field="名称",value="错"))
        resp=c.post("/api/bundle/import",json={"data":base64.b64encode(bundle).decode()})
        self.assertEqual(resp.status_code,200,resp.data)
        self.assertEqual(c.get('/api/review').json[0]['fields'][0][1],"鱼甲")

    def test_versions(self):
        old=review.revision(self.row,self.data)
        Image.new("RGBA",(64,64),(35,0,0,255)).save(self.icon)
        self.assertNotEqual(review.revision(self.row,self.data),old)

    def test_missing(self):
        self.icon.unlink()
        row=self.c.get('/api/review').json[0]
        self.assertEqual(self.c.post('/api/review/confirm',json={"versions":{"abc1":row['rev']}}).status_code,409)

    def test_two_tabs(self):
        items=[self.row.copy(),dict(self.row,科普='abcdefgh12345678',标签页='万象科普'),dict(self.row,科普='12345678xyz',标签页='万象科普')]
        merge_museum_pages(items)
        self.assertEqual(items[0]["科普"],"abcdefgh12345678xyz")
        self.assertEqual(len(items[0]["证据页"]),3)
        self.assertTrue(items[0]['简介'])

    def test_identity(self):
        rows=[self.row.copy(),dict(self.row,类别="昆虫"),dict(self.row,名称=""),dict(self.row,名称="")]
        self.assertEqual(merge_museum_pages(rows),4)

    def test_folder(self):
        folder=self.root/"游戏"
        folder.mkdir()
        existing=folder/"原有.png"
        existing.write_bytes(self.icon.read_bytes())
        inbox=self.root/"inbox"
        inbox.mkdir()
        monitor=Inbox()
        monitor.scan(inbox,folder)
        self.assertEqual(len(monitor.snapshot()[0]),0)
        f=folder/"新图.png"
        f.write_bytes(b'bad')
        monitor.scan(inbox,folder)
        monitor.scan(inbox,folder)
        f.write_bytes(self.icon.read_bytes())
        monitor.scan(inbox,folder)
        monitor.scan(inbox,folder)
        self.assertEqual(len(monitor.snapshot()[0]),1)
        self.assertFalse(monitor.accept(self.icon))
        self.assertEqual(monitor.snapshot()[1],1)
        Image.new('RGB',(64,64),'blue').save(folder/'新页.png')
        self.assertTrue(monitor.accept(folder/'新页.png'))
        self.assertEqual(monitor.snapshot()[1],2)

    def test_resume(self):
        task=Journal(self.data,["512"])
        src=self.root/'原图.png'
        src.write_bytes(self.icon.read_bytes())
        task.put(task.key(src),self.row,"detail")
        self.assertEqual(task.get(src)['row'],self.row)
        self.assertIsNone(Journal(self.data,["1024"]).get(src))
        src.write_bytes(b"changed")
        self.assertIsNone(task.get(src))
        src.write_bytes(self.icon.read_bytes())
        self.icon.write_bytes(b"truncated")
        self.assertIsNone(task.get(src))

if __name__=="__main__":
    unittest.main()
