"""段階4: 多言語の反映、処理の流れ、依頼文。"""

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from code_intake import ask, explain, verify
from code_intake.errors import IntakeError
from code_intake.extract import extract_blocks
from code_intake.flow import Project
from code_intake.languages import language_for
from code_intake.narrate import cond_text, flat_steps
from code_intake.server import ROUTES, page
from code_intake.service import Service
from code_intake.store import Store
from code_intake.units import analyze
from code_intake.words import known

SAMPLE = Path(__file__).resolve().parent.parent / "samples"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "p"
        self.root.mkdir()
        self.svc = Service(Store(self.tmp / "home"))
        self.p = str(self.root)

    def put(self, rel, text, enc="utf-8"):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode(enc))
        return f

    def replace(self, rel, code):
        """1対1で決まる置き換えを適用する。選択が必要なら失敗させる。"""
        plan = self.svc.plan(self.p, rel, code)
        for it in plan["items"]:
            self.assertNotEqual(it["status"], "choose", it)
        pv = self.svc.preview(plan["plan"], {})
        return self.svc.apply(plan["plan"], {}, pv["sha"]), plan


CASES = {
    "a.cpp": ("#include <cmath>\nnamespace fem {\n// 面積\ndouble area(double b, double h) {\n    return b * h;\n}\n\nint n() { return 1; }\n}\n",
              "double area(double b, double h) {\n    if (b < 0) { return 0.0; }\n    return b * h;\n}\n", "b < 0", "int n() { return 1; }"),
    "A.cs": ("using System;\nnamespace Cae\n{\n    public class A\n    {\n        public int F(int x)\n        {\n            return x;\n        }\n\n        public int G() => 2;\n    }\n}\n",
             "public class A\n{\n    public int F(int x)\n    {\n        return x + 1;\n    }\n}\n", "return x + 1;", "public int G() => 2;"),
    "a.js": ("const fs = require('fs');\nfunction load(p) {\n  return fs.readFileSync(p, 'utf8'); // }\n}\nconst twice = (x) => x * 2;\nmodule.exports = { load, twice };\n",
             "function load(p) {\n  const s = fs.readFileSync(p, 'utf8');\n  return s.trim();\n}\n", "s.trim()", "const twice = (x) => x * 2;"),
    "A.jsx": ("import React from 'react';\nexport default function A({ rows }) {\n  return <p>{rows.length} 件 {'}'}</p>;\n}\nfunction B() {\n  return <b>b</b>;\n}\n",
              "function B() {\n  return <b className=\"x\">{'{'}b</b>;\n}\n", 'className="x"', "{rows.length} 件"),
    "a.rs": ("use std::fs;\n\npub struct P { x: f64 }\n\nimpl P {\n    pub fn new(x: f64) -> Self {\n        P { x }\n    }\n\n    fn get<'a>(&'a self) -> f64 {\n        self.x\n    }\n}\n",
             "impl P {\n    fn get<'a>(&'a self) -> f64 {\n        self.x * 2.0\n    }\n}\n", "self.x * 2.0", "pub fn new(x: f64)"),
    "a.css": (":root { --a: 1px }\n.ng { color: red; }\n@media print {\n  .ng { color: black; }\n}\n", ".ng {\n  color: blue;\n}\n", "color: blue", "color: black"),
    "a.py": ("import os\n\ndef f(x):\n    return x\n\ndef g():\n    return 2\n", "def f(x):\n    return x + 1\n", "x + 1", "return 2"),
}


