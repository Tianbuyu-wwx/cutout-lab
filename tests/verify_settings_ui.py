"""Opt-in Windows integration test. Use a throwaway writable configuration and headless Edge."""
import argparse
import json
import logging
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


def serve(app_dir, root):
    from werkzeug.serving import make_server
    sys.path.insert(0, str(app_dir))
    from gui import app
    import dataset
    import proofdata

    assert Path(app.__file__).resolve().is_relative_to(app_dir)
    assert root.name.startswith("Cutout-设置测试 ") and root.is_dir()
    app.ROOT = root
    app.CONFIG = root / "out/gui_config.json"
    app.NCFG = root / "out/notify_config.json"
    app.LOGFILE = root / "out/gui.log"
    app.SAVED = root / "out/gui"
    app.UPLOADS = root / "out/uploads"
    app.INBOX = root / "inbox"
    dataset.DATA = proofdata.DATA = data = root / "out/wiki_data"
    dataset.HIST = data / "_history"
    proofdata.CORR = data / "corrections.json"
    data.mkdir()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    service = make_server("127.0.0.1", 0, app.app, threaded=True)
    print(service.server_port, flush=True)
    service.serve_forever()


def exercise(browser, url, gui, capture, screenshots):
    from playwright.sync_api import expect

    saved = {file: file.read_bytes() for file in (gui, capture)}
    errors = []

    def open_panel(path):
        page = browser.new_page(viewport={"width": 1100, "height": 720})
        page.set_default_timeout(7000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url + path)
        if path == "/proof":
            page.wait_for_selector("#loading.on", state="hidden")
        page.click("#settingsBtn" if path == "/" else "#setBtn")
        expect(page.locator("#settingsStatus")).to_be_attached()
        return page

    def change(page, control, route, code, value=None):
        field = page.locator("#" + control)
        with page.expect_response(lambda r: r.url == url + "/api/" + route and r.request.method == "POST") as pending:
            if value:
                field.select_option(value)
            else:
                field.click()
        response = pending.value
        assert response.status == code and response.json().get("ok") == (code == 200)
        expect(field).to_be_enabled()
        status = page.locator("#settingsStatus")
        expect(status).to_be_visible()
        expect(status).not_to_have_text("正在保存…")
        if code == 403:
            expect(status).to_contain_text("只读")
            expect(status).to_be_in_viewport()
            for file, original in saved.items():
                assert original == file.read_bytes()
        elif code == 412:
            expect(status).to_contain_text("重新")
        else:
            expect(status).not_to_contain_text("失败")

    home = open_panel("/")
    proof = open_panel("/proof")
    for file in saved:
        file.chmod(stat.S_IREAD)
    try:
        for page, prefix in ((home, "set"), (proof, "pSet")):
            change(page, prefix + "Museum", "layout", 403)
            expect(page.locator("#" + prefix + "Museum")).not_to_be_checked()
            change(page, prefix + "Parallel", "parallel", 403)
            expect(page.locator("#" + prefix + "Parallel")).to_be_checked()
            change(page, "defaultView", "review-view", 403, "grid")
            expect(page.locator("#defaultView")).to_have_value("desk")
        home.fill("#setHotkey", "ctrl+alt+t")
        for button in ("resetTarget", "setResetPos", "stopWatch", "setSave"):
            change(home, button, "settings", 403)
        expect(home.locator("#setHotkey")).to_have_value("ctrl+alt+t")
        expect(home.locator("#settingsStatus")).not_to_contain_text("已重置")
        if screenshots:
            home.screenshot(path=screenshots / "home.png")
            proof.screenshot(path=screenshots / "proof.png")
        assert not errors, errors
        print("PASS 10 read-only UI operations, rollback and input retention")
    finally:
        for file in saved:
            file.chmod(stat.S_IREAD | stat.S_IWRITE)
    change(home, "setSave", "settings", 200)
    change(home, "setResetPos", "settings", 200)
    change(home, "resetTarget", "settings", 200)
    change(home, "stopWatch", "settings", 200)
    change(proof, "pSetMuseum", "layout", 200)
    change(home, "setMuseum", "layout", 412)
    expect(home.locator("#setMuseum")).to_be_checked()
    change(home, "setParallel", "parallel", 200)
    change(proof, "pSetParallel", "parallel", 412)
    expect(proof.locator("#pSetParallel")).not_to_be_checked()
    change(proof, "defaultView", "review-view", 200, "grid")
    change(home, "defaultView", "review-view", 412, "grid")
    expect(home.locator("#defaultView")).to_have_value("grid")
    assert json.loads(gui.read_bytes()) == dict(parallel3=False, museum_default=True, review_view="grid")
    settings = json.loads(capture.read_bytes())
    assert settings["hotkey"] == "ctrl+alt+t" and settings["target_only"]
    assert settings["watch_folder"] == "" and settings["x"] is None and settings["y"] is None
    reopened = open_panel("/")
    expect(reopened.locator("#setMuseum")).to_be_checked()
    expect(reopened.locator("#setParallel")).not_to_be_checked()
    expect(reopened.locator("#defaultView")).to_have_value("grid")
    expect(reopened.locator("#setHotkey")).to_have_value("ctrl+alt+t")
    print("PASS 7 retries, 3 stale-window rejections, persistence in fresh window")
    # A lost or malformed reply must not masquerade as a successful change.
    def bad_reply(route):
        if route.request.method == "POST":
            route.fulfill(status=500, content_type="text/html", body="<p>fixture</p>")
        else:
            route.continue_()
    reopened.route("**/api/parallel", bad_reply)
    reopened.click("#setParallel")
    expect(reopened.locator("#settingsStatus")).to_contain_text("无法确认")
    expect(reopened.locator("#setParallel")).not_to_be_checked()
    assert not errors, errors
    print("PASS malformed response handled, no page errors")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--python", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    app_dir = args.app.resolve()
    if args.serve:
        serve(app_dir, args.serve)
        return
    if sys.platform != "win32":
        parser.error("This test needs the Windows read-only file attribute.")
    from playwright.sync_api import sync_playwright
    worker = args.python or app_dir / "runtime/venv/Scripts/python.exe"
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="Cutout-设置测试 ") as tmp:
        root = Path(tmp)
        out = root / "out"
        out.mkdir()
        gui, capture = out / "gui_config.json", out / "notify_config.json"
        gui.write_text(json.dumps(dict(parallel3=True, museum_default=False)), encoding="utf8")
        capture.write_text(json.dumps(dict(hotkey="ctrl+alt+m", x=11, y=25, target_only=True,
                                           watch_folder=str(root))), encoding="utf8")
        server = subprocess.Popen([str(worker), "-B", "-X", "utf8", str(Path(__file__).resolve()),
                                   "--app", str(app_dir), "--serve", tmp], stdout=subprocess.PIPE)
        try:
            url = "http://127.0.0.1:" + str(int(server.stdout.readline()))
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge", headless=True)
                try:
                    exercise(browser, url, gui, capture, args.screenshots)
                finally:
                    browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)
            for file in (gui, capture):
                file.chmod(stat.S_IREAD | stat.S_IWRITE)


if __name__ == "__main__":
    main()
