"""1つのファイルを、処理のかたまり(関数など)に分けて説明を付ける。"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from .braces import split_args, squeeze
from .languages import HTML, language_for
from .matching import flatten
from .narrate import BraceNarrator, Call, PythonNarrator, Step, flat_steps
from .words import gloss

TOP = "(最初に動く部分)"


@dataclass
class Func:
    key: str
    name: str
    qualname: str
    kind: str                 # function method main top call handler
    start: int                # 1始まり
    end: int
    args: tuple = ()
    doc: str = ""             # コードに書かれた説明
    steps: list[Step] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)
    owner: str = ""           # 属するクラス
    route: str = ""           # 受け付けるURL
    entry: str = ""           # 起動点ならその理由
    code: str = ""

    @property
    def gloss(self):
        return gloss(self.name)

    def tags(self) -> list[str]:
        return [t for t in dict.fromkeys(s.tag for _, s in flat_steps(self.steps)) if t]


@dataclass
class Unit:
    path: str
    lang: object
    lines: list[str]
    funcs: list[Func] = field(default_factory=list)
    classes: dict[str, str] = field(default_factory=dict)     # 名前 → 説明
    imports: list[tuple[str, int]] = field(default_factory=list)  # (読み込む相手, 行)
    names: dict[str, tuple] = field(default_factory=dict)     # この場での名前 → (モジュール, 元の名前)
    doc: str = ""
    error: dict | None = None
    types: dict[str, set] = field(default_factory=dict)       # 変数名 → 入っていると思われる型
    packed: bool = False      # 圧縮済みで、人が読むものではない


_TYPES = [re.compile(x) for x in (
    r"\b(?P<v>\w+)\s*(?::\s*[\w.\[\]]+\s*)?=\s*(?:await\s+)?(?:new\s+)?(?:\w+(?:\.|::))*(?P<t>[A-Z]\w*)(?:<[^;()]*>)?\s*[({]",
    r"\b(?P<v>\w+)\s*=\s*&?(?:mut\s+)?(?:\w+::)*(?P<t>[A-Z]\w*)::\w+\s*\(",
    r"\b(?P<t>[A-Z]\w*)(?:<[^;()]*>)?\s*[&*]?\s+(?P<v>[a-z_]\w*)\s*[;=({,)]",
    r"\b(?P<v>[a-z_]\w*)\s*:\s*&?(?:mut\s+)?[\"']?(?:\w+(?:\.|::))*(?P<t>[A-Z]\w*)")]


def _clean(text: str) -> str:
    """コメントの記号を除いた、最初の1文。"""
    rows = []
    for x in text.split("\n"):
        x = re.sub(r"^\s*(?:/\*+|\*+/|///?!?|//!|#+|<!--|\*)\s?|\s*(?:\*/|-->)\s*$", "", x).strip()
        x = re.sub(r"</?\w+[^>]*>", "", x).strip()
        if re.match(r"^@param|^@return|^[-=*~]{3,}|^Args:|^Returns:|^Parameters|^file\s*:|^[\w./\\-]+\.\w{1,5}$", x):
            if rows:
                break
            continue
        if x:
            rows.append(x)
        elif rows:
            break
    text = " ".join(rows)
    m = re.match(r"^(.{12,}?(?:。|[.!](?=\s|$)))", text)
    return (m.group(1) if m else text)[:160]


def _arg_names(w, s, a) -> tuple:
    """C++とC#の、受け取る値の名前。名前がなければ型を使う。照合に使う引数の型とは別に求める。"""
    end = s.body[0] if s.body else len(w.mask)
    m = re.compile(rf"{re.escape(s.name.split('::')[-1])}\s*(?:<[^()]*>\s*)?\(").search(w.mask, a, end)
    if not m or m.end() - 1 not in w.scan.match:
        return tuple(x for x in s.args if x != "const")
    out = []
    for x in split_args(w.mask[m.end():w.scan.match[m.end() - 1]]):
        x = re.sub(r"=.*$", "", x, flags=re.S).strip()
        n = re.search(r"[\s*&>\]](\w+)\s*(?:\[[^\]]*\]\s*)*$", x)
        name = n.group(1) if n and n.group(1) not in ("int", "long", "short", "char", "double", "float", "bool", "const", "unsigned") else squeeze(x)
        if name and name != "void":
            out.append(name)
    return tuple(out)


def _comment(lines, s) -> str:
    return _clean("\n".join(lines[s.start:s.core])) if s.start < s.core else ""