class Replace(Base):
    def test_各言語で関数だけを置き換える(self):
        for rel, (old, new, want, keep) in CASES.items():
            with self.subTest(rel):
                f = self.put(rel, old)
                r, plan = self.replace(rel, new)
                text = f.read_text("utf-8")
                self.assertIn(want, text)
                self.assertIn(keep, text)
                self.assertIsNone(language_for(rel).check(text))
                self.svc.undo(r["apply"])
                self.assertEqual(f.read_bytes(), old.encode())

    def test_cp932とCRLFを保つ(self):
        old = "// 応力の計算\r\ndouble s(double a) {\r\n    return a; // 表示\r\n}\r\n"
        f = self.put("s.cpp", old, "cp932")
        r, _ = self.replace("s.cpp", "// 応力の計算\ndouble s(double a) {\n    return a * 2; // 表示\n}\n")
        self.assertEqual(f.read_bytes(), old.replace("return a;", "return a * 2;").encode("cp932"))
        self.svc.undo(r["apply"])
        self.assertEqual(f.read_bytes(), old.encode("cp932"))

    def test_オーバーロードは引数の型で選ぶ(self):
        f = self.put("o.cpp", "int f(int a) {\n    return 1;\n}\nint f(double a) {\n    return 2;\n}\n")
        self.replace("o.cpp", "int f(double b) {\n    return 3;\n}\n")
        self.assertEqual(f.read_text(), "int f(int a) {\n    return 1;\n}\nint f(double b) {\n    return 3;\n}\n")

    def test_曖昧なら選ばせる(self):
        self.put("o.cpp", "namespace a {\nint f(int x) {\n    return 1;\n}\n}\nnamespace b {\nint f(int x) {\n    return 2;\n}\n}\n")
        it = self.svc.plan(self.p, "o.cpp", "int f(int x) {\n    return 3;\n}\n")["items"][0]
        self.assertEqual((it["status"], it["choice"]), ("choose", None))
        self.assertGreaterEqual(len(it["candidates"]), 2)

    def test_省略を見つける(self):
        self.put("a.js", "function f(a) {\n  one(a);\n  two(a);\n}\n")
        for mark in ("// 既存のまま", "// ... existing code ...", "/* 省略 */", "/// ... existing code ..."):
            it = self.svc.plan(self.p, "a.js", "function f(a) {\n  one(a);\n  " + mark + "\n}\n")["items"][0]
            self.assertTrue(it["omissions"], mark)

    def test_文書コメントの使用例は省略とみなさない(self):
        text = "/// one\n/// // ...\n/// is returned and `buf` is unchanged.\n/// two\npub fn f() {\n    1;\n}\n"
        self.put("a.rs", text)
        self.assertEqual(self.svc.plan(self.p, "a.rs", text)["items"][0]["status"], "same")

    def test_途中で切れた回答は止める(self):
        self.put("a.cpp", CASES["a.cpp"][0])
        with self.assertRaises(IntakeError):
            p = self.svc.plan(self.p, "a.cpp", "double area(double b, double h) {\n    if (b < 0) {\n")
            self.svc.preview(p["plan"], {i["id"]: {"decision": "accept", "candidate": 0} for i in p["items"]})

    def test_HTMLの中のスクリプトと見た目(self):
        f = self.put("i.html", "<html><head><style>\n.a { color: red; }\n</style></head>\n<body><p id=\"x\">a</p>\n<script>\nfunction go() {\n  return 1;\n}\n</script></body></html>\n")
        for code, lang, want in (("function go() {\n  return 2;\n}\n", "javascript", "return 2;"), (".a { color: blue; }\n", "css", "color: blue")):
            plan = self.svc.plan(self.p, "i.html", code, "sections", lang)
            d = {i["id"]: {"decision": "accept", "candidate": i["choice"] or 0} for i in plan["items"]}
            self.svc.apply(plan["plan"], d, self.svc.preview(plan["plan"], d)["sha"])
            self.assertIn(want, f.read_text())
        self.assertIn('<p id="x">a</p>', f.read_text())
        it = self.svc.plan(self.p, "i.html", "function go() {\n  return 3;\n}\n")["items"]      # 言語名がなくても全体を消さない
        self.assertEqual([i["label"] for i in it], ["go"])

    def test_違う言語のファイルには入れない(self):
        self.put("a.py", "def f():\n    return 1\n")
        self.put("i.html", "<html><body><p>a</p></body></html>\n")
        for rel, code in (("a.py", "#include <cmath>\nint f() {\n    return 1;\n}\n"), ("i.html", "def f(x):\n    return x\n")):
            with self.assertRaises(IntakeError):
                self.svc.plan(self.p, rel, code)


