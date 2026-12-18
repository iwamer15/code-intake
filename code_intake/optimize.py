"""最適化の候補を示す。機能の変更とは別の差分にし、自動で直すのは未使用importの削除だけ。"""

from __future__ import annotations

import ast
import hashlib
import re
import shutil
import statistics
import threading
import time
import uuid
from pathlib import Path

from .callers import _parsed
from .errors import IntakeError
from .paths import SKIP_DIRS, iter_files, rel_of, safe_path
from .store import Change
from .textio import TextDoc
from .verify import Job

MAX_COPY = 200_000_000


def _used_names(tree) -> set[str]:
    used = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            used.add(n.id)
        elif isinstance(n, ast.Attribute):
            base = n
            while isinstance(base, ast.Attribute):
                base = base.value
            if isinstance(base, ast.Name):
                used.add(base.id)
    return used


def _exported(root: Path, rel: str) -> set[str]:
    """ほかのファイルが from このモジュール import している名前。"""
    mod = rel[:-3].replace("/", ".").removesuffix(".__init__")
    out = set()
    for other, _, tree in _parsed(root):
        if other == rel:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module and (mod == n.module or mod.endswith("." + n.module)):
                out.update(a.name for a in n.names)
    return out


def unused_imports(root: Path, rel: str, doc: TextDoc, tree) -> list[dict]:
    if rel.endswith("__init__.py"):
        return []
    used = _used_names(tree)
    text = doc.text
    exported = _exported(root, rel)
    out = []
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)) or (
                isinstance(node, ast.ImportFrom) and node.module == "__future__"):
            continue
        line = doc.lines[node.lineno - 1]
        if node.lineno != node.end_lineno or "noqa" in line or ";" in line:
            continue  # 複数行や1行に複数の文は、手で直してもらう
        drop = []
        for a in node.names:
            bound = (a.asname or a.name).split(".")[0]
            if a.name == "*" or bound in used or a.name in exported or bound in exported:
                continue
            # 文字列の注釈や __all__ で使われている可能性があれば残す
            if len(re.findall(rf"\b{re.escape(bound)}\b", text)) > 1:
                continue
            drop.append(a)
        if drop:
            keep = [a for a in node.names if a not in drop]
            out.append({"line": node.lineno, "names": [a.asname or a.name for a in drop], "keep": keep,
                        "node": node, "plain": isinstance(node, ast.Import)})
    return out


def _body_key(node) -> str:
    dump = ast.dump(ast.Module(body=node.body, type_ignores=[]), annotate_fields=False)
    args = [a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs]
    for i, a in enumerate(args):   # 引数名の違いは無視する
        dump = dump.replace(f"'{a}'", f"'_a{i}'")
    return hashlib.sha1(dump.encode()).hexdigest()


def _slow(tree, lines) -> list[dict]:
    out = []

    def add(node, what):
        out.append({"kind": "遅い箇所", "line": node.lineno, "text": lines[node.lineno - 1].strip()[:160],
                    "detail": what})

    def loops(node, depth):
        for c in ast.iter_child_nodes(node):
            inner = depth
            if isinstance(c, (ast.For, ast.While, ast.AsyncFor)):
                inner = depth + 1
                if inner == 3:
                    add(c, "3重以上のループです。件数が増えると急に遅くなります")
            if depth and isinstance(c, ast.AugAssign) and isinstance(c.op, ast.Add) and isinstance(c.value, (ast.JoinedStr, ast.BinOp)) and isinstance(c.target, ast.Name):
                add(c, "ループ内で文字列を += でつないでいる可能性があります。リストにためて join すると速くなります")
            if depth and isinstance(c, ast.Compare) and any(isinstance(o, (ast.In, ast.NotIn)) for o in c.ops) and any(
                    isinstance(x, ast.List) for x in c.comparators):
                add(c, "ループ内でリストに対して in を使っています。集合(set)にすると速くなります")
            if depth and isinstance(c, ast.Call):
                name = ast.unparse(c.func)
                if name in ("re.compile", "open", "copy.deepcopy"):
                    add(c, f"ループの中で {name} を毎回呼んでいます。外に出せるか確かめてください")
            if not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                loops(c, inner)
            else:
                loops(c, 0)
    loops(tree, 0)
    return out


