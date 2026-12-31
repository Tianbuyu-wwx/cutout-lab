"""Batch recovery, guarded activation and undo on private, generated fixtures."""
import json
from pathlib import Path
import sys
import tempfile
import time
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parents[1]/'src')]
from gui import app,change_history
import dataset
import game_spaces
import proofdata
import task_queue


class Child:
    def __init__(self,ready,block=False):
        self.code=None
        self.ready=ready
        self.finished=Event()
        if not block:
            self.finished.set()

    def kill(self):
        self.code=-1
        self.finished.set()

    def wait(self):
        self.ready.set()
        if not self.finished.wait(8):
            return 1
        self.code=self.code or 0
        return self.code

    def poll(self):
        return self.code


class Workspace(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=root=Path(tmp.name).resolve()
        self.pic=root/"视图.png"
        Image.new("RGB",(55,55),"blue").save(self.pic)
        self.entry=dict(file=str(self.pic),v=task_queue.stamp(self.pic))
        self.ready=Event()
        self.jobs=[]
        self.block=False
        self.queue=task_queue.TaskQueue(root/"out/batch_queue",self.worker)
        data=root/"out/wiki_data"
        for mod,args in [(dataset,dict(DATA=data,HIST=data/"history")),
                         (app,dict(TASKS=self.queue,ROOT=root,CONFIG=root/"config.json",
                                   BY_ID={"x":self.entry},_proof_cache={"rows":None})),
                         (proofdata,dict(DATA=data,CORR=data/"corrections.json"))]:
            ctx=patch.multiple(mod,**args)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.api=app.app.test_client()
        dataset.save([dict(id="old",名称="原条目")],[],import_id="a"*32)

    def worker(self,folder,stream,settings):
        self.jobs.append(settings["size"])
        Image.new("RGBA",(50,50),"red").save(folder/"A.png")
        meta=dict(import_id=folder.name)
        game_spaces.stamp(meta)
        task_queue.write(folder/"_raw.json",dict(meta=meta,details=[
            dict(id="other",图标="A.png",证据页=[dict(图标="A.png")],源文件路径=str(self.pic))],captures=[]))
        stream.write("[1/2] 300ms | image | test\n")
        stream.flush()
        return Child(self.ready,self.block)

    def post(self,op,code=200,**data):
        data.setdefault("version",self.queue.snapshot()["version"])
        r=self.api.post("/api/tasks",json=dict(op=op,**data))
        self.assertEqual(r.status_code,code,r.get_json())
        return r.get_json()

    def wait(self):
        until=time.monotonic()+12
        while self.queue.busy and time.monotonic()<until:
            time.sleep(.01)
        self.assertFalse(self.queue.busy)
        return self.queue.snapshot()["items"]

    def test_serial_activation_explicit_retains_source_and_old_result(self):
        old=self.post("add",ids=["x"],size=256)
        self.post("add",ids=["x"],size=512)
        self.post("start",409,version=old["version"])
        self.post("start")
        a,b=self.wait()
        self.assertEqual(self.jobs,[256,512])
        self.assertEqual((a["state"],b["state"]),("done","done"))
        self.assertEqual(dataset.load()["details"][0]["id"],"old")
        self.post("open",409,key=a["key"],revision="stale")
        self.post("open",key=a["key"],revision=app.batch_revision())
        item=dataset.load()["details"][0]
        self.assertEqual(item["图标"],item["证据页"][0]["图标"])
        self.assertEqual(item["源文件路径"],str(self.pic))
        self.assertEqual(len(dataset.history()),1)
        self.post("remove",key=a["key"])
        self.assertTrue((dataset.DATA/item["图标"]).is_file())
        self.assertTrue(self.pic.is_file())

    def test_reopen_previous_review_across_multiple_batches(self):
        self.post("add",ids=["x"],size=256)
        self.post("add",ids=["x"],size=512)
        self.post("start")
        a,b=self.wait()
        self.post("open",key=a["key"],revision=app.batch_revision())
        proofdata.save_corr({"other":{"名称":"校对甲"}})
        first=dataset.load()
        self.post("open",key=b["key"],revision=app.batch_revision())
        self.assertFalse(proofdata.load_corr())
        proofdata.save_corr({"other":{"名称":"校对乙"}})
        self.post("open",key=a["key"],revision=app.batch_revision())
        self.assertEqual(dataset.load(),first)
        self.assertEqual(proofdata.load_corr()["other"]["名称"],"校对甲")
        self.post("open",key=b["key"],revision=app.batch_revision())
        self.assertEqual(proofdata.load_corr()["other"]["名称"],"校对乙")
        (dataset.DATA/first["details"][0]["图标"]).write_bytes(b"changed")
        self.post("open",400,key=a["key"],revision=app.batch_revision())
        self.assertEqual(proofdata.load_corr()["other"]["名称"],"校对乙")

    def test_pause_restart_progress_no_auto_run(self):
        self.block=True
        self.post("add",ids=["x"],size=512)
        self.post("start")
        self.assertTrue(self.ready.wait(4))
        self.assertEqual(self.queue.snapshot()["items"][0]["progress"],1)
        self.post("start",409)
        queue=task_queue.TaskQueue(self.queue.root,self.worker)
        self.assertEqual(queue.snapshot()["items"][0]["state"],"paused")
        self.post("pause")
        self.assertEqual(self.wait()[0]["state"],"paused")
        self.block=False
        self.post("start")
        self.assertEqual(self.wait()[0]["state"],"done")

    def test_duplicate_changed_missing_and_invalid_options(self):
        self.post("add",400,ids=["x"],model="--output")
        self.post("add",409,ids=["missing"])
        self.post("add",ids=["x"],size=512)
        self.post("add",400,ids=["x"],size=512)
        self.pic.write_bytes(b"changed")
        self.post("start")
        item=self.wait()[0]
        self.assertEqual(item["state"],"failed")
        self.assertFalse(self.jobs)
        self.post("retry",400,key=item["key"])
        self.post("remove",409,key="..")

    def test_changed_result_and_activation_write_failure_preserve_live(self):
        self.post("add",ids=["x"],size=256)
        self.post("start")
        item=self.wait()[0]
        options=dict(key=item["key"],revision=app.batch_revision())
        with patch.object(dataset,"save",side_effect=OSError):
            self.post("open",400,**options)
        self.assertFalse(list(dataset.DATA.glob("queue-*.png")))
        (self.queue.directory(item["key"])/"A.png").write_bytes(b"corrupted")
        self.post("open",400,**options)
        self.assertEqual(dataset.load()["details"][0]["id"],"old")

    def test_lifo_history_reload_conflict_and_clear(self):
        url="/api/history"
        def get():
            return self.api.get(url).get_json()["items"]
        def undo(token):
            return self.api.post(url,json=dict(op="undo",token=token)).status_code
        for name in ["第一","第二"]:
            r=self.api.post("/api/proof/save",json=dict(id="old",field="名称",value=name))
            self.assertEqual(r.status_code,200)
        top,old=get()
        self.assertTrue(top["undo"])
        self.assertEqual(undo(old["token"]),409)
        self.assertEqual(undo(top["token"]),200)
        self.assertEqual(proofdata.load_corr()["old"]["名称"],"第一")
        self.assertEqual(undo(top["token"]),409)
        proofdata.save_corr({"old":{"名称":"第二个窗口"}})
        self.assertEqual(undo(old["token"]),409)
        self.assertEqual(self.api.post(url,json=dict(op="clear",token=old["token"])).status_code,200)
        self.assertEqual(get(),[])
        self.assertEqual(proofdata.load_corr()["old"]["名称"],"第二个窗口")

    def test_failed_worker_leaves_next_batch_ready_and_can_retry(self):
        self.post("add",ids=["x"],size=256)
        self.post("add",ids=["x"],size=512)
        with patch.object(self.queue,"execute",side_effect=OSError("failed")):
            self.post("start")
            a,b=self.wait()
        self.assertEqual([a["state"],b["state"]],["failed","ready"])
        self.post("retry",key=a["key"])
        self.post("start")
        self.assertEqual([r["state"] for r in self.wait()],["done","done"])
        self.assertEqual(dataset.load()["details"][0]["id"],"old")

    def test_committed_open_can_recover_from_queue_metadata_failure(self):
        self.post("add",ids=["x"],size=256)
        self.post("start")
        item=self.wait()[0]
        with patch.object(self.queue,"save",side_effect=OSError):
            res=self.post("open",key=item["key"],revision=app.batch_revision())
        self.assertTrue(res["warning"])
        before=dataset.load()
        self.post("open",key=item["key"],revision=app.batch_revision())
        self.assertEqual(dataset.load(),before)
        self.assertEqual(len(dataset.history()),1)

    def test_draft_and_cross_batch_guard(self):
        change_history.save({"old":{"名称":"草稿前"}},"修改字段")
        event=change_history.load()[-1]
        task_queue.write(dataset.DATA/"_review-private.json",dict(batches={"a"*32:{"old":{"draft":{"名称":"另一份"}}}}))
        self.assertFalse(change_history.allowed(event,proofdata.load_corr()))
        dataset.save([dict(id="old",名称="新批次")],[],import_id="b"*32)
        self.assertFalse(change_history.allowed(event,proofdata.load_corr()))

    def history_tools(self):
        result=self.api.get("/api/history/tools")
        self.assertEqual(result.status_code,200)
        return result.get_json()

    def edit_icon(self):
        Image.new("RGBA",(64,64),"orange").save(dataset.DATA/"icon.png")
        dataset.save([dict(id="old",名称="原条目",图标="icon.png")],[],import_id="a"*32)
        change_history.save({"old":{"名称":"先改文字"}},"修改字段")
        latest=self.api.get("/api/review").get_json()[0]
        where={k:latest[k] for k in ("id","batch","rev")}
        stroke=dict(mode="erase",radius=4,path=[[25,25],[30,25]])
        res=self.api.post("/api/mask",json=dict(op="apply",strokes=[stroke],**where))
        self.assertEqual(res.status_code,200,res.data[:180])
        item,=self.history_tools()["items"]
        self.assertEqual(item["kind"],"mask")
        self.assertEqual(item["label"],"先改文字")
        return {k:item[k] for k in ("id","batch","rev","guard","token")}

    def test_mask_history_preview_undo_unlocks_prior_fields(self):
        data=self.edit_icon()
        before=dataset.load()
        edits=proofdata.load_corr()
        url="/api/history"
        action,=self.api.get(url).get_json()["items"]
        self.assertFalse(action["undo"])
        def post(op,**extra):
            return self.api.post("/api/mask",json=dict(op=op,**data,**extra))
        result=post("history-preview").get_json()
        self.assertNotEqual(result["current"],result["previous"])
        self.assertEqual(post("history-undo",receipt="stale").status_code,409)
        self.assertEqual(dataset.load(),before)
        self.assertEqual(proofdata.load_corr(),edits)
        self.assertEqual(post("history-undo",receipt=result["receipt"]).status_code,200)
        self.assertEqual(dataset.load()["details"][0]["图标"],"icon.png")
        self.assertEqual(self.history_tools()["items"],[])
        self.assertEqual(post("history-undo",receipt=result["receipt"]).status_code,409)
        self.assertTrue(self.api.get(url).get_json()["items"][0]["undo"])
        self.assertEqual(self.api.post(url,json=dict(op="undo",token=action["token"])).status_code,200)
        self.assertEqual(proofdata.load_corr(),{})

    def test_tool_history_blocks_drafts_changed_files_and_interleaved_writes(self):
        data=self.edit_icon()
        preview=self.api.post("/api/mask",json=dict(op="history-preview",**data)).get_json()
        cmd=dict(op="history-undo",receipt=preview["receipt"],**data)
        path=dataset.DATA/"_review-private.json"
        before=dataset.load()
        task_queue.write(path,dict(batches={"a"*32:{"old":{"draft":{"名称":"在编辑"}}}}))
        self.assertTrue(self.history_tools()["items"][0]["draft"])
        self.assertEqual(self.api.post("/api/mask",json=cmd).status_code,409)
        task_queue.write(path,{})
        edits=proofdata.load_corr()
        proofdata.save_corr({**edits,"other":{"名称":"另一个窗口"}})
        self.assertEqual(self.api.post("/api/mask",json=cmd).status_code,409)
        proofdata.save_corr(edits)
        Image.new("RGBA",(64,64),"purple").save(dataset.DATA/"icon.png")
        self.assertEqual(self.api.post("/api/mask",json=cmd).status_code,409)
        self.assertEqual(before,dataset.load())

    def test_history_only_ignores_write_time_and_backup_in_same_named_batch(self):
        change_history.save({"old":{"名称":"修改过"}},"修改字段")
        event=change_history.load()[-1]
        def allowed(meta):
            raw=dataset.load()
            raw["meta"].update(meta)
            task_queue.write(dataset.DATA/"_raw.json",raw)
            return change_history.allowed(event,proofdata.load_corr())
        self.assertTrue(allowed(dict(built_at="later",backup_of_previous="backup")))
        self.assertFalse(allowed(dict(import_id="b"*32)))
        self.assertFalse(allowed(dict(import_id="a"*32,source="another source")))
        self.assertFalse(change_history.allowed({k:v for k,v in event.items() if k!="content"},proofdata.load_corr()))

    def test_workflow_preference_head_readonly_stale_and_damaged_source_isolation(self):
        import studio,local_preferences
        self.assertEqual(self.history_tools(),dict(items=[],unavailable=[]))
        self.assertFalse((self.root/"out/studio.json").exists())
        self.assertFalse((self.root/"out/_preferences").exists())
        profile=dict(name="测试",preset="images",settings=dict(model="single_ben2",size=512),layout=None)
        def set_default(size,rev):
            return local_preferences.preferences(self.root,"batch","save",revision=rev,
                      settings=dict(model="single_ben2",size=size))
        first=set_default(256,"new")
        second=set_default(512,first["revision"])
        data=studio.profiles(self.root,dict(op="save",profile=profile,revision="new"))
        rows={r["kind"]:r for r in self.history_tools()["items"]}
        self.assertEqual(rows["preference"]["previous"],first["history"][-1])
        self.assertEqual(rows["workflow"]["changes"],[dict(name="测试",action="移除")])
        self.assertNotIn("layout",repr(rows))
        latest=studio.profiles(self.root,dict(op="remove",name="测试",revision=data["revision"]))
        self.assertEqual(self.api.post("/api/studio/profile",json=dict(op="undo",revision=rows["workflow"]["revision"])).status_code,409)
        set_default(1024,second["revision"])
        self.assertEqual(self.api.post("/api/local-preferences",json=dict(scope="batch",op="rollback",
                          revision=rows["preference"]["revision"])).status_code,409)
        (self.root/"out/_preferences/batch.json").write_text("{","utf8")
        broken=self.history_tools()
        self.assertEqual(len(broken["unavailable"]),1)
        self.assertEqual(broken["items"][0]["revision"],latest["revision"])
        self.assertEqual(broken["items"][0]["changes"],[dict(name="测试",action="恢复")])

    def test_project_preview_reuses_native_guards_and_does_not_edit_working_batch(self):
        from gui import project_api
        store=project_api.store()
        pid=store.create("测试项目")
        self.assertFalse(self.history_tools()["items"])
        icon=dataset.DATA/"icon.png"
        Image.new("RGBA",(128,128),"orange").save(icon)
        dataset.save([dict(id="old",图标=icon.name,类别="鱼",名称="示例",版式="万象馆图鉴",编号="018",
                           简介="资料",科普="介绍",源文件="示例.png",cls_conf=1)],[],import_id="a"*32)
        raw=dataset.load()
        def execute(action,**fields):
            r=self.api.post("/api/projects",json=dict(project=pid,action=action,**fields))
            self.assertEqual(r.status_code,200,r.data[:180])
            return r.get_json()
        info=execute("inspect")
        execute("archive",fingerprint=info["fingerprint"],name="批次",version="1",rev=store.view(pid)["rev"])
        self.assertFalse(self.history_tools()["items"])
        event=store.view(pid)
        record,=event["body"]["records"]
        rev=execute("verify",record=record,rev=event["rev"],preview=False)["rev"]
        item,=self.history_tools()["items"]
        self.assertEqual((item["kind"],item["rev"]),("project",rev))
        self.assertEqual(execute("undo",rev=rev,preview=True)["affected"],[record])
        self.assertEqual(store.view(pid)["rev"],rev)
        execute("undo",rev=rev,preview=False)
        self.assertEqual(self.history_tools()["items"],[])
        self.assertEqual(dataset.load(),raw)
