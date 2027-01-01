"""段階1の完了条件。"""

import os
import tempfile
import unittest
from pathlib import Path

from code_intake import planner
from code_intake.errors import IntakeError
from code_intake.extract import extract_blocks
from code_intake.omission import is_marker
from code_intake.service import Service
from code_intake.store import Change, Store
from code_intake.textio import sha256

BASE = '''\
#!/usr/bin/env python3
"""説明。"""
import os
from typing import Dict, List

LIMIT = 10


# 合計を出す
def total(xs):
    return sum(xs)   


class Box(object):
    """箱。"""

    size = 1

    def __init__(self, a):
        self.a = a

    @property
    def value(self):
        return self.a

    @value.setter
    def value(self, v):
        self.a = v

    def show(self):
        print(self.a)


class Other:
    def show(self):
        print("other")


if __name__ == "__main__":
    print(total([1]))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = (Path(self.tmp.name) / "proj").resolve()
        self.root.mkdir()
        self.svc = Service(Store(Path(self.tmp.name) / "home"))

    def put(self, data, name="m.py"):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        return p

    def plan(self, code, name="m.py", mode="sections"):
        return self.svc.plan(str(self.root), name, code, mode)

    def apply(self, p, decisions=None):
        d = decisions or {}
        return self.svc.apply(p["plan"], d, self.svc.preview(p["plan"], d)["sha"])["apply"]

    def item(self, p, label):
        return next(i for i in p["items"] if i["label"] == label)

    def err(self, code, fn, *a, **k):
        with self.assertRaises(IntakeError) as c:
            fn(*a, **k)
        self.assertEqual(c.exception.code, code, c.exception.message)
        return c.exception


class Sections(Base):
    def test_関数の置換と取り消し(self):
        f = self.put(BASE)
        p = self.plan("def total(xs):\n    return sum(xs) * 2\n")
        self.assertEqual([i["status"] for i in p["items"]], ["replace"])
        aid = self.apply(p)
        # 受け取った側にない直前のコメントは残り、ほかは1バイトも変わらない
        self.assertEqual(f.read_bytes().decode(),
                         BASE.replace("return sum(xs)   ", "return sum(xs) * 2"))
        self.svc.undo(aid)
        self.assertEqual(f.read_bytes(), BASE.encode())
        self.err("undone", self.svc.undo, aid)

    def test_メソッドの追加(self):
        f = self.put(BASE)
        p = self.plan("class Box(object):\n    def show(self):\n        print(self.a)\n\n"
                      "    def clear(self):\n        self.a = None\n")
        self.assertEqual({i["label"]: i["status"] for i in p["items"]},
                         {"Box.show": "same", "Box.clear": "new"})
        self.assertTrue(any("__init__" in x for x in p["infos"]))
        aid = self.apply(p)
        self.assertEqual(f.read_text(), BASE.replace(
            "        print(self.a)\n", "        print(self.a)\n\n    def clear(self):\n        self.a = None\n"))
        self.svc.undo(aid)
        self.assertEqual(f.read_bytes(), BASE.encode())

    def test_同名関数が複数あれば選ばせる(self):
        f = self.put(BASE)
        p = self.plan("def show(self):\n    print('新')\n")
        it = p["items"][0]
        self.assertEqual(it["status"], "choose")
        self.assertIsNone(it["choice"])
        reps = [c for c in it["candidates"] if c["action"] == "replace"]
        self.assertEqual(len(reps), 2)
        self.err("unresolved", self.svc.preview, p["plan"], {})
        other = next(c["id"] for c in reps if "Other" in c["label"])
        self.apply(p, {it["id"]: {"decision": "accept", "candidate": other}})
        self.assertEqual(f.read_text(), BASE.replace('print("other")', "print('新')"))

    def test_同じ完全修飾名が複数(self):
        self.put("def f():\n    return 1\n\n\ndef f():\n    return 2\n")
        it = self.plan("def f():\n    return 3\n")["items"][0]
        self.assertEqual((it["status"], it["choice"]), ("choose", None))
        p = self.plan("def g():\n    return 3\n\n\ndef g():\n    return 4\n")
        self.assertTrue(all(i["choice"] is None for i in p["items"]))

    def test_propertyのsetterを取り違えない(self):
        f = self.put(BASE)
        p = self.plan("class Box(object):\n    @value.setter\n    def value(self, v):\n        self.a = v + 1\n")
        self.assertEqual([(i["label"], i["status"]) for i in p["items"]], [("Box.value (setter)", "replace")])
        self.apply(p)
        self.assertEqual(f.read_text(), BASE.replace("self.a = v\n", "self.a = v + 1\n"))

    def test_省略があると適用できない(self):
        f = self.put(BASE)
        for body in ("    # ... 既存のまま\n    return 1\n", "    ...\n", "    x = 1\n    # ... rest of code\n",
                     "    # 以下省略\n    pass\n"):
            with self.subTest(body):
                p = self.plan("def total(xs):\n" + body)
                it = p["items"][0]
                self.assertTrue(it["omissions"])
                self.assertIsNone(it["decision"])
                d = {it["id"]: {"decision": "accept"}}
                self.err("unresolved", self.svc.preview, p["plan"], d)
                self.err("unresolved", self.svc.apply, p["plan"], d, None)
                self.assertEqual(f.read_bytes(), BASE.encode())
        # 省略を補えば適用できる。補ったつもりで残っていれば止める
        d = {it["id"]: {"decision": "accept", "text": "def total(xs):\n    # 以下同様\n    return 5"}}
        self.err("unresolved", self.svc.preview, p["plan"], d)
        d[it["id"]]["text"] = "def total(xs):\n    return 5"
        self.apply(p, d)
        self.assertIn("return 5", f.read_text())

    def test_省略の確認(self):
        self.put(BASE)
        p = self.plan("def stub():\n    ...\n")
        i = p["items"][0]["id"]
        self.apply(p, {i: {"decision": "accept", "ack": True}})

    def test_クラス内の省略の目印は既存を消さない(self):
        f = self.put(BASE)
        p = self.plan("class Box(object):\n    # ... 既存のメソッド ...\n\n    def show(self):\n        return 1\n"
                      "    # 残りは変更なし\n")
        self.assertEqual([i["label"] for i in p["items"]], ["Box.show"])
        self.assertEqual(p["items"][0]["omissions"], [])
        self.apply(p)
        self.assertEqual(f.read_text(), BASE.replace(
            "def show(self):\n        print(self.a)", "def show(self):\n        return 1"))
        self.assertNotIn("既存", f.read_text())

    def test_構文エラーの入力(self):
        f = self.put(BASE)
        e = self.err("syntax", self.plan, "def total(xs:\n    return 1\n")
        self.assertEqual(e.detail["line"], 1)
        self.assertEqual(f.read_bytes(), BASE.encode())

    def test_既存が構文エラーならファイル単位(self):
        self.put("def broken(:\n")
        p = self.plan("x = 1\n")
        self.assertEqual((p["mode"], p["items"][0]["choice"]), ("file", None))

    def test_CP932とCRLF(self):
        src = ("# -*- coding: cp932 -*-\r\n# 表示①\r\ndef a():\r\n    return 'ソ表'\r\n\r\n\r\n"
               "def b():\r\n    return 2").encode("cp932")
        # 同じ文字に2つの符号がある「∪」。読み直して書くと 81BE に変わる
        src = src.replace(b"# \x95\x5c", b"# \x87\x9b\x95\x5c", 1)
        self.assertNotEqual(src.decode("cp932").encode("cp932"), src)
        f = self.put(src)
        p = self.plan("def b():\n    # 変更\n    return '予定'\n\ndef c():\n    return 3\n")
        self.assertEqual((p["encoding"], p["newline"]), ("cp932", "CRLF"))
        aid = self.apply(p)
        head = src[:src.index(b"def b")]
        self.assertEqual(f.read_bytes(), head + (
            "def b():\r\n    # 変更\r\n    return '予定'\r\n\r\n\r\ndef c():\r\n    return 3").encode("cp932"))
        self.svc.undo(aid)
        self.assertEqual(f.read_bytes(), src)

    def test_CP932で表せない文字は止める(self):
        f = self.put("def a():\n    return 'あ'\n".encode("cp932"))
        p = self.plan("def a():\n    return '😀'\n")
        self.err("unencodable", self.svc.preview, p["plan"], {})
        self.assertIn("あ".encode("cp932"), f.read_bytes())

    def test_BOMと混在改行(self):
        src = b"\xef\xbb\xbfimport os\r\nX = 1\nY = 2\r\nZ = 3\r\n"
        f = self.put(src)
        p = self.plan("import sys\nX = 5\n")
        self.apply(p)
        self.assertEqual(f.read_bytes(), b"\xef\xbb\xbfimport os\r\nimport sys\r\nX = 5\r\nY = 2\r\nZ = 3\r\n")
        f.write_bytes(b"\xef\xbb\xbfdef a():\n    return 1\n")
        self.apply(self.plan("import sys\n\ndef a():\n    return 2\n"))
        self.assertEqual(f.read_bytes(), b"\xef\xbb\xbfimport sys\ndef a():\n    return 2\n")

    def test_却下した部分は変わらない(self):
        f = self.put(BASE)
        p = self.plan("LIMIT = 99\n\ndef total(xs):\n    return 0\n\nclass Box(object):\n    size = 2\n")
        d = {self.item(p, "total")["id"]: {"decision": "reject"}}
        self.apply(p, d)
        self.assertEqual(f.read_text(), BASE.replace("LIMIT = 10", "LIMIT = 99").replace("size = 1", "size = 2"))

    def test_importは足りない名前だけ足す(self):
        f = self.put(BASE)
        p = self.plan("import os\nfrom typing import List, Optional\n")
        self.assertEqual([i["status"] for i in p["items"]], ["same", "new"])
        self.apply(p)
        self.assertEqual(f.read_text(), BASE.replace(
            "import Dict, List\n", "import Dict, List\nfrom typing import Optional\n"))

    def test_字下げと複数行文字列(self):
        f = self.put("class A:\n    def f(self):\n        return 1\n")
        p = self.plan('def f(self):\n    """説明\n\n    続き\n    """\n    return """\nそのまま\n  """\n')
        it = p["items"][0]
        self.assertEqual(it["status"], "choose")
        self.apply(p, {it["id"]: {"decision": "accept", "candidate": 0}})
        self.assertEqual(f.read_text(), 'class A:\n    def f(self):\n        """説明\n\n        続き\n        """\n'
                                        '        return """\nそのまま\n  """\n')

    def test_字下げされた断片(self):
        f = self.put("class A:\n    def f(self):\n        return 1\n\n\nX = 1\n")
        p = self.plan("    def g(self):\n        return 2\n")
        it = p["items"][0]
        self.assertIsNone(it["choice"])
        c = next(c for c in it["candidates"] if "クラス A" in c["label"])
        self.apply(p, {it["id"]: {"decision": "accept", "candidate": c["id"]}})
        self.assertEqual(f.read_text(), "class A:\n    def f(self):\n        return 1\n\n"
                                        "    def g(self):\n        return 2\n\n\nX = 1\n")

    def test_デコレータと引数の警告(self):
        self.put(BASE)
        w = self.item(self.plan("class Box(object):\n    def value(self, x):\n        return 1\n"), "Box.value")
        self.assertTrue(any("@property" in x for x in w["warnings"]))
        self.assertTrue(any("引数" in x for x in w["warnings"]))

    def test_似た関数は改名の候補にする(self):
        body = "(rows):\n    out = []\n    for r in rows:\n        out.append(r.strip().lower())\n    return out\n"
        self.put("def clean" + body)
        it = self.plan("def clean_rows" + body)["items"][0]
        self.assertEqual((it["status"], it["candidates"][0]["action"]), ("choose", "replace"))

    def test_新しい関数は本体の前に入る(self):
        f = self.put(BASE)
        self.apply(self.plan("def extra():\n    return 1\n"))
        self.assertEqual(f.read_text(), BASE.replace(
            "if __name__", "def extra():\n    return 1\n\n\nif __name__"))

    def test_同じ置き場所への二重適用を止める(self):
        self.put("def f():\n    return 1\n")
        p = self.plan("def f():\n    return 3\n\n\ndef f():\n    return 4\n")
        d = {i["id"]: {"decision": "accept", "candidate": 0} for i in p["items"]}
        self.err("overlap", self.svc.preview, p["plan"], d)

    def test_結果が壊れるなら止める(self):
        f = self.put(BASE)
        p = self.plan("def total(xs):\n    return 1\n")
        self.err("result_syntax", self.svc.preview, p["plan"],
                 {p["items"][0]["id"]: {"decision": "accept", "text": "return 1"}})
        self.assertEqual(f.read_bytes(), BASE.encode())

    def test_未対応の種類はファイル単位(self):
        f = self.put("a\r\nb\r\n", "x.txt")
        p = self.plan("a\nc\n", "x.txt")
        self.assertEqual(p["mode"], "file")
        self.assertIsNone(p["items"][0]["choice"])
        self.apply(p, {"s0": {"decision": "accept", "candidate": 0}})
        self.assertEqual(f.read_bytes(), b"a\r\nc\r\n")
        p = self.plan("a\n// ... existing code ...\n", "x.txt")
        self.assertTrue(p["items"][0]["omissions"])


class Writing(Base):
    def test_確認後の変更で中止(self):
        f = self.put(BASE)
        p = self.plan("LIMIT = 1\n")
        sha = self.svc.preview(p["plan"], {})["sha"]
        f.write_text(BASE + "# 手で編集\n")
        self.err("changed", self.svc.apply, p["plan"], {}, sha)
        self.assertTrue(f.read_text().endswith("# 手で編集\n"))
        self.assertEqual(self.svc.history()["items"], [])

    def test_確認した内容と違う選択は適用しない(self):
        self.put(BASE)
        p = self.plan("LIMIT = 1\n\ndef total(xs):\n    return 1\n")
        sha = self.svc.preview(p["plan"], {})["sha"]
        self.err("stale", self.svc.apply, p["plan"], {p["items"][0]["id"]: {"decision": "reject"}}, sha)

    def test_手編集後の取り消しは警告する(self):
        f = self.put(BASE)
        aid = self.apply(self.plan("LIMIT = 1\n"))
        mine = f.read_bytes() + b"# mine\n"
        f.write_bytes(mine)
        self.err("edited", self.svc.undo, aid)
        self.assertEqual(f.read_bytes(), mine)
        uid = self.svc.undo(aid, True)["undo"]
        self.assertEqual(f.read_bytes(), BASE.encode())
        self.svc.undo(uid)  # 消えた手編集も戻せる
        labels = [x["label"] for x in self.svc.history(str(self.root))["items"]]
        self.assertTrue(labels[0].startswith("もう一度反映: "), labels)
        self.assertTrue(labels[1].startswith("元に戻した: "), labels)
        self.assertEqual(f.read_bytes(), mine)

    def test_新規ファイルとフォルダ(self):
        aid = self.apply(self.plan("x = 1\n", "a/b/new.py"))
        self.assertEqual((self.root / "a/b/new.py").read_bytes(), b"x = 1\n")
        self.svc.undo(aid)
        self.assertFalse((self.root / "a").exists())

    def test_外への書き込みを拒否(self):
        out = Path(self.tmp.name) / "out"
        out.mkdir()
        for bad in ("../x.py", "a/../../x.py", "/tmp/x.py", "C:\\x.py", "..\\x.py", "a\\..\\..\\x.py", "nul.py",
                    ".git/hooks/pre-commit", ".GIT/config", "a:b.py", "", "x.py.", "con"):
            with self.subTest(bad):
                self.err("path", self.plan, "x = 1\n", bad)
                self.err("path", self.svc.store.apply, self.root, [Change(bad, None, b"x")], "t")
        os.symlink(out, self.root / "link")
        (out / "t.py").write_text("x = 1\n")
        os.symlink(out / "t.py", self.root / "f.py")
        self.err("path", self.plan, "x = 2\n", "link/t.py")
        self.err("path", self.plan, "x = 2\n", "f.py")
        self.assertEqual((out / "t.py").read_text(), "x = 1\n")

    def test_途中で失敗したら全部戻す(self):
        a = self.put("a\n", "a.txt")
        (self.root / "d").mkdir()
        b = self.put("b\n", "d/b.txt")
        os.chmod(self.root / "d", 0o500)
        self.addCleanup(os.chmod, self.root / "d", 0o700)
        self.err("write", self.svc.store.apply, self.root, [
            Change("a.txt", sha256(b"a\n"), b"A\n"), Change("d/b.txt", sha256(b"b\n"), b"B\n")], "t")
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b"a\n", b"b\n"))

    def test_権限を保つ(self):
        f = self.put(BASE)
        f.chmod(0o755)
        self.apply(self.plan("LIMIT = 1\n"))
        self.assertEqual(f.stat().st_mode & 0o777, 0o755)


class Extract(Base):
    def test_回答文から抜き出す(self):
        text = ("次のように直します。\n\n**src/a.py**\n```python\nx = 1\n```\n\n```bash\npython a.py\n```\n"
                "1. 手順\n   ```py title=\"b.py\"\n   def f():\n       return 1\n   ```\n```python:c/d.py\ny = 2\n")
        b = extract_blocks(text)
        self.assertEqual([(x.language, x.path_hint) for x in b],
                         [("python", "src/a.py"), ("bash", ""), ("python", "b.py"), ("python", "c/d.py")])
        self.assertEqual(b[2].code, "def f():\n    return 1\n")
        self.assertTrue(b[3].warning)

    def test_文字列内の囲みで分割しない(self):
        code = 'DOC = """\n```python\nx\n```\n"""\n'
        self.assertEqual([x.code for x in extract_blocks(code)], [code])

    def test_入れ子の囲み(self):
        b = extract_blocks("````md\n```python\nx\n```\n````\n")
        self.assertEqual(len(b), 1)

    def test_ファイルの推定(self):
        self.put(BASE, "pkg/m.py")
        self.put("def other():\n    pass\n", "n.py")
        r = self.svc.intake(str(self.root), "```python\ndef total(xs):\n    return 1\n```")
        self.assertEqual(r["blocks"][0]["target"], "pkg/m.py")
        self.put(BASE, "copy.py")
        r = self.svc.intake(str(self.root), "```python\ndef total(xs):\n    return 1\n```")
        self.assertEqual(r["blocks"][0]["target"], "")  # 2つあるなら選ばせる
        self.assertEqual(len(r["blocks"][0]["targets"]), 2)

    def test_省略の判定(self):
        for s in ("# ... existing code ...", "# 既存のまま", "# …", "# (省略)", "# 以下同様", "# rest of the code",
                  "# 残りの処理は変更なし", "# 既存のコード", "# your code here", "# （略）"):
            self.assertTrue(is_marker(s), s)
        for s in ("# 省略時は10を使う", "# 合計を計算する", "# returns the code", "# 戦略を選ぶ", "# type: ignore",
                  "# noqa: E501"):
            self.assertFalse(is_marker(s), s)


class Randomized(Base):
    def test_採用した範囲の外は変わらない(self):
        """全セクションを1つずつ置き換え、前後のバイト列が元と同じか確かめる。"""
        for raw in (BASE.encode(), BASE.replace("\n", "\r\n").encode("cp932"), BASE.rstrip("\n").encode()):
            f = self.put(raw)
            for s, new in (("total", "def total(xs):\n    return 7\n"), ("LIMIT", "LIMIT = 7\n"),
                           ("__main__", "if __name__ == '__main__':\n    pass\n"),
                           ("Box.show", "class Box(object):\n    def show(self):\n        return 7\n")):
                p = self.plan(new)
                it = self.item(p, s)
                cand = self.svc.plans[p["plan"]][1].items[0].candidates[it["choice"]]
                doc = self.svc.plans[p["plan"]][1].doc
                aid = self.apply(p)
                got = f.read_bytes()
                pre, post = b"".join(doc.raw_lines[:cand.start]), b"".join(doc.raw_lines[cand.end:])
                self.assertTrue(got.startswith(pre) and got.endswith(post), s)
                self.svc.undo(aid)
                self.assertEqual(f.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
