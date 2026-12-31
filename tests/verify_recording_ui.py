"""Opt-in Edge integration. Generate a silent local clip, never use a user's video."""
import argparse
import base64
import io
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def clip(root, mp4):
    from PIL import Image, ImageDraw, ImageFont
    file = root/("本机 试验.mp4" if mp4 else "本机 试验.webm")
    encoder = ["libx264","-preset","veryfast"] if mp4 else ["libvpx-vp9","-speed","4","-b:v","0"]
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 30)
    def picture(k, shift=0):
        p = Image.new("RGB", (960, 540), "#e4f2ed")
        pen = ImageDraw.Draw(p)
        pen.rectangle((0, 0, 959, 86), fill="#236b66")
        pen.text((46, 20), ("不在选区", "珊瑚鱼　·　基础资料", "珊瑚鱼　·　科普资料", "蓝色小鱼　·　基础资料")[k],
                 fill="white", font=font)
        pen.rounded_rectangle((55, 130, 450, 435), 18, fill="#ffffff")
        for i in range(5):
            top = 155 + i*57-shift
            pen.rectangle((520, top, 875-25*(i%3), top+11), fill="#659a91")
        color=["#ffdc53", "#e77b43", "#e77b43", "#2380c1"][k]
        pen.polygon([(175,280),(104,221),(104,343)], fill=color)
        pen.ellipse((157,190,391,370), fill=color)
        pen.ellipse((306,232,334,260), fill="#0b1f28")
        pen.rectangle((480, 422, 520, 462), fill=["#ffffff","#ff0000","#00ff00","#0000ff"][k])
        return p.tobytes()
    pages=[picture(i) for i in range(4)]
    # 0–1 and 7–8 are excluded, scrolling between the first two full stops.
    parts=[(pages[0],10),(pages[1],15)]
    parts.extend((picture(1, 9*(i+1)),1) for i in range(10))
    parts.extend([(pages[2],15),(bytes(960*540*3),5),(pages[3],15),(pages[0],10)])
    media=b"".join(frame*count for frame,count in parts)
    subprocess.run(["ffmpeg","-v","error","-nostdin","-f","rawvideo","-pix_fmt","rgb24",
                    "-s","960x540","-r","10","-i","pipe:0","-an","-c:v",*encoder,
                    "-pix_fmt","yuv420p","-threads","2","-crf","24",str(file)],
                   input=media, check=True, timeout=70)
    return file


def serve(location, root):
    assert root.name.startswith("Cutout-frames ") and root.is_dir()
    out=root/"out"
    out.mkdir()
    sys.path.insert(0,str(location))
    sys.path.insert(0,str(location/"src"))
    import game_spaces
    # cutout reads calibration at import time. Use the fixture before the
    # first app import, even if a desktop window has its own saved boxes.
    game_spaces.HOME=root.resolve()
    from gui import app
    from werkzeug.serving import make_server
    import dataset
    import proofdata
    assert Path(app.__file__).resolve().is_relative_to(location)
    app.ROOT=root
    app.CONFIG=out/"gui_config.json"
    app.LOGFILE=out/"gui.log"
    app.NCFG=out/"notify_config.json"
    app.SAVED=out/"gui"
    app.UPLOADS=out/"uploads"
    app.INBOX=root/"inbox"
    # All local deliveries in these fixtures must stay inside the temporary profile.
    from gui import library_api
    library_api.downloads=lambda:out
    dataset.DATA=proofdata.DATA=out/"wiki_data"
    dataset.HIST=dataset.DATA/"_history"
    proofdata.CORR=dataset.DATA/"corrections.json"
    app.publish_inputs([])
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    service=make_server("127.0.0.1",0,app.app,threaded=True)
    print(service.server_port,flush=True)
    service.serve_forever()


