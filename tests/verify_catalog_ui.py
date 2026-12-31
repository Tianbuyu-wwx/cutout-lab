"""End-to-end project coverage check with generated data in an isolated game profile."""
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
        from verify_icon_repairs import seed
        raw=seed(root)
        def example(first):
            data=json.loads(raw.read_bytes())
            data["details"][0].update(版式="万象馆图鉴",编号="003",类别="鱼",名称="银色鱼",
                                      简介="历史资料" if first else "",地区="北方")
            data["meta"]["import_id"]="older" if first else "current"
            raw.write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")
        example(True)
        page.goto(url)
        q=page.locator
        dlg=q('.projectBox')
        def select(label):return dlg.get_by_label(label,exact=True)
        def commit(name):
            page.once("dialog",lambda dialog:dialog.accept())
            q(name).click()
            expect(dlg).not_to_have_attribute("aria-busy","true")
        q('#projectBtn').click()
        select('新项目名称').fill("测试项目")
        q('#projectCreate').click()
        for batch in ('旧片','新片'):
            q('#projectArchive').click()
            select('批次名称').fill(batch)
            select('游戏版本（可留空）').fill("1")
            q('#projectArchiveCommit').click()
            commit('#projectVerify')
            if batch=='旧片':
                commit('#projectIdentity')
                example(False)
            else:
                select('历史物品').select_option(index=1)
                commit('#projectLink')
        original=raw.read_bytes()
        q('#projectCoverage').click()
        expect(q('.catalogCard')).to_have_count(2)
        expect(q('.catalogMissing')).to_contain_text("未知")
        select('起始编号').fill('001')
        select('结束编号').fill('004')
        expect(q('.catalogMissing')).to_contain_text("未见 3 个编号")
        select('待办').select_option("可补齐")
        expect(q('.catalogCard')).to_have_count(1)
        expect(q('.catalogCard')).to_contain_text("简介")
        q('.catalogCard').click()
        q('.projectQuickFill').click()
        row=q('.projectDiff').filter(has_text="简介")
        row.locator('input').check()
        page.once('dialog',lambda dialog:dialog.dismiss())
        q('#projectFill').click()
        expect(q('.projectQuickFill')).to_be_visible()
        commit('#projectFill')
        expect(q('.projectQuickFill')).to_have_count(0)
        dlg.get_by_role("button",name="字段履历").click()
        expect(q('.projectHistory')).to_contain_text("历史资料")
        commit('#projectUndo')
        q('#projectCoverage').click()
        expect(select("待办")).to_have_value("可补齐")
        expect(q('.catalogCard')).to_have_count(1)
        expect(select('结束编号')).to_have_value("004")
        q('#projectClose').click()
        page.goto(url+'/proof')
        q('#reviewTools').click()
        page.get_by_role("button",name="打开项目库").click()
        q('.projectOpen').click()
        q('#projectCoverage').click()
        expect(q('.catalogCard')).to_have_count(2)
        expect(select("待办")).to_have_value("")
        assert not errors,errors
        assert raw.read_bytes()==original
        print("PASS map, gaps, cross-batch preview and cancel, fill, trace, undo, no live edits",flush=True)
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
