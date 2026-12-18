"""段階3の完了条件: 偽のLLMサーバで、承認なしの書き込みと実行が起きないこと。"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from code_intake import llm

from .test_stage1 import BASE, Base


class FakeLLM:
    """決めた返答を順に返す、OpenAI互換の偽サーバ。"""

    def __init__(self, replies):
        self.replies, self.seen = list(replies), []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.seen.append(body["messages"])
                text = me.replies.pop(0) if me.replies else '{"action": "done", "message": "終わり"}'
                if text == "REDIRECT":
                    self.send_response(302)
                    self.send_header("Location", "http://example.com/")
                    self.end_headers()
                    return
                data = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def act(**k):
    return json.dumps(k, ensure_ascii=False)


class AgentTest(Base):
    def setUp(self):
        super().setUp()
        self.f = self.put(BASE)
        self.flag = self.root / "ran.txt"
        self.put(f"open({str(self.flag)!r}, 'w').write('x')\n", "job.py")
        self.svc.save_commands(str(self.root), [{"name": "t", "command": "{python} job.py", "timeout": 20}])

    def start(self, replies, steps=10):
        fake = FakeLLM(replies)
        self.addCleanup(fake.close)
        self.svc.save_llm({"url": fake.url, "model": "m"})
        a = self.svc.agent_start(str(self.root), "直して", steps)
        return fake, a["agent"]

    def wait(self, aid, until=("approve", "done", "failed", "limit", "stopped")):
        for _ in range(200):
            a = self.svc.agent_status(aid)
            if a["status"] in until:
                return a
            time.sleep(.05)
        self.fail("終わりません")

    def test_書き込みは承認まで起きない(self):
        fake, aid = self.start([act(action="read", path="m.py"),
                                act(action="write", path="m.py", code="def total(xs):\n    return 42\n")])
        a = self.wait(aid)
        self.assertEqual(a["status"], "approve")
        self.assertIn("class Box", fake.seen[1][-1]["content"])   # 読んだ内容がAIに渡る
        time.sleep(.3)
        self.assertEqual(self.f.read_bytes(), BASE.encode())
        p = a["pending"]
        self.err("stale", self.svc.agent_approve, aid, p["id"], {}, None)   # 確認なしの承認は受け付けない
        self.err("stale", self.svc.agent_approve, aid, "別のid", {}, "x")
        self.assertEqual(self.f.read_bytes(), BASE.encode())
        sha = self.svc.preview(p["plan"]["plan"], {})["sha"]
        self.svc.agent_approve(aid, p["id"], {}, sha)
        self.assertIn("return 42", self.f.read_text())
        self.assertEqual(self.wait(aid)["status"], "done")
        self.err("stale", self.svc.agent_approve, aid, p["id"], {}, sha)   # 同じ承認は1回だけ

    def test_実行は承認まで起きず_却下できる(self):
        fake, aid = self.start([act(action="run", name="t"), act(action="run", name="t")])
        a = self.wait(aid)
        self.assertEqual(a["pending"]["type"], "run")
        time.sleep(.3)
        self.assertFalse(self.flag.exists())
        self.svc.agent_reject(aid, a["pending"]["id"], "まだ")
        a = self.wait(aid)
        self.assertFalse(self.flag.exists())
        self.svc.agent_approve(aid, a["pending"]["id"], {}, None)
        self.wait(aid, ("done",))
        self.assertTrue(self.flag.exists())
        self.assertIn("実行結果", fake.seen[-1][-1]["content"])

    def test_登録していないコマンドや外への書き込みは提案にもならない(self):
        fake, aid = self.start([act(action="run", name="rm -rf /"), act(action="write", path="../x.py", code="x = 1\n"),
                                act(action="write", path="m.py", code="def total(xs):\n    # ... 既存のまま\n"),
                                act(action="read", path=".env"), "でたらめ"])
        a = self.wait(aid, ("done",))
        self.assertIsNone(a["pending"])
        self.assertEqual(self.f.read_bytes(), BASE.encode())
        self.assertFalse(self.flag.exists())
        self.assertIn("秘密情報", fake.seen[4][-1]["content"])

    def test_省略を含む提案は承認しても適用されない(self):
        fake, aid = self.start([act(action="write", path="m.py", code="def total(xs):\n    ...\n")])
        p = self.wait(aid)["pending"]
        self.err("unresolved", self.svc.agent_approve, aid, p["id"], {}, "x")
        self.assertEqual(self.f.read_bytes(), BASE.encode())
        self.assertEqual(self.svc.agent_status(aid)["status"], "approve")

    def test_回数の上限と中止(self):
        fake, aid = self.start([act(action="list")] * 10, steps=3)
        self.assertEqual(self.wait(aid)["status"], "limit")
        self.assertEqual(len(fake.seen), 3)
        fake, aid = self.start([act(action="run", name="t")])
        a = self.wait(aid)
        self.svc.agent_stop(aid)
        self.err("stale", self.svc.agent_approve, aid, a["pending"]["id"], {}, None)
        self.assertFalse(self.flag.exists())

    def test_既定は接続なし_転送には従わない(self):
        self.assertEqual(self.svc.llm_info()["connected"], False)
        self.err("llm_off", self.svc.agent_start, str(self.root), "直して")
        fake = FakeLLM(["REDIRECT"])
        self.addCleanup(fake.close)
        self.err("llm", llm.OpenAICompatible(fake.url, "m").complete, [])
        self.err("llm_config", self.svc.save_llm, {"url": "file:///etc/passwd"})
        self.err("llm_config", self.svc.save_llm, {"url": "http://user:pw@127.0.0.1/"})


class OptimizeTest(Base):
    def test_未使用importの削除は別の差分で_前後を比べる(self):
        src = ("import os, sys\nimport json\nfrom typing import List, Dict\n\n\ndef f(x: List[int]):\n    print(sys.argv[:0], x)\n\n\n"
               "def g(rows):\n    out = ''\n    for r in rows:\n        for c in r:\n            for d in c:\n                out += f'{d}'\n    return out\n\n\n"
               "def h(rows):\n    out = ''\n    for r in rows:\n        for c in r:\n            for d in c:\n                out += f'{d}'\n    return out\n\n\nf([1])\n")
        f = self.put(src.replace("\n", "\r\n"), "a.py")
        r = self.svc.optimize(str(self.root), "a.py")
        kinds = {x["kind"] for x in r["findings"]}
        self.assertEqual(kinds, {"未使用", "重複", "遅い箇所"})
        self.assertEqual(f.read_bytes(), src.replace("\n", "\r\n").encode())   # 調べるだけでは変えない
        self.svc.save_commands(str(self.root), [{"name": "t", "command": "{python} a.py", "timeout": 20}])
        c = self.svc.compare(r["plan"]["plan"], {}, "t", 2)
        self.svc.compares[c["compare"]].thread.join(60)
        res = self.svc.compare_status(c["compare"])
        self.assertEqual(res["status"], "done", res["message"])
        self.assertTrue(res["result"]["same"])
        self.assertEqual(f.read_bytes(), src.replace("\n", "\r\n").encode())
        self.apply(r["plan"])
        self.assertEqual(f.read_bytes(), src.replace("import os, sys\nimport json\nfrom typing import List, Dict\n",
                                                     "import sys\nfrom typing import List\n").replace("\n", "\r\n").encode())

    def test_出力が変われば知らせる(self):
        self.put("import os\nprint(1)\n", "a.py")
        p = self.svc.plan(str(self.root), "a.py", "import os\nprint(2)\n", "file")
        self.svc.save_commands(str(self.root), [{"name": "t", "command": "{python} a.py", "timeout": 20}])
        c = self.svc.compare(p["plan"], {"s0": {"decision": "accept", "candidate": 0}}, "t", 1)
        self.svc.compares[c["compare"]].thread.join(60)
        self.assertFalse(self.svc.compare_status(c["compare"])["result"]["same"])
