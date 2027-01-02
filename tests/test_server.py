import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from code_intake.server import Server

from .test_stage1 import BASE, Base


class ServerTest(Base):
    def setUp(self):
        super().setUp()
        self.srv = Server(self.svc)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.host = f"127.0.0.1:{self.srv.port}"

    def req(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        h = {"Host": self.host, "Origin": f"http://{self.host}", "X-Intake-Token": self.srv.token,
             "Content-Type": "application/json"}
        h.update({k.replace("_", "-"): v for k, v in headers.items()})
        c.request(method, path, json.dumps(body or {}) if method == "POST" else None,
                  {k: v for k, v in h.items() if v is not None})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r.headers

    def test_自分のPCだけで待ち受ける(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_トークンとHostとOriginを検査する(self):
        self.assertEqual(self.req("POST", "/api/recent")[0], 200)
        for bad in ({"X_Intake_Token": "x"}, {"X_Intake_Token": None}, {"Host": "evil.example"},
                    {"Origin": "http://evil.example"}, {"Origin": None}, {"Origin": "null"},
                    {"Host": "evil.example:1", "Origin": "http://evil.example:1"}):
            with self.subTest(bad):
                self.assertEqual(self.req("POST", "/api/recent", **bad)[0], 403)
        self.assertEqual(self.req("GET", "/", Origin=None)[0], 403)
        self.assertEqual(self.req("GET", f"/?token={self.srv.token}", Origin=None, Host="evil.example")[0], 403)
        s, html, h = self.req("GET", f"/?token={self.srv.token}", Origin=None)
        self.assertEqual(s, 200)
        self.assertNotIn(b"__NONCE__", html)
        self.assertNotIn(b"https://", html)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertEqual(self.req("POST", "/api/recent", Content_Type="text/plain")[0], 415)

    def test_画面からの一連の流れ(self):
        f = self.put(BASE)

        def call(name, **b):
            s, d, _ = self.req("POST", "/api/" + name, b)
            return s, json.loads(d)
        root = str(self.root)
        self.assertEqual(call("open", project=root)[1]["files"], ["m.py"])
        b = call("intake", project=root, text="```python\nLIMIT = 3\ndef total(xs):\n    return 1\n```")[1]["blocks"][0]
        p = call("plan", project=root, path=b["target"], code=b["code"])[1]
        pv = call("preview", plan=p["plan"], decisions={})[1]
        self.assertEqual(f.read_bytes(), BASE.encode())
        a = call("apply", plan=p["plan"], decisions={}, sha=pv["sha"])[1]
        self.assertIn("LIMIT = 3", f.read_text())
        self.assertEqual(call("undo", apply=a["apply"])[0], 200)
        self.assertEqual(f.read_bytes(), BASE.encode())
        self.assertEqual(call("plan", project=root, path="../x.py", code="x=1")[0], 400)
        self.assertEqual(call("plan", project=root)[0], 400)
        self.assertEqual(call("apply", plan=p["plan"], decisions={}, sha="")[1]["code"], "stale")


@unittest.skipIf(sys.platform == "win32", "Windows では終わり方が違う")
class Close(unittest.TestCase):
    """ウィンドウを閉じたら、動かしているコマンドも残さない。"""

    def check(self, sig):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "p"
            root.mkdir()
            (root / "wait.py").write_text("import os, time\nopen('pid', 'w').write(str(os.getpid()))\ntime.sleep(30)\n", "utf-8")
            code = ("import sys\nfrom pathlib import Path\nfrom code_intake.server import serve\nfrom code_intake.service import Service\n"
                    "from code_intake.store import Store\ns = Service(Store(Path(sys.argv[1]) / 'home'))\np = sys.argv[1] + '/p'\n"
                    "s.save_commands(p, [{'name': 'w', 'command': '{python} wait.py', 'timeout': 60}])\ns.run(p, 'w', False)\nserve(s, 0, False)\n")
            tool = subprocess.Popen([sys.executable, "-c", code, str(root.parent)], cwd=Path(__file__).resolve().parent.parent,
                                    stdout=subprocess.PIPE, text=True)
            self.addCleanup(tool.stdout.close)
            self.addCleanup(tool.kill)
            while "終了するには" not in tool.stdout.readline():
                self.assertIsNone(tool.poll())
            until = time.monotonic() + 10
            while not ((root / "pid").exists() and (root / "pid").read_text()) and time.monotonic() < until:
                time.sleep(.05)
            pid = int((root / "pid").read_text())
            time.sleep(.2)
            tool.send_signal(sig)
            tool.wait(10)
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_閉じたら止める(self):
        for sig in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(sig):
                self.check(sig)