def exercise(browser,url,root,screens,mp4):
    from PIL import Image
    from playwright.sync_api import expect
    sample=clip(root,mp4)
    original=hashlib.sha256(sample.read_bytes()).hexdigest()
    page=browser.new_page(viewport={"width":1250,"height":810})
    errors,external,uploads=[],[],[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    def observe(req):
        if req.url.startswith("http") and not req.url.startswith(url+"/"):external.append(req.url)
        if req.url.endswith("/api/upload"):uploads.append(req)
    page.on("request", observe)
    page.set_default_timeout(14000)
    def screen(label):
        if screens:page.screenshot(path=screens/(label+".png"))
    page.goto(url)
    screen("opening")
    def choose(file):
        with page.expect_file_chooser() as picker:
            page.locator("#recordingOpen").click()
        picker.value.set_files(file)
        expect(page.locator("#recordingDialog")).to_be_visible()
    def open_clip():
        choose(sample)
        expect(page.locator("#recScan")).to_be_enabled()
        page.locator("#recFrom").fill("1")
        page.locator("#recTo").fill("7")
    def candidates():
        return page.locator("#recList .recItem")
    def queue():return page.request.get(url+"/api/images").json()
    assert queue()==[]
    broken=root/"错误.webm"
    broken.write_bytes(b"not a video")
    choose(broken)
    expect(page.locator("#recStatus")).to_contain_text("无法读取")
    page.keyboard.press("Escape")
    open_clip()
    page.locator("#recTo").fill("15")
    page.locator("#recScan").click()
    expect(page.locator("#recStatus")).to_contain_text("有效")
    page.locator("#recTo").fill("7")
    page.locator("#recScan").click()
    page.locator("#recStop").click()
    expect(page.locator("#recStatus")).to_contain_text("已停止")
    # Startup creates an empty uploads directory, cancellation must leave it empty.
    assert queue()==[] and not uploads and not any((root/"out/uploads").iterdir())
    page.locator("#recClose").click()
    open_clip()
    started=time.monotonic()
    page.locator("#recScan").click()
    expect(page.locator("#recBusy")).to_be_hidden(timeout=60000)
    print("scan",round(time.monotonic()-started,2),"s",page.locator("#recStatus").inner_text(),
          page.locator(".recStamp").all_text_contents(),flush=True)
    expect(page.locator("#recGap")).to_be_visible()
    page.locator("#recGap").click()
    expect(page.locator("#recStatus")).to_contain_text("片段 1 / 1")
    expect(page.locator("#recTime")).to_have_text("00:00:03.000")
    screen("holds")
    expect(candidates()).to_have_count(3)
    expect(page.locator("#recAdd")).to_be_disabled()
    for size in [(1250,810),(840,630)]:
        page.set_viewport_size({"width":size[0],"height":size[1]})
        for item in ("#recordingDialog",".recBody",".recLeft","#recList"):
            assert page.locator(item).evaluate("e=>e.scrollWidth<=e.clientWidth+1"),item
        expect(page.locator("#recAdd")).to_be_in_viewport(ratio=1)
    page.locator("#recFrom").fill("3.5")
    page.locator("#recFrom").blur()
    expect(page.locator("#recGap")).to_be_hidden()
    page.locator("#recFrom").fill("1")
    page.locator("#recFrom").blur()
    page.locator("#recAll").click()
    page.locator("#recTo").fill("5")
    page.locator("#recTo").blur()
    expect(candidates().nth(2)).to_contain_text("范围外")
    expect(candidates().nth(2).locator("input")).to_be_disabled()
    expect(candidates().nth(2).locator("input")).not_to_be_checked()
    page.locator("#recTo").fill("7")
    page.locator("#recTo").blur()
    candidates().nth(2).locator("input").check()
    candidates().nth(1).locator('input').uncheck()
    expect(page.locator("#recAdd")).to_contain_text("2")
    expected={}
    for idx in (2,0):
        candidates().nth(idx).locator("button").click()
        expect(page.locator("#recTime")).to_have_text(page.locator(".recStamp").nth(idx).text_content())
        stamp=page.locator(".recStamp").nth(idx).text_content().replace(":","-")
        content=page.locator("#recVideo").evaluate("""v=>{
            const c=document.createElement('canvas');c.width=v.videoWidth;c.height=v.videoHeight;
            c.getContext('2d').drawImage(v,0,0);return c.toDataURL('image/png').split(',')[1];
        }""")
        with Image.open(io.BytesIO(base64.b64decode(content))) as im:
            expected["录屏-"+stamp+".png"]=im.convert("RGBA").tobytes()
    page.locator("#recKeep").click()
    expect(page.locator("#recStatus")).to_contain_text("已保留")
    expect(candidates()).to_have_count(3)
    screen("selected")
    assert not uploads and queue()==[]
    # One changed full-size pixel, invisible to the reduced preview, must stop all writes.
    page.evaluate("""()=>{
        const proto=CanvasRenderingContext2D.prototype;
        const draw=proto.drawImage;
        proto.drawImage=function(...args){
            draw.apply(this,args);
            if(this.canvas.width===960){
                this.fillStyle='#ff00ff';this.fillRect(0,0,1,1);
                proto.drawImage=draw;
            }
        };
    }""")
    page.locator("#recAdd").click()
    expect(page.locator("#recStatus")).to_contain_text("原尺寸画面与预览不一致")
    assert not uploads and queue()==[]
    page.locator("#recAdd").click()
    expect(page.locator("#recordingDialog")).not_to_be_visible()
    assert len(uploads)==1 and not external and not errors,(len(uploads),external,errors)
    boost=page.locator("#fastCpu")
    expect(boost).to_be_enabled()
    expect(boost).not_to_be_checked()
    fast = page.locator("#fastOcr")
    note = page.locator("#ocrEstimate")
    expect(fast).not_to_be_checked()
    expect(note).to_be_hidden()
    fast.check()
    expect(note).to_contain_text("启动时复核")
    dual=page.locator("#dualOcr")
    expect(dual).not_to_be_checked()
    for toggle in ("#deferPages","#reuseSubject"):
        dual.check()
        page.locator(toggle).check()
        expect(dual).not_to_be_checked()
        expect(dual).to_be_hidden()
        page.locator(toggle).uncheck()
        expect(dual).to_be_visible()
    dual.check()
    fast.uncheck()
    expect(dual).not_to_be_checked()
    expect(dual).to_be_hidden()
    fast.check()
    dual.check()
    screen("setup")
    page.locator("#runMode").select_option("assisted")
    expect(fast).not_to_be_checked()
    expect(dual).not_to_be_checked()
    expect(dual).to_be_hidden()
    expect(note).to_be_hidden()
    page.locator("#runMode").select_option("auto")
    expect(note).to_be_hidden()
    print("PASS OCR preview, no persistent opt-in, mode reset", flush=True)
    for control,option,normal in (("#mode","single_u2","single_ben2"),("#runMode","manual","auto"),
                                  ("#runMode","assisted","auto")):
        boost.check()
        page.locator(control).select_option(option)
        expect(boost).to_be_disabled()
        expect(boost).not_to_be_checked()
        page.locator(control).select_option(normal)
        expect(boost).to_be_enabled()
        expect(boost).not_to_be_checked()
    files=queue()
    assert len(files)==2,files
    for i,item in enumerate(files):
        path=Path(item["source"]).resolve()
        assert path.is_relative_to(root/"out/uploads") and path.name.startswith("录屏-")
        with Image.open(path) as im:
            assert im.size==(960,540) and im.format=="PNG"
            pixel=im.getpixel((500,440))
            # YUV video conversion can shift RGB values. Check the page marker,
            # then require every decoded preview pixel to equal the exported one.
            assert pixel[2*i]>220 and max(pixel[k] for k in range(3) if k!=2*i)<48,pixel
            assert im.convert("RGBA").tobytes()==expected[path.name]
    assert not list((root/"out").rglob("*"+sample.suffix))
    assert not (root/"out/wiki_data/_raw.json").exists()
    assert hashlib.sha256(sample.read_bytes()).hexdigest()==original
    print("PASS bad input, cancellation, private range, 3 stable pages, manual frame, range narrowed, unselected skipped, 2 pixel-exact PNGs, no network outside app",flush=True)
    page.close()


def exercise_museum(browser, url, root, mp4, screens):
    """Two groups of mock pages. Only the title and text hold still."""
    from PIL import Image, ImageDraw
    from playwright.sync_api import expect
    clip_path=root/("mock.mp4" if mp4 else "mock.webm")
    encoder=["libx264","-preset","veryfast"] if mp4 else ["libvpx-vp9","-speed","4","-b:v","0"]
    def sequence():
        for k in range(20):
            for n in range(4):
                p=Image.new("RGB",(192,108),"#8fb9c6")
                pen=ImageDraw.Draw(p)
                pen.rectangle((47+n*6,25,120+n*6,68),fill="#cf6128")
                x=12 if k%2==0 else 57
                pen.rectangle((x,76,x+20,80),fill="white")
                for i in range(12,37,2):
                    pen.line((i,9,i,13),fill="white")
                for j in range(5):
                    if k & (1<<j):
                        pen.rectangle((12+6*j,4,15+6*j,6),fill="black")
                if k==19:
                    pen.rectangle((177,24,188,36),fill="#301a09")
                if k!=8:
                    for j in range(96 if k%2==0 else 91,102,3):
                        pen.line((12,j,88,j),fill="#26494c")
                yield p.resize((576,324),Image.Resampling.NEAREST).tobytes()
    subprocess.run(["ffmpeg","-v","error","-nostdin","-f","rawvideo","-pix_fmt","rgb24",
                    "-s","576x324","-r","4","-i","pipe:0","-an","-c:v",*encoder,
                    "-pix_fmt","yuv420p","-threads","2","-crf","18",str(clip_path)],
                   input=b"".join(sequence()),check=True,timeout=70)
    page=browser.new_page(viewport={"width":960,"height":720})
    errors,external=[],[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    def observe(req):
        if req.url.startswith("http") and not req.url.startswith(url+"/"):external.append(req.url)
    page.on("request",observe)
    page.goto(url)
    with page.expect_file_chooser() as picker:
        page.locator("#recordingOpen").click()
    picker.value.set_files(clip_path)
    mode=page.locator("#recMuseum")
    expect(mode).not_to_be_checked()
    mode.check()
    page.locator("#recTo").fill("3")
    page.locator("#recEnd").click()
    expect(page.locator("#recTo")).to_have_value("20")
    # Interrupt in the middle of a hold and verify that resume starts there.
    page.evaluate("""()=>{
        const v=document.getElementById('recVideo');
        window.scanTimes=[];
        function tick(){
            window.scanTimes.push(v.currentTime);
            if(window.scanTimes.length===12){
                document.getElementById('recStop').click();
                v.removeEventListener('seeked',tick);
            }
        }
        v.addEventListener('seeked',tick);
    }""")
    page.locator("#recScan").click()
    expect(page.locator("#recStatus")).to_contain_text("已停止")
    expect(page.locator("#recScan")).to_contain_text("继续分析")
    page.locator("#recFrom").fill("1")
    page.locator("#recFrom").blur()
    expect(page.locator("#recScan")).not_to_contain_text("继续分析")
    page.locator("#recFrom").fill("0")
    page.locator("#recFrom").blur()
    expect(page.locator("#recScan")).to_contain_text("继续分析")
    # Save an incomplete analysis even before the first candidate list is shown.
    import json
    paused=root/"pause.json"
    q=page.locator
    expect(q("#recSave")).to_be_enabled()
    expect(q("#recSave")).to_have_text("保存暂停进度")
    with page.expect_download() as transfer:
        q("#recSave").click()
    transfer.value.save_as(paused)
    state=json.loads(paused.read_bytes())
    assert state["version"]==2 and state["frames"]==[] and state["scan"]["active"]
    assert state["scan"]["offset"]==11
    assert all(k not in paused.read_text("utf8") for k in ("mock","rgba","blob:","image/","thumb","file:"))
    initial=page.request.get(url+"/api/images").json()
    q("#recClose").click()
    page.reload()
    with page.expect_file_chooser() as picker:
        q("#recordingOpen").click()
    picker.value.set_files(clip_path)
    expect(q("#recLoad")).to_be_enabled()
    altered=root/"edited.json"
    state["scan"]["offset"]=100000
    altered.write_text(json.dumps(state),"utf8")
    q("#recFile").set_input_files(altered)
    expect(q("#recStatus")).to_contain_text("暂停位置无效")
    state=json.loads(paused.read_bytes())
    state["scan"]["pages"][0]["improved"]=not state["scan"]["pages"][0]["improved"]
    altered.write_text(json.dumps(state),"utf8")
    q("#recFile").set_input_files(altered)
    expect(q("#recStatus")).to_contain_text("暂停进度内容已变化")
    expect(q("#recScan")).not_to_contain_text("继续分析")
    q("#recFile").set_input_files(paused)
    expect(q("#recStatus")).to_contain_text("已恢复暂停位置")
    expect(mode).to_be_checked()
    expect(q("#recScan")).to_contain_text("继续分析")
    expect(q(".recItem")).to_have_count(0)
    assert page.request.get(url+"/api/images").json()==initial
    print("PASS saved an interrupted scan, refused edit and reopened without queuing",flush=True)
    page.evaluate("""()=>{
        const v=document.getElementById('recVideo');
        v.addEventListener('seeked',()=>window.resumedAt=v.currentTime,{once:true});
    }""")
    page.locator("#recScan").click()
    expect(page.locator("#recBusy")).to_be_hidden(timeout=30000)
    items=page.locator(".recItem")
    expect(items).to_have_count(19)
    expect(items.first).to_contain_text("基础")
    expect(items.nth(1)).to_contain_text("科普")
    warned=items.filter(has_text="疑似通知")
    expect(warned).to_have_count(1)
    expect(warned.locator("input")).to_be_disabled()
    expect(warned.locator("img")).to_have_count(0)
    expect(warned.locator(".recThumb")).to_have_text("回看")
    expect(page.locator("#recAdd")).to_be_disabled()
    def queue():return page.request.get(url+"/api/images").json()
    before=len(queue())
    assert page.evaluate("window.resumedAt>=2.625")
    expect(page.locator(".recGroup")).to_have_count(19)
    page.locator("#recIssue").click()
    expect(page.locator("#recStatus")).to_contain_text("疑似通知")
    expect(warned).to_have_class("recItem recTarget")
    alt=items.filter(has=page.locator(".recAlt")).first
    original=alt.locator("input").get_attribute("id")
    alt.locator("input").check()
    alt.locator(".recAlt").click()
    expect(alt.locator(".recAlt")).to_have_text("还原主帧")
    expect(alt.locator("input")).not_to_be_checked()
    assert original!=alt.locator("input").get_attribute("id")
    alt.locator(".recAlt").click()
    expect(alt.locator("input")).to_have_attribute("id",original)
    page.locator("#recAll").click()
    items.first.locator("input").uncheck()
    page.set_viewport_size({"width":840,"height":630})
    expect(page.locator("#recSave")).to_be_in_viewport(ratio=1)
    with page.expect_download() as transfer:
        page.locator("#recSave").click()
    save=root/"progress.json"
    transfer.value.save_as(save)
    import json
    state=json.loads(save.read_bytes())
    assert len(state["frames"])==19 and "mock" not in save.read_text("utf8")
    assert state["frames"][0]["excluded"] and sum(x["warning"] for x in state["frames"])==1
    assert len(queue())==before
    page.locator("#recClose").click()
    page.reload()
    with page.expect_file_chooser() as picker:
        page.locator("#recordingOpen").click()
    picker.value.set_files(clip_path)
    expect(page.locator("#recLoad")).to_be_enabled()
    def load(path):
        with page.expect_file_chooser() as pick:
            page.locator("#recLoad").click()
        pick.value.set_files(path)
        expect(page.locator("#recBusy")).to_be_hidden(timeout=15000)
    changed=root/"mismatch.json"
    changed.write_text(json.dumps({**state,"source":"0"*64}),encoding="utf8")
    load(changed)
    expect(page.locator("#recStatus")).to_contain_text("录屏内容已变")
    expect(items).to_have_count(0)
    state["frames"][-1]["digest"]="0"*64
    changed.write_text(json.dumps(state),encoding="utf8")
    load(changed)
    expect(page.locator("#recStatus")).to_contain_text("画面与原进度不一致")
    expect(items).to_have_count(0)
    load(save)
    expect(page.locator("#recStatus")).to_contain_text("已恢复 19 张")
    expect(mode).to_be_checked()
    expect(page.locator(".recItem input:checked")).to_have_count(15)
    expect(items.first).to_contain_text("已排除")
    expect(warned.locator("input")).to_be_disabled()
    assert len(queue())==before
    page.locator("#recClose").click()
    with page.expect_file_chooser() as picker:
        page.locator("#recordingOpen").click()
    picker.value.set_files(clip_path)
    mode.check()
    page.locator("#recEnd").click()
    page.locator("#recScan").click()
    expect(page.locator("#recBusy")).to_be_hidden(timeout=30000)
    expect(page.locator(".recItem input:checked")).to_have_count(0)
    print("PASS pause across hold, range change, warning priority, alternative, progress reload, "
          "wrong source and frame mismatch, no implicit writes",flush=True)
    page.locator("#recAll").click()
    expect(page.locator(".recItem input:checked")).to_have_count(16)
    items.first.locator("input").uncheck()
    page.locator("#recAdd").click()
    expect(items).to_have_count(4,timeout=15000)
    assert len(queue())==before+15
    page.locator("#recAll").click()
    expect(items.first.locator("input")).not_to_be_checked()
    expect(page.locator(".recItem input:checked")).to_have_count(2)
    page.locator("#recAdd").click()
    expect(items).to_have_count(2,timeout=15000)
    expect(warned.locator("input")).to_be_disabled()
    assert len(queue())==before+17
    assert not errors and not external
    page.locator("#recClose").click()

    def select_all():
        with page.expect_file_chooser() as picker:
            page.locator("#recordingOpen").click()
        picker.value.set_files(clip_path)
        mode.check()
        page.locator("#recScan").click()
        expect(items).to_have_count(19)
        expect(page.locator(".recItem input:checked")).to_have_count(0)
        page.locator("#recSelectAll").click()
        expect(page.locator(".recItem input:checked")).to_have_count(18)
        expect(warned.locator("input")).not_to_be_checked()
        expect(page.locator("#recAdd")).to_contain_text("分批加入")

    select_all()
    items.first.locator("input").uncheck()
    page.locator("#recAll").click()
    page.locator("#recScan").click()
    expect(page.locator("#recBusy")).to_be_hidden(timeout=30000)
    page.locator("#recSelectAll").click()
    expect(items.first.locator("input")).not_to_be_checked()
    expect(page.locator(".recItem input:checked")).to_have_count(17)
    names=["录屏-"+s.replace(":","-")+".png" for s in
           items.locator("input:checked + button + label .recStamp").all_text_contents()]
    assert len(names)==17
    page.set_viewport_size({"width":840,"height":630})
    expect(page.locator("#recAdd")).to_be_in_viewport(ratio=1)
    for selector in (".recRight","#recordingDialog","#recList"):
        assert page.locator(selector).evaluate("e=>e.scrollWidth<=e.clientWidth+1"),selector
    if screens:page.screenshot(path=screens/"museum-batches.png")
    # Stop as a real group is being acknowledged, then resume with the tail only.
    page.evaluate("""()=>{
        const original=window.fetch;
        window.fetch=async (...args)=>{
            const result=await original(...args);
            if(args[0]==='/api/upload'){
                window.fetch=original;
                const stop=document.getElementById('recStop');
                if(stop.hidden||!document.getElementById('recClose').disabled)throw Error('posting controls');
                stop.click();
            }
            return result;
        };
    }""")
    before=len(queue())
    page.locator("#recAdd").click()
    expect(page.locator("#recStatus")).to_contain_text("已停止",timeout=15000)
    expect(items).to_have_count(3)
    expect(page.locator(".recItem input:checked")).to_have_count(1)
    assert len(queue())==before+16
    page.locator("#recAdd").click()
    expect(items).to_have_count(2)
    assert [Path(row["source"]).name for row in queue()[before:]]==names
    page.locator("#recClose").click()

    # Ambiguous writes must never trigger the next batch or an automatic retry.
    for partial in (True,False):
        select_all()
        attempts=[]
        def interrupt(route):
            attempts.append(route.request.url)
            if partial:
                route.fulfill(json={"added":3,"errors":["test partial"]})
            else:
                # The local service has already committed. Lose only its reply.
                assert route.fetch().ok
                route.abort()
        page.route("**/api/upload",interrupt)
        page.locator("#recAdd").click()
        expect(page.locator("#recordingDialog")).not_to_be_visible(timeout=15000)
        expect(page.locator("#inputWarnings")).to_contain_text("3 / 16" if partial else "未收到")
        total=before+17+(0 if partial else 16)
        assert len(attempts)==1 and len(queue())==total
        expect(page.locator("#count")).to_have_text(f"共 {total} 张",timeout=3000)
        page.unroute("**/api/upload",interrupt)
    # A fully synthetic short-stop panel. Both tabs last two samples each.
    # Reject a rapid tab change, and an unreadable stop.
    short=root/("short.mp4" if mp4 else "short.webm")
    seq=list(sequence())
    frames=seq[:2]+seq[4:6]+[seq[12],seq[16]]+seq[32:34]+seq[76:78]
    subprocess.run(["ffmpeg","-v","error","-nostdin","-f","rawvideo","-pix_fmt","rgb24",
                    "-s","576x324","-r","4","-i","pipe:0","-an","-c:v",*encoder,
                    "-pix_fmt","yuv420p","-threads","2","-crf","18",str(short)],
                   input=b"".join(frames),check=True,timeout=70)
    initial=queue()
    with page.expect_file_chooser() as prompt:
        page.locator("#recordingOpen").click()
    prompt.value.set_files(short)
    mode.check()
    q("#recScan").click()
    expect(q("#recBusy")).to_be_hidden(timeout=15000)
    expect(items).to_have_count(3)
    expect(items.nth(0)).to_contain_text("基础 · 短停待核")
    expect(items.nth(1)).to_contain_text("科普 · 短停待核")
    expect(items.nth(2).locator("input")).to_be_disabled()
    expect(q("#recAdd")).to_be_disabled()
    assert queue()==initial
    print("PASS rapid basic and education holds, tab transition, empty and obstructed frames",flush=True)
    assert not errors and not external,(errors,external)
    page.close()
    print("PASS museum moving subjects, 19 proposals, explicit exclusion and notification withheld, "
          "stop at 16, resume one, partial and missing receipts, refresh committed queue",flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--python",type=Path)
    parser.add_argument("--serve",type=Path)
    parser.add_argument("--screenshots",type=Path)
    parser.add_argument("--mp4", action="store_true", help="Use H.264 MP4 instead of VP9 WebM")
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
                    exercise(browser,url,Path(name),opt.screenshots,opt.mp4)
                    exercise_museum(browser,url,Path(name),opt.mp4,opt.screenshots)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=="__main__":
    main()
