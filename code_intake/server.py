"""127.0.0.1だけで待ち受けるHTTPサーバ。"""

from __future__ import annotations

import hmac
import json
import secrets
import sys
import signal
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .errors import IntakeError
from .service import Service

SCRIPTS = ("core", "review", "flow", "ask", "apply", "tools", "main")
STATIC = Path(__file__).resolve().parent / "static"
MAX_JSON = 70_000_000  # 50MBのZIPをBase64で受け取れる大きさ

ROUTES = {
    "browse": lambda s, b: s.browse(_str(b, "path", "")),
    "recent": lambda s, b: {"items": s.recent()},
    "sample": lambda s, b: s.sample(),
    "open": lambda s, b: s.open_project(_str(b, "project")),
    "intake": lambda s, b: s.intake(_str(b, "project"), _str(b, "text"), _str(b, "filename", "")),
    "plan": lambda s, b: s.plan(_str(b, "project"), _str(b, "path"), _str(b, "code"),
                                _str(b, "mode", "sections"), _str(b, "language", "")),
    "plan_many": lambda s, b: s.plan_many(_str(b, "project"), _list(b, "parts")),
    "preview_many": lambda s, b: s.preview_many(_items(b)),
    "apply_many": lambda s, b: s.apply_many(_items(b), _str(b, "sha")),
    "flow": lambda s, b: s.flow(_str(b, "project")),
    "flow_story": lambda s, b: s.flow_story(_str(b, "project"), _str(b, "entry")),
    "flow_detail": lambda s, b: s.flow_detail(_str(b, "project"), _str(b, "id")),
    "ask_info": lambda s, b: s.ask_info(_str(b, "project")),
    "ask_outline": lambda s, b: s.ask_outline(_str(b, "project"), _str(b, "path")),
    "ask_build": lambda s, b: s.ask_build(_str(b, "project"), _str(b, "kind"), _str(b, "task"), _str(b, "notes", ""),
                                          _list(b, "files"), _int(b, "limit")),
    "suggest_commands": lambda s, b: s.suggest_commands(_str(b, "project")),
    "preview": lambda s, b: s.preview(_str(b, "plan"), _decisions(b)),
    "apply": lambda s, b: s.apply(_str(b, "plan"), _decisions(b), _str(b, "sha")),
    "undo": lambda s, b: s.undo(_int(b, "apply"), b.get("force") is True),
    "zip_open": lambda s, b: s.zip_open(_str(b, "project"), _str(b, "data")),
    "zip_classify": lambda s, b: s.zip_classify(_str(b, "zip"), _int(b, "strip"), _str(b, "dest")),
    "zip_plan": lambda s, b: s.zip_plan(_str(b, "zip"), _str(b, "path"), _str(b, "mode", "sections")),
    "zip_preview": lambda s, b: s.zip_preview(_str(b, "zip"), _list(b, "items"), _list(b, "deletes")),
    "zip_apply": lambda s, b: s.zip_apply(_str(b, "zip"), _list(b, "items"), _list(b, "deletes"), _str(b, "sha")),
    "syntax": lambda s, b: s.syntax(_str(b, "project")),
    "commands": lambda s, b: {"items": s.commands(_str(b, "project"))},
    "save_commands": lambda s, b: s.save_commands(_str(b, "project"), _list(b, "items")),
    "run": lambda s, b: s.run(_str(b, "project"), _str(b, "name"), b.get("trace") is True,
                              [x for x in b.get("before") or [] if isinstance(x, str)] if isinstance(b.get("before"), list) else [],
                              b.get("native") is True),
    "trace_plan": lambda s, b: s.trace_plan(_str(b, "project"), _str(b, "name")),
    "flow_run": lambda s, b: s.flow_run(_str(b, "project")),
    "forget_run": lambda s, b: s.forget_run(_str(b, "project")),
    "restore_run": lambda s, b: s.restore_run(_str(b, "project")),
    "job": lambda s, b: s.job(_str(b, "job")),
    "stop": lambda s, b: s.stop(_str(b, "job")),
    "ai_message": lambda s, b: s.ai_message(_str(b, "job")),
    "optimize": lambda s, b: s.optimize(_str(b, "project"), _str(b, "path")),
    "compare": lambda s, b: s.compare(_str(b, "plan"), _decisions(b), _str(b, "name"), _int(b, "repeat")),
    "compare_status": lambda s, b: s.compare_status(_str(b, "compare")),
    "compare_stop": lambda s, b: s.compare_stop(_str(b, "compare")),
    "llm": lambda s, b: s.llm_info(),
    "save_llm": lambda s, b: s.save_llm(b),
    "agent_start": lambda s, b: s.agent_start(_str(b, "project"), _str(b, "task"), _int(b, "max")),
    "agent_status": lambda s, b: s.agent_status(_str(b, "agent")),
    "agent_approve": lambda s, b: s.agent_approve(_str(b, "agent"), _str(b, "pending"), _decisions(b), b.get("sha")),
    "agent_reject": lambda s, b: s.agent_reject(_str(b, "agent"), _str(b, "pending"), _str(b, "reason", "")),
    "agent_stop": lambda s, b: s.agent_stop(_str(b, "agent")),
    "history": lambda s, b: s.history(_str(b, "project", "")),
}