def analyze(path: str, lines: list[str]) -> Unit:
    lang = language_for(path)
    u = Unit(path, lang, lines)
    if lang is None or lang.family == "css":
        return u
    size = sum(map(len, lines))
    if size > 20_000 and size / max(1, len(lines)) > 300 and lang is not HTML:
        u.packed = True
        u.doc = "圧縮済みのファイル(外部の部品と思われるため、中は読みません)"
        return u
    if lang.family == "python":
        _python(u)
    elif lang is HTML:
        _html(u)
    else:
        _brace(u, lang, lines, 0)
    for x in lines:
        if len(x) < 400:
            for rx in _TYPES:
                for m in rx.finditer(x):
                    u.types.setdefault(m.group("v"), set()).add(m.group("t"))
    seen: dict[str, int] = {}
    for f in u.funcs:
        n = seen[f.key] = seen.get(f.key, 0) + 1
        if n > 1:
            f.key += f"#{n}"
        f.code = "\n".join(lines[f.start - 1:f.end])
    return u


def _python(u: Unit):
    n = PythonNarrator(u.lines)
    if n.error:
        u.error = n.error
        return
    body = n.tree.body[0].body if n.off else n.tree.body
    u.doc = _clean(ast.get_docstring(n.tree) or "") if not n.off else ""

    def visit(nodes, parent, owner):
        for x in nodes:
            if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = f"{parent}.{x.name}" if parent else x.name
                row = min([x.lineno] + [d.lineno for d in x.decorator_list]) - n.off
                doc = _clean(ast.get_docstring(x) or "")
                k = row - 2
                while not doc and k >= 0 and u.lines[k].lstrip().startswith("#"):
                    k -= 1
                doc = doc or _clean("\n".join(u.lines[k + 1:row - 1]))
                f = Func(q, x.name, q, "method" if owner else "function", row, x.end_lineno - n.off,
                         tuple(a.arg for a in x.args.posonlyargs + x.args.args + x.args.kwonlyargs if a.arg not in ("self", "cls")),
                         doc, n.steps(x.body), n.calls(x.body), owner)
                for d in x.decorator_list:
                    t = n.src(d)
                    m = re.match(r"""^[\w.]+\.(?:route|get|post|put|delete|websocket)\(\s*['"]([^'"]+)""", t)
                    if m:
                        f.route = m.group(1)
                    elif re.search(r"\.(?:command|callback|on_\w+|event|task)\b", t):
                        f.entry = f"@{t[:40]} により、操作や指定に応じて呼ばれる"
                u.funcs.append(f)
                visit(x.body, q, "")
            elif isinstance(x, ast.ClassDef):
                q = f"{parent}.{x.name}" if parent else x.name
                u.classes[q] = _clean(ast.get_docstring(x) or "")
                visit(x.body, q, q)
            elif isinstance(x, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for part in ("body", "orelse", "finalbody"):
                    visit(getattr(x, part, []), parent, owner)
                for h in getattr(x, "handlers", []):
                    visit(h.body, parent, owner)
    visit(body, "", "")
    for x in ast.walk(n.tree):
        row = getattr(x, "lineno", 1) - n.off
        if isinstance(x, ast.Import):
            for a in x.names:
                u.imports.append((a.name, row))
                u.names[a.asname or a.name.split(".")[0]] = (a.name if a.asname else a.name.split(".")[0], "")
        elif isinstance(x, ast.ImportFrom):
            mod = "." * x.level + (x.module or "")
            u.imports.append((mod, row))
            for a in x.names:
                u.names[a.asname or a.name] = (mod, a.name)
    top, main = [], None
    for x in body:
        if isinstance(x, ast.If) and "__name__" in ast.dump(x.test) and "__main__" in ast.dump(x.test):
            main = x
        elif not isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)):
            top.append(x)
    active = [x for x in top if any(isinstance(c, ast.Call) for c in ast.walk(x)) or isinstance(x, (ast.For, ast.While, ast.With))]
    if main:
        u.funcs.insert(0, Func("__main__", "__main__", "直接起動したときに動く部分", "main", main.lineno - n.off, main.end_lineno - n.off,
                               steps=n.steps(main.body), calls=n.calls(main.body), entry="このファイルを直接起動すると、ここから始まる"))
    if active:
        u.funcs.insert(0, Func(TOP, TOP, TOP, "top", active[0].lineno - n.off, active[-1].end_lineno - n.off,
                               steps=n.steps([x for x in top if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant))]),
                               calls=n.calls(top)))


