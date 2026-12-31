"""End-to-end manual templates check with generated data in an isolated game profile."""
import argparse
import json
from pathlib import Path
import tempfile
import subprocess
from playwright.sync_api import sync_playwright, expect


def run(url,root):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",headless=True)
        page=browser.new_page(viewport={"width":1080,"height":740})
        page.set_default_timeout(5000)
        errors=[]
        page.on("pageerror",lambda exc:errors.append(str(exc)))
        page.on("request",lambda r:errors.append('external')if r.url.startswith("http")and
                not r.url.startswith(url+"/")else None)
        from PIL import Image,ImageDraw,ImageFont
        from io import BytesIO
        page.set_default_timeout(10000)
        page.goto(url)
        q=page.locator
        q('#recipeOpen').click()
        expect(q('#recipePresets button')).to_have_count(6)
        q('[data-preset="new"]').click()
        samples=[]
        for i,(width,scale,dx) in enumerate([(640,1,0),(1280,2,0),(800,1,80)]):
            image=Image.new("RGB",(width,360*scale),"#eeeedd")
            pen=ImageDraw.Draw(image)
            pen.ellipse((100*scale+dx,100*scale,180*scale+dx,180*scale),fill="#4466aa")
            pen.text((260*scale+dx,80*scale),"银鱼",font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc',38*scale),fill='#111111')
            file=root/("image-"+str(i)+".png")
            image.save(file)
            samples.append(file)
        q('#recipePhotos').set_input_files(samples)
        stage=q('#recipeCanvas')
        expect(stage).to_be_visible()
        def drag(key,x,y,r,b):
            q('#recipeField').select_option(key)
            stage.scroll_into_view_if_needed()
            rect=stage.bounding_box()
            start=lambda u:rect['x']+rect['width']*u/640
            top=lambda v:rect['y']+rect['height']*v/360
            page.mouse.move(start(x),top(y))
            page.mouse.down()
            page.mouse.move(start(r),top(b),steps=6)
            page.mouse.up()
        drag("anchor",100,90,100,90)
        drag("icon",70,70,210,210)
        drag("title",240,60,385,155)
        q('#recipeBack').click()
        expect(q('#recipeSample canvas')).to_have_count(1)
        drag("title",240,60,385,155)
        q('#recipeName').fill("标记甲")
        q('#recipeSave').click()
        expect(q('#recipeSaved')).to_contain_text("标记甲")
        saved=root/'out/studio.json'
        initial=saved.read_bytes()
        assert 'image-' not in initial.decode('utf8')
        q('#recipePreview').click()
        expect(q('#recipeReview input[type=checkbox]')).to_have_count(2)
        expect(q('#recipeReview')).to_contain_text("比例不同")
        q('#recipeSwitch').select_option("2")
        page.once("dialog",lambda d:d.accept())
        drag("anchor",144,90,144,90)
        q('#recipePreview').click()
        checks=q('#recipeReview input[type=checkbox]')
        expect(checks).to_have_count(3)
        assert checks.evaluate_all("xs=>xs.every(x=>!x.checked)")
        q('#recipeRead').click()
        expect(q('#recipeStatus')).to_contain_text('请核对识别结果',timeout=90000)
        inputs=q('#recipeReview input:not([type])')
        values=inputs.evaluate_all("xs=>xs.map(x=>x.value)")
        print("OCR",values,flush=True)
        checks.first.check()
        inputs.first.fill("改后标题")
        expect(checks.first).not_to_be_checked()
        checks.first.check()
        checks.nth(1).check()
        assert page.request.get(url+'/api/images').json()==[]
        q('#recipeAdd').click()
        expect(q('#recipeStatus')).to_contain_text("已加入 2 张")
        assert len(page.request.get(url+'/api/images').json())==2
        data=sorted((root/'out/uploads').glob("subject-*/*.png"))
        assert len(data)==2
        sizes=[Image.open(f).width for f in data]
        assert 138<=sizes[0]<=142 and sizes[1]==2*sizes[0],sizes
        assert json.loads(data[0].with_suffix('.json').read_bytes())['title']=="改后标题"
        page.once('dialog',lambda d:d.accept())
        q('#recipeClose').click()
        q('#recipeOpen').click()
        expect(q('#recipeSaved')).to_contain_text("标记甲")
        data=json.loads(initial)["items"][0]
        file=root/'workflow.json'
        file.write_text(json.dumps(dict(data,cmd="not allowed")),"utf8")
        q('#recipeFile').set_input_files(file)
        expect(q('#recipeStatus')).to_contain_text("请检查工作流")
        file.write_text(json.dumps(dict(data,name="乙")),"utf8")
        q('#recipeFile').set_input_files(file)
        expect(q('#recipeStatus')).to_contain_text("导入预览")
        assert saved.read_bytes()==initial
        q('#recipeSave').click()
        expect(q('#recipeSaved')).to_contain_text("乙")
        q('#recipeUndo').click()
        expect(q('#recipeSaved')).not_to_contain_text("乙")
        assert not errors,errors
        print("PASS templates, manual anchor, two scales, verified selection, data-only import and undo",flush=True)
        q('#recipeClose').click()
        q('#projectBtn').click()
        page.get_by_label('新项目名称',exact=True).fill("校对示例")
        q('#projectCreate').click()
        expect(q('#projectVersions')).to_be_visible()
        q('#projectClose').click()
        for key,target in [('gaps','#catalogBack'),('version','#versionBack')]:
            q('#recipeOpen').click()
            q('[data-preset="'+key+'"]').click()
            q('.projectOpen').click()
            expect(q(target)).to_be_visible()
            q('#projectClose').click()
        q('#recipeOpen').click()
        q('[data-preset="library"]').click()
        expect(q('#libPreviewFolder')).to_be_visible()
        expect(q('#libPreviewFile')).to_be_visible()
        expect(q('#libImportTitles')).to_have_count(0)
        q('#libClose').click()
        q('#recipeOpen').click()
        with page.expect_file_chooser() as file:
            q('[data-preset="recording"]').click()
        assert file.value.is_multiple() is False
        q('#recipeOpen').click()
        q('[data-preset="images"]').click()
        q('#recipeSize').select_option("256")
        page.once("dialog",lambda d:d.accept())
        q('#recipeApply').click()
        expect(q('#size')).to_have_value("256")
        assert len(page.request.get(url+'/api/images').json())==2
        assert not errors,errors
        print("PASS six local workflows, settings only, no auto-run",flush=True)
        browser.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--worker',type=Path)
    args=parser.parse_args()
    app=args.app.resolve()
    py=args.worker or app/'runtime/venv/Scripts/python.exe'
    with tempfile.TemporaryDirectory(prefix='Cutout-frames ') as temp:
        root=Path(temp).resolve()
        server=subprocess.Popen([py,'-I','-B','-X','utf8',Path(__file__).with_name("verify_recording_ui.py"),
                                 '--app',app,'--serve',root],stdout=subprocess.PIPE)
        try:
            run('http://127.0.0.1:'+str(int(server.stdout.readline())),root)
        finally:
            server.terminate()
            server.wait(timeout=15)


if __name__=='__main__':
    main()