def page() -> str:
    """CSSとJavaScriptを1枚のHTMLにまとめる。外部からは何も読み込まない。"""
    css = (STATIC / "app.css").read_text("utf-8")
    js = "\n".join((STATIC / f"{x}.js").read_text("utf-8") for x in SCRIPTS)
    return (STATIC / "index.html").read_text("utf-8").replace("/*__CSS__*/", css).replace("/*__JS__*/", js)


def _str(body: dict, key: str, default: str | None = None) -> str:
    v = body.get(key, default)
    if not isinstance(v, str):
        raise IntakeError(f"入力が正しくありません({key})。", "input")
    return v


def _int(body: dict, key: str) -> int:
    v = body.get(key)
    if type(v) is not int:
        raise IntakeError(f"入力が正しくありません({key})。", "input")
    return v


def _list(body: dict, key: str) -> list:
    v = body.get(key)
    if not isinstance(v, list):
        raise IntakeError(f"入力が正しくありません({key})。", "input")
    return v


def _decisions(body: dict) -> dict:
    d = body.get("decisions", {})
    if not isinstance(d, dict) or not all(isinstance(v, dict) and isinstance(v.get("text") or "", str)
                                          for v in d.values()):
        raise IntakeError("入力が正しくありません(decisions)。", "input")
    return d


def _items(body: dict) -> list:
    items = _list(body, "items")
    for x in items:
        if not isinstance(x, dict):
            raise IntakeError("入力が正しくありません(items)。", "input")
        _decisions(x)
    return items


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # Windowsでは他プロセスとの共有を許してしまう

    def __init__(self, service: Service, port: int = 0):
        super().__init__(("127.0.0.1", port), Handler)
        self.service = service
        self.token = secrets.token_urlsafe(32)
        self.port = self.server_address[1]
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?token={self.token}"


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "code-intake"
    sys_version = ""
    timeout = 60

    def log_message(self, *args):
        pass  # URLにトークンが含まれるため、記録しない

    def _send(self, status: int, data: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        for k, v in {"Content-Type": ctype, "Content-Length": str(len(data)), "Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                     "Referrer-Policy": "no-referrer", **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, status: int = 200):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace"),
                   "application/json; charset=utf-8")

    def _allowed(self, token: str, need_origin: bool) -> bool:
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in self.server.hosts:
            return False
        if (origin is not None or need_origin) and origin != f"http://{host}":
            return False
        return hmac.compare_digest(token.encode(), self.server.token.encode())

    def do_GET(self):
        url = urlsplit(self.path)
        token = parse_qs(url.query).get("token", [""])[0]
        if not self._allowed(token, False):
            return self._send(403, "開けません。起動用のファイルからもう一度開いてください。".encode(),
                              "text/plain; charset=utf-8")
        if url.path != "/":
            return self._send(404, b"not found", "text/plain")
        nonce = secrets.token_urlsafe(16)
        html = page().replace("__NONCE__", nonce)
        csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self._send(200, html.encode(), "text/html; charset=utf-8", {"Content-Security-Policy": csp})

    def do_POST(self):
        self.close_connection = True
        if not self._allowed(self.headers.get("X-Intake-Token", ""), True):
            return self._json({"error": "許可されていない接続です。", "code": "forbidden"}, 403)
        name = urlsplit(self.path).path.removeprefix("/api/")
        if name != "quit" and name not in ROUTES:
            return self._json({"error": "見つかりません。", "code": "missing"}, 404)
        if self.headers.get_content_type() != "application/json":
            return self._json({"error": "形式が正しくありません。", "code": "input"}, 415)
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._json({"error": "長さが必要です。", "code": "input"}, 411)
        if not 0 <= size <= MAX_JSON:
            return self._json({"error": "入力が大きすぎます。", "code": "input"}, 413)
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json({"error": "形式が正しくありません。", "code": "input"}, 400)
        if name == "quit":
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        try:
            return self._json(ROUTES[name](self.server.service, body))
        except IntakeError as e:
            return self._json({"error": e.message, "code": e.code, "detail": e.detail}, 400)
        except PermissionError as e:
            return self._json({"error": f"アクセスできません: {e.filename}", "code": "permission"}, 400)
        except Exception:  # 画面が固まらないよう、想定外の失敗も返す
            traceback.print_exc()
            return self._json({"error": "内部エラーが起きました。起動した画面に詳細があります。",
                               "code": "internal"}, 500)


def serve(service: Service, port: int = 0, open_browser: bool = True):
    srv = Server(service, port)
    print("code-intake を起動しました。ブラウザが開かないときは、次のURLを開いてください。")
    print(srv.url, flush=True)
    print("終了するには、画面の「終了」を押すか、このウィンドウを閉じてください。", flush=True)
    if open_browser:
        threading.Thread(target=webbrowser.open, args=(srv.url,), daemon=True).start()
    # ウィンドウを閉じたときも、動かしているコマンドを止めてから終わる
    def leave(*_):
        raise KeyboardInterrupt
    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name) and threading.current_thread() is threading.main_thread():
            signal.signal(getattr(signal, name), leave)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.close()
        srv.server_close()
