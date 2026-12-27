"""Run an actual local browser against disposable layout copies and synthetic pictures."""
import argparse
import json
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_recording_ui import serve


def exercise(browser, url, root, screens=None):
    from PIL import Image, ImageDraw
    from playwright.sync_api import expect

    page = browser.new_page(viewport={"width":1280, "height":900})
    page.set_default_timeout(8000)
    errors, external, changes = [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def observe(r):
        if r.url.startswith("http") and not r.url.startswith(url+"/"):
            external.append(r.url)
        if "/api/calib" in r.url and r.method == "POST":
            changes.append(r.url)
    page.on("request", observe)
    page.goto(url)
    original = dict((p.name, p.read_bytes()) for p in (root/"templates").glob("*.json"))
    files = {}
    for w in (1920, 2560, 3840):
        im = Image.new("RGB", (w, w*9//16), "#cce5fa")
        draw = ImageDraw.Draw(im)
        for rect in [[507,297,725,515], [740,300,1500,700]]:
            draw.rectangle(tuple(round(a*w/1920) for a in rect),outline="#073255",width=4)
        f = root/f"{w}.png"
        im.save(f)
        files[w] = f
    page.locator("#imageFiles").set_input_files(files[1920])
    page.locator("#calib").click()
    canvas = page.locator("#calCanvas")
    save = page.locator("#calSave")
    expect(canvas).to_be_visible()
    expect(save).to_be_disabled()
    coords = page.locator("#calCoords input")
    def values():
        return [int(coords.nth(i).input_value()) for i in range(4)]

    def commit():
        with page.expect_response(lambda r:r.url.endswith("/api/calibrate")) as reply:
            save.click()
        assert reply.value.ok,reply.value.text()
        expect(page.locator("#calMsg")).to_contain_text("已保存")
        expect(save).to_be_disabled()

    for vw,vh in [(1280,900),(840,630)]:
        page.set_viewport_size({"width":vw,"height":vh})
        for w in [1920,2560,3840]:
            page.locator("#calFile").set_input_files(files[w])
            expect(page.locator("#calSize")).to_contain_text(str(w)+" ×")
            expect(page.locator("#calReplace")).to_be_enabled()
            expected_base = page.request.get(url+"/api/template?tpl=B").json()["icon_box"]
            assert max(abs(a-round(b*w/1920)) for a,b in zip(values(),expected_base)) <= 1
            expect(save).to_be_disabled()
            b = canvas.bounding_box()
            reference = [507,297,725,515] if w!=2560 else [497,287,715,505]
            x,y,r,bottom = reference

            def point(px,py):
                return round(b["x"]+b["width"]*px/1920),round(b["y"]+b["height"]*py/1080)
            begin,end = point(x,y),point(r,bottom)
            if vw==840:
                begin,end = end,begin
            page.mouse.move(*begin)
            page.mouse.down()
            page.mouse.move(*end,steps=10)
            page.mouse.up()
            observed = values()
            expected = [round(a*w/1920) for a in reference]
            delta = max(abs(a-b) for a,b in zip(observed,expected))
            assert delta <= 1 + w/b["width"] + w/3840,(w,observed,expected,b)
            print("drag",vw,w,"max error px",delta)
            for i,pixel in enumerate(expected):
                ctl = coords.nth(i)
                ctl.fill(str(pixel))
                ctl.press("Tab")
            assert max(abs(a-b) for a,b in zip(values(),expected)) <= 1
            if screens and w == 2560:
                screens.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=screens/f"cal-{vw}.png")
            if save.is_enabled():
                commit()
            active = page.request.get(url+"/api/template?tpl=B").json()
            assert active["icon_box"] == reference and active["ref_size"] == [1920,1080]
            assert active["desc_box"] == [740,300,1500,700]

    assert changes
    before = len(changes)
    page.locator("#calPrev").click()
    assert values()==[994,574,1430,1010]
    assert len(changes)==before
    commit()
    page.locator("#calDefault").click()
    commit()
    page.locator('[data-tpl="v0"]').click()
    expect(page.locator('[data-cal="crop_box"]')).to_be_visible()
    assert values()==[192,778,1766,1037]
    assert page.locator("#calModes button").count()==1
    page.locator('[data-tpl="v3"]').click()
    expect(page.locator('[data-cal="icon_box"]')).to_be_visible()
    assert page.locator("#calModes button").count()==1
    page.locator('[data-tpl="v1"]').click()
    expect(page.locator('[data-cal="desc_box"]')).to_be_visible()
    assert page.locator("#calModes button").count()==2
    page.locator("#calClose").click()
    expect(page.locator("#calibModal")).not_to_be_visible()
    assert all(r == url+"/api/calibrate" for r in changes)
    assert not errors and not external,(errors,external)
    assert original == {p.name:p.read_bytes() for p in (root/"templates").glob("*.json")}
    assert [p.name for p in (root/"out/calib").iterdir()]==["v2.json"]
    print("PASS 6 drags, original pixels, 4 layouts, previous/default, no sample upload or outside requests")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--python",type=Path)
    parser.add_argument("--serve",type=Path)
    parser.add_argument("--screenshots",type=Path)
    args = parser.parse_args()
    location = args.app.resolve()
    if args.serve:
        serve(location,args.serve)
        return
    from playwright.sync_api import sync_playwright
    worker = args.python or location/"runtime/venv/Scripts/python.exe"
    with tempfile.TemporaryDirectory(prefix="Cutout-frames ") as tmp:
        root = Path(tmp)
        shutil.copytree(location/"templates",root/"templates")
        proc = subprocess.Popen([str(worker),"-I","-B","-X","utf8",str(Path(__file__).resolve()),
                                 "--app",str(location),"--serve",tmp],stdout=subprocess.PIPE)
        try:
            url = "http://127.0.0.1:"+str(int(proc.stdout.readline()))
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge",headless=True)
                try:
                    exercise(browser,url,root,args.screenshots)
                finally:
                    browser.close()
        finally:
            proc.terminate()
            proc.wait(timeout=15)


if __name__ == "__main__":
    main()
