"""Run with Playwright and Edge against an isolated server and a generated icon."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile


def seed(root):
    from PIL import Image,ImageDraw
    data=root/"out/wiki_data"
    data.mkdir(exist_ok=True)
    icon=Image.new("RGBA",(256,256))
    pen=ImageDraw.Draw(icon)
    pen.ellipse((40,60,218,192),fill=(79,142,168,255))
    pen.polygon([(50,130),(15,100),(15,160)],fill=(79,142,168,255))
    pen.ellipse((167,100,181,114),fill=(24,38,67,255))
    original=root/"item.png"
    icon.convert("RGB").save(original)
    pen.rectangle((11,11,14,13),fill=(233,221,195,200))
    icon.save(data/"icon.png")
    box=[0,0,256,256]
    row=dict(id="test-icon",名称="返修样例",图标="icon.png",源文件=original.name,
             源文件路径=str(original),原图摘要=hashlib.sha256(original.read_bytes()).hexdigest(),
             版式="独立素材",cutout=dict(size=256,crop_box=box,geometry=dict(trim=box,placed=box)))
    path=data/"_raw.json"
    path.write_text(json.dumps(dict(details=[row],captures=[],meta=dict(import_id="isolated-repair"))),encoding="utf8")
    return path


def check(page,url,root,screens):
    from playwright.sync_api import expect
    path=seed(root)
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    page.on("request",lambda r:errors.append("external") if r.url.startswith("http") and
            not r.url.startswith(url+"/") else None)
    page.set_default_timeout(7000)
    page.goto(url+"/proof")
    q=page.locator
    old=json.loads(path.read_bytes())["details"][0]
    q("#maskEdit").click()
    button=q('[data-plan="dust"]')
    expect(button).to_be_visible()
    button.click()
    expect(q("#maskReport")).to_contain_text("12 个像素变化")
    q("#repairPair").click()
    expect(q(".repairBefore")).to_be_visible()
    if screens:
        screens.mkdir(parents=True,exist_ok=True)
        page.screenshot(path=screens/"proposal.png")
    q("#maskUndo").click()
    expect(q("#maskSave")).to_be_disabled()
    q("#maskRedo").click()
    expect(q("#maskSave")).to_be_enabled()
    assert json.loads(path.read_bytes())["details"][0]==old
    q("#maskSave").click()
    expect(q(".maskEditor")).to_have_count(0)
    current=json.loads(path.read_bytes())["details"][0]
    assert current["图标"]!=old["图标"] and (path.parent/old["图标"]).is_file()
    q("#maskEdit").click()
    expect(button).to_have_count(0)
    page.once("dialog",lambda dialog:dialog.accept())
    q("#maskRevert").click()
    expect(q(".maskEditor")).to_have_count(0)
    assert json.loads(path.read_bytes())["details"][0]==old
    assert not errors,errors
    print("PASS local icon comparison, preview, undo and redo, publish and revert",flush=True)


def main():
    from playwright.sync_api import sync_playwright
    parser=argparse.ArgumentParser()
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--screenshots",type=Path)
    args=parser.parse_args()
    location=args.app.resolve()
    worker=location/"runtime/venv/Scripts/python.exe"
    helper=Path(__file__).with_name("verify_recording_ui.py")
    with tempfile.TemporaryDirectory(prefix="Cutout-frames ") as name:
        root=Path(name).resolve()
        server=subprocess.Popen([worker,"-I","-B","-X","utf8",helper,"--app",location,"--serve",root],
                                stdout=subprocess.PIPE)
        try:
            url="http://127.0.0.1:"+str(int(server.stdout.readline()))
            with sync_playwright() as pw:
                browser=pw.chromium.launch(channel="msedge",headless=True)
                try:
                    check(browser.new_page(viewport={"width":1000,"height":680}),url,root,args.screenshots)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=="__main__":
    main()
