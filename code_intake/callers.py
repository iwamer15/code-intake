"""変わった関数の呼び出し元と、未審査の可能性があるimportを調べる。"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from .errors import IntakeError
from .matching import flatten
from .paths import iter_files, rel_of
from .sections import PythonLanguage, import_names, try_parse
from .textio import TextDoc, split_text

_LANG = PythonLanguage()


def _parsed(root: Path):
    for p in iter_files(root, ".py"):
        try:
            if p.stat().st_size > 2_000_000:
                continue
            doc = TextDoc.from_bytes(p.read_bytes())
        except (OSError, IntakeError):
            continue
        tree, _, _ = try_parse(doc.text)
        if tree:
            yield rel_of(root, p), doc.lines, tree


def changed_symbols(old: list[str], new: list[str]) -> list[dict]:
    """中身が変わった、または消えた関数・メソッド・クラス。"""
    a, _, e1 = _LANG.split(old)
    b, _, e2 = _LANG.split(new)
    if e1 or e2:
        return []
    kinds = ("function", "method", "class")

    def table(secs, lines):
        return {s.key: (s, lines[s.core:s.end]) for s in flatten(secs) if s.kind in kinds}
    before, after = table(a, old), table(b, new)
    out = []
    for key, (s, body) in before.items():
        now = after.get(key)
        if now and (now[1] == body or (s.kind == "class" and s.children and now[0].children)):
            continue
        out.append({"name": s.name, "qualname": s.qualname, "kind": s.kind,
                    "change": "削除" if not now else "引数の変更" if now[0].args != s.args else "中身の変更"})
    return out


def _module(rel: str) -> str:
    parts = rel[:-3].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _matches_module(mod: str, level: int, rel: str, target: str) -> bool:
    if level:
        base = rel.split("/")[:-1]
        base = base[:len(base) - (level - 1)] if level > 1 else base
        return ".".join(base + ([mod] if mod else [])) == target
    # src/ などが検索パスに入っている場合も拾う
    return bool(mod) and (target == mod or target.endswith("." + mod))


def find_callers(root: Path, path: str, symbols: list[dict], limit: int = 200) -> list[dict]:
    if not symbols or not path.endswith(".py"):
        return []
    target = _module(path)
    by_name: dict[str, list[dict]] = {}
    for s in symbols:
        by_name.setdefault(s["name"], []).append(s)
    out: list[dict] = []
    for rel, lines, tree in _parsed(root):
        direct: dict[str, str] = {}    # この場での名前 → 元の名前
        modules: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    if _matches_module(n.module or "", n.level, rel, target):
                        direct.update({k: k for k in by_name} if a.name == "*" else {a.asname or a.name: a.name})
                    full = ".".join(x for x in (n.module, a.name) if x)
                    if _matches_module(full, n.level, rel, target):
                        modules.add(a.asname or a.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if _matches_module(a.name, 0, rel, target):
                        modules.add(a.asname or a.name)
        own = rel == path

        def visit(node, scope, cls, called):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope = scope + [node.name]
                if isinstance(node, ast.ClassDef):
                    cls = ".".join(scope)
            if isinstance(node, ast.Call):
                visit(node.func, scope, cls, True)
                for c in node.args + node.keywords:
                    visit(c, scope, cls, False)
                return
            hit = None
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                real = node.id if own else direct.get(node.id)
                for s in by_name.get(real or "", []):
                    if s["kind"] != "method":
                        hit = (s, "確か")
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                for s in by_name.get(node.attr, []):
                    recv = ast.unparse(node.value)
                    if s["kind"] == "method":
                        parent = s["qualname"].rsplit(".", 1)[0]
                        mine = own and cls == parent and recv in ("self", "cls")
                        named = recv.rsplit(".", 1)[-1] == parent.rsplit(".", 1)[-1]
                        if mine or named or hit is None:
                            hit = (s, "確か" if mine or named else "名前だけ一致")
                    elif recv in modules:
                        hit = (s, "確か")
            if hit and len(out) < limit:
                s, sure = hit
                out.append({"symbol": s["qualname"], "change": s["change"], "path": rel, "line": node.lineno,
                            "scope": ".".join(scope) or "(モジュール直下)", "sure": sure,
                            "how": "呼び出し" if called else "参照",
                            "text": lines[node.lineno - 1].strip()[:200]})
            for c in ast.iter_child_nodes(node):
                visit(c, scope, cls, False)
        try:
            visit(tree, [], "", False)
        except RecursionError:
            continue
    out.sort(key=lambda x: (x["symbol"], x["sure"] != "確か", x["path"], x["line"]))
    return out


def _roots(tree) -> dict[str, int]:
    found: dict[str, int] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level:
            continue
        for mod, name, _ in import_names(n):
            found.setdefault((mod or name).split(".")[0], n.lineno)
    return found


def unknown_imports(root: Path, code: str, extra_files: list[str] = ()) -> list[dict]:
    """標準ライブラリにも既存コードにもないimport。"""
    tree, off, _ = try_parse("\n".join(split_text(code)) + "\n")
    if not tree:
        return []
    wanted = {k: v - off for k, v in _roots(tree).items()
              if k not in sys.stdlib_module_names and k != "__future__"}
    if not wanted:
        return []
    known: set[str] = set()
    for rel in [rel_of(root, p) for p in iter_files(root, ".py")] + [f for f in extra_files if f.endswith(".py")]:
        known.update(rel[:-3].split("/"))
    if set(wanted) - known:
        for _, _, t in _parsed(root):
            known.update(_roots(t))
    return [{"name": k, "line": v} for k, v in sorted(wanted.items()) if k not in known]
