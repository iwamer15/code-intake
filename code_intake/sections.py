"""Pythonのソースをセクションに分ける。実行はせず、構文解析だけを使う。"""

from __future__ import annotations

import ast
import io
import re
import tokenize
import warnings
from dataclasses import dataclass, field

from .omission import find_python, is_ellipsis, is_marker

WRAP = "if True:\n"


@dataclass
class Section:
    kind: str            # import constant function class method main docstring other
    name: str
    qualname: str
    start: int           # 直前のコメントを含む開始行(0始まり)
    core: int            # デコレータまたは本体の開始行
    end: int             # 終了行の次
    indent: str = ""
    parent: str = ""
    args: tuple = ()
    decorators: tuple = ()
    variant: str = ""    # propertyのsetterなど
    children: list["Section"] = field(default_factory=list)
    header_end: int = 0  # クラスを分解できるときの見出しの終わり。0なら分解不可
    imports: tuple = ()  # (module, name, asname)。import x は module が None
    placeholder: str = ""  # pass または ...
    body_end: int = 0    # クラスを分解できるとき、メンバーを足せる範囲の終わり
    title: str = ""      # 種類の呼び名(構造体、implなど)。空なら種類ごとの既定
    ns: str = ""         # 名前空間
    access: str = ""     # C++の public / private
    cond: str = ""       # 囲んでいる条件付きコンパイル
    member: bool = False  # クラスの外に単独で書かれた、メンバーと思われるもの
    props: tuple = ()    # CSSのプロパティ名
    zone: str = ""       # HTMLの中のscript / style
    body: tuple = ()     # 本体のかっこの位置(マスク上)

    @property
    def key(self) -> str:
        return self.qualname + (f"@{self.variant}" if self.variant else "")

    @property
    def label(self) -> str:
        return self.qualname + (f" ({self.variant})" if self.variant else "")


