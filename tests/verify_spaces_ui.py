"""Two games with identical IDs, shared images and separate images. Loopback only."""
import argparse
import base64
import io
import json
import logging
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile


def serve(root, port):
    from PIL import Image, ImageDraw
    from werkzeug.serving import make_server

    assert root.name=="test-install" and root.parent.name.startswith("Cutout-spaces ")
    sys.path[:0]=[str(root),str(root/"src")]
    import game_spaces as gs
    boot=gs.boot()
    gs.initialize()
    from gui import app, field_api, library_api, project_api
    import calibration
    import dataset
    import proofdata
    import project_store
    import pipeline
    import hotkey
    assert app.ROOT==gs.HOME==dataset.DATA.parents[1]==proofdata.DATA.parents[1]
    assert pipeline.OUT==dataset.DATA==proofdata.DATA
    assert hotkey.INBOX==app.INBOX==gs.HOME/"wiki截图/inbox"
    assert hotkey.CFG==app.NCFG and gs.HOME.is_relative_to(root)
    assert app.CODE==root and app.SPACE.registry.root==root
    app.SPACE.record=boot
    stopped=threading.Event()
    app.SPACE.restart=stopped.set
    first=not (dataset.DATA/"_raw.json").exists()
    name=gs.NAME
    answer={"默认空间":"初始","演示甲":"甲","演示乙":"乙"}[name]
    color={"甲":"blue","乙":"green","初始":"red"}[answer]
    dims={"甲":401,"乙":402,"初始":403}[answer]
    def icon(fill):
        im=Image.new("RGBA",(104,104))
        ImageDraw.Draw(im).ellipse((12,18,90,80),fill=fill)
        buf=io.BytesIO()
        im.save(buf,"PNG")
        return buf.getvalue()
    store=project_api.store()
    lib=library_api.db()
    state=gs.HOME/"out/fixture.json"
    picture=gs.HOME/"wiki截图/同名.png"
    if first:
        assert not store.list() and not lib.references()
        assert not field_api.state() and not app.load_cfg().get("input_files")
        assert not calibration.preview(gs.HOME,"v2")["previous"]
        dataset.DATA.mkdir(parents=True,exist_ok=True)
        picture.parent.mkdir(parents=True,exist_ok=True)
        picture.write_bytes(icon(color))
        app.import_inputs([picture],replace=True)
        rows=[]
        for i,fill in enumerate((color,"orange")):
            blob=icon(fill)
            fname=f"图标-{i}.png"
            (dataset.DATA/fname).write_bytes(blob)
            rows.append(dict(id=f"same-{i}",名称="白鱼",编号="001",类别="鱼",版式="万象馆图鉴",
                             图标=fname,地区=answer,学名="Fish",简介="说明",cls_conf=1))
            lib.apply("new",dict(name="白鱼",number="001",category="鱼",png=blob),
                      lib.snapshot()["revision"])
        dataset.save(rows,[],backup_first=False,import_id="b"*32)
        proofdata.save_corr({"same-0":{"简介":"手改"+answer}})
        field_api.store({"terms":[dict(scope=field_api.scope(rows[0],"地区"),value=answer)]})
        boxes=calibration.preview(gs.HOME,"v2")
        calibration.save(gs.HOME,dict(tpl="v2",revision=boxes["revision"],
                         boxes=dict(icon_box=[dims,270,600,510],desc_box=[630,290,1240,720])))
        pid=store.create("同名项目")
        saved,assets=project_api.capture()
        store.archive(pid,store.view(pid)["rev"],"同批","1",saved,assets,project_store.digest(saved))
        backup=store.backup(pid)
        lib.backup(root.parent/(answer+".zip"))
        state.write_text(json.dumps([pid,backup]),"utf8")
    pid,backup=json.loads(state.read_text("utf8"))
    refs=lib.references()
    assert len(refs)==2 and {lib.png(r["sample_id"]) for r in refs}=={icon(color),icon("orange")}
    assert len(store.list())==1
    assert field_api.state()["terms"][0]["value"]==answer
    assert proofdata.load_corr()["same-0"]["简介"]=="手改"+answer
    assert app.load_cfg()["input_files"]==[str(picture)]
    assert calibration.preview(gs.HOME,"v2")["boxes"]["icon_box"][0]==dims
    if not first:
        assert app.TEMPLATES["B"]["icon_box"][0]==dims
        copy=store.restore(pid,backup)
        restored=store.view(copy)["body"]["records"].values()
        assert len(restored)==2 and all(r["fields"]["地区"]==answer for r in restored)
        assert {store.png(copy,r["icon"]) for r in restored}=={icon(color),icon("orange")}
        lib.restore(root.parent/(answer+".zip"),lib.snapshot()["revision"])
        assert len(lib.references())==2
    if answer=="乙":
        try:
            lib.preview_restore(root.parent/"甲.zip")
        except ValueError:
            pass
        else:
            raise AssertionError("foreign restore accepted")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server=make_server("127.0.0.1",port,app.app,threaded=True)
    server.timeout=.15
    print(server.server_port,flush=True)
    while not stopped.is_set():
        server.handle_request()
    time.sleep(.4)
    server.server_close()


