"""Opt-in Windows test of the review dialog with real local OCR on synthetic pages."""
import argparse
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import time

LEFT="潮水漫过平坦的沙地"
RIGHT="它们喜欢在浅水中游动"
BRIDGE=LEFT+"傍晚"+RIGHT
BEFORE="已由人工核对的原有段落"
AFTER="春天来临，"+BRIDGE+"，夜间潜入水底。"


def make_page(name, body, filename):
    from PIL import Image, ImageDraw, ImageFont
    picture=Image.new("RGB",(2560,1440),"#e4f5ff")
    drawer=ImageDraw.Draw(picture)
    drawer.rectangle((0,450,390,600),fill="#4689ce")
    normal="C:/Windows/Fonts/msyh.ttc"
    for xy,line,size in [((182,50),"编号 201",42),((182,137),name,72),((175,1105),"学名: Test fish",40),((175,1190),body,40)]:
        drawer.text(xy,line,fill="#142238",font=ImageFont.truetype(normal,size))
    picture.save(filename)


def serve(location,root,scroll=False):
    from werkzeug.serving import make_server
    sys.path.insert(0,str(location))
    sys.path.insert(0,str(location/"src"))
    import game_spaces
    game_spaces.HOME=root.resolve()
    from gui import app
    import dataset
    import proofdata
    assert Path(app.__file__).resolve().is_relative_to(location)
    assert root.name.startswith("Cutout-补页 ") and root.is_dir()
    out=root/"out"
    data=out/"wiki_data"
    data.mkdir(parents=True)
    dataset.DATA=proofdata.DATA=data
    dataset.HIST=data/"_history"
    proofdata.CORR=data/"corrections.json"
    app.ROOT=root
    app.CONFIG=out/"gui_config.json"
    app.LOGFILE=out/"gui.log"
    app.NCFG=out/"notify_config.json"
    app.SAVED=out/"gui"
    app.UPLOADS=out/"uploads"
    app.INBOX=root/"inbox"
    if scroll:
        import edu_review
        from test_edu_review import scroll_fixture
        from PIL import ImageFont
        assert Path(edu_review.__file__).resolve().is_relative_to(location)
        font=ImageFont.truetype("C:/Windows/Fonts/msyh.ttc",32)
        pages=[scroll_fixture(root,1,offset=27,font=font),scroll_fixture(root,0,font=font)]
        row=dict(pages[0],证据页=pages,科普="\n".join(p["科普"] for p in pages),
                 科普接缝=[dict(页=1,位置=len(pages[0]["科普"])+1,状态="未连接",重叠=0)],疑点=["科普接缝待核"])
        dataset.save([row],[],backup_first=False,import_id="f"*32)
        proofdata.save_corr({"1":{"科普":BEFORE}})
    else:
        setup_extra(root, data)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    service=make_server("127.0.0.1",0,app.app,threaded=True)
    print(service.server_port,flush=True)
    service.serve_forever()


def setup_extra(root, data):
    from PIL import Image,ImageDraw
    import dataset, field_evidence, proofdata
    pages=[]
    for i,body in enumerate(["春天来临，"+LEFT,RIGHT+"，夜间潜入水底。"]):
        path=root/f"旧截图{i}.png"
        make_page("蓝色小鱼",body,path)
        icon=Image.new("RGBA",(128,128))
        ImageDraw.Draw(icon).ellipse((8,38,120,90),fill="#297abc")
        icon.save(data/f"{i}.png")
        box=field_evidence.annotate([dict(text=body,field="科普",left=164,top=1170,right=1240,h=96)],(2560,1440))
        pages.append(dict(id=f"page{i}",源文件路径=str(path),源文件=path.name,图标=f"{i}.png",
                          版式="万象馆图鉴",标签页="万象科普",名称="蓝色小鱼",编号="201",类别="鱼",
                          原始标题="蓝色小鱼",名称来源="OCR",原图摘要=hashlib.sha256(path.read_bytes()).hexdigest(),
                          学名="Test fish",科普=body,cls_conf=1,**box))
    recovered=root/"搬移后"
    recovered.mkdir()
    (recovered/"改名.png").write_bytes((root/"旧截图0.png").read_bytes())
    pages[0]["源文件路径"]=str(root/"原目录"/"旧截图0.png")
    row=dict(pages[0],证据页=pages,科普=pages[0]["科普"]+"\n"+pages[1]["科普"],
             科普接缝=[dict(页=1,位置=len(pages[0]["科普"])+1,状态="未连接",重叠=0)],疑点=["科普接缝待核"])
    dataset.save([row],[],backup_first=False,import_id="e"*32)
    proofdata.save_corr({"page0":{"科普":BEFORE}})
    make_page("蓝色飞鱼",BRIDGE,root/"错误补页.png")
    make_page("蓝色小鱼",BRIDGE,root/"补拍.png")


