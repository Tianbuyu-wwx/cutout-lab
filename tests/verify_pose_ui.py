"""Opt-in local Edge test of gallery review. Uses disposable, generated fixtures only."""
import argparse
import hashlib
import logging
from pathlib import Path
import subprocess
import sys
import tempfile


def serve(location, root, focus=False):
    from PIL import Image, ImageDraw, ImageFont
    from werkzeug.serving import make_server
    sys.path[:0] = [str(location), str(location/"src")]
    import game_spaces
    assert root.name.startswith("Cutout-poses ") and root.is_dir()
    game_spaces.HOME = root.resolve()
    from gui import app, library_api as api
    import dataset, proofdata, title_evidence
    assert Path(api.__file__).resolve().is_relative_to(location)
    out = root/"out"
    data = out/"wiki_data"
    data.mkdir(parents=True)
    dataset.DATA = proofdata.DATA = data
    dataset.HIST = data/"_history"
    proofdata.CORR = data/"corrections.json"
    app.ROOT = root
    app.CONFIG, app.LOGFILE = out/"gui_config.json", out/"gui.log"
    app.NCFG, app.SAVED = out/"notify_config.json", out/"gui"
    app.UPLOADS, app.INBOX = out/"uploads", root/"inbox"
    folder, titles = root/"gallery", root/"title"
    folder.mkdir()
    titles.mkdir()
    store = api.db()
    names = ["红鱼","蓝鱼"]
    for i,name in enumerate(names):
        for j in (0,1):
            icon = Image.new("RGBA",(120,120))
            color = ((219,93,49),(55,119,209))[i]
            if j:
                color = tuple(c+12 for c in color)
            pen = ImageDraw.Draw(icon)
            pen.polygon([(9,36),(44,57),(9,84)],fill=color)
            pen.ellipse((27,30+4*j,108,91),fill=color)
            pen.ellipse((84,52,92,60),fill="white")
            pen.ellipse((86,54,90,58),fill="black")
            icon.save((folder if j else data)/(name+".png"))
        store.apply("new", dict(name=name, number="00"+str(i+1), category="鱼",
                                 png=(data/(name+".png")).read_bytes()), store.snapshot()["revision"])
        path = titles/f"{i}.png"
        img = Image.new("RGB",(2560,1440),"#387ab4")
        ImageDraw.Draw(img).text((164,120),name,anchor="lt",font=ImageFont.truetype(
            "C:/Windows/Fonts/msyhbd.ttc",60),fill="white")
        img.save(path)
    api.picker = lambda kind: titles if kind=="read_titles" else folder

    def read(file, expected=""):
        if expected and expected!=hashlib.sha256(file.read_bytes()).hexdigest():
            raise ValueError("截图变化")
        # Deterministic OCR test double, keeping the real raster and template checks.
        with Image.open(file) as photo:
            return dict(title=names[0] if file.stem=="0" else "", category="鱼", size="1-2",
                        number="00"+str(int(file.stem)+1), glyph=title_evidence.glyph(photo),
                        sha=hashlib.sha256(file.read_bytes()).hexdigest())

    title_evidence.read = read
    second = dict(初读="未命名002",读数=names[1],仅供对照=True,box=[164,120,284,180],
                  字位=[dict(position=i+1,old="",char=c) for i,c in enumerate(names[1])])
    row = dict(id="entry",源文件路径=str(path),源文件=path.name,图标="蓝鱼.png",名称=second["初读"],
               版式="万象馆图鉴",标签页="基础信息",类别="鱼",原始标题="",名称来源="OCR",
               编号="002",尺寸="1-2",原图尺寸=[2560,1440],字段来源={},原图摘要=read(path)["sha"],
               字形复读=second,疑点=["身份待确认"],cls_conf=1)
    if focus:
        path = root/"0.png"
        with Image.open(titles/"0.png") as pic:
            pic.putpixel((0,0),(128,128,128))
            pic.save(path)
        # Deliberately conflicting thumbnail, which must not auto-bind.
        row.pop("字形复读")
        row.update(名称=names[0],原始标题=names[0],编号="001",疑点=[],
                   源文件路径=str(path),源文件=path.name,原图摘要=read(path)["sha"])
    dataset.save([row],[],backup_first=False,import_id="e"*32)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1",0,app.app,threaded=True)
    print(server.server_port,flush=True)
    server.serve_forever()


