"""Guard the single-record copy workflow and the portable view preference."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui import app
import dataset
import proofdata


class StudioTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        data = self.data = root/"out"/"wiki_data"
        data.mkdir(parents=True)
        for target, settings in [
            (app, dict(ROOT=root,CONFIG=root/"out/gui_config.json",NCFG=root/"out/notify_config.json",
                       IMAGES=[], BY_ID={},_proof_cache={"rows":None})),
            (dataset, dict(DATA=data,HIST=data/"history")),
            (proofdata,dict(DATA=data,CORR=data/"corrections.json"))
        ]:
            ctx=patch.multiple(target,**settings)
            ctx.start()
            self.addCleanup(ctx.stop)
        rows=[]
        for rid in ["fish", "shrimp"]:
            name=rid+".png"
            Image.new("RGBA",(64,64),"turquoise").save(data/name)
            rows.append({"id":rid,"名称":rid,"类别":"鱼","版式":"万象馆图鉴","编号":"004","图标":name,
                         "cls_conf":1,"颜色":"青色","学名":"Example name"})
        dataset.save(rows,[],backup_first=False)
        self.client=app.app.test_client()

    def get(self):
        return self.client.get('/api/review').get_json()

    def item(self,row,**fields):
        return self.client.post('/api/review/item',json=dict(id=row['id'],rev=row['rev'],fields=fields))

    def confirm(self,row):
        return self.client.post('/api/review/confirm',json={'versions':{row['id']:row['rev']}})

    def test_reset_toast_position_keeps_hotkey(self):
        endpoint = "/api/settings"
        self.client.post(endpoint, json={"x": 42, "y": 88, "hotkey": "ctrl+alt+z"})
        reply = self.client.post(endpoint, json={"x": None, "y": None})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(self.client.get(endpoint).json, {"x": None, "y": None, "hotkey": "ctrl+alt+z"})

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop notifications")
    def test_toast_uses_bundled_runtime_and_shared_paths(self):
        import os
        import hotkey
        import notify

        root = Path(__file__).resolve().parents[1]
        self.assertEqual(hotkey.CFG, root / "out" / "notify_config.json")
        self.assertEqual(hotkey.CFG, notify.CFG)
        self.assertEqual(hotkey.INBOX, proofdata.SRC_ROOT / "inbox")
        with patch("hotkey.socket.create_connection", side_effect=OSError), patch("hotkey.subprocess.Popen") as start:
            hotkey.ensure_notify()
        start.assert_called_once()
        command = start.call_args.args[0]
        self.assertEqual(command[0], sys.executable)
        self.assertIn(str(Path(notify.__file__).resolve()), command)
        self.assertEqual(command[-1], str(os.getpid()))
        self.assertEqual(start.call_args.kwargs["cwd"], str(root))

    def test_view_persists_without_clobbering_inputs(self):
        c=self.client
        app.save_cfg({'input_files':['甲.png'],'parallel3':False})
        self.assertEqual(c.get('/api/review-view').json['view'],'desk')
        self.assertEqual(c.post('/api/review-view',json={'view':'grid'}).json['view'],'grid')
        self.assertEqual(c.post('/api/review-view',json={'view':'fake'}).status_code,400)
        self.assertEqual(app.load_cfg(),{'input_files':['甲.png'],'parallel3':False,'review_view':'grid'})
        self.assertFalse(app.NCFG.exists())

    def test_confirm_only_current_and_recheck_changes(self):
        a,b=self.get()
        new=self.item(a,名称='草鱼',颜色='绿色',类别='鱼').json
        self.assertNotEqual(a['rev'],new['rev'])
        self.assertEqual(self.confirm(a).status_code,409)
        self.assertEqual(self.confirm(new).json,dict(accepted=1))
        self.assertEqual([r['status'] for r in self.get()],['已确认','待校对'])
        self.assertEqual(self.item(new).json['status'],'已确认')
        self.assertEqual(self.confirm(b).status_code,200)
        self.assertEqual(self.item(new,颜色='红色').json['status'],'需重核')
        self.assertEqual(self.item(new).status_code,409)
        self.assertEqual(self.get()[1]['status'],'已确认')

    def test_rejected_changes_do_not_partially_apply(self):
        a=self.get()[0]
        self.assertEqual(self.item(a,名称='不会写入',类别='其他').status_code,400)
        self.assertEqual(self.item(a,图标='fake.png').status_code,400)
        self.assertEqual(self.get()[0],a)
        Image.new('RGBA',(64,64),'red').save(self.data/'fish.png')
        self.assertEqual(self.item(a,名称='旧内容').status_code,409)
        self.assertEqual(self.confirm(a).status_code,409)

    def test_revoke_checks_revision(self):
        a=self.get()[0]
        self.confirm(a)
        path='/api/review/unconfirm'
        self.assertEqual(self.client.post(path,json={'id':'fish','rev':'stale'}).status_code,409)
        self.assertEqual(self.get()[0]['status'],'已确认')
        self.assertEqual(self.client.post(path,json={'id':'fish','rev':a['rev']}).status_code,200)
        self.assertEqual(self.get()[0]['status'],'待校对')

    def test_same_input_twice_in_one_drop(self):
        f=str(self.data/'fish.png')
        res=self.client.post('/api/inputs',json={'paths':[f,f]}).json
        self.assertEqual((res['added'],res['duplicates'],res['total']),(1,1,1))
