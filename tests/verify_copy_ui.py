"""Optional Edge exercise. Only synthetic local records and an in-page clipboard double."""
import argparse
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ORDER = ["名称","图片","学名","科普","简介","颜色","万象馆分区","地区","出没地","活跃季节","活跃天气","出没时间"]


def serve(location,root):
    from PIL import Image,ImageDraw,PngImagePlugin
    from werkzeug.serving import make_server

    sys.path.insert(0,str(location))
    from gui import app
    import dataset
    import proofdata
    import review
    assert Path(app.__file__).resolve().is_relative_to(location)
    assert root.name.startswith("Cutout-copy ") and root.is_dir()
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
    entries=[]
    for turn in range(3):
        for k,kind in enumerate(review.ORDERS):
            i=turn*3+k
            picture=Image.new("RGBA",(128,128))
            pen=ImageDraw.Draw(picture)
            pen.ellipse((12,26,114,106),fill=(15+i*23,112,133,255))
            pen.ellipse((75,48,85,58),fill="white")
            icon=f"图标-{i}.png"
            meta=PngImagePlugin.PngInfo()
            meta.add_text("Note","for local QA only")
            picture.save(data/icon,pnginfo=meta)
            src=root/f"画面-{i}.png"
            picture.save(src)
            row=dict(id=f"i{i}",名称=["红鲑","青带凤蝶","寄居蟹"][k]+str(turn),
                     版式="万象馆图鉴",类别=kind,图标=icon,地区="湖边",颜色="蓝色",编号=str(i+1),
                     学名="Genus example"+str(i),源文件=src.name,源文件路径=str(src),标签页="基础信息",
                     万象馆分区="分区"+str(i),出没地="浅滩",活跃季节="春",活跃天气="晴",出没时间="白天",
                     科普=f"段落 {i}\n第二行"+("长文校对"*160 if i==8 else ""),简介=f"说明 {i}" if turn!=2 else "",cls_conf=1)
            entries.append(row)
    dataset.save(entries,[],backup_first=False,import_id="a"*32)
    client=app.app.test_client()
    cards=client.get("/api/review").get_json()
    for r in cards:
        answer=client.post("/api/review/confirm",json={"batch":r["batch"],"versions":{r["id"]:r["rev"]}})
        assert answer.status_code==200, answer.get_json()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server=make_server("127.0.0.1",0,app.app,threaded=True)
    print(server.server_port,flush=True)
    server.serve_forever()