class Reply(Base):
    def setUp(self):
        super().setUp()
        shutil.copytree(SAMPLE / "cae-demo", self.root, dirs_exist_ok=True)
        self.before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.reply = (SAMPLE / "copilot-reply.md").read_text("utf-8")

    def _items(self):
        bs = [b for b in self.svc.intake(self.p, self.reply)["blocks"] if not b["usage"]]
        r = self.svc.plan_many(self.p, [{"path": b["target"], "code": b["code"], "language": b["language"], "index": b["index"]} for b in bs])
        return [{"plan": f["plan"]["plan"], "decisions": {i["id"]: {"decision": "accept", "candidate": 0} for i in f["plan"]["items"] if i["choice"] is None}}
                for f in r["files"]]

    def test_回答の全ファイルをまとめて反映し取り消す(self):
        items = self._items()
        self.assertEqual(len(items), 4)
        pv = self.svc.preview_many(items)
        names = {f["name"] for f in pv["flow"]["functions"]}
        self.assertEqual(names, {"StressModel.calc_stress", "BeamSolver.stress", "App.handleRun"})
        r = self.svc.apply_many(items, pv["sha"])
        self.assertEqual(len(r["paths"]), 4)
        self.svc.undo(r["apply"])
        self.assertEqual({p: p.read_bytes() for p in self.before}, self.before)

    def test_決めていない所があれば1つも書き込まない(self):
        items = self._items()
        for x in items:
            x["decisions"] = {}
        with self.assertRaises(IntakeError):
            self.svc.preview_many(items)
        self.assertEqual({p: p.read_bytes() for p in self.before}, self.before)

    def test_確認した後にファイルが変わったら止める(self):
        items = self._items()
        sha = self.svc.preview_many(items)["sha"]
        f = self.root / "solver/src/beam.cpp"
        f.write_text(f.read_text("utf-8") + "// 追記\n", "utf-8")
        with self.assertRaises(IntakeError):
            self.svc.apply_many(items, sha)
        self.assertEqual((self.root / "pipeline/stress.py").read_bytes(), self.before[self.root / "pipeline/stress.py"])

    def test_外へは書けない(self):
        for bad in ("../x.py", "/tmp/x.py", "a/../../x.py"):
            r = self.svc.plan_many(self.p, [{"path": bad, "code": "x = 1\n", "index": 0}])
            self.assertIn("error", r["files"][0])

    def test_囲みが消えた貼り付け(self):
        text = "直しました。\n\n# pipeline/stress.py\ndef f():\n    return 1\n\nC++側です。\n\n// solver/src/beam.cpp\nint g() {\n    return 2;\n}\n"
        bs = extract_blocks(text)
        self.assertEqual([b.path_hint for b in bs], ["pipeline/stress.py", "solver/src/beam.cpp"])
        self.assertNotIn("C++側", bs[0].code)


