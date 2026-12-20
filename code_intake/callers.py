"""変わった関数の呼び出し元と、未審査の可能性があるimportを調べる。"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

from .errors import IntakeError
from .languages import language_for, zone_for
from .lexer import Scan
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


def changed_symbols(old: list[str], new: list[str], lang=_LANG) -> list[dict]:
    """中身が変わった、または消えた関数・メソッド・クラス。"""
    a, _, e1 = lang.split(old)
    b, _, e2 = lang.split(new)
    if e1 or e2:
        return []
    kinds = ("function", "method", "class")

    def table(secs, lines):
        def body(s):                # 中にある関数の変更は、その関数の側で数える
            kids = {n for c in s.children for n in range(c.start, c.end)} if s.kind != "class" else set()
            return [lines[n] for n in range(s.core, s.end) if n not in kids]
        return {s.key: (s, body(s)) for s in flatten(secs) if s.kind in kinds}
    if lang.overloads:          # 引数の型が違う同名の関数を区別する
        for s in list(flatten(a)) + list(flatten(b)):
            s.variant += "".join(s.args)
    before, after = table(a, old), table(b, new)
    out = []
    for key, (s, body) in before.items():
        now = after.get(key)
        if now and (now[1] == body or (s.kind == "class" and s.children and now[0].children)):
            continue
        out.append({"name": s.name, "qualname": s.qualname, "kind": s.kind,
                    "change": "削除" if not now else "引数の変更" if now[0].args != s.args else "中身の変更"})
    return out


def _family_files(root: Path, lang):
    """同じ系統の言語のファイルを (パス, 行, 解析結果) で返す。"""
    for p in iter_files(root):
        other = language_for(p.name)
        if not other or not (other.family == lang.family or zone_for(other, lang)):
            continue
        try:
            if p.stat().st_size > 2_000_000:
                continue
            yield rel_of(root, p), TextDoc.from_bytes(p.read_bytes()).lines, other
        except (OSError, IntakeError):
            continue


def find_mentions(root: Path, path: str, symbols: list[dict], limit: int = 200) -> list[dict]:
    """Python以外。文字列とコメントを除いたうえで、同じ名前の呼び出しを探す。"""
    names = {s["name"]: s for s in symbols if re.fullmatch(r"[\w$~]+", s["name"])}
    lang = language_for(path)
    if not names or not lang or lang.family in ("css", "html"):
        return []
    rx = re.compile(r"(?<![\w$])(" + "|".join(re.escape(n) for n in names) + r")(?![\w$])(\s*(?:<[^<>()]*>)?\s*\()?")
    out: list[dict] = []
    for rel, lines, other in _family_files(root, lang):
        if not any(n in x for x in lines for n in names):
            continue
        flat = other.split(lines)[0]
        secs = [s for s in flatten(flat) if s.kind in ("function", "method", "class", "call")]
        heads = {s.core: s.name for s in secs}
        masked = Scan("\n".join(lines) + "\n", other.family).mask.split("\n") if other.family != "html" else lines
        for n, x in enumerate(lines):
            text = masked[n] if masked[n].count('"') < len(masked[n].strip()) else ""
            for m in rx.finditer(text):
                s = names[m.group(1)]
                owner = [k for k in secs if k.start <= n < k.end]
                head = any(k.name == m.group(1) and k.core <= n <= k.core + 4 and not k.body_end and m.group(2)
                           and text[:m.start()].strip()[-1:] not in "=(,.&|?:+-" for k in owner)
                if heads.get(n) == m.group(1) or head or len(out) >= limit:
                    continue
                out.append({"symbol": s["qualname"], "change": s["change"], "path": rel, "line": n + 1,
                            "scope": owner[-1].qualname if owner else "(ファイル直下)", "sure": "名前だけ一致",
                            "how": "呼び出し" if m.group(2) else "参照", "text": x.strip()[:200]})
    out.sort(key=lambda x: (x["symbol"], x["how"] != "呼び出し", x["path"], x["line"]))
    return out


_NODE = set("assert buffer child_process cluster console crypto dgram dns events fs http http2 https module net os path "
            "perf_hooks process querystring readline stream string_decoder test timers tls tty url util v8 vm "
            "worker_threads zlib".split())


def unknown_packages(root: Path, lang, lines: list[str], path: str, extra: list[str] = ()) -> list[dict]:
    """Python以外。プロジェクトの設定に書かれていない外部の部品。"""
    secs, _, err = lang.split(lines)
    if err:
        return []
    out = []
    names = {p.name.lower() for p in iter_files(root)} if lang.family == "cpp" else set()
    names |= {x.rsplit("/", 1)[-1].lower() for x in extra}
    known = None
    for s in flatten(secs):
        if s.kind not in ("import", "constant"):
            continue
        text = "\n".join(lines[s.core:s.end])
        if lang.family == "cpp" and s.kind == "import":
            m = re.match(r'\s*#\s*include\s*"([^"]+)"', text)
            if m and m.group(1).replace("\\", "/").rsplit("/", 1)[-1].lower() not in names:
                out.append({"name": m.group(1), "line": s.core + 1})
        elif lang.family == "js":
            mods = [i[0] for i in s.imports if i[0]] or re.findall(r"""\brequire\(\s*["']([^"']+)["']""", text)
            for mod in dict.fromkeys(mods):
                name = "/".join(mod.split("/")[:2 if mod.startswith("@") else 1])
                if mod.startswith((".", "/", "node:", "@/", "~")) or name in _NODE:
                    continue
                known = _manifest(root, "package.json") if known is None else known
                if name not in known:
                    out.append({"name": name, "line": s.core + 1})
        elif lang.family == "rust" and s.kind == "import":
            for name in dict.fromkeys(i[1].lstrip(":").split("::")[0] for i in s.imports if i[0] == "use"):
                known = _manifest(root, "Cargo.toml") if known is None else known
                own = {x.name for x in flatten(secs)} | {x.name[4:] for x in flatten(secs) if x.name.startswith("mod ")}
                if name not in {"std", "core", "alloc", "crate", "super", "self"} | known | own and not s.ns:
                    out.append({"name": name, "line": s.core + 1})
    return out


def _manifest(root: Path, filename: str) -> set:
    """package.json / Cargo.toml に書かれた依存先の名前。"""
    out: set = set()
    for p in iter_files(root, filename.lower()):
        if p.name != filename:
            continue
        try:
            text = TextDoc.from_bytes(p.read_bytes()).text
            if filename == "package.json":
                d = json.loads(text)
                for k in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                    out |= set(d.get(k) or {})
                out.add(d.get("name"))
                continue
        except (OSError, IntakeError, ValueError, AttributeError):
            continue
        table = ""
        for x in text.split("\n"):
            m = re.match(r"\s*\[+([^\]]+)\]", x)
            if m:
                table = m.group(1).strip()
                k = re.match(r"(?:.*\.)?(?:dev-|build-)?dependencies\.([\w-]+)$", table)
                if k:
                    out.add(k.group(1).replace("-", "_"))
                continue
            m = re.match(r'\s*([\w-]+)\s*=\s*"?', x)
            if m and (table.endswith("dependencies") or table == "package" and m.group(1) == "name"):
                out.add((x.split('"')[1] if m.group(1) == "name" and '"' in x else m.group(1)).replace("-", "_"))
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
