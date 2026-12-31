"""End-to-end local preference check with generated data in an isolated game profile."""
import argparse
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
        page.goto(url)
        q=page.locator
        box=q('dialog.localPrefs')
        def btn(label):box.get_by_role('button',name=label,exact=True).click()
        from PIL import Image
        Image.new('RGB',(128,128),'orange').save(root/'input.png')
        q('#imageFiles').set_input_files(root/'input.png')
        expect(q('#size')).to_be_visible()
        before=page.request.get(url+'/api/images').json()
        assert len(before)==1
        q('#size').select_option("256")
        q('#batchPrefs').click()
        expect(box).to_contain_text("当前选项")
        assert not (root/'out/_preferences').exists()
        btn("记住当前选项")
        expect(box).to_contain_text("已记住")
        btn("开启本场景学习")
        expect(box).to_contain_text("已记录最近 0 次")
        btn("关闭")
        for i in range(3):
            page.evaluate("()=>LocalPreferences.observe('batch',{model:'single_ben2',size:512})")
        q('#batchPrefs').click()
        expect(box).to_contain_text("根据最近操作建议")
        btn("记为偏好")
        expect(box).to_contain_text("上一版")
        btn("回退到这一版")
        expect(box).not_to_contain_text("上一版")
        btn("关闭")
        q('#size').select_option("1024")
        q('#batchPrefs').click()
        btn("应用一次")
        expect(q('#size')).to_have_value("256")
        q('#batchPrefs').click()
        btn("停用")
        expect(box).to_contain_text("已停用")
        page.once('dialog',lambda dialog:dialog.accept())
        btn("清空本场景偏好")
        expect(box).not_to_contain_text("已停用")
        assert not (root/'out/_preferences/batch.json').exists()
        assert not errors,errors
        assert page.request.get(url+'/api/images').json()==before
        print("PASS batch preferences, opt-in suggestion, rollback, apply once, disable and clear",flush=True)
        from verify_icon_repairs import seed
        path=seed(root)
        original=path.read_bytes()
        page.goto(url+'/proof')
        q('#maskEdit').click()
        q('#maskBase').click()
        q('#brushRadius').fill("27")
        q('#brushPreferences').click()
        expect(box).to_contain_text("半径 27")
        btn("记住当前选项")
        expect(box).to_contain_text("已记住")
        btn("关闭")
        q('#maskBase').click()
        q('#brushRadius').fill("57")
        q('#brushPreferences').click()
        btn("应用一次")
        expect(q('.maskStage')).to_have_attribute("data-base","1")
        expect(q('#brushRadius')).to_have_value("27")
        expect(q('#maskSave')).to_be_disabled()
        q('#maskCancel').click()
        q('#reviewTools').click()
        page.get_by_role("button",name="素材整理与录入记录").click()
        q('#assetOutput').click()
        pct=q('.assetsBox [aria-label="主体占比"]')
        prefs=q('.assetsBox').get_by_role("button",name="本机偏好")
        pct.fill("75")
        q('.assetsBox').get_by_label("256",exact=True).check()
        prefs.click()
        expect(box).to_contain_text("256 / 512")
        btn("记住当前选项")
        expect(box).to_contain_text("已记住")
        btn("关闭")
        pct.fill("87")
        q('.assetsBox').get_by_label("256",exact=True).uncheck()
        prefs.click()
        btn("应用一次")
        expect(pct).to_have_value("75")
        expect(q('.assetsBox').get_by_label("256",exact=True)).to_be_checked()
        assert path.read_bytes()==original
        assert not errors,errors
        assert {p.name for p in (root/'out/_preferences').iterdir()}=={'mask.json','export.json'}
        print("PASS brush and export settings, no edit or confirmation",flush=True)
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