def _brace(u: Unit, lang, lines, shift):
    secs, w, err = lang.split(lines)
    if err:
        u.error = {**err, "line": err["line"] + shift}
        return
    n = BraceNarrator(w)
    if not shift:
        top = []
        for k, x in enumerate(lines[:20]):
            if not x.strip() and not top:
                continue
            if w.ml[k].strip() or not x.strip() or k in w.pre:
                break
            top.append(x)
        # 1つ目の宣言に付いた説明は、その宣言のもの
        u.doc = _clean("\n".join(top)) if not secs or secs[0].kind in ("import", "directive") or secs[0].start > len(top) else ""
    spans = []
    impl = {}
    for s in flatten(secs):
        text = "\n".join(lines[s.core:s.end])
        if s.kind == "class":
            name = s.qualname
            if name.startswith("impl "):
                target = re.split(r"\bfor\b", name[5:])[-1].strip()
                impl[name] = re.sub(r"<.*", "", target).split("::")[-1]
            else:
                u.classes[re.sub(r"<.*", "", name)] = _comment(lines, s)
        elif s.kind == "import" or "require(" in text and s.kind == "constant":
            _brace_import(u, s, text, lang, shift)
        elif s.kind == "constant" and s.name.startswith("mod ") and lang.family == "rust":
            u.imports.append((s.name, s.core + 1 + shift))
        if s.kind not in ("function", "method", "call") and not (s.kind == "property" and s.body):
            continue
        if s.kind == "property" and not re.search(r"\b(?:get|set)\s*(?:\{|=>)", text):
            continue
        a = w.scan.starts[s.core]
        b = w.scan.starts[s.end] if s.end < len(w.scan.starts) else len(w.text)
        owner = impl.get(s.parent, re.sub(r"<.*", "", s.parent)) if s.kind in ("method", "property") else ""
        if lang.family == "cpp" and s.kind == "function" and "." in s.qualname:
            owner = s.qualname.rsplit(".", 1)[0]
        key = s.qualname if not s.qualname.startswith("impl ") else f"{owner}.{s.name}"
        title = s.name if s.kind != "call" else s.name
        f = Func(key + (f"@{s.variant}" if s.variant else ""), title, key, s.kind, s.core + 1 + shift, s.end + shift,
                 _arg_names(w, s, a) if lang.family in ("cpp", "cs") else tuple(x for x in s.args if x not in ("&self", "&mut self", "self", "const")),
                 _comment(lines, s), owner=owner)
        if s.body:
            o, c = s.body
            f.steps = n.steps(o + 1, c)
            kids = [k.body for k in s.children if k.body]
            f.calls = n.calls(o + 1, c, kids)
            if s.kind == "property":
                f.steps = []
        elif s.kind == "call":
            o = w.mask.find("(", a, b)
            end = w.scan.match.get(o, b)
            f.steps = n._inline(o, end)
            f.calls = n.calls(o + 1, end)
            m = re.match(r"(?:\w+\.)*(get|post|put|delete|use|patch|all)\([\"'`](/[^\"'`]*)", s.name)
            if m:
                f.route = m.group(2)
        else:                                   # 式だけの関数、memo(...) など
            eq = w.mask.find("=>", a, b)
            if eq >= 0:
                inner = n._inline(a, b)
                f.steps = inner or [x for x in [n._return(eq + 2, b, lambda t, text, kids=(), tag="": Step(t, text, f.start, "", tag, list(kids)))] if x]
                f.calls = n.calls(eq + 2, b)
        for st in _all(f.steps):
            st.line += shift
        for x in f.calls:
            x.line += shift
        if s.name in ("main", "Main") and lang.family in ("cpp", "cs", "rust") and (s.name != "main" or lang.family != "cs"):
            f.entry = "プログラムを起動すると、ここから始まる"
        u.funcs.append(f)
        if not s.parent:
            spans.append((a, b))
    if lang.family in ("js", "cs"):
        _top_level(u, n, w, secs, shift)


def _all(steps):
    return [s for _, s in flat_steps(steps)]


