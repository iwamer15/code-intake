"""段階2の完了条件。"""

import base64
import io
import os
import stat
import sys
import time
import unittest
import zipfile
from unittest import mock

from code_intake import callers, verify, zipintake

from .test_stage1 import BASE, Base


def make(files, links=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (files.items() if isinstance(files, dict) else files):
            z.writestr(name, data)
        for name in links:
            i = zipfile.ZipInfo(name)
            i.create_system = 3
            i.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(i, "/etc/passwd")
    return buf.getvalue()


class Zip(Base):
    def open(self, data):
        return self.svc.zip_open(str(self.root), base64.b64encode(data).decode())

    def test_不正なZIPを拒否する(self):
        bad = [make({n: "x"}) for n in (
            "../evil.py", "a/../../evil.py", "/abs.py", "C:/x.py", "..\\evil.py", "\\\\srv\\x", "con.txt", "a/NUL",
            "a:b", "end.", "sp /x.py", "q?.py", "a//b.py")]
        bad += [make({"ok.py": "x"}, ["link"]), make([("A.py", "1"), ("a.py", "2")]), make([("a", "1"), ("a/b", "2")]),
                b"not a zip", make({}), make({"__MACOSX/a": "x"}), make({".git/../../x": "1"})]
        enc = bytearray(make({"a.py": "x"}))
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            enc[enc.index(sig) + off] |= 1
        bad.append(bytes(enc))
        broken = bytearray(make({"a.py": "hello" * 50}))
        broken[38] ^= 0xff
        bad.append(bytes(broken))
        for i, data in enumerate(bad):
            with self.subTest(i):
                self.err("zip", self.open, data)
        iso = self.svc.store.home / "isolated"
        self.assertEqual(list(iso.iterdir()) if iso.exists() else [], [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_件数とサイズの上限(self):
        with mock.patch.object(zipintake, "MAX_FILES", 2):
            self.err("zip", self.open, make({f"{i}.py": "" for i in range(3)}))
        with mock.patch.object(zipintake, "MAX_TOTAL", 1000):
            self.err("zip", self.open, make({"a": "x" * 600, "b": "x" * 600}))
            # 申告サイズを小さく偽ったZIP
            data = bytearray(make({"a": "x" * 5000}))
            n = (5000).to_bytes(4, "little")
            while n in data:
                data[data.index(n):data.index(n) + 4] = (10).to_bytes(4, "little")
            self.err("zip", self.open, bytes(data))

    def test_分類して適用し取り消す(self):
        self.put(BASE.replace("\n", "\r\n").encode("cp932"))
        self.put("same\r\n", "same.txt")
        self.put("keep\n", "old.py")
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        z = self.open(make({"proj-main/m.py": BASE.replace("LIMIT = 10", "LIMIT = 11"), "proj-main/same.txt": "same\n",
                            "proj-main/pkg/__init__.py": "", "proj-main/pkg/new.py": "x = 'あ'\r\n",
                            "proj-main/bin.dat": b"\0\1", "__MACOSX/x": "1", "proj-main/.git/config": "x"}))
        self.assertEqual((z["strip"], z["dest"]), (1, ""))
        self.assertEqual({e["path"]: e["status"] for e in z["entries"]}, {
            "m.py": "changed", "same.txt": "same", "pkg/__init__.py": "new", "pkg/new.py": "new", "bin.dat": "new"})
        self.assertEqual(z["deletes"], ["old.py"])
        self.assertEqual(len(z["skipped"]), 2)
        items = [{"path": e["path"]} for e in z["entries"] if e["status"] != "same"]
        pv = self.svc.zip_preview(z["zip"], items, [])
        a = self.svc.zip_apply(z["zip"], items, [], pv["sha"])["apply"]
        self.assertTrue((self.root / "old.py").exists())   # 削除候補は何もしない
        self.assertEqual((self.root / "m.py").read_bytes(),
                         BASE.replace("LIMIT = 10", "LIMIT = 11").replace("\n", "\r\n").encode("cp932"))
        self.assertEqual((self.root / "pkg/new.py").read_bytes(), "x = 'あ'\r\n".encode())
        self.svc.undo(a)
        self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)

    def test_削除は選んだときだけ(self):
        f = self.put("x = 1\n", "old.py")
        z = self.open(make({"a.py": "y = 1\n"}))
        pv = self.svc.zip_preview(z["zip"], [], ["old.py"])
        a = self.svc.zip_apply(z["zip"], [], ["old.py"], pv["sha"])["apply"]
        self.assertFalse(f.exists())
        self.svc.undo(a)
        self.assertEqual(f.read_bytes(), b"x = 1\n")
        self.err("input", self.svc.zip_preview, z["zip"], [], ["../x"])

    def test_省略のあるファイルは止める(self):
        f = self.put(BASE)
        z = self.open(make({"m.py": "def total(xs):\n    # ... 既存のまま\n    pass\n"}))
        self.err("unresolved", self.svc.zip_preview, z["zip"], [{"path": "m.py"}], [])
        p = self.svc.zip_plan(z["zip"], "m.py", "sections")
        d = {p["items"][0]["id"]: {"decision": "accept", "text": "def total(xs):\n    return 5"}}
        items = [{"path": "m.py", "plan": p["plan"], "decisions": d}]
        self.svc.zip_apply(z["zip"], items, [], self.svc.zip_preview(z["zip"], items, [])["sha"])
        self.assertIn("return 5", f.read_text())
        self.assertIn("class Box", f.read_text())

    def test_確認後の変更で中止(self):
        f = self.put(BASE)
        z = self.open(make({"m.py": "x = 1\n"}))
        items = [{"path": "m.py"}]
        sha = self.svc.zip_preview(z["zip"], items, [])["sha"]
        f.write_text("手編集")
        self.err("changed", self.svc.zip_apply, z["zip"], items, [], sha)
        self.assertEqual(f.read_text(), "手編集")

    def test_置き場所のフォルダを提案する(self):
        self.put("x = 1\n", "src/app/a.py")
        self.put("x = 1\n", "src/app/b.py")
        z = self.open(make({"app/a.py": "x = 2\n", "app/b.py": "x = 2\n"}))
        self.assertTrue(all(e["status"] == "changed" for e in z["entries"]))

    def test_CP932の名前(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as w:
            w.writestr("AAAA.py", "x = 1\n")
        z = self.open(buf.getvalue().replace(b"AAAA.py", "表示".encode("cp932") + b".py"))
        self.assertEqual(z["entries"][0]["path"], "表示.py")


class Callers(Base):
    def test_呼び出し元(self):
        self.put("def f(a):\n    return a\n\n\nclass C:\n    def m(self):\n        return self.n()\n\n"
                 "    def n(self):\n        return f(1)\n", "pkg/a.py")
        self.put("from pkg.a import f as g\nimport pkg.a\n\n\ndef use(x):\n    x.n()\n    pkg.a.f(2)\n    return g(1)\n", "b.py")
        self.put("def f():\n    pass\n\n\nf()\n", "other.py")
        p = self.plan("def f(a, b):\n    return b\n\n\nclass C:\n    def n(self):\n        return 2\n", "pkg/a.py")
        r = self.svc.preview(p["plan"], {})["callers"]
        got = {(c["symbol"], c["path"], c["line"], c["sure"]) for c in r}
        self.assertEqual(got, {("f", "pkg/a.py", 10, "確か"), ("f", "b.py", 7, "確か"), ("f", "b.py", 8, "確か"),
                               ("C.n", "pkg/a.py", 7, "確か"), ("C.n", "b.py", 6, "名前だけ一致")})

    def test_未審査のimport(self):
        self.put("import numpy\n", "a.py")
        code = "import os\nimport numpy as np\nimport a\nfrom . import z\nfrom requests.auth import X\nimport newmod\n"
        self.assertEqual([x["name"] for x in callers.unknown_imports(self.root, code, ["newmod.py"])], ["requests"])


class Verify(Base):
    def run_to_end(self, code, timeout=20):
        self.put(code, "job.py")
        self.svc.save_commands(str(self.root), [{"name": "t", "command": "{python} job.py", "timeout": timeout}])
        j = self.svc.run(str(self.root), "t")
        self.svc.jobs[j["job"]][1].thread.join(20)
        return self.svc.job(j["job"])

    def test_成功と失敗(self):
        self.assertEqual(self.run_to_end("print('表示')\n")["log"], "表示\n")
        j = self.run_to_end("def boom():\n    return 1 / 0\n\n\nboom()\n")
        self.assertEqual((j["status"], j["code"]), ("failed", 1))
        text = self.svc.ai_message(j["job"])["text"]
        for x in ("ZeroDivisionError", "def boom():", "job.py"):
            self.assertIn(x, text)

    def test_時間制限は子プロセスも止める(self):
        flag = self.root / "alive"
        child = f"import time; time.sleep(2.5); open({str(flag)!r}, 'w')"
        t = time.monotonic()
        j = self.run_to_end(f"import subprocess, sys, time\nprint('start', flush=True)\n"
                            f"subprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(30)\n", 1)
        self.assertEqual(j["status"], "timeout")
        self.assertIn("start", j["log"])
        self.assertLess(time.monotonic() - t, 5)
        time.sleep(2)
        self.assertFalse(flag.exists())

    def test_中止(self):
        self.put("import time\ntime.sleep(30)\n", "job.py")
        self.svc.save_commands(str(self.root), [{"name": "t", "command": "{python} job.py", "timeout": 60}])
        j = self.svc.run(str(self.root), "t")
        self.err("busy", self.svc.run, str(self.root), "t")
        self.assertEqual(self.svc.stop(j["job"])["status"], "stopped")

    def test_登録したものだけを実行し_シェルは通さない(self):
        self.err("command", self.svc.run, str(self.root), "なし")
        if sys.platform != "win32":
            self.assertEqual(verify.argv_of("echo a; rm x"), ["echo", "a;", "rm", "x"])

    def test_構文チェックは実行しない(self):
        self.put(f"open({str(self.root / 'ran')!r}, 'w')\n", "a.py")
        self.put("def (:\n", "b.py")
        r = self.svc.syntax(str(self.root))
        self.assertEqual([e["path"] for e in r["errors"]], ["b.py"])
        self.assertFalse(os.path.exists(self.root / "ran"))


if __name__ == "__main__":
    unittest.main()
