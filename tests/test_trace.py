"""実行の記録(どの処理が動いたか)を、流れの画面に重ねる。"""

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from code_intake import verify
from code_intake.service import Service
from code_intake.store import Store
from code_intake.textio import IntakeError

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "cae-demo"


class Trace(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "p"
        shutil.copytree(SAMPLE, self.root)
        (self.root / "data" / "zero.csv").write_text("node,moment,section\n1,30,0\n", "utf-8")
        self.svc = Service(Store(self.tmp / "home"))
        self.p = str(self.root)

    def run_cmd(self, command, trace=True):
        self.svc.save_commands(self.p, [{"name": "x", "command": command, "timeout": 60}])
        j = self.svc.run(self.p, "x", trace)
        while j["status"] == "running":
            time.sleep(.05)
            j = self.svc.job(j["job"])
        return j

    def test_記録できるコマンドだけをトレーサに通す(self):
        t = verify.TRACERS
        self.assertEqual(verify.trace_argv("{python} -u main.py a.csv")[1:], [str(t / "tracer.py"), "script", "main.py", "a.csv"])
        self.assertEqual(verify.trace_argv("python -m unittest -q")[1:4], [str(t / "tracer.py"), "module", "unittest"])
        self.assertEqual(verify.trace_argv('py -3 "a b.py"', "win32"), ["py", "-3", str(t / "tracer.py"), "script", "a b.py"])
        self.assertEqual(verify.trace_argv("node web/server.js")[1:3], ["--require", str(t / "tracer_node.js")])
        for c in ("npm run build", "cargo test", "{python} -c print(1)", "dotnet run"):
            self.assertIsNone(verify.trace_argv(c), c)

    def test_動いた処理と回数を重ねる(self):
        j = self.run_cmd("{python} main.py data/beam.csv")
        self.assertEqual(j["status"], "ok")
        self.assertTrue(j["traced"])
        run = self.svc.flow_run(self.p)["run"]
        f = run["funcs"]
        self.assertEqual(f["pipeline/stress.py#StressModel.calc_stress"]["calls"], 3)
        self.assertIn("main.py#__main__", f)
        self.assertNotIn("main.py#run_solver", f)      # --solver を付けていないので動かない
        self.assertTrue(run["counted"])
        self.assertEqual(run["lost"], 0)
        self.assertFalse(self.svc.jobs[j["job"]][1]._tmp.exists())      # 一時ファイルは片付ける

    def test_実際に動いた始まりを選ぶ(self):
        for command, want in (("{python} main.py data/beam.csv", "main.py|main.py#__main__"),       # 同じ処理を含む 起動.bat より先
                              ("{python} main.py data/zero.csv", "main.py|main.py#__main__"),       # 途中で止まっても
                              ('{python} tests/only_import.py', "")):                                # 読み込んだだけなら選ばない
            with self.subTest(command):
                (self.root / "tests").mkdir(exist_ok=True)
                (self.root / "tests" / "only_import.py").write_text("import sys\nsys.path.insert(0, '.')\nimport main\n", "utf-8")
                self.run_cmd(command)
                run = self.svc.flow_run(self.p)["run"]
                self.assertEqual(run["entry"], want)
                if want:
                    self.assertIn(want, [e["id"] for e in self.svc.flow(self.p)["entries"]])

    def test_止まった処理を示す(self):
        j = self.run_cmd("{python} main.py data/zero.csv")
        self.assertEqual(j["status"], "failed")
        run = self.svc.flow_run(self.p)["run"]
        self.assertEqual(run["error_at"], "pipeline/stress.py#StressModel.calc_stress")
        self.assertIn("ZeroDivisionError", run["funcs"][run["error_at"]]["error"])
        self.assertIn("ZeroDivisionError", j["log"])        # 普段と同じエラー表示も残る
        self.assertNotIn("tracer.py", j["log"])

    def test_記録しない実行は流れを変えない(self):
        self.run_cmd("{python} main.py data/beam.csv", trace=False)
        self.assertIsNone(self.svc.flow_run(self.p)["run"])

    def test_実行後にコードが変わったら知らせる(self):
        self.run_cmd("{python} main.py data/beam.csv")
        time.sleep(.05)
        f = self.root / "pipeline" / "loader.py"
        f.write_text(f.read_text("utf-8") + "\n", "utf-8")
        self.assertEqual(self.svc.flow_run(self.p)["run"]["changed"], ["pipeline/loader.py"])
        self.svc.forget_run(self.p)
        self.assertIsNone(self.svc.flow_run(self.p)["run"])

    def test_消した記録は戻せる(self):
        with self.assertRaises(IntakeError):
            self.svc.restore_run(self.p)
        self.run_cmd("{python} main.py data/beam.csv")
        before = self.svc.flow_run(self.p)["run"]
        self.svc.forget_run(self.p)
        self.svc.forget_run(self.p)                       # 2回消しても、控えは残る
        self.svc.restore_run(self.p)
        self.assertEqual(self.svc.flow_run(self.p)["run"], before)
        self.svc.forget_run(self.p)
        self.run_cmd("{python} main.py data/beam.csv")    # 新しい記録は上書きしない
        with self.assertRaises(IntakeError):
            self.svc.restore_run(self.p)

    @unittest.skipUnless(shutil.which("node"), "Node.js がない")
    def test_NodeJSの処理も記録する(self):
        (self.root / "calc.js").write_text(
            "function area(b, h) {\n  return b * h;\n}\nconst twice = (x) => x * 2;\n"
            "[1, 2].forEach((n) => { console.log(twice(area(n, 3))); });\n"
            "const app = { get(p, f) { f(); } };\napp.get('/api/x', (req, res) => {\n  area(1, 1);\n});\n", "utf-8")
        j = self.run_cmd("node calc.js")
        self.assertEqual(j["status"], "ok", j["log"])
        f = self.svc.flow_run(self.p)["run"]["funcs"]
        self.assertEqual(f["calc.js#area"]["calls"], 3)
        self.assertEqual(f["calc.js#twice"]["calls"], 2)
        self.assertIn("calc.js#app.get('/api/x')", f)      # 名前のない関数は、書かれた場所で対応づける

    @unittest.skipUnless(shutil.which("node"), "Node.js がない")
    def test_Nodeの回数は呼ばれた数になる(self):
        (self.root / "count.mjs").write_text(
            "const wait = (ms) => new Promise((r) => setTimeout(r, ms));\n"
            "function total(xs) {\n  return xs.map((x) => x * 2)\n    .reduce((a, b) => a + b, 0);\n}\n"
            "async function slow() {\n  for (let i = 0; i < 4; i++) await wait(100);\n}\n"        # 途中で書き出しをまたぐ
            "function* items() {\n  yield 1;\n  yield 2;\n}\n"
            "const app = { get(p, f) { f(); } };\n"
            "app.get('/api/x', async () => { [1, 2, 3].forEach((x) => total([x])); await wait(1); });\n"
            "app.get('/api/y',\n  () => {\n    [1, 2].map((x) => x);\n  });\n"                                 # 関数が次の行から始まる
            "total([1, 2, 3]);\nawait Promise.all([slow(), slow()]);\n[...items()];\n", "utf-8")
        j = self.run_cmd("node count.mjs")
        self.assertEqual(j["status"], "ok", j["log"])
        f = self.svc.flow_run(self.p)["run"]["funcs"]
        got = {k.split("#")[1]: v["calls"] for k, v in f.items()}
        self.assertEqual((got["total"], got["slow"], got["items"], got["app.get('/api/x')"], got["app.get('/api/y')"]), (4, 2, 1, 1, 1))
        self.assertEqual(got["wait"], 9)
        self.assertEqual([v for k, v in got.items() if "total" not in k and k.startswith(("<", "("))], [1], got)      # ファイルの先頭部分

    def test_Pythonの無名関数を外側の回数に足さない(self):
        (self.root / "lam.py").write_text("def pick(xs):\n    return sorted(\n        xs, key=lambda x: -x)\n\n\npick([1, 2, 3])\n", "utf-8")
        self.assertEqual(self.run_cmd("{python} lam.py")["status"], "ok")
        self.assertEqual(self.svc.flow_run(self.p)["run"]["funcs"]["lam.py#pick"]["calls"], 1)


if __name__ == "__main__":
    unittest.main()