def analyze(root: Path, rel: str) -> dict:
    p = safe_path(root, rel)
    if not p.is_file() or not rel.endswith(".py"):
        raise IntakeError("Pythonのファイルを選んでください。", "input")
    doc = TextDoc.from_bytes(p.read_bytes())
    try:
        tree = ast.parse(doc.text)
    except (SyntaxError, ValueError) as e:
        raise IntakeError(f"構文エラーがあるため調べられません({e})。", "syntax") from None
    findings = []
    unused = unused_imports(root, rel, doc, tree)
    for u in unused:
        findings.append({"kind": "未使用", "line": u["line"], "text": doc.lines[u["line"] - 1].strip(),
                         "detail": f"importした {', '.join(u['names'])} を使っていません"
                         + ("(読み込むだけで動く処理がないか確かめてください)" if u["plain"] else "")})
    # 未使用の関数: プロジェクトのどこからも名前が出てこないもの
    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if defs:
        words: dict[str, int] = {}
        for q in iter_files(root, ".py"):
            try:
                t = TextDoc.from_bytes(q.read_bytes()).text
            except (IntakeError, OSError):
                continue
            for w in re.findall(r"[A-Za-z_]\w*", t):
                words[w] = words.get(w, 0) + 1
        for d in defs:
            if words.get(d.name, 0) <= 1 and not d.decorator_list and not d.name.startswith("__") and d.name not in ("main",):
                findings.append({"kind": "未使用", "line": d.lineno, "text": f"def {d.name}(...)",
                                 "detail": "どこからも呼ばれていない関数です。外部から使われていないか確かめてください"})
    # 重複: 中身が同じ関数(引数名の違いは無視)
    mine = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and len(n.body) >= 2:
            mine.setdefault(_body_key(n), []).append(n)
    others = {}
    for other, _, t in _parsed(root):
        if other == rel:
            continue
        for n in ast.walk(t):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and len(n.body) >= 2:
                others.setdefault(_body_key(n), []).append(f"{other}:{n.lineno} {n.name}")
    for key, nodes in mine.items():
        where = [f"{rel}:{n.lineno} {n.name}" for n in nodes[1:]] + others.get(key, [])
        if where:
            findings.append({"kind": "重複", "line": nodes[0].lineno, "text": f"def {nodes[0].name}(...)",
                             "detail": "同じ中身の関数があります: " + "、".join(where[:5])})
    findings += _slow(tree, doc.lines)
    findings.sort(key=lambda f: f["line"])
    fixed = None
    if unused:
        lines = list(doc.lines)
        for u in sorted(unused, key=lambda u: -u["line"]):
            i = u["line"] - 1
            if not u["keep"]:
                del lines[i]
            else:
                indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
                body = ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in u["keep"])
                n = u["node"]
                lines[i] = indent + (f"import {body}" if u["plain"] else
                                     f"from {'.' * n.level}{n.module or ''} import {body}")
        fixed = "\n".join(lines) + "\n"
    return {"path": rel, "findings": findings, "fixed": fixed}


class Compare:
    """変更前と変更後をそれぞれ複製した場所で動かし、出力と実行時間を比べる。"""

    def __init__(self, home: Path, root: Path, change: Change, command: str, timeout: float, repeat: int):
        self.id = uuid.uuid4().hex
        self.status = "running"   # running / done / failed / stopped
        self.message = ""
        self.result: dict = {}
        self.job: Job | None = None
        self._stop = threading.Event()
        self.base = home / "compare" / self.id
        self.args = (root, change, command, timeout, max(1, min(repeat, 10)))
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _copy(self, root: Path, dest: Path):
        total = 0

        def ignore(d, names):
            nonlocal total
            skip = {n for n in names if n in SKIP_DIRS}
            for n in names:
                p = Path(d) / n
                if n not in skip and p.is_file():
                    total += p.stat().st_size
            if total > MAX_COPY:
                raise IntakeError("プロジェクトが大きすぎて複製できません(上限200MB)。", "copy")
            return skip
        shutil.copytree(root, dest, ignore=ignore, symlinks=True)

    def _once(self, cwd: Path, command: str, timeout: float):
        self.job = Job(command, cwd, timeout)
        while self.job.thread.is_alive():
            if self._stop.wait(.05):
                self.job.stop()
        d = self.job.to_dict()
        # 複製先のフォルダ名は出力から消して比べる
        out = d["log"].replace(str(cwd), "<project>").replace(str(cwd.resolve()), "<project>")
        return d["status"], d["code"], out, d["seconds"]

    def _run(self):
        root, change, command, timeout, repeat = self.args
        try:
            before, after = self.base / "before", self.base / "after"
            self._copy(root, before)
            self._copy(root, after)
            target = safe_path(after, change.path)
            if change.data is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(change.data)
            runs = {"before": [], "after": []}
            for _ in range(repeat):   # 交互に動かして、ほかの負荷の影響をそろえる
                for name, cwd in (("before", before), ("after", after)):
                    if self._stop.is_set():
                        self.status = "stopped"
                        return
                    runs[name].append(self._once(cwd, command, timeout))
            stable = len({r[2] for r in runs["before"]}) == 1
            same = stable and all((r[1], r[2]) == (runs["before"][0][1], runs["before"][0][2]) for r in runs["after"])
            ok = all(r[0] == "ok" for v in runs.values() for r in v)
            t = {k: statistics.median(r[3] for r in v) for k, v in runs.items()}
            if not stable:
                verdict = "変更前でも毎回出力が変わるため、一致は判断できません"
            elif same:
                verdict = "出力と終了コードは変更前と一致しました"
            else:
                verdict = "出力または終了コードが変わりました。機能が変わっている可能性があります"
            self.result = {"same": same, "stable": stable, "ok": ok, "verdict": verdict,
                           "before": {"seconds": t["before"], "log": runs["before"][0][2][-4000:], "status": runs["before"][0][0]},
                           "after": {"seconds": t["after"], "log": runs["after"][0][2][-4000:], "status": runs["after"][0][0]},
                           "repeat": repeat}
            self.status = "done"
        except (IntakeError, OSError) as e:
            self.status, self.message = "failed", getattr(e, "message", str(e))
        finally:
            shutil.rmtree(self.base, ignore_errors=True)

    def stop(self):
        self._stop.set()
        self.thread.join(10)

    def to_dict(self):
        return {"compare": self.id, "status": self.status, "message": self.message, "result": self.result}