def _parse(text: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(text)


def try_parse(text: str):
    """(構文木, 前に足した行数, エラー)。全体が字下げされた断片も受け付ける。"""
    first = next((x for x in text.split("\n") if x.strip() and not x.lstrip().startswith("#")), "")
    try:
        if first[:1] in (" ", "\t"):
            return _parse(WRAP + text), 1, None
        return _parse(text), 0, None
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        if isinstance(e, SyntaxError):
            line = (e.lineno or 1) - (1 if first[:1] in (" ", "\t") else 0)
            return None, 0, {"line": max(line, 1), "message": e.msg or "構文エラー"}
        return None, 0, {"line": 1, "message": f"解析できません: {type(e).__name__}"}


def check_syntax(text: str) -> dict | None:
    """return の位置なども含めて調べる。コードは実行しない。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text, "<check>", "exec", dont_inherit=True)
        return None
    except SyntaxError as e:
        return {"line": e.lineno or 1, "message": e.msg or "構文エラー"}
    except (ValueError, RecursionError, MemoryError) as e:
        return {"line": 1, "message": f"解析できません: {type(e).__name__}"}


def leading(line: str) -> str:
    return line[:len(line) - len(line.lstrip(" \t"))]


def _width(line: str) -> int:
    return len(leading(line).expandtabs(8))


def _is_main(node) -> bool:
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and "__name__" in ast.dump(node.test) and "__main__" in ast.dump(node.test))


def import_names(node) -> tuple:
    if isinstance(node, ast.Import):
        return tuple((None, a.name, a.asname) for a in node.names)
    if isinstance(node, ast.ImportFrom):
        mod = "." * node.level + (node.module or "")
        return tuple((mod, a.name, a.asname) for a in node.names)
    return ()


def all_imports(nodes) -> set:
    """モジュール直下のimport。tryやifの中も含める。"""
    out = set()
    for n in nodes:
        out.update(import_names(n))
        if isinstance(n, (ast.If, ast.Try)):
            for part in (n.body, n.orelse, getattr(n, "finalbody", [])):
                out |= all_imports(part)
            for h in getattr(n, "handlers", []):
                out |= all_imports(h.body)
    return out


def _target_names(node) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    names = []
    for t in targets:
        for x in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]):
            if not isinstance(x, ast.Name):
                return []
            names.append(x.id)
    return names


_PATH_COMMENT = re.compile(r"^\s*(?:#|//|/\*|--|<!--)\s*(?:file(?:name)?\s*[:=]\s*|ファイル\S*?\s*[:：]\s*)?"
                           r"((?:[\w.\-]+[/\\])*[\w\-][\w.\-]*\.[A-Za-z][A-Za-z0-9]{0,5})\s*(?:-->|\*/)?\s*$", re.I)


def path_comment(line: str) -> str:
    """「# src/app.py」のような、置き場所だけを書いたコメントならそのパス。"""
    m = _PATH_COMMENT.match(line)
    return m.group(1) if m else ""


class PythonLanguage:
    """言語ごとの解析。ほかの言語を足すときは同じメソッドを持つものを用意する。"""

    name = "python"
    family = "python"
    label = "Python"
    suffixes = (".py", ".pyw")
    gap = 2              # 関数の間の空行
    overloads = False

    def check(self, text: str):
        return check_syntax(text)

    def reindent(self, lines, new):
        return reindent(lines, new)

    def omissions(self, lines):
        tree, off, _ = try_parse("\n".join(lines) + "\n")
        return find_python(lines, tree, off)

    def region(self, lines, secs, zone=""):
        """(先頭に足す位置, 末尾に足す位置, 字下げ)。"""
        if secs and secs[0].kind == "docstring":
            return secs[0].end, len(lines), ""
        i = 0
        while i < min(2, len(lines)) and lines[i].startswith("#") and (
                lines[i].startswith("#!") or "coding" in lines[i]):
            i += 1
        return i, len(lines), ""

    def render_imports(self, names, lines):
        mod = names[0][0]
        body = ", ".join(n + (f" as {a}" if a else "") for _, n, a in names)
        return [f"from {mod} import {body}" if mod is not None else f"import {body}"]

    def split(self, lines: list[str], incoming: bool = False):
        """(セクション一覧, 構文木, エラー) を返す。"""
        tree, off, err = try_parse("\n".join(lines) + "\n")
        if err:
            return [], None, err
        body = tree.body[0].body if off else tree.body
        secs = self._walk(body, lines, off, "", 0, len(lines), incoming)
        return secs, tree, None

    def _walk(self, body, lines, off, parent, lo, hi, incoming):
        groups: list[list] = []
        for node in body:
            # 「a = 1; b = 2」のように行を共有する文はまとめて扱う
            if groups and node.lineno <= groups[-1][-1].end_lineno:
                groups[-1].append(node)
            else:
                groups.append([node])
        out = []
        prev_end = lo
        for i, group in enumerate(groups):
            node = group[0]
            core = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            core -= 1 + off
            end = group[-1].end_lineno - off
            nxt = hi
            if i + 1 < len(groups):
                n2 = groups[i + 1][0]
                nxt = min([n2.lineno] + [d.lineno for d in getattr(n2, "decorator_list", [])]) - 1 - off
            if hasattr(node, "body"):
                # 本体の末尾にあるコメントは構文木に現れないため、字下げで判断して含める
                for j in range(end, nxt):
                    if not lines[j].strip():
                        continue
                    if _width(lines[j]) <= _width(lines[core]):
                        break
                    end = j + 1
            start = core
            while start > prev_end:
                line = lines[start - 1]
                if not line.lstrip().startswith("#") or leading(line) != leading(lines[core]):
                    break
                if start <= 2 and (line.startswith("#!") or re.search(r"coding[:=]", line)):
                    break
                if incoming and (is_marker(line) or (start == 1 and path_comment(line))):
                    break
                start -= 1
            out.append(self._make(group, lines, off, parent, start, core, end, incoming, i == 0))
            prev_end = end
        return out

    def _make(self, group, lines, off, parent, start, core, end, incoming, first):
        node = group[0]
        pre = parent + "." if parent else ""
        base = dict(start=start, core=core, end=end, indent=leading(lines[core]), parent=parent)
        if len(group) > 1:
            return Section("other", "", pre + f"(文 {core + 1}行目)", **base)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            args = tuple(x.arg for x in a.posonlyargs + a.args)
            args += tuple("*" + x.arg for x in (a.vararg,) if x)
            args += tuple(x.arg for x in a.kwonlyargs)
            args += tuple("**" + x.arg for x in (a.kwarg,) if x)
            decos = tuple(ast.unparse(d) for d in node.decorator_list)
            variant = next((d.rsplit(".", 1)[1] for d in decos
                            if d in (f"{node.name}.setter", f"{node.name}.deleter",
                                     f"{node.name}.getter")), "")
            return Section("method" if parent else "function", node.name, pre + node.name,
                           args=args, decorators=decos, variant=variant, **base)
        if isinstance(node, ast.ClassDef):
            s = Section("class", node.name, pre + node.name,
                        decorators=tuple(ast.unparse(d) for d in node.decorator_list), **base)
            b0 = node.body[0]
            line0 = min([b0.lineno] + [d.lineno for d in getattr(b0, "decorator_list", [])]) - 1 - off
            header = self._header_end(lines, node.lineno - 1 - off, line0)
            if header and header <= line0:
                s.children = self._walk(node.body, lines, off, pre + node.name, header, end, incoming)
                s.header_end, s.body_end = header, end
            return s
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = import_names(node)
            label = ("from " + names[0][0] + " import " if names[0][0] is not None else "import ")
            label += ", ".join(n + (f" as {a}" if a else "") for _, n, a in names)
            return Section("import", label, pre + label, imports=names, **base)
        if _is_main(node):
            return Section("main", "__main__", pre + "__main__", **base)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            names = _target_names(node)
            if names:
                return Section("constant", ", ".join(names), pre + ", ".join(names), **base)
        if (first and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            return Section("docstring", "__doc__", pre + "__doc__", **base)
        s = Section("other", "", pre + f"(文 {core + 1}行目)", **base)
        if isinstance(node, ast.Pass):
            s.placeholder = "pass"
        elif is_ellipsis(node):
            s.placeholder = "..."
        return s

    @staticmethod
    def _header_end(lines, start, limit) -> int:
        """class文の「:」がある行の次。1行で書かれたクラスは0。"""
        depth = 0
        try:
            src = "\n".join(lines[start:limit]) + "\n"
            for t in tokenize.generate_tokens(io.StringIO(src).readline):
                if t.type == tokenize.OP:
                    depth += (t.string in "([{") - (t.string in ")]}")
                    if t.string == ":" and depth == 0:
                        return start + t.start[0]
        except (tokenize.TokenError, SyntaxError):
            pass
        return 0


def reindent(lines: list[str], new: str) -> list[str]:
    """字下げを合わせる。複数行の文字列の中身は、説明文(docstring)以外は変えない。"""
    old = leading(next((x for x in lines if x.strip()), ""))
    if old == new:
        return list(lines)
    protected: set[int] = set()
    prev = None
    fstart = []
    fs, fe = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_END", -1)
    skip = (tokenize.COMMENT, tokenize.NL)
    try:
        for t in tokenize.generate_tokens(io.StringIO("\n".join(lines) + "\n").readline):
            span = None
            if t.type == tokenize.STRING and t.end[0] > t.start[0]:
                span = (t.start[0], t.end[0])
                inner = lines[t.start[0]:t.end[0]]
                if prev in (None, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT) and all(
                        not x.strip() or x.startswith(old) for x in inner):
                    span = None
            elif t.type == fs:
                fstart.append(t.start[0])
            elif t.type == fe and fstart:
                span = (fstart.pop(), t.end[0])
            if span:
                protected.update(range(span[0], span[1]))
            if t.type not in skip:
                prev = t.type
    except (tokenize.TokenError, SyntaxError):
        pass
    out = []
    for i, line in enumerate(lines):
        if i in protected or not line.strip():
            out.append(line)
        elif line.startswith(old):
            out.append(new + line[len(old):])
        elif line.lstrip().startswith("#"):
            out.append(new + line.lstrip())
        else:
            out.append(line)
    return out