def exercise(app, root, browser, screenshots):
    root.mkdir()
    for tree in ("gui","src","templates"):
        for sub in [Path(tree)]+([Path("gui/static")] if tree=="gui" else []):
            (root/sub).mkdir(parents=True,exist_ok=True)
            for p in (app/sub).iterdir():
                if p.is_file() and p.suffix in {".py",".html",".js",".css",".ico",".json"}:
                    shutil.copyfile(p,root/sub/p.name)
    shutil.copyfile(app/"pipeline.py",root/"pipeline.py")
    worker=app/"runtime/venv/Scripts/python.exe"
    port=0
    errors=[]
    packets={}
    stale=None
    previous_page=None
    proc=None
    try:
        for i,(name,target) in enumerate([("默认空间","演示甲"),("演示甲","演示乙"),("演示乙","演示甲"),
                                           ("演示甲","演示乙"),("演示乙","默认空间"),("默认空间",None)]):
            proc=subprocess.Popen([str(worker),"-I","-B","-X","utf8",str(Path(__file__).resolve()),
                                   "--serve",str(root),"--port",str(port)],stdout=subprocess.PIPE)
            service=proc.stdout.readline()
            assert service, (i,proc.poll())
            port=int(service)
            url=f"http://127.0.0.1:{port}"
            page=browser.new_page(viewport={"width":1000 if i%2 else 1350,"height":745})
            page.set_default_timeout(8000)
            page.on("pageerror",lambda e:errors.append(str(e)))
            page.on("request",lambda r:errors.append("external") if r.url.startswith("http") and not r.url.startswith(url+"/") else None)
            page.on("dialog",lambda d:d.accept())
            headers={"X-Cutout-Window":page.goto(url+"/").headers["x-cutout-window"]}
            from playwright.sync_api import expect
            expect(page.locator("#gameSpaces")).to_contain_text(name)
            assert page.locator(".appbar").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            if stale:
                res=page.request.post(url+"/api/inputs",headers=stale,data=dict(paths=[],replace=True))
                assert res.status==409 and res.json()["stale_window"]
                assert previous_page.request.get(url+"/api/proof/icon/same-0",headers={"Sec-Fetch-Dest":"image"}).status==409
                assert page.request.get(url+"/api/proof/icon/same-0",headers={"Sec-Fetch-Dest":"image"}).ok
                assert previous_page.evaluate("""async()=> (await fetch('/api/review')).status""")==409
                expect(previous_page.locator("#spaceStop")).to_be_visible()
                previous_page.close()
            assert len(page.request.get(url+"/api/images",headers=headers).json())==1
            rows=page.request.get(url+"/api/review",headers=headers).json()
            assert [r["id"] for r in rows]==["same-0","same-1"]
            if i==1:
                reply=page.request.post(url+"/api/review/confirm",headers=headers,
                      data=dict(batch=rows[0]["batch"],versions={"same-0":rows[0]["rev"]}))
                assert reply.ok,reply.text()[:100]
            elif i>1:
                assert (rows[0]["status"]=="已确认")==(name=="演示甲")
            package=page.request.post(url+"/api/bundle/export",headers=headers,data={})
            assert package.ok
            with zipfile.ZipFile(io.BytesIO(package.body())) as archive:
                body=json.loads(archive.read("_raw.json"))
                assert name not in str(body["meta"])
                assert ("space" in body["meta"])==(name!="默认空间")
                assert all(r["地区"]==("初始" if name=="默认空间" else name[-1]) for r in body["details"])
            packets[name]=base64.b64encode(package.body()).decode()
            if i==2:
                blocked=page.request.post(url+"/api/bundle/import",headers=headers,
                    data=dict(data=packets["演示甲"],claim=True))
                assert blocked.status==400 and "其他游戏空间" in blocked.json()["error"]
                unmarked=page.request.post(url+"/api/bundle/import",headers=headers,
                    data=dict(data=packets["默认空间"]))
                assert unmarked.status==409 and unmarked.json()["unmarked"]
                assert page.request.get(url+"/api/review",headers=headers).json()==rows
            page.goto(url+"/proof")
            expect(page.locator(".spaceBadge")).to_have_text(name)
            expect(page.locator("#entryName")).to_have_text("白鱼")
            assert page.locator(".appbar").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            page.goto(url+"/")
            page.locator("#gameSpaces").click()
            panel=page.locator(".spaceModal[open]")
            expect(panel.locator('[data-current="true"]')).to_contain_text(name)
            if screenshots and i==3:
                screenshots.mkdir(parents=True,exist_ok=True)
                page.screenshot(path=screenshots/"manager.png")
            print("verified",i,name,flush=True)
            if not target:break
            previous_page=browser.new_page()
            previous_page.goto(url+"/proof")
            expect(previous_page.locator(".spaceBadge")).to_have_text(name)
            if i==0:
                panel.locator("input").fill("默认空间")
                panel.get_by_text("新建并切换").click()
                expect(panel.locator(".spaceMessage")).to_contain_text("同名")
            if i<2:
                panel.locator("input").fill(target)
                panel.get_by_text("新建并切换").click()
            else:
                panel.get_by_role("button",name="切换到"+target).click()
            expect(page.locator("#spaceStop")).to_be_visible()
            page.close()
            assert proc.wait(timeout=10)==0
            proc.stdout.close()
            stale=headers
        assert not errors,errors
        print("PASS 6 boots, 5 stale windows, isolated libraries, projects, approvals, terms, calibration, inputs and restore")
        print("PASS legacy challenge and foreign bundle rejection, 2 viewport widths, no outside requests")
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--screenshots",type=Path)
    parser.add_argument("--serve",type=Path)
    parser.add_argument("--port",type=int,default=0)
    args=parser.parse_args()
    if args.serve:
        serve(args.serve,args.port)
        return
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory(prefix="Cutout-spaces ") as temp,sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",headless=True)
        try:
            exercise(args.app.resolve(),Path(temp)/"test-install",browser,args.screenshots)
        finally:
            browser.close()


if __name__=="__main__":
    main()
