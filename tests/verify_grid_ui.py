"""Exercise grid selection in Edge against an isolated local service and generated fixtures."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_recording_ui import serve


def exercise(browser,url,root,screens):
    from PIL import Image, ImageDraw, PngImagePlugin
    from playwright.sync_api import expect
    page=browser.new_page(viewport={"width":1250,"height":810})
    page.set_default_timeout(8000)
    external,errors,writes=[],[],[]
    def observe(req):
        if req.url.startswith("http") and not req.url.startswith(url+"/"):external.append(req.url)
        if req.url.endswith("/api/grid/import"):writes.append(req)
    page.on("request",observe)
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    def shot(name):
        if screens:page.screenshot(path=screens/(name+".png"))
    def choose(file):
        with page.expect_file_chooser() as picker:
            page.locator("#tilesOpen").click()
        picker.value.set_files(file)
        expect(page.locator("#tilesDialog")).to_be_visible()
    def queue():return page.request.get(url+"/api/images").json()
    def spin(name,value):page.locator("#tiles"+name).fill(str(value))
    def corners(which,rect):
        page.locator("#tiles"+which).click()
        for name,n in zip(("X0","Y0","X1","Y1"),rect):
            spin(name,n)
    def drag(rect,reverse=False):
        view=page.locator("#tilesView").bounding_box()
        def move(x,y):
            page.mouse.move(view["x"]+view["width"]*x/900,view["y"]+view["height"]*y/600,steps=4)
        a,b=rect[:2],rect[2:]
        if reverse:a,b=b,a
        move(*a)
        expect(page.locator("#tilesZoom")).to_be_visible()
        page.mouse.down()
        move(*b)
        page.mouse.up()
    page.goto(url)
    assert queue()==[]
    broken=root/"not_an_image.png"
    broken.write_bytes(b'not a picture')
    choose(broken)
    expect(page.locator("#tilesStatus")).to_contain_text("PNG")
    expect(page.locator("#tilesAdd")).to_be_disabled()
    page.keyboard.press("Escape")
    sample=root/"unshared original.png"
    im=Image.new("RGB",(900,600),"#13303b")
    draw=ImageDraw.Draw(im)
    draw.text((12,8),"PRIVATE-OUTSIDE-ALL-CROPS")
    rects=[]
    for i in range(24):
        x,y=142+i%6*104,102+i//6*104
        rects.append((x,y,x+90,y+90))
        draw.rectangle((x,y,x+89,y+89),fill="#fbefd9")
        if i==1:continue
        draw.rectangle((x,y,x+89,y+89),outline="#09716e",width=3)
        if i==3:
            draw.arc((x+30,y+18,x+59,y+49),180,360,fill="#774422",width=4)
            draw.rectangle((x+25,y+34,x+65,y+65),fill="#774422")
            continue
        color=["#ea7f36","#37a5aa","#d45156","#5a7ba3"][i%4]
        shape=[draw.ellipse,draw.rounded_rectangle][i%2]
        shape((x+14,y+13,x+74,y+71),fill=color)
        draw.line((x+36,y+29,x+36,y+49,x+52,y+38),fill="#ffffff",width=4)
        draw.text((x+65,y+73),str(10+i),fill="#292929")
    info=PngImagePlugin.PngInfo()
    info.add_text("Comment","NOT-FOR-IMPORT")
    im.save(sample,pnginfo=info)
    before=hashlib.sha256(sample.read_bytes()).digest()
    choose(sample)
    expect(page.locator("#tilesPreview")).to_be_enabled()
    drag(rects[0])
    expect(page.locator("#tilesLast")).to_have_attribute("aria-pressed","true")
    drag(rects[-1],True)
    for name,n in zip(("X0","Y0","X1","Y1"),rects[-1]):
        assert abs(int(page.locator("#tiles"+name).input_value())-n)<=2
    spin("Cols",9)
    page.locator("#tilesPreview").click()
    expect(page.locator("#tilesStatus")).to_contain_text("重叠")
    spin("Cols",6)
    corners("First",rects[0])
    corners("Last",rects[-1])
    shot("grid")
    page.locator("#tilesPreview").click()
    cells=page.locator(".tilesItem")
    expect(cells).to_have_count(24)
    expect(cells.nth(1)).to_be_disabled()
    expect(page.locator("#tilesAdd")).to_be_disabled()
    cells.nth(0).click()
    cells.nth(2).click(modifiers=["Shift"])
    expect(page.locator("#tilesAdd")).to_contain_text("2")
    page.locator("#tilesEdit").click()
    page.locator("#tilesPreview").click()
    expect(page.locator("#tilesAdd")).to_be_disabled()
    cells.nth(0).click()
    page.locator("#tilesClose").click()
    assert not writes and queue()==[]
    choose(sample)
    expect(page.locator("#tilesPreview")).to_be_enabled()
    corners("First",rects[0])
    corners("Last",rects[-1])
    page.locator("#tilesPreview").click()
    view=page.locator("#tilesView").bounding_box()
    for i in (23,1,0):
        x,y=rects[i][:2]
        page.mouse.click(view["x"]+view["width"]*(x+45)/900,view["y"]+view["height"]*(y+45)/600)
    expect(cells.nth(1)).to_have_attribute("aria-pressed","false")
    cells.nth(2).click()
    expect(page.locator("#tilesAdd")).to_contain_text("3")
    for width,height in [(1250,810),(840,630)]:
        page.set_viewport_size({"width":width,"height":height})
        expect(page.locator("#tilesAdd")).to_be_in_viewport(ratio=1)
        for item in ("#tilesDialog",".tilesBody","#tilesList"):
            assert page.locator(item).evaluate("e=>e.scrollWidth<=e.clientWidth+1"),item
        shot("preview-"+str(width))
    assert queue()==[] and not writes
    page.locator("#tilesAdd").click()
    expect(page.locator("#tilesDialog")).not_to_be_visible()
    files=queue()
    assert len(files)==3 and len(writes)==1 and not external and not errors,(len(files),external,errors)
    for file,i in zip(files,(0,2,23)):
        p=Path(file["source"]).resolve()
        assert p.is_relative_to(root/"out/uploads") and file["tpl"]=="single"
        with Image.open(p)as tile:
            assert tile.size==(90,90) and tile.mode=="RGBA"
            assert tile.tobytes()==im.crop(rects[i]).convert("RGBA").tobytes()
            assert "NOT-FOR-IMPORT" not in str(tile.info)
            assert tile.info["CutoutLab.Grid"]==f"v1 {rects[i][0]} {rects[i][1]} 90 90"
    assert before==hashlib.sha256(sample.read_bytes()).digest()
    assert len(list((root/"out/uploads").rglob("*.png")))==3
    print("PASS bad input, forward/reverse drags, zoom, overlap, disabled empty, selection reset, cancel, two viewports")
    print("PASS 3 crops exact and ordered, no source metadata, original unchanged, no outside requests")
    page.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--python",type=Path)
    parser.add_argument("--serve",type=Path)
    parser.add_argument("--screenshots",type=Path)
    opt=parser.parse_args()
    location=opt.app.resolve()
    if opt.serve:
        serve(location,opt.serve)
        return
    from playwright.sync_api import sync_playwright
    if opt.screenshots:opt.screenshots.mkdir(parents=True,exist_ok=True)
    worker=opt.python or location/"runtime/venv/Scripts/python.exe"
    with tempfile.TemporaryDirectory(prefix="Cutout-frames ") as name:
        name=str(Path(name).resolve(strict=True))
        server=subprocess.Popen([str(worker),"-I","-B","-X","utf8",str(Path(__file__).resolve()),
                                 "--app",str(location),"--serve",name],stdout=subprocess.PIPE)
        try:
            url="http://127.0.0.1:"+str(int(server.stdout.readline()))
            with sync_playwright() as pw:
                browser=pw.chromium.launch(channel="msedge",headless=True)
                try:
                    exercise(browser,url,Path(name),opt.screenshots)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=="__main__":
    main()