def exercise(browser,url,root,screens,mode):
    from PIL import Image
    from playwright.sync_api import expect
    errors=[]
    page=browser.new_page(viewport={"width":1280,"height":900},accept_downloads=True)
    page.set_default_timeout(6200)
    page.on("pageerror", lambda exc:errors.append(str(exc)))
    page.on("request",lambda req:errors.append("external") if req.url.startswith("http") and not req.url.startswith(url+"/") else None)
    page.add_init_script("""
      window.written=[];window.deny=false;
      Object.defineProperty(navigator,'clipboard',{value:{writeText:async value=>{
        if(window.deny)throw Error('refused');
        window.written.push(value);
      }}});
      document.execCommand=()=>false;
    """)
    page.goto(url+"/proof")
    panel=page.locator("#copyDesk")
    modal=page.locator("#orderDialog")
    cards=page.request.get(url+"/api/review").json()
    assert len(cards)==9 and all(r["status"]=="已确认" for r in cards)

    def shot(label):
        if screens:
            screens.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=screens/(label+".png"))

    def click(host,label):
        host.get_by_role("button",name=label,exact=True).click()

    def show(i):
        panel.locator("select").select_option(str(i))
        expect(panel.locator("h2")).to_have_text(cards[i]["fields"][0][1])

    def displayed():
        return panel.locator(".pair b").all_text_contents()

    def log():
        return page.evaluate("window.written")

    def idle():
        expect(page.locator('#bench[aria-busy=true]')).to_have_count(0)

    def reopen():
        page.locator("#reviewBtn").click()
        expect(panel).to_be_visible()

    def move(names,a,b):
        row=modal.locator("li")
        row.nth(a).drag_to(row.nth(b))
        names.insert(b,names.pop(a))
        assert row.locator("b").all_text_contents()==names

    reopen()
    start=time.monotonic()
    changes=0
    for i in range(3):
        show(i)
        names=displayed()
        assert names==[k for k,_,_ in cards[i]["fields"]]
        click(panel,"调整本类顺序")
        if mode=="legacy":
            rows=panel.locator(".copyFields>div>div")
            for target,key in enumerate(ORDER):
                pos=names.index(key)
                while pos>target:
                    click(rows.nth(pos),"↑")
                    names.insert(pos-1,names.pop(pos))
                    pos-=1
                    changes+=1
            click(panel,"本机保存顺序")
        else:
            expect(modal).to_be_visible()
            if mode=="drag":
                for target,key in enumerate(ORDER):
                    pos=names.index(key)
                    if pos!=target:
                        move(names,pos,target)
                        changes+=1
            else:
                modal.locator("textarea").fill("、".join(ORDER))
                click(modal,"预览顺序")
                changes+=2
                if i==0:shot("preview")
            click(modal,"保存顺序")
        assert displayed()==ORDER,displayed()
    print("ORDER",mode,"3 layouts moves",changes,"including enter/save",changes+6,
          "automated seconds",round(time.monotonic()-start,2),flush=True)
    if mode=="drag":
        assert not errors,errors
        page.close()
        return
    if mode!="legacy":
        show(0)
        mode_switch=panel.get_by_label("仅连续复制文字")
        mode_switch.check()
        shot("copy")
    expected=[]
    start=time.monotonic()
    for i in range(9):
        show(i)
        assert displayed()==ORDER
        values={k:v for k,v,t in cards[i]["fields"] if t=="复制" and v}
        for name in ORDER:
            if name not in values:continue
            if mode=="legacy":
                item=panel.locator(".pair").nth(ORDER.index(name))
                click(item,"复制")
            else:
                expect(panel.locator('.pair[data-next] b')).to_have_text(name)
                click(panel,"复制下一项")
            idle()
            expected.append(values[name])
            assert log()==expected
        if mode!="legacy":
            expect(panel.locator(".copyDock .primary")).to_be_disabled()
    print("PASS 9 records 33 text values, no options or upload copied, seconds",
          round(time.monotonic()-start,2),flush=True)
    assert len(expected)==33
    if mode=="legacy":
        assert not errors,errors
        page.close()
        return

    show(0)
    mode_switch.uncheck()
    expect(panel.locator(".pair[data-next] b")).to_have_text("颜色")
    click(panel,"跳过")
    expect(panel.locator(".pair[data-next] b")).to_have_text("万象馆分区")
    click(panel,"上一项")
    page.evaluate("window.deny=true")
    click(panel,"复制下一项")
    expect(panel.locator("#copyMessage")).to_contain_text("复制失败")
    expect(panel.locator(".pair[data-next] b")).to_have_text("颜色")
    assert log()==expected
    page.evaluate("window.deny=false")
    click(panel,"复制下一项")
    idle()
    assert log()==expected+["蓝色"]
    for _ in range(6):
        click(panel,"跳过")
    click(panel,"回到未复制")
    expect(panel.locator(".pair[data-next] b")).to_have_text("万象馆分区")
    click(panel,"调整本类顺序")
    for text in ("名称、名称","名称、陌生","<img src=x>"):
        modal.locator("textarea").fill(text)
        click(modal,"预览顺序")
        expect(modal.locator(".problem")).to_be_visible()
        expect(modal.locator("[data-save]")).to_be_disabled()
    click(modal,"取消")
    assert displayed()==ORDER
    click(panel,"调整本类顺序")
    click(modal,"上一版")
    click(modal,"保存顺序")
    assert displayed()==[k for k,_,_ in cards[0]["fields"]]
    click(panel,"调整本类顺序")
    click(modal,"上一版")
    click(modal,"保存顺序")
    assert displayed()==ORDER

    page.reload()
    reopen()
    show(0)
    expect(panel.locator(".pair[data-next] b")).to_have_text("万象馆分区")
    assert log()==[]
    page.set_viewport_size({"width":840,"height":630})
    def visible_target():
        page.wait_for_function("""
            () => {
              const box=s=>document.querySelector(s).getBoundingClientRect();
              const item=box('#copyDesk .pair[data-next]');
              return item.top>=box('.copyBar').bottom && item.bottom<=box('.copyDock').top;
            }
        """)
    visible_target()
    shot("compact")
    for _ in range(4):
        click(panel,"跳过")
        visible_target()
    show(0)
    visible_target()
    click(panel,"调整本类顺序")
    modal.locator("li").nth(1).press("Alt+ArrowUp")
    assert modal.locator("li b").first.inner_text()=="图片"
    shot("compact-edit")
    click(modal,"取消")
    assert displayed()==ORDER
    for i in [0,1,2,0]:
        show(i)
        with page.expect_download() as download:
            click(panel,"保存 PNG")
        item=download.value
        icon=next(v for k,v,t in cards[i]["fields"] if k=="图片")
        assert item.suggested_filename==icon
        with Image.open(item.path()) as actual, Image.open(root/"out/wiki_data"/icon) as source:
            assert actual.tobytes()==source.tobytes() and not actual.info
    print("PASS clipboard denial, skip and return, reload, keyboard, 4 downloads, matching RGBA and no metadata",flush=True)
    # Close the panel while the local revision check is pending.
    requests=[]
    page.route("**/api/review/item",lambda route:requests.append(route))
    with page.expect_request("**/api/review/item"):
        click(panel,"复制下一项")
    page.keyboard.press("Escape")
    expect(panel).not_to_be_visible()
    assert len(requests)==1
    requests[0].continue_()
    page.unroute("**/api/review/item")
    idle()
    assert log()==[]
    reopen()
    show(0)
    print("PASS active field visible in compact window and closed panel writes nothing",flush=True)
    old=cards[0]
    ident={k:old[k] for k in ("batch","id","rev")}
    assert page.request.post(url+"/api/review/unconfirm",data=ident).ok
    click(panel,"复制下一项")
    expect(panel.locator("#copyMessage")).to_contain_text("撤回")
    with page.expect_response(lambda r:r.url.endswith("/api/review/copy-image")) as fail:
        click(panel,"保存 PNG")
    assert fail.value.status==409 and log()==[]
    show(2)
    ident={k:cards[2][k] for k in ("batch","id","rev")}
    assert page.request.post(url+"/api/review/item",data=ident|{"fields":{"名称":"新版名称"}}).ok
    click(panel,"复制下一项")
    expect(panel.locator("#copyMessage")).to_contain_text("变化")
    assert log()==[] and not errors,errors
    print("PASS revoked confirmation, stale revision, two viewports and no outside requests",flush=True)
    page.close()


def main():
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    args.add_argument("--python",type=Path)
    args.add_argument("--serve",type=Path)
    args.add_argument("--screenshots",type=Path)
    args.add_argument("--legacy",action="store_true")
    opt=args.parse_args()
    location=opt.app.resolve()
    if opt.serve:
        serve(location,opt.serve)
        return
    from playwright.sync_api import sync_playwright
    worker=opt.python or location/"runtime/venv/Scripts/python.exe"
    with tempfile.TemporaryDirectory(prefix="Cutout-copy ") as tmp:
        proc=subprocess.Popen([str(worker),"-I","-B","-X","utf8",str(Path(__file__).resolve()),
                               "--app",str(location),"--serve",tmp],stdout=subprocess.PIPE)
        try:
            url="http://127.0.0.1:"+str(int(proc.stdout.readline()))
            with sync_playwright() as pw:
                browser=pw.chromium.launch(channel="msedge",headless=True)
                try:
                    for mode in (["legacy"] if opt.legacy else ["drag","paste"]):
                        exercise(browser,url,Path(tmp),opt.screenshots,mode)
                finally:
                    browser.close()
        finally:
            proc.terminate()
            proc.wait(timeout=15)


if __name__=="__main__":
    main()