def exercise_scroll(browser,url,root,screens):
    from playwright.sync_api import expect
    page=browser.new_page(viewport={"width":1250,"height":810})
    page.set_default_timeout(9500)
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.on("request",lambda r:errors.append("outside request") if r.url.startswith("http") and
            not r.url.startswith(url+"/") else None)
    raw=root/"out/wiki_data/_raw.json"
    initial=raw.read_bytes()
    expected=json.loads(initial)["details"][0]["证据页"][1]["科普"]
    card=lambda:page.request.get(url+"/api/review").json()[0]
    before=card()
    q=page.locator
    page.goto(url+"/proof")
    target=q("#edit-科普")
    proposal=page.get_by_label("建议值",exact=True)
    def start():
        expect(target).to_have_value(BEFORE)
        q('[data-source="科普"]').click()
        expect(page.get_by_alt_text("科普末行原图")).to_be_visible()
        q("#eduPanel summary").first.click()
        q("#eduCompare").press("Enter")
        expect(q(".eduComparison fieldset")).to_have_count(3)
        expect(q("#eduCompareUse")).to_be_disabled()
        q(".eduComparison input").last.press("Space")
        expect(q("#eduCompareUse")).to_be_enabled()
        assert "残行误读" not in q(".eduComparison").inner_text()
        expect(proposal).to_have_value(BEFORE)
    start()
    if screens:q(".eduComparison").screenshot(path=screens/"compare.png")
    page.once("dialog",lambda d:d.dismiss())
    q("#eduCompareUse").click()
    expect(q("#eduCompareUse")).to_be_enabled()
    expect(proposal).to_have_value(BEFORE)
    page.once("dialog",lambda d:d.accept())
    q("#eduCompareUse").click()
    expect(proposal).to_have_value(expected)
    proposal.fill("稍后手改")
    page.once("dialog",lambda d:d.dismiss())
    page.get_by_text("还原采用前的文字",exact=True).click()
    expect(proposal).to_have_value("稍后手改")
    page.once("dialog",lambda d:d.accept())
    page.get_by_text("还原采用前的文字",exact=True).click()
    expect(proposal).to_have_value(BEFORE)
    page.get_by_role("button",name="第 2 页上移").click()
    expect(q("#eduCompare")).to_have_count(0)
    page.keyboard.press("Escape")
    page.set_viewport_size({"width":840,"height":630})
    page.evaluate("localStorage.setItem('theme','dark')")
    page.reload()
    start()
    assert q(".fieldDialog").evaluate("e => e.scrollWidth <= e.clientWidth+1")
    if screens:q(".eduComparison").screenshot(path=screens/"compare-dark.png")
    source=root/"scroll1.png"
    original=source.read_bytes()
    source.write_bytes(b"changed")
    q("#eduCompareUse").click()
    expect(q(".fieldDialog>.fieldNotice")).to_contain_text("变化")
    expect(proposal).to_have_value(BEFORE)
    source.write_bytes(original)
    page.once("dialog",lambda d:d.accept())
    q("#eduCompareUse").click()
    expect(proposal).to_have_value(expected)
    q("#fieldAdopt").click()
    expect(target).to_have_value(expected)
    assert card()["rev"]==before["rev"]
    q("#saveItem").click()
    expect(q("#saveItem")).to_be_disabled()
    assert card()["rev"]!=before["rev"] and card()["status"]!="已确认"
    assert raw.read_bytes()==initial and not errors,errors
    page.close()
    print("PASS scroll comparison, line choice, clipping, changed source, reorder, manual restore, save without confirmation, two viewports")