def exercise(browser,url,root,screens):
    from playwright.sync_api import expect
    page = browser.new_page(viewport={"width":1250,"height":810})
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.on("request",lambda r:errors.append(r.url) if r.url.startswith("http") and not r.url.startswith(url+"/") else None)
    page.goto(url+"/proof")
    q = page.locator

    def snapshot():
        return page.request.get(url+"/api/library").json()

    def check(label):
        if screens:
            page.screenshot(path=screens/(label+".png"))
        assert not errors,errors
        assert q("#libraryDialog").evaluate("d=>d.scrollWidth<=d.clientWidth+1")
        expect(q(".libFoot .primary")).to_be_in_viewport(ratio=1)

    def accept(value=True):
        page.once("dialog",lambda dialog:dialog.accept() if value else dialog.dismiss())

    # Guided review must not narrow the user's original search or approve work.
    q("#guideOpen").click()
    center=q('.guidePanel')
    expect(center).to_be_visible()
    expect(center.locator('[data-group="names"]')).to_contain_text('1 条')
    center.locator('[data-group="names"]').click()
    expect(q("#nameSave")).to_be_visible()
    page.keyboard.press("Escape")
    expect(center).to_be_visible()
    q("#guideStart").click()
    expect(q("#guideBar")).to_be_visible()
    q("#guideOpen").click()
    expect(q("#guideStart")).to_have_text("继续上次审核")
    page.reload()
    q("#guideOpen").click()
    expect(q("#guideStart")).to_have_text("继续上次审核")
    q("#guideStart").click()
    q("#guideLater").click()
    expect(center).to_contain_text("跳过 1 条")
    page.keyboard.press("Escape")
    expect(q("#guideBar")).to_be_hidden()
    expect(q("#reviewProgress")).to_contain_text("已确认 0 / 1")
    print("PASS guided review, names, resume after reload, skip without confirmation",flush=True)

    # The focused name queue may suggest text, but neither skipping nor
    # closing a dirty input should silently edit a record.
    q("#reviewTools").click()
    q("#checkNames").click()
    modal=q('.fieldDialog[aria-label="集中核名"]')
    expect(modal.locator(".namePages img")).to_be_visible()
    expect(q("#nameSave")).to_be_disabled()
    q(".nameChoice").press("Space")
    expect(modal.locator("input")).to_have_value("蓝鱼")
    modal.locator("input").fill("手动名称")
    accept(False)
    q(".nameChoice").click()
    expect(modal.locator("input")).to_have_value("手动名称")
    accept()
    q(".nameChoice").click()
    expect(modal.locator("input")).to_have_value("蓝鱼")
    if screens:
        modal.screenshot(path=screens/"name-check.png")
    accept(False)
    page.keyboard.press("Escape")
    expect(modal).to_be_visible()
    source = root/"title/1.png"
    original = source.read_bytes()
    source.write_bytes(b"changed")
    q("#nameSave").click()
    expect(modal.locator('[role="status"]')).to_contain_text("原图")
    expect(modal.locator("input")).to_have_value("蓝鱼")
    source.write_bytes(original)
    accept()
    modal.get_by_role("button", name="跳过", exact=True).click()
    expect(modal).to_contain_text("已保存名称 0 条")
    modal.get_by_role("button", name="返回校对").click()
    expect(q("#edit-名称")).to_have_value("未命名002")
    assert page.request.get(url+"/api/review").json()[0]["status"]=="待校对"
    print("PASS name queue keyboard, cancel, changed source and skip",flush=True)
    q("#reviewTools").click()
    q("#checkNames").click()
    adopt=modal.get_by_role("button",name="采用「蓝鱼」并继续",exact=True)
    expect(adopt).to_be_enabled()
    expect(q("#nameUndo")).to_be_hidden()
    modal.locator("input").fill("手动名称")
    expect(adopt).to_be_disabled()
    modal.locator("input").fill("")
    expect(adopt).to_be_enabled()
    adopt.dispatch_event("click",{"detail":2})
    expect(modal.locator("input")).to_have_value("")
    source.write_bytes(b"changed")
    adopt.click()
    expect(modal.locator('[role="status"]')).to_contain_text("原图")
    expect(modal.locator("input")).to_have_value("蓝鱼")
    expect(adopt).to_be_disabled()
    source.write_bytes(original)
    q("#nameSave").click()
    expect(modal).to_contain_text("已保存名称 1 条")
    q("#nameUndo").click()
    expect(adopt).to_be_enabled()
    expect(q("#nameUndo")).to_be_hidden()
    q(".nameChoice").dispatch_event("keydown",{"key":"Enter","shiftKey":True,"repeat":True})
    expect(modal.locator("input")).to_have_value("")
    q(".nameChoice").press("Shift+Enter")
    expect(modal).to_contain_text("已保存名称 1 条")
    record=page.request.get(url+"/api/review").json()[0]
    assert record["fields"][0][1]=="蓝鱼" and record["status"]=="待校对" and not record.get("binding")
    q("#nameUndo").press("Space")
    expect(adopt).to_be_enabled()
    modal.get_by_role("button",name="跳过",exact=True).click()
    modal.get_by_role("button",name="返回校对").click()
    expect(q("#edit-名称")).to_have_value("未命名002")
    print("PASS explicit adopt, double-click guard, dirty input, failed save retry and undo",flush=True)
    before = snapshot()
    page.route("**/api/library/preview/*/0",lambda route:route.abort())
    q("#libraryBtn").click()
    q("#libImports").click()
    q("#libPreviewFolder").click()
    q("#libComparePoses").click()
    expect(q(".libPoseCard").first).to_contain_text("图片加载失败")
    expect(q(".libPoseCard input").first).to_be_disabled()
    page.unroute("**/api/library/preview/*/0")
    q("#libPoseBack").click()
    q("#libComparePoses").click()
    boxes = q(".libPoseCard input")
    expect(boxes).to_have_count(2)
    expect(boxes.first).to_be_enabled()
    expect(q("#libPoseSave")).to_be_disabled()
    boxes.first.press("Space")
    expect(boxes.first).to_be_checked()
    accept(False)
    q("#libPoseBack").click()
    expect(boxes.first).to_be_checked()
    accept(False)
    q("#libPoseSave").click()
    assert snapshot()==before
    check("poses")
    page.set_viewport_size({"width":840,"height":630})
    page.evaluate("document.documentElement.classList.add('dark')")
    boxes.last.check()
    check("poses-small")
    accept()
    q("#libPoseSave").click()
    expect(q(".libStatus")).to_contain_text("已追加 2 张")
    assert [len(x["samples"]) for x in snapshot()["items"]]==[2,2]
    q("#libManage").click()
    q("#libUndo").click()
    q("#libImpactApply").click()
    expect(q(".libStatus")).to_contain_text("撤销")
    assert snapshot()["items"]==before["items"]
    q("#libImports").click()
    q("#libReadTitles").click()
    direct = q(".libTitleRow input").last
    expect(direct).to_be_enabled(timeout=60000)
    expect(q("#libTitleCommit")).to_be_disabled()
    direct.press("Space")
    q(".libPoseSkipped summary").first.click()
    chooser = q(".libTitleRow select")
    manual = q(".libTitleRow input").first
    expect(manual).to_be_disabled()
    chooser.focus()
    chooser.select_option(snapshot()["items"][1]["id"])
    manual.check()
    expect(q("#libTitleCount")).to_contain_text("2 / 2")
    chooser.select_option("")
    expect(manual).not_to_be_checked()
    expect(manual).to_be_disabled()
    chooser.select_option(snapshot()["items"][1]["id"])
    manual.check()
    check("manual-title")
    accept()
    q("#libTitleCommit").click()
    expect(q(".libStatus")).to_contain_text("已核准 2 份")
    assert all(item["title_sample"] for item in snapshot()["items"])
    q("#libClose").click()
    page.set_viewport_size({"width":1250,"height":810})
    q('[data-source="名称"]').click()
    q(".fieldGlyph").last.click()
    expect(q('.gapHint img')).to_be_in_viewport(ratio=.98)
    if screens:
        page.screenshot(path=screens/"glyph.png")
    proposal = page.get_by_label("建议值",exact=True)
    proposal.fill("手动输入")
    accept(False)
    q("#fieldSecond").click()
    expect(proposal).to_have_value("手动输入")
    accept()
    q("#fieldSecond").click()
    expect(proposal).to_have_value("蓝鱼")
    file = root/"title/1.png"
    original = file.read_bytes()
    file.write_bytes(b"changed")
    q("#fieldAdopt").click()
    expect(q("#fieldAdopt")).to_be_enabled()
    expect(q("#edit-名称")).to_have_value("未命名002")
    file.write_bytes(original)
    q("#fieldAdopt").click()
    expect(q("#edit-名称")).to_have_value("蓝鱼")
    assert not errors,errors
    print("PASS paired previews, keyboard, cancel, two samples, undo, OCR/explicit target, reselect, glyph, edit guard, changed source",flush=True)
    page.close()


