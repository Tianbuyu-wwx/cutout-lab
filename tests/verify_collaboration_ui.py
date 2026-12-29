"""Optional offline, two-process Edge regression on synthetic workspaces."""
import argparse
from contextlib import ExitStack
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def serve(location, root):
    from PIL import Image
    from werkzeug.serving import make_server
    sys.path.insert(0, str(location))
    from gui import app
    import dataset
    import proofdata
    assert Path(app.__file__).resolve().is_relative_to(location)
    assert root.parent.name.startswith("Cutout-collab ") and root.name in ("A", "B")
    out = root/"out"
    data = out/"wiki_data"
    data.mkdir(parents=True)
    dataset.DATA = proofdata.DATA = data
    dataset.HIST = data/"_history"
    proofdata.CORR = data/"corrections.json"
    app.ROOT = root
    app.CONFIG = out/"gui_config.json"
    app.LOGFILE = out/"gui.log"
    app.NCFG = out/"notify_config.json"
    app.SAVED = out/"gui"
    app.UPLOADS = out/"uploads"
    app.INBOX = root/"inbox"
    icon = "仅限本机-"+root.name+".png"
    Image.new("RGBA", (100,100), "teal").save(data/icon)
    entries = [dict(id="private-key-"+str(i), 名称="青鱼"+str(i), 编号=str(i), 类别="鱼", 版式="万象馆图鉴",
                    图标=icon, 学名="Example", 地区="南方", 出没地="浅滩", 简介="原文", 颜色="蓝色", 活跃天气="晴",
                    活跃季节="春", 出没时间="白天", 万象馆分区="淡水", 科普="文字", cls_conf=1)
               for i in range(3)]
    dataset.save(entries, [], backup_first=False, import_id=root.name.lower()*32)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1", 0, app.app, threaded=True)
    print(server.server_port, flush=True)
    server.serve_forever()


def exercise(browser, urls, root, shots):
    from playwright.sync_api import expect
    errors = []
    def make_page(url, width):
        p = browser.new_page(viewport=dict(width=width, height=770))
        p.set_default_timeout(6000)
        p.on("pageerror", lambda exc:errors.append(str(exc)))
        p.on("request", lambda r:errors.append("external") if r.url.startswith("http") and not r.url.startswith(url+"/") else None)
        p.on("dialog", lambda d:d.accept())
        p.goto(url+"/proof")
        p.locator("#reviewTools").click()
        p.get_by_text("离线协作 · 试用", exact=True).click()
        p.get_by_role("button", name="建立共同基线").click()
        expect(p.locator(".teamStatus")).to_contain_text("已在本机建立基线")
        close(p)
        return p
    def close(page):
        page.locator(".fieldDialog[open]").get_by_role("button",name="关闭",exact=True).click()
    def edit(page, **values):
        for key,value in values.items():
            page.locator("#edit-"+key).fill(value)
        page.locator("#saveItem").click()
        expect(page.locator("#saveItem")).to_be_disabled()
        expect(page.locator("#feedback")).to_be_visible()
        expect(page.locator("#feedback")).to_contain_text("修改已保存")
    def open_desk(page):
        page.locator("#reviewTools").click()
        page.get_by_role("button",name="离线协作 · 试用").click()
    def check_layout(page, label):
        assert page.locator(".fieldDialog[open]").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        if shots:
            shots.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=shots/(label+".png"))
    a,b = [make_page(url,w) for url,w in zip(urls,[1280,980])]
    edit(a, 地区="北方", 出没地="深水", 简介="第二版", 活跃天气="阴", 活跃季节="冬", 颜色="湖蓝")
    edit(b, 地区="西部", 科普="本机独有")
    open_desk(a)
    a.get_by_text("选择要分享的改动").click()
    checks = a.locator(".teamLabel input")
    expect(checks).to_have_count(6)
    assert not a.locator(".teamLabel input:checked").count()
    for item in checks.all():
        item.check()
    a.get_by_text("导出所选").click()
    code = a.locator(".teamCode").inner_text()
    packet, = (root/"A/out").glob("校对变更-*.json")
    assert "private-key" not in packet.read_text("utf8") and len(code)==10
    open_desk(b)
    start = time.perf_counter()
    picker = b.get_by_label("变更文件")
    picker.set_input_files(packet)
    expect(b.locator(".teamRow")).to_have_count(6)
    delay = (time.perf_counter()-start)*1000
    assert b.locator(".teamRow input:checked").count()==0
    button = b.get_by_text("接收所选")
    b.get_by_text("选中无冲突项", exact=False).click()
    expect(b.locator(".teamRow input:checked")).to_have_count(5)
    conflict = b.locator('[data-kind="conflict"] input')
    expect(conflict).not_to_be_checked()
    expect(button).to_be_disabled()
    check_layout(b, "compare")
    b.get_by_label("核对码").fill("f"*10 if code!="f"*10 else "0"*10)
    button.click()
    expect(b.locator(".teamFeedback")).to_contain_text("核对码不符")
    b.get_by_label("核对码").fill(code)
    button.click()
    expect(b.locator(".teamStatus")).to_contain_text("已接收 5 项")
    expect(b.locator("#edit-地区")).to_have_value("西部")
    expect(b.locator("#edit-简介")).to_have_value("第二版")
    picker.set_input_files(packet)
    expect(b.locator(".teamRow input")).to_have_count(1)
    conflict.check()
    b.get_by_label("核对码").fill(code)
    button.click()
    expect(b.locator(".teamStatus")).to_contain_text("已接收 1 项")
    expect(b.locator("#edit-地区")).to_have_value("北方")
    close(b)
    edit(b, 简介="后来修改")
    b.reload()
    open_desk(b)
    expect(b.locator(".fieldDialog[open]")).to_contain_text("撤回本次接收")
    b.get_by_text("撤回本次接收").last.click()
    expect(b.locator(".teamStatus")).to_contain_text("已撤回 4 项，保留后续修改 1 项")
    expect(b.locator("#edit-简介")).to_have_value("后来修改")
    expect(b.locator("#edit-科普")).to_have_value("本机独有")
    expect(b.locator("#edit-颜色")).to_have_value("蓝色")
    check_layout(b,"history")
    picker.set_input_files(packet)
    expect(b.locator(".teamRow")).to_have_count(6)
    expect(b.locator(".teamRow input")).to_have_count(0)
    assert not errors,errors
    print(f"PASS 2 workspaces 6 changes 5 safe in 1 click 1 conflict preview_ms={delay:.1f}")
    print("PASS wrong code partial replay reload selective undo local edits no remote requests")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    location = args.app.resolve()
    if args.serve:
        serve(location, args.serve)
        return
    from playwright.sync_api import sync_playwright
    worker = location/"runtime/venv/Scripts/python.exe"
    with tempfile.TemporaryDirectory(prefix="Cutout-collab ") as tmp, ExitStack() as stack:
        urls = []
        for name in "AB":
            proc = stack.enter_context(subprocess.Popen(
                [str(worker),"-I","-B","-X","utf8",str(Path(__file__).resolve()),
                 "--app",str(location),"--serve",str(Path(tmp)/name)], stdout=subprocess.PIPE))
            stack.callback(proc.terminate)
            urls.append("http://127.0.0.1:"+str(int(proc.stdout.readline())))
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge",headless=True)
            try:
                exercise(browser, urls, Path(tmp), args.screenshots)
            finally:
                browser.close()


if __name__=="__main__":
    main()
