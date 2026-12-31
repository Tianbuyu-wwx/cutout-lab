"""Isolated desktop pass from a reviewed crop through queue, approval, undo and delivery."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile
from hashlib import sha256
from playwright.sync_api import sync_playwright, expect


def exercise(browser,url,root,screens):
    from PIL import Image,ImageDraw
    page=browser.new_page(viewport=dict(width=1200,height=785))
    page.set_default_timeout(12000)
    q=page.locator
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.on("request",lambda r:errors.append("external") if r.url.startswith("http") and
            not r.url.startswith(url+"/") else None)

    def capture(name):
        assert not errors,errors
        if screens:
            screens.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=screens/(name+".png"))

    def state():
        return page.request.get(url+"/api/tasks").json()

    def yes():
        page.once("dialog",lambda d:d.accept())

    page.goto(url)
    page.keyboard.press("Control+k")
    expect(q("#hubNext")).to_be_visible()
    capture("home")
    page.set_viewport_size(dict(width=880,height=650))
    q("#hub-capture").click()
    q("#hub .hubSteps button").nth(2).click()
    q('[data-preset="new"]').click()
    files=[]
    for i in range(2):
        im=Image.new("RGB",(640,360),"#fafafa")
        draw=ImageDraw.Draw(im)
        draw.ellipse((100,80,215,207),fill=["#306788","#a33f23"][i])
        draw.ellipse((130,110,171,161),fill="#cebb95")
        files.append(root/f"素材{i}.png")
        im.save(files[-1])
    q("#recipePhotos").set_input_files(files)
    stage=q("#recipeCanvas")
    expect(stage).to_be_visible()
    q("#recipeField").select_option("icon")
    stage.scroll_into_view_if_needed()
    r=stage.bounding_box()
    def move(x,y):
        page.mouse.move(r["x"]+r["width"]*x/640,r["y"]+r["height"]*y/360,steps=4)
    move(65,47)
    page.mouse.down()
    move(252,240)
    page.mouse.up()
    q("#recipePreview").click()
    checks=q("#recipeReview input[type=checkbox]")
    expect(checks).to_have_count(2)
    for i in range(2):
        q("#recipeReview input:not([type])").nth(i).fill(["蓝色样本","红色样本"][i])
        checks.nth(i).check()
    q("#recipeAdd").click()
    expect(q("#recipeStatus")).to_contain_text("已加入 2 张")
    yes()
    q("#recipeClose").click()
    q("#mode").select_option("single_u2")
    q("#size").select_option("256")
    q("#addTask").click()
    expect(q("#hub .hubEntry")).to_have_count(1)
    assert state()["items"][0]["state"]=="ready"
    page.reload()
    page.keyboard.press("Alt+3")
    expect(q("#hub .hubEntry")).to_have_count(1)
    capture("tasks")
    yes()
    q("#runQueue").click()
    expect(q("#pauseQueue")).to_be_visible()
    q("#pauseQueue").click()
    expect(q("#runQueue")).to_contain_text("继续队列",timeout=30000)
    assert not (root/"out/wiki_data/_raw.json").exists()
    yes()
    q("#runQueue").click()
    page.reload()
    page.keyboard.press("Alt+3")
    expect(q("#hub .hubEntry")).to_be_visible()
    try:
        expect(q("#hub .hubEntry")).to_contain_text("可载入",timeout=100000)
    except AssertionError:
        print(state(),flush=True)
        for p in root.glob("out/batch_queue/*/run.log"):
            print(p.read_text("utf8",errors="ignore")[-1200:],flush=True)
        raise
    assert not (root/"out/wiki_data/_raw.json").exists()
    yes()
    q('#hub button[id^="open-"]').click()
    page.wait_for_url(url+"/proof")
    expect(q("#edit-名称")).to_be_visible()
    rows=page.request.get(url+"/api/review").json()
    assert {x["fields"][0][1] for x in rows}=={"蓝色样本","红色样本"},rows
    assert all(x["status"]!="已确认" and "标题经过补字" not in x["flags"] for x in rows)
    print("PASS template to isolated queue, pause, restart, original text, no implicit activation",flush=True)
    page.set_viewport_size(dict(width=1200,height=760))
    capture("proof")
    q("#hubOpen").click()
    q("#hub-review").click()
    expect(q("#hubEvidence")).to_contain_text("2")
    q("#hubEvidence").click()
    expect(q("#guideStep")).to_contain_text("核对名称来源")
    q("#guideLater").click()
    expect(q("#guideStep")).to_contain_text("1 / 1")
    q("#guideExit").click()
    assert all(x["status"]!="已确认" for x in page.request.get(url+"/api/review").json())
    name=q("#edit-名称").input_value()
    q("#edit-名称").fill("草稿测试")
    expect(q("#draft")).to_contain_text("本地草稿")
    page.keyboard.press("Control+s")
    expect(q("#saveItem")).to_be_disabled()
    q("#hubOpen").click()
    q("#hub-history").click()
    expect(q("#hubUndo")).to_be_visible()
    yes()
    q("#hubUndo").click()
    expect(q("#hub .hubAlert")).to_contain_text("已撤销")
    expect(q("#edit-名称")).to_have_value(name)
    q("#hub-compare").click()
    expect(q("#hub img")).to_have_count(2)
    page.wait_for_function("()=>[...document.querySelectorAll('#hub img')].every(x=>x.naturalWidth>0)")
    q('#hub select[aria-label="同步缩放"]').select_option("2")
    capture("compare")
    q("#hubClose").click()
    q("#theme").click()
    q("#accept").click()
    expect(q("#reviewProgress")).to_contain_text("1")
    q("#hubOpen").click()
    q("#hub-delivery").click()
    expect(q("#hubDelivery")).to_be_enabled()
    expect(q("#hub .hubBody")).to_contain_text("还剩 1 条")
    page.set_viewport_size(dict(width=880,height=640))
    capture("delivery")
    q("#hubDelivery").click()
    expect(q("#deliveryKind")).to_have_value("icons")
    choice=q(".libDeliveryRow input")
    expect(choice).to_have_count(1)
    expect(choice).to_be_enabled()
    assert not choice.is_checked()
    choice.check()
    yes()
    q("#deliverySubmit").click()
    expect(q(".libSaved")).to_contain_text("已保存 1 项")
    file,=(root/"out").glob("纯图标*.zip")
    with zipfile.ZipFile(file) as bundle:
        records=json.loads(bundle.read("manifest.json"))
        assert not bundle.testzip() and len(records)==1
        assert records[0]["名称"]==name and len(bundle.namelist())==2
        assert not any(str(root) in str(r) for r in records)
    q("#deliveryClose").click()
    q("#hubOpen").click()
    q("#hub-delivery").click()
    expect(q("#hub .hubBody")).to_contain_text(sha256(file.read_bytes()).hexdigest())
    print("PASS confirmed-only PNG ZIP, manifest and recorded hash, unconfirmed excluded",flush=True)
    q("#hub-history").click()
    expect(q("#hubUndo")).to_be_visible()
    yes()
    q("#hubUndo").click()
    expect(q("#hub .hubAlert")).to_contain_text("已撤销")
    assert all(x["status"]!="已确认" for x in page.request.get(url+"/api/review").json())
    q("#hubClose").click()
    page.reload()
    expect(q("#edit-名称")).to_be_visible()
    assert not errors,errors
    print("PASS autosave, field and approval undo, comparison, keyboard, delivery summary and reload",flush=True)

    def post(api,**payload):
        r=page.request.post(url+"/api/"+api,data=payload)
        assert r.ok,(api,r.status,r.text()[:200])
        return r.json()

    def profiles(**kw):
        return post("studio/profile",**kw)

    def prefs(**kw):
        return post("local-preferences",scope="batch",**kw)

    first=prefs(op="save",settings=dict(model="single_ben2",size=256),revision=prefs(op="read")["revision"])
    prefs(op="save",settings=dict(model="single_ben2",size=512),revision=first["revision"])
    def add(name):
        return profiles(op="save",revision=profiles(op="list")["revision"],
            profile=dict(name=name,preset="images",settings=dict(model="single_ben2",size=512),layout=None))
    add("自用模板")
    pid=post("projects",action="create",name="工作台演练")["project"]
    def project(action,**kw):
        return post("projects",action=action,project=pid,**kw)
    project("archive",name="素材",version="1",fingerprint=project("inspect")["fingerprint"],
            rev=project("view")["rev"])
    before=project("view")
    rid=next(iter(before["body"]["records"]))
    project("verify",record=rid,rev=before["rev"],preview=False)
    expect(q("#edit-名称")).to_be_visible()
    q("#edit-名称").fill("恢复演练")
    expect(q("#draft")).to_contain_text("本地草稿")
    page.keyboard.press("Control+s")
    expect(q("#saveItem")).to_be_disabled()
    data=root/"out/wiki_data"
    raw=lambda:json.loads((data/"_raw.json").read_bytes())["details"]
    old=raw()
    rows=page.request.get(url+"/api/review").json()
    row=next(r for r in rows if r["fields"][0][1]=="恢复演练")
    rec=next(r for r in old if r.get("id")==row["id"])
    path=data/rec["图标"]
    pristine=path.read_bytes()
    with Image.open(path) as icon:
        x,y=icon.width//2,icon.height//2
    post("mask",op="apply",id=row["id"],batch=row["batch"],rev=row["rev"],
         strokes=[dict(mode="erase",radius=9,path=[[x,y],[x+9,y]])])
    edited=raw()
    assert edited!=old
    page.reload()
    expect(q("#edit-名称")).to_be_visible()
    page.keyboard.press("Alt+h")
    entries=q("#hub .hubEntry")
    expect(entries).to_have_count(5)
    assert set(entries.evaluate_all("es=>es.map(e=>e.dataset.source)"))=={"edit","project","preference","workflow","mask"}
    capture("undo-all")
    def preview(kind):
        q('#hub select[aria-label="筛选操作来源"]').select_option(kind)
        q('#hub [data-source="'+kind+'"] button').click()
        expect(q("#hubRestoreApply")).to_be_enabled()
        assert q("#hub .hubBody").evaluate("n=>n.scrollWidth<=n.clientWidth+1")
    def apply():
        q("#hubRestoreApply").click()
        expect(q("#hub .hubAlert")).to_contain_text("已回退")
        expect(q("#hubRestoreApply")).to_have_count(0)
    preview("mask")
    expect(q("#hub .hubHistoryPair img")).to_have_count(2)
    assert q("#hub .hubHistoryPair img").evaluate_all("xs=>xs.every(x=>x.naturalWidth)&&xs[0].src!==xs[1].src")
    capture("undo-mask")
    q("#hub .hubRestore").get_by_text("取消",exact=True).click()
    assert raw()==edited
    preview("mask")
    apply()
    assert raw()==old and path.read_bytes()==pristine
    expect(q("#hubUndo")).to_be_visible()
    page.set_viewport_size(dict(width=1240,height=780))
    preview("workflow")
    expect(q("#hub .hubRestore")).to_contain_text("移除「自用模板」")
    add("另一个窗口")
    q("#hubRestoreApply").click()
    expect(q("#hub .hubAlert")).to_contain_text("请刷新历史")
    assert profiles(op="list")["items"][0]["name"]=="另一个窗口"
    q("#hubHistoryRefresh").click()
    expect(q("#hubRestoreApply")).to_have_count(0)
    preview("workflow")
    expect(q("#hub .hubRestore")).to_contain_text("另一个窗口")
    apply()
    assert profiles(op="list")["items"][0]["name"]=="自用模板"
    preview("preference")
    expect(q("#hub .hubRestore")).to_contain_text("256 px")
    apply()
    assert prefs(op="read")["history"][-1]["size"]==256
    preview("project")
    expect(q("#hub .hubRestore")).to_contain_text("影响 1 条")
    apply()
    assert project("view")["body"]["records"]==before["body"]["records"] and raw()==old
    yes()
    q("#hub").get_by_text("清空校对历史",exact=True).click()
    expect(q('#hub [data-source="edit"]')).to_have_count(0)
    expect(q('#hub [data-source="workflow"]')).to_have_count(1)
    assert not errors,errors
    print("PASS cross-tool history, cancel, stale preview rejection, selective rollback and clear",flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--worker",type=Path)
    parser.add_argument("--screens",type=Path)
    args=parser.parse_args()
    app=args.app.resolve()
    py=(args.worker or app/"runtime/venv/Scripts/python.exe").resolve()
    with tempfile.TemporaryDirectory(prefix="Cutout-frames ") as temp:
        root=Path(temp).resolve()
        for sub in ("gui","src","templates"):
            shutil.copytree(app/sub,root/sub,ignore=shutil.ignore_patterns("__pycache__"))
        for f in ["pipeline.py","models/ben2.onnx","models/u2netp.onnx"]:
            (root/f).parent.mkdir(exist_ok=True)
            shutil.copyfile(app/f,root/f)
        # A freshly unzipped runtime uses a relative Python home until the
        # launcher sets it. Queued workers run with this fixture as their cwd.
        cfg=py.parent.parent/"pyvenv.cfg"
        if cfg.is_file() and "home = .\\" in cfg.read_text("utf-8-sig"):
            shutil.copytree(py.parents[2]/"python",root/"runtime/python")
        env=dict(os.environ,CUTOUT_GAME_SPACE="default")
        server=subprocess.Popen([py,"-I","-B","-X","utf8",Path(__file__).with_name("verify_recording_ui.py"),
                                 "--app",root,"--serve",root],stdout=subprocess.PIPE,env=env,cwd=app)
        try:
            url="http://127.0.0.1:"+str(int(server.stdout.readline()))
            with sync_playwright() as pw:
                browser=pw.chromium.launch(channel="msedge",headless=True)
                try:
                    exercise(browser,url,root,args.screens)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=="__main__":
    main()