def exercise_focus(browser,url,root,screens):
    from playwright.sync_api import expect
    page = browser.new_page(viewport={"width":1280,"height":860})
    errors = []
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.on("request",lambda r:errors.append(r.url) if r.url.startswith("http") and not r.url.startswith(url+"/") else None)
    page.goto(url+"/proof")
    q = page.locator

    def snapshot():
        return page.request.get(url+"/api/library").json()

    def capture(label):
        if screens:
            page.screenshot(path=screens/(label+".png"))
        assert q("#libraryDialog").evaluate("d=>d.scrollWidth<=d.clientWidth+1")
        assert not errors,errors

    def confirm(ok=True):
        page.once("dialog",lambda dlg:dlg.accept() if ok else dlg.dismiss())

    before = snapshot()
    red,blue = (item["id"] for item in before["items"])
    q("#libraryBtn").click()
    q("#libScan").click()
    expect(q("#libFocusPhotos")).to_be_disabled()
    capture("intake")
    q("#libFocusTitles").click()
    expect(q("#libFocusSummary")).to_contain_text("共 2 张，列出 1 张")
    box = q(".libTitleRow input")
    expect(box).to_be_enabled()
    expect(box).not_to_be_checked()
    box.press("Space")
    confirm(False)
    q("#libFocusBack").click()
    expect(box).to_be_checked()
    capture("focus-titles")
    confirm()
    q("#libFocusBack").click()
    assert snapshot()==before
    q("#libFocusTitles").click()
    box.check()
    confirm()
    q("#libTitleCommit").click()
    expect(q(".libStatus")).to_contain_text("已重新检索")
    expect(q("#libScanFilter")).to_have_value("new")
    titled = snapshot()
    assert [bool(i.get("title_sample")) for i in titled["items"]]==[True,False]
    page.set_viewport_size({"width":1000,"height":680})
    page.evaluate("document.documentElement.classList.add('dark')")
    q("#libFocusTitles").click()
    expect(q("#libFocusSummary")).to_contain_text("列出 0 张")
    expect(q("#libTitleCommit")).to_be_disabled()
    q("#libFocusBack").click()
    q("#libFocusPhotos").click()
    expect(q("#libFocusSummary")).to_contain_text("列出 1 张")
    expect(box).to_be_disabled()
    pick = q(".libTitleRow select")
    pick.focus()
    pick.select_option(blue)
    expect(box).to_be_disabled()
    pick.select_option(red)
    box.check()
    pick.select_option("")
    expect(box).not_to_be_checked()
    pick.select_option(red)
    box.press("Space")
    capture("focus-png")
    confirm(False)
    q("#libTitleCommit").click()
    assert snapshot()==titled
    # Simulate the scan failing after a successful write. No second approval.
    page.route("**/api/library/search",lambda route:route.abort(),times=1)
    confirm()
    q("#libTitleCommit").click()
    expect(q(".libStatus")).to_contain_text("刷新失败")
    expect(q("#libTitleCommit")).to_have_count(0)
    assert [len(x["samples"]) for x in snapshot()["items"]]==[2,1]
    q("#libScan").click()
    expect(q("#libScanFilter")).to_be_visible()
    assert all(not r.get("binding") for r in page.request.get(url+"/api/review").json())
    q("#libManage").click()
    q("#libUndo").click()
    q("#libImpactApply").click()
    expect(q(".libStatus")).to_contain_text("撤销")
    assert snapshot()["items"]==titled["items"]
    assert not errors,errors
    page.close()
    print("PASS scoped title and PNG, return, cancel, manual target, no binding, refresh interruption, retry and undo")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--serve",type=Path)
    parser.add_argument("--screenshots",type=Path)
    parser.add_argument("--focus",action="store_true")
    opt = parser.parse_args()
    location = opt.app.resolve()
    if opt.serve:
        serve(location,opt.serve,opt.focus)
        return
    from playwright.sync_api import sync_playwright
    if opt.screenshots:
        opt.screenshots.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="Cutout-poses ") as name:
        server = subprocess.Popen([location/"runtime/venv/Scripts/python.exe","-I","-B","-X","utf8",
                                   Path(__file__).resolve(),"--app",location,"--serve",name,*(["--focus"] if opt.focus else [])],stdout=subprocess.PIPE)
        try:
            url = "http://127.0.0.1:"+str(int(server.stdout.readline()))
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge",headless=True)
                try:
                    (exercise_focus if opt.focus else exercise)(browser,url,Path(name),opt.screenshots)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=="__main__":
    main()
