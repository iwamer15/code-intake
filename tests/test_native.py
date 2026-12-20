"""C++ / Rust の実行の記録(記録用の写しへの差し込み)。"""

import hashlib
import json
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from code_intake import native
from code_intake.service import Service
from code_intake.store import Store

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "cae-demo"
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")

CALC = """#include <stdexcept>
#include <cstdio>

// 割り算
double divide(double a, double b) {
    if (b == 0) throw std::runtime_error("section is zero");
    return a / b;
}

constexpr int twice(int x) { return x * 2; }

struct Box {
    Box() = default;
    int size() const { return twice(3); }
};

int main(int argc, char**) {
    Box b;
    double s = 0;
    for (int i = 0; i < 3; ++i) s += divide(10, 2);
    std::printf("%f %d\\n", s, b.size());
    if (argc > 1) divide(1, 0);
    return 0;
}
"""


def digest(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class Instrument(unittest.TestCase):
    def test_CPPは行番号を変えずに関数の先頭へ入れる(self):
        text, sites = native.instrument_cpp(CALC, "src/calc.cpp", 10)
        self.assertEqual([s[2] for s in sites], ["divide", "size", "main"])     # constexpr と = default は除く
        self.assertEqual(sites[0], ("src/calc.cpp", 5, "divide"))
        lines = text.split("\n")
        self.assertEqual(lines[0], '#include "../.code-intake-probe/ci_probe.hpp"')
        self.assertEqual(lines[1], "#line 1")
        body = lines[2:]
        self.assertEqual(len(body), len(CALC.split("\n")))
        self.assertEqual(body[4], "double divide(double a, double b) {ci_probe::Guard ci_g_(10);")
        clean = [re.sub(r"ci_probe::Guard ci_g_\(\d+\);", "", x) for x in body]
        self.assertEqual(clean, CALC.split("\n"))                  # 差し込んだ1文のほかは元のまま

    def test_プリコンパイル済みヘッダの後ろに入れる(self):
        src = '#include "pch.h"\n#include <vector>\nint f() {\n  return 1;\n}\n'
        text, _ = native.instrument_cpp(src, "a/b/f.cpp", 0)
        lines = text.split("\n")
        self.assertEqual(lines[:4], ['#include "pch.h"', '#include "../../.code-intake-probe/ci_probe.hpp"', "#line 2", "#include <vector>"])

    def test_Rustは関数の先頭とcrateの末尾に入れる(self):
        src = ("mod units;\n\nfn convert(t: &str) -> String {\n    t.to_string()\n}\n\n"
               "const fn k() -> u32 { 3 }\nasync fn later() {}\n\nfn main() {\n    convert(\"a\");\n}\n")
        text, sites = native.instrument_rust(src, "c/src/main.rs", 0, "../../.code-intake-probe/ci_probe_rs0.rs")
        self.assertEqual([s[2] for s in sites], ["convert", "main"])
        lines = text.split("\n")
        self.assertEqual(lines[2], "fn convert(t: &str) -> String { let _ci_g = crate::ci_probe::enter(0);")
        self.assertEqual(lines[6], "const fn k() -> u32 { 3 }")
        self.assertEqual(lines[12], '#[allow(warnings)] #[path = "../../.code-intake-probe/ci_probe_rs0.rs"] mod ci_probe;')
        self.assertEqual(native.instrument_rust("#![no_std]\nfn f() {}\n", "x.rs", 0)[1], [])

    def test_写しは元を変えず_変わったものだけ書く(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        root, dest = tmp / "p", tmp / "copy"
        shutil.copytree(SAMPLE, root)
        (root / "build").mkdir()
        (root / "build" / "old.o").write_bytes(b"x")
        before = digest(root)
        a = native.sync(root, dest)
        self.assertEqual(digest(root), before)
        self.assertEqual((a["cpp"], a["rust"]), (True, True))
        self.assertFalse((dest / "build").exists())                   # ビルドの出力は写さない
        sites = native.load_sites(dest)
        self.assertIn(["solver/src/beam.cpp", 27, "stress"], sites)
        self.assertIn(["converter/src/units.rs", 2, "mm_to_m"], sites)
        rs = (dest / ".code-intake-probe" / "ci_probe_rs0.rs").read_text("utf-8")
        self.assertNotIn("/*__", rs)
        self.assertIn(f"const N: usize = {len(sites)};", rs)
        self.assertIn("mod ci_probe;", (dest / "converter/src/main.rs").read_text("utf-8"))
        self.assertNotIn("mod ci_probe;", (dest / "converter/src/units.rs").read_text("utf-8"))
        b = native.sync(root, dest)
        self.assertEqual((b["copied"], b["written"], b["removed"]), (0, 0, 0))
        (root / "data" / "beam.csv").unlink()
        self.assertEqual(native.sync(root, dest)["removed"], 1)
        self.assertFalse((dest / "data" / "beam.csv").exists())

    def test_記録を合わせる(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        sites = [["s/a.cpp", 3, "f"], ["s/a.cpp", 9, "main"], ["c/src/main.rs", 4, "run"]]
        (tmp / "native-1-cpp.json").write_text(json.dumps({"lang": "cpp", "done": False, "fn": [[0, 2, 1.5, 1.0], [1, 1, 3.0, 1.5]],
                                                          "stack": [1, 0], "exc": {"site": 0, "type": "St13runtime_error", "msg": "x"}}))
        (tmp / "native-2-rs0.json").write_text(json.dumps({"lang": "rust", "done": True, "fn": [[2, 1, 0.1, 0.1]], "stack": [],
                                                          "exc": {"site": 2, "type": "panic", "msg": "boom", "file": "src/main.rs", "line": 6}}))
        (tmp / "native-3-cpp.json").write_text("{壊れた")
        m = native.merge(None, tmp, sites)
        self.assertIn(["s/a.cpp", 3, "f", 2, 1.5, 1.0, "native"], m["fn"])
        self.assertEqual(m["stack"], [["s/a.cpp", 9, "main", 9, "native"], ["s/a.cpp", 3, "f", 3, "native"]])
        self.assertEqual(m["exc"], {"type": "panic", "msg": "boom", "where": ["c/src/main.rs", 6]})
        self.assertEqual(native._cpp_type("St13runtime_error"), "std::runtime_error")
        self.assertEqual(native._cpp_type("class std::out_of_range"), "std::out_of_range")


@unittest.skipUnless(CXX, "C++ のコンパイラがない")
class CppRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "p"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "calc.cpp").write_text(CALC, "utf-8")
        self.svc = Service(Store(self.tmp / "home"))
        self.p = str(self.root)
        self.svc.save_commands(self.p, [
            {"name": "ビルド", "command": f"{CXX} -std=c++11 -Wall -Wextra -Werror -o calc src/calc.cpp", "timeout": 120},
            {"name": "動かす", "command": "./calc", "timeout": 30},
            {"name": "ゼロ", "command": "./calc zero", "timeout": 30}])

    def go(self, name, **kw):
        j = self.svc.run(self.p, name, **kw)
        while j["status"] == "running":
            time.sleep(.05)
            j = self.svc.job(j["job"])
        return j

    def test_ビルドの候補を出す(self):
        plan = self.svc.trace_plan(self.p, "動かす")
        self.assertEqual(plan["native"], {"cpp": True, "rust": False})
        self.assertEqual(plan["before"], ["ビルド"])

    def test_回数と止まった場所を流れに重ねる(self):
        before = digest(self.root)
        j = self.go("動かす", trace=True, before=["ビルド"], record_native=True)
        self.assertEqual(j["status"], "ok", j["log"])
        self.assertIn("▶ ビルド", j["log"])
        f = self.svc.flow_run(self.p)["run"]["funcs"]
        self.assertEqual(f["src/calc.cpp#divide"]["calls"], 3)
        self.assertEqual(f["src/calc.cpp#Box.size"]["calls"], 1)
        self.assertNotIn("src/calc.cpp#twice", f)
        self.assertEqual(digest(self.root), before)                  # 元のプロジェクトは変わらない
        self.assertFalse((self.root / "calc").exists())
        j = self.go("ゼロ", trace=True, before=["ビルド"], record_native=True)
        self.assertEqual(j["status"], "failed")
        run = self.svc.flow_run(self.p)["run"]
        self.assertEqual(run["error_at"], "src/calc.cpp#divide")
        self.assertEqual(run["error"]["type"], "std::runtime_error")
        self.assertEqual(run["funcs"]["src/calc.cpp#divide"]["calls"], 4)
        self.assertEqual(self.svc.trace_plan(self.p, "ゼロ")["before"], ["ビルド"])   # 選んだものを覚える

    def test_ビルドに失敗したらそこで止める(self):
        self.svc.save_commands(self.p, [{"name": "壊れたビルド", "command": f"{CXX} no_such_file.cpp", "timeout": 60},
                                        {"name": "動かす", "command": "./calc", "timeout": 30}])
        j = self.go("動かす", trace=True, before=["壊れたビルド"], record_native=True)
        self.assertEqual((j["status"], j["failed_step"]), ("failed", "壊れたビルド"))
        self.assertNotIn("▶ 本番", j["log"])

    def test_記録しないなら写しを作らない(self):
        j = self.go("ビルド", trace=False)
        self.assertEqual(j["status"], "ok", j["log"])
        self.assertTrue((self.root / "calc").exists())                # 普段の実行は元の場所で行う
        self.assertFalse((self.tmp / "home" / "trace").exists())


@unittest.skipUnless(CXX and shutil.which("cmake"), "cmake がない")
class SampleSolver(unittest.TestCase):
    def test_サンプルのソルバーをcmakeでビルドして記録する(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = tmp / "p"
        shutil.copytree(SAMPLE, root)
        svc, p = Service(Store(tmp / "home")), str(root)
        svc.save_commands(p, [{"name": "準備", "command": "cmake -S solver -B build", "timeout": 300},
                              {"name": "ビルド", "command": "cmake --build build", "timeout": 600},
                              {"name": "ソルバー", "command": "build/beam_solver data/beam.csv", "timeout": 60}])
        j = svc.run(p, "ソルバー", True, ["準備", "ビルド"], True)
        while j["status"] == "running":
            time.sleep(.1)
            j = svc.job(j["job"])
        self.assertEqual(j["status"], "ok", j["log"])
        f = svc.flow_run(p)["run"]["funcs"]
        self.assertEqual(f["solver/src/beam.cpp#BeamSolver.stress"]["calls"], 3)
        self.assertEqual(f["solver/src/main.cpp#main"]["calls"], 1)


if __name__ == "__main__":
    unittest.main()
