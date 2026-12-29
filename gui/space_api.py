"""Desktop-only workspace selection. The active data root is never rebound in place."""
from pathlib import Path
import threading
from uuid import uuid4

from flask import g, jsonify, make_response, request

import game_spaces
from config_io import ConfigError


class Window:
    def __init__(self, code):
        self.registry = game_spaces.Registry(code)
        self.session = uuid4().hex
        self.record = None
        self.restart = None
        self.closed = False
        self.writers = 0
        self.lock = threading.RLock()

    def page(self, filename):
        html = Path(__file__).with_name(filename).read_text("utf8")
        script = '<script src="/static/spaces.js" data-window="' + self.session + '"></script>'
        response = make_response(html.replace("</head>", '<link rel="stylesheet" href="/static/spaces.css">\n</head>', 1)
                                 .replace("<head>", "<head>\n" + script, 1))
        response.cache_control.no_store = True
        response.headers["X-Cutout-Window"] = self.session
        if self.record:
            response.set_cookie(self.cookie(), self.session, httponly=True, samesite="Strict")
        return response

    @staticmethod
    def cookie():
        return "cutout_window_" + request.environ["SERVER_PORT"]

    def check(self):
        if not request.path.startswith("/api/") or request.path == "/api/ping":
            return None
        writing = request.method not in ("GET", "HEAD", "OPTIONS")
        stamp = request.headers.get("X-Cutout-Window")
        image = request.headers.get("Sec-Fetch-Dest") == "image"
        with self.lock:
            if (self.closed or (stamp is not None and stamp != self.session)
                    or (self.record and writing and not stamp)
                    or (self.record and image and request.cookies.get(self.cookie()) != self.session)):
                return jsonify(error="窗口已失效，请在当前游戏空间重新打开", stale_window=True), 409
            if writing and self.record:
                try:
                    current = self.registry.read()
                    if current != self.record:
                        raise ValueError
                    self.registry.resolve(current, current["active"])
                except (ConfigError, OSError, ValueError, RecursionError):
                    return jsonify(error="空间已切换或目录异常，写入已停止", stale_window=True), 409
                self.writers += 1
                g.space_writer = True

    def finish(self, error):
        if g.pop("space_writer", False):
            with self.lock:
                self.writers -= 1

    def register(self, app, exclusive):
        app.before_request(self.check)
        app.teardown_request(self.finish)

        @app.get("/api/spaces")
        def spaces():
            if self.record is None:
                return jsonify(enabled=False)
            return jsonify(enabled=True, **self.record)

        @app.post("/api/spaces/switch")
        @exclusive
        def switch_space():
            body = request.get_json(silent=True)
            if (not self.record or not self.restart or not isinstance(body, dict)
                    or body.get("confirmed") is not True or set(body)-{"confirmed","revision","target","title"}):
                return jsonify(error="请在桌面首页确认要打开的空间"), 400
            with self.lock:
                if self.closed or self.writers != 1:
                    return jsonify(error="请等正在保存的内容写完，再切换"), 409
                try:
                    changed = self.registry.change(body.get("revision"), target=body.get("target"),
                                                   title=body.get("title"))
                except (ValueError, RuntimeError) as exc:
                    return jsonify(error=str(exc)), 409
                except (ConfigError, OSError):
                    return jsonify(error="空间未保存，请检查磁盘空间和写入权限"), 400
                self.closed = True
            self.restart()
            return jsonify(ok=True, active=changed["active"])