def exercise(browser,url,root,screens):
    from playwright.sync_api import expect
    errors=[]
    page=browser.new_page(viewport={"width":1250,"height":810})
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.on("dialog",lambda dialog:dialog.accept())
    page.set_default_timeout(12000)
    def screen(label):
        if screens:
            page.screenshot(path=screens/(label+".png"))
    def start():
        page.locator('[data-source="科普"]').click()
        page.locator("#eduPanel summary").first.click()
        expect(page.locator(".eduPair.uncertain")).to_have_count(1)
    def add(file,code):
        t=time.monotonic()
        with page.expect_response(lambda r:r.url.endswith("/api/review/edu-page"),timeout=70000) as response:
            page.locator("#eduFile").set_input_files(root/file)
        assert response.value.status==code,response.value.text()[:120]
        print("supplement",code,round(time.monotonic()-t,2),flush=True)
    def card():
        return page.request.get(url+"/api/review").json()[0]
    d=root/"out/wiki_data"
    raw=(d/"_raw.json").read_bytes()
    before=card()
    page.goto(url+"/proof")
    target=page.locator("#edit-科普")
    expect(target).to_have_value(BEFORE)
    target.fill(BEFORE+"待核")
    page.locator('#imageMode [data-kind="raw"]').click()
    locate=page.get_by_role("button",name="从文件夹找回原图")
    expect(locate).to_be_in_viewport(ratio=1)
    screen("missing")
    page.set_viewport_size({"width":840,"height":630})
    expect(locate).to_be_in_viewport(ratio=1)
    screen("missing-small")
    # Only the system picker is replaced. Folder matching and rendering use the app.
    chosen=iter(["",str(root/"搬移后")])
    page.route("**/api/pickfolder",lambda route:route.fulfill(json={"path":next(chosen)}))
    locate.click()
    expect(page.locator("#bench")).not_to_have_attribute("aria-busy","true")
    expect(locate).to_be_visible()
    locate.click()
    expect(page.locator("#imageMeta")).to_have_text("2560 × 1440")
    expect(target).to_have_value(BEFORE+"待核")
    assert card()["rev"]==before["rev"] and (d/"_raw.json").read_bytes()==raw
    screen("located")
    target.fill(BEFORE)
    page.set_viewport_size({"width":1250,"height":810})
    print("PASS original lookup after cancel, renamed image, unchanged draft and record",flush=True)
    start()
    page.get_by_role("button",name="第 2 页上移").click()
    assert page.locator(".eduPreview").text_content().startswith(RIGHT)
    page.get_by_role("button",name="第 2 页下移").click()
    add("错误补页.png",400)
    expect(page.locator(".eduInfo")).to_contain_text("未加入")
    expect(page.locator(".eduPage")).to_have_count(2)
    requests=[]
    page.on("request",lambda r:requests.append(r.url) if r.url.endswith("/api/review/edu-page") else None)
    add("补拍.png",200)
    preview=page.locator(".eduPreview")
    expect(page.locator(".eduPage")).to_have_count(3)
    reading=preview.text_content()
    if reading!=AFTER:
        # The mobile character model can drop 傍 even when both seams are exact.
        assert reading==AFTER.replace("傍晚","晚"),reading
        expect(page.locator(".eduHint mark")).to_have_text("傍")
        screen("reread")
        page.get_by_role("button",name="选用复读",exact=True).click()
        expect(preview).to_have_text(AFTER)
        page.get_by_role("button",name="还原初读",exact=True).click()
        expect(preview).to_have_text(reading)
        page.get_by_role("button",name="选用复读",exact=True).click()
        print("PASS one omitted character found by three crops, explicit choice and revert",flush=True)
    expect(preview).to_have_text(AFTER)
    expect(page.locator(".eduPair.uncertain")).to_have_count(0)
    page.locator(".eduPair button").first.click()
    assert "\n" in preview.text_content()
    page.locator(".eduPair button").first.click()
    expect(preview).to_have_text(AFTER)
    page.locator("#eduFile").set_input_files(root/"补拍.png")
    expect(page.locator(".eduInfo")).to_contain_text("无需重复")
    assert len(requests)==1
    expect(page.locator(".eduPage")).to_have_count(3)
    screen("wide")
    page.set_viewport_size({"width":840,"height":630})
    for el in ("dialog.fieldDialog",".eduPanel",".eduOrder",".eduPair"):
        assert not page.locator(el).first.evaluate("e=>e.scrollWidth>e.clientWidth+2"),el
    expect(page.locator("#eduUse")).to_be_in_viewport(ratio=1)
    screen("small")
    assert card()["rev"]==before["rev"]
    proposal=page.get_by_label("建议值",exact=True)
    expect(proposal).to_have_value(BEFORE)
    page.locator("#eduUse").click()
    expect(proposal).to_have_value(AFTER)
    page.get_by_text("还原采用前的文字",exact=True).click()
    expect(proposal).to_have_value(BEFORE)
    page.locator("#eduUse").click()
    expect(proposal).to_have_value(AFTER)
    page.locator("#fieldAdopt").click()
    expect(target).to_have_value(AFTER)
    assert card()["rev"]==before["rev"]
    page.locator("#saveItem").click()
    expect(page.locator("#saveItem")).to_be_disabled()
    now=card()
    assert now["rev"]!=before["rev"] and now["status"]!="已确认"
    assert (d/"_raw.json").read_bytes()==raw
    page.evaluate("localStorage.setItem('theme','dark')")
    page.reload()
    expect(target).to_have_value(AFTER)
    start()
    screen("dark")
    page.get_by_role("button",name="第 2 页上移").click()
    page.keyboard.press("Escape")
    expect(target).to_have_value(AFTER)
    assert card()["rev"]==now["rev"]
    start()
    other={key:now[key] for key in ("id","batch","rev")}
    change=page.request.post(url+"/api/review/item",data={**other,"fields":{"科普":"另一个窗口"}})
    assert change.ok
    page.locator("#eduUse").click()
    expect(page.locator(".fieldNotice")).to_contain_text("变化")
    expect(proposal).to_have_value(AFTER)
    page.locator("#fieldAdopt").click()
    expect(page.locator("#eduPanel")).to_be_visible()
    assert card()["rev"]==change.json()["rev"] and not errors,errors
    page.close()
    print("PASS reorder, wrong and duplicate page, real OCR, manual restore, save without confirmation, stale edit, two viewports")


def main():
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    args.add_argument("--python",type=Path)
    args.add_argument("--serve",type=Path)
    args.add_argument("--scroll",action="store_true")
    args.add_argument("--screenshots",type=Path)
    opt=args.parse_args()
    location=opt.app.resolve()
    if opt.serve:
        serve(location,opt.serve,opt.scroll)
        return
    from playwright.sync_api import sync_playwright
    if opt.screenshots:
        opt.screenshots.mkdir(parents=True,exist_ok=True)
    worker=opt.python or location/"runtime/venv/Scripts/python.exe"
    with tempfile.TemporaryDirectory(prefix="Cutout-补页 ") as name:
        server=subprocess.Popen([str(worker),"-B","-X","utf8",str(Path(__file__).resolve()),
                                 "--app",str(location),"--serve",name,*(["--scroll"] if opt.scroll else [])],stdout=subprocess.PIPE)
        try:
            url="http://127.0.0.1:"+str(int(server.stdout.readline()))
            with sync_playwright() as pw:
                browser=pw.chromium.launch(channel="msedge",headless=True)
                try:
                    (exercise_scroll if opt.scroll else exercise)(browser,url,Path(name),opt.screenshots)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=="__main__":
    main()