def _top_level(u, n, w, secs, shift):
    """関数の外に書かれ、読み込まれたときに動く部分。"""
    loose = [s for s in secs if s.kind in ("other", "call", "constant") and not s.ns and (
        s.kind != "constant" or re.search(r"\w\s*\(", "\n".join(w.ml[s.core:s.end]))
        and not re.match(r"\s*(?:export\s+)?(?:const|let|var)\s+.*?=\s*require\(", "\n".join(w.lines[s.core:s.end])))]
    if not loose or not any(s.kind != "constant" for s in loose) and n.fam == "cs":
        return
    steps, calls = [], []
    for s in loose:
        a = w.scan.starts[s.core]
        b = w.scan.starts[s.end] if s.end < len(w.scan.starts) else len(w.text)
        if s.kind == "call":
            f = next((f for f in u.funcs if f.start == s.core + 1 + shift and f.kind == "call"), None)
            t = f"「{f.route}」への要求を受けたときの動きを登録する" if f and f.route else n._simple(n.src(a, b).rstrip(";"))[0]
            steps.append(Step("do", t, s.core + 1, w.lines[s.core].strip(), "画面" if not (f and f.route) else "通信"))
            calls.append(Call(s.name, "", s.core + 1, later=True, arg="登録"))
            continue
        steps += n.steps(a, b)
        calls += n.calls(a, b)
    if not steps:
        return
    for st in _all(steps):
        st.line += shift
    for c in calls:
        c.line += shift
    u.funcs.insert(0, Func(TOP, TOP, TOP, "top", loose[0].core + 1 + shift, loose[-1].end + shift, steps=steps, calls=calls))


def _brace_import(u, s, text, lang, shift):
    row = s.core + 1 + shift
    if lang.family == "cpp":
        m = re.match(r'\s*#\s*(?:include|import)\s*(["<][^">]+[">])', text)
        if m:
            u.imports.append((m.group(1), row))
    elif lang.family == "cs":
        m = re.search(r"using\s+(?:static\s+)?([\w.]+)", text)
        if m:
            u.imports.append((m.group(1), row))
    elif lang.family == "rust":
        for _, path, alias in s.imports:
            if path:
                u.imports.append((path, row))
                u.names[alias or path.split("::")[-1]] = (path, "")
    elif s.kind == "import":
        for mod, name, alias in s.imports:
            if mod:
                if not u.imports or u.imports[-1] != (mod, row):
                    u.imports.append((mod, row))
                u.names[alias or name] = (mod, name)
    else:
        m = re.search(r"""require\(\s*["']([^"']+)["']""", text)
        if m:
            u.imports.append((m.group(1), row))
            for x in re.findall(r"[\w$]+", s.name):
                u.names[x] = (m.group(1), x if "{" in s.name else "*")


def _html(u: Unit):
    text = "\n".join(u.lines)
    m = re.search(r"<title>([^<]*)</title>", text, re.I)
    u.doc = f"画面「{m.group(1).strip()}」" if m and m.group(1).strip() else ""
    for m in re.finditer(r"""<script\b[^>]*\bsrc\s*=\s*["']([^"']+)["']|<link\b[^>]*\bhref\s*=\s*["']([^"']+\.css)["']""", text, re.I):
        u.imports.append(("./" + (m.group(1) or m.group(2)).removeprefix("./") if not re.match(r"\w+:|//|/", m.group(1) or m.group(2)) else m.group(1) or m.group(2),
                          text[:m.start()].count("\n") + 1))
    for tag, lang, a, b in HTML.blocks(u.lines):
        if tag == "script":
            _brace(u, lang, u.lines[a:b], a)
    steps, calls = [], []
    for i, x in enumerate(u.lines):
        for m in re.finditer(r"""\son(\w+)\s*=\s*(["'])(.*?)\2""", x):
            tag = re.search(r"<([\w-]+)", x)
            label = re.search(r">([^<>]{1,30})</", x)
            what = f"「{label.group(1).strip()}」" if label and label.group(1).strip() else f"<{tag.group(1)}>" if tag else "部品"
            names = re.findall(r"([A-Za-z_$][\w$]*)\s*\(", m.group(3))
            word = {"click": "押す", "change": "変える", "input": "入力する", "submit": "送信する", "load": "表示し終わる"}.get(m.group(1), m.group(1))
            steps.append(Step("do", f"{what}を{word}と、{'・'.join(names) or m.group(3)[:40]} が動く", i + 1, x.strip(), "画面"))
            calls += [Call(n, "", i + 1, later=True, arg="操作") for n in names]
    if steps:
        u.funcs.insert(0, Func("(画面の操作)", "(画面の操作)", "画面の操作", "handler", steps[0].line, steps[-1].line, steps=steps, calls=calls,
                               entry="利用者が画面を操作すると動く"))