class Flow(Base):
    def test_画面からソルバーまでたどる(self):
        shutil.copytree(SAMPLE / "cae-demo", self.root, dirs_exist_ok=True)
        ov = self.svc.flow(self.p)
        entry = next(e["id"] for e in ov["entries"] if e["path"].endswith("index.html"))
        ids = [r["id"] for r in self.svc.flow_story(self.p, entry)["rows"]]
        want = ["web/src/App.jsx#App.handleRun", "web/server.js#app.post('/api/run')", "main.py#main", "pipeline/stress.py#StressModel.evaluate", "solver/src/main.cpp#main", "solver/src/beam.cpp#BeamSolver.stress"]
        at = [ids.index(x) for x in want]
        self.assertEqual(at, sorted(at))
        bat = next(e["id"] for e in ov["entries"] if e["path"] == "起動.bat")
        st = self.svc.flow_story(self.p, bat)
        self.assertTrue(st["script"])
        self.assertEqual(st["rows"][0]["path"], "main.py")
        d = self.svc.flow_detail(self.p, "solver/src/beam.cpp#BeamSolver.load")
        self.assertEqual(d["args"], ["path"])
        self.assertTrue(any(s["type"] == "loop" for s in d["steps"]))
        self.assertTrue(d["callers"])

    def test_読み込むだけのファイルは準備に分ける(self):
        self.put("run.py", "import part\n\ndef main():\n    part.work()\n\nif __name__ == '__main__':\n    main()\n")
        self.put("part.py", "import logging\nlog = logging.getLogger('a')\n\ndef work():\n    return 1\n")
        st = self.svc.flow_story(self.p, self.svc.flow(self.p)["entries"][0]["id"])
        self.assertEqual([r["id"] for r in st["prep"]], ["part.py#(最初に動く部分)"])
        self.assertEqual([r["id"] for r in st["rows"]], ["run.py#__main__", "run.py#main", "part.py#work"])

    def test_自分を呼ぶ処理でも止まる(self):
        self.put("m.py", "def a(n):\n    return b(n)\n\ndef b(n):\n    return a(n - 1) if n else 0\n\nif __name__ == '__main__':\n    a(3)\n")
        rows = self.svc.flow_story(self.p, self.svc.flow(self.p)["entries"][0]["id"])["rows"]
        self.assertTrue(any(r["loop"] for r in rows))

    def test_手順の言葉(self):
        src = {"a.cpp": "void f(std::istream& in) {\n  std::string s;\n  while (std::getline(in, s)) {\n    std::cout << s << std::endl;\n  }\n  throw std::runtime_error(\"x\");\n}\n",
               "a.py": "def f(p):\n    for x in open(p):\n        if not x:\n            continue\n        print(x)\n    raise ValueError('x')\n"}
        for rel, text in src.items():
            u = analyze(rel, text.rstrip("\n").split("\n"))
            f = next(f for f in u.funcs if f.name == "f")
            kinds = [s.type for _, s in flat_steps(f.steps)]
            self.assertIn("loop", kinds)
            self.assertEqual(kinds[-1], "stop")
        self.assertNotIn("<<", "".join(s.text for _, s in flat_steps(analyze("a.cpp", src["a.cpp"].split("\n")).funcs[0].steps)))

    def test_よく使う関数を取り違えない(self):
        for callee, want in (("os.path.join", "ファイルの場所"), ("', '.join", "つなげて"), ("thread.join", "終わるまで待つ"), ("self.btn.clicked.connect", "登録"),
                             ("cursor.execute", "データベース"), ("os.path.exists", "ある"), ("logging.getLogger", "ログ"), ("np.load", "読み込む")):
            self.assertIn(want, known(callee)[0], callee)
        self.assertIsNone(known("self.task.execute"))
        for text, want in (("!fs.existsSync(p)", "p が存在しない"), ("name.startsWith('a')", "name が 'a' で始まる"), ("v.empty()", "v が空である"),
                           ("a.has(x) && !b.empty()", "a に x が含まれる、かつ b が空でない"), ("ready(a) == f(b)", "ready(a) が f(b) と等しい")):
            self.assertEqual(cond_text(text), want)
        u = analyze("a.py", ["def f(p):", "    if not os.path.exists(p) or isinstance(p, str):", "        return 1"])
        self.assertEqual(u.funcs[0].steps[0].text, "もし p が存在しない、または p が str という種類のデータであるとき")

    def test_壊れたファイルがあっても続ける(self):
        self.put("bad.py", "def f(:\n")
        self.put("bad.cpp", "int f() { \"\n")
        self.put("ok.py", "def g():\n    return 1\n")
        files = {f["path"]: f for f in self.svc.flow(self.p)["files"]}
        self.assertTrue(files["bad.py"]["error"])
        self.assertEqual(files["ok.py"]["count"], 1)

    def test_変わったファイルを読み直す(self):
        f = self.put("a.py", "def f():\n    return 1\n")
        pr = Project(self.root).refresh()
        f.write_text("def longer_name():\n    return 1\n")
        self.assertIn("a.py#longer_name", pr.refresh().funcs)
        f.unlink()
        self.assertFalse(pr.refresh().funcs)

    def test_保存や削除が加わると知らせる(self):
        r = explain.compare([("a.py", b"def f(p):\n    return 1\n", b"def f(p):\n    import os\n    os.remove(p)\n    return 1\n")])
        self.assertTrue(r["notes"])
        self.assertTrue(any(s["mark"] == "add" for s in r["functions"][0]["steps"]))


class Ask(Base):
    def test_選んだ関数だけ全文を入れる(self):
        self.put("a.py", "def f():\n    return 111\n\ndef g():\n    return 222\n")
        o = self.svc.ask_outline(self.p, "a.py")
        r = self.svc.ask_build(self.p, "fix", "直す", "単位は mm", [{"path": "a.py", "picks": [o["items"][0]["id"]]}], 0)
        text = r["parts"][0]
        self.assertIn("return 111", text)
        self.assertNotIn("return 222", text)
        self.assertIn("def g()", text)
        self.assertIn("単位は mm", text)
        self.assertNotIn(self.p, text)
        self.assertEqual(self.svc.ask_info(self.p)["notes"], "単位は mm")

    def test_長い依頼文を分ける(self):
        self.put("a.py", "".join(f"x{i} = {i}\n" for i in range(900)))
        parts = self.svc.ask_build(self.p, "explain", "", "", [{"path": "a.py"}], 3000)["parts"]
        self.assertGreater(len(parts), 2)
        self.assertTrue(all(len(p) <= 3100 for p in parts))
        self.assertTrue(all(p.count("```") % 2 == 0 for p in parts))
        for i in range(900):
            self.assertTrue(any(f"x{i} = {i}\n" in p for p in parts))

    def test_秘密の疑いを知らせる(self):
        bad = ['password = "abcdefg"', r"C:\Users\taro\x", r"\\fs01\share", "a@example.com", "192.168.0.1", "社外秘"]
        for x in bad:
            self.assertTrue(ask.risks(x), x)
        self.assertFalse(ask.risks("x = a @ b\nversion = 10.2\nreturn 1 // 説明"))
        self.put(".env", "A=1\n")
        with self.assertRaises(IntakeError):
            self.svc.ask_build(self.p, "fix", "x", "", [{"path": ".env"}], 0)
        with self.assertRaises(IntakeError):
            self.svc.ask_build(self.p, "fix", "x", "", [{"path": "../home/x.py"}], 0)


class Check(Base):
    def test_Windowsのnpm(self):
        found = {"npm": r"C:\Program Files\nodejs\npm.CMD", "cargo": r"C:\c\cargo.exe"}.get
        self.assertEqual(verify.windows_command("npm run build", found), r'"C:\Program Files\nodejs\npm.CMD" run build')
        self.assertEqual(verify.windows_command("cargo test", found), "cargo test")
        self.assertIn("main.py", verify.windows_command("{python} main.py", found))

    def test_エラーの場所を読む(self):
        for log, want in (("src/a.cpp:12:5: error: x", ("src/a.cpp", 12)), (r"C:\p\a.cpp(7): error C2065: x", (r"C:\p\a.cpp", 7)),
                          (r"C:\p\A.cs(3,9): error CS0103: x [C:\p\a.csproj]", (r"C:\p\A.cs", 3)), ("error[E0425]: x\n  --> src/main.rs:4:9", ("src/main.rs", 4)),
                          ("Error: x\n    at load (/p/a.js:9:3)", ("/p/a.js", 9)), ('  File "/p/a.py", line 2, in f', ("/p/a.py", 2))):
            self.assertIn(want, verify.frames(log), log)

    def test_候補を出すだけで登録も実行もしない(self):
        shutil.copytree(SAMPLE / "cae-demo", self.root, dirs_exist_ok=True)
        c = self.svc.suggest_commands(self.p)["items"]
        text = " ".join(x["command"] for x in c)
        for w in ("main.py data/beam.csv", "cargo check", "cmake", "dotnet build", "npm"):
            self.assertIn(w, text)
        self.assertEqual(self.svc.commands(self.p), [])
        self.assertFalse((self.root / "build").exists())

    def test_全言語の構文を調べる(self):
        self.put("a.cpp", "int f() {\n")
        self.put("b.rs", "fn f() {}\n")
        r = self.svc.syntax(self.p)
        self.assertEqual([e["path"] for e in r["errors"]], ["a.cpp"])
        self.assertEqual(r["count"], 2)


class Screen(unittest.TestCase):
    def test_画面は1枚で外部を参照しない(self):
        html = page()
        self.assertNotIn("/*__", html)
        self.assertNotRegex(html, r"(?:src|href)=[\"']?https?:")
        self.assertNotIn("innerHTML", html)
        self.assertNotIn("</script>", html[html.index("<script"):html.rindex("</script>")])
        used = set(re.findall(r"\bapi\(\"(\w+)\"", html))
        self.assertFalse(used - set(ROUTES) - {"quit"}, "画面が使う操作は、すべてサーバにある")


if __name__ == "__main__":
    unittest.main()
