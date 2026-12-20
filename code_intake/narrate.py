"""関数の中身を、日本語の手順に直す。実行はせず、書かれている順番と分岐だけを読む。"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from .braces import squeeze, split_args
from .lexer import STR
from .sections import try_parse
from .words import gloss, known

MAX_STEPS = 400


@dataclass
class Step:
    type: str                 # do if elif else loop try catch finally return stop def
    text: str
    line: int
    code: str = ""
    tag: str = ""
    kids: list["Step"] = field(default_factory=list)

    def to_dict(self):
        return {"type": self.type, "text": self.text, "line": self.line, "code": self.code[:300], "tag": self.tag,
                "kids": [k.to_dict() for k in self.kids]}


@dataclass
class Call:
    name: str                 # 最後の名前
    recv: str                 # 「.」などの前
    line: int
    later: bool = False       # 渡しておいて、あとで呼ばれる
    arg: str = ""             # 最初の引数
    full: str = ""            # 引数の全体


def flat_steps(steps, depth=0):
    for s in steps:
        yield depth, s
        yield from flat_steps(s.kids, depth + 1)


def short(text: str, n: int = 60) -> str:
    text = squeeze(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def call_text(callee: str, args: list[str]) -> tuple[str, str]:
    """(説明, 目印)。"""
    hit = known(callee)
    if hit and re.search(r"(^|\.)f?open$", callee) and len(args) > 1 and re.search(r"[wax+]", args[1].split("=")[-1]):
        return f"ファイル {short(args[0], 50)} を書き込み用に開く", "保存"
    if hit:
        first = short(args[0], 50) if args and not re.search(r"=>|\bfunction\b|\blambda\b", args[0]) else ""
        text = hit[0]
        if "{0}" in text:
            if first:
                text = text.replace("{0}", first)
            else:
                text = re.sub(r"^(?:ファイル|画面の部品|操作|別のプログラム|PCの環境設定)? ?\{0\} ?(?:から|に|を|と)?", "", text)
                text = {"データを読み込む": "データを読み込む", "画面や記録に出す": "画面や記録に出す"}.get(text, text.replace("{0}", ""))
        return text, hit[1]
    name = re.split(r"\.|::|->", callee)[-1]
    g = gloss(name)
    if g and not g.startswith("全体の入り口"):
        return f"{g}({callee})", ""
    return f"「{callee}」を呼び出す", ""


_TESTS = [
    (r"(?:^|[.:])(?:exists|is_file|is_dir|isfile|isdir|existsSync|Exists)$", "{0} が存在する", "{0} が存在しない"),
    (r"(?:IsNullOrEmpty|IsNullOrWhiteSpace)$", "{0} が空である", "{0} が空でない"),
    (r"\.(?:empty|is_empty)$", "{r} が空である", "{r} が空でない"),
    (r"\.(?:startswith|startsWith|StartsWith|starts_with)$", "{r} が {0} で始まる", "{r} が {0} で始まらない"),
    (r"\.(?:endswith|endsWith|EndsWith|ends_with)$", "{r} が {0} で終わる", "{r} が {0} で終わらない"),
    (r"\.(?:includes|contains|Contains|contains_key|ContainsKey|has)$", "{r} に {0} が含まれる", "{r} に {0} が含まれない"),
    (r"^isinstance$", "{0} が {1} という種類のデータである", "{0} が {1} という種類のデータでない"),
]


def predicate(callee: str, args: list[str], yes: bool = True) -> str:
    """よく使う確認の関数を、条件の言葉にする。知らない関数なら空。"""
    recv = re.split(r"\.|->|::", callee)
    for rx, ja, no in _TESTS:
        if not re.search(rx, callee):
            continue
        r = re.sub(r"(?:\.|->|::)[^.:>]+$", "", callee)
        a = list(args)
        if "{0}" in ja and not a and len(recv) > 1 and "{r}" not in ja:
            a = [r]
        if ja.count("{") - ja.count("{r}") > len(a) or "{r}" in ja and len(recv) < 2:
            return ""
        out = ja if yes else no
        for k, x in enumerate(a[:2]):
            out = out.replace(f"{{{k}}}", short(x, 40))
        return out.replace("{r}", short(r, 40))
    return ""


_GETLINE = re.compile(r"^(?:std::)?getline\s*\(\s*([\w:.>\-]+)\s*,\s*([\w.]+)\s*(?:,[^()]*)?\)$")


def cond_text(text: str) -> str:
    """条件式を日本語にする(波かっこの言語)。"""
    t = squeeze(text)
    while t.startswith("(") and t.endswith(")") and _closes(t) == len(t) - 1:
        t = t[1:-1].strip()
    m = _GETLINE.match(t)
    if m:
        return f"{m.group(1)} から次の1行を読み込める({m.group(2)} に入れる)"
    for op, ja in (("||", "、または"), ("&&", "、かつ")):
        parts = _split_op(t, op)
        if len(parts) > 1:
            return f"{ja} ".join(cond_text(p) for p in parts)
    m = re.match(r"^let\s+(.+?)\s*=\s*(.+)$", t)
    if m:
        pat = m.group(1)
        if pat.startswith("Some"):
            return f"{short(m.group(2))} に値がある"
        return f"{short(m.group(2))} が {pat} の形である"
    for op, ja in (("===", "が {} と等しい"), ("!==", "が {} と違う"), ("==", "が {} と等しい"), ("!=", "が {} と違う"),
                   (">=", "が {} 以上である"), ("<=", "が {} 以下である"), (">", "が {} より大きい"), ("<", "が {} より小さい")):
        parts = _split_op(t, op)
        if len(parts) == 2:
            a, b = parts
            if b.strip() in ("null", "nullptr", "undefined", "NULL", '""', "''"):
                return f"{short(a)} が空である" if op in ("==", "===") else f"{short(a)} が空でない"
            return f"{short(a)} " + ja.format(short(b))
    m = re.match(r"^(!?)\s*([\w.:>$\-]+)\((.*)\)$", t, re.S)
    if m and _closes(t[len(m.group(1)):].lstrip()[len(m.group(2)):]) == len(m.group(3)) + 1:
        said = predicate(m.group(2), split_args(m.group(3)), not m.group(1))
        if said:
            return said
    if t.startswith("!"):
        return f"{cond_text(t[1:])} が成り立たない" if "(" in t else f"{t[1:]} が空、または「いいえ」である"
    m = re.match(r"^([\w.:>$\-]+)\((.*)\)$", t)
    if m:
        hit = known(m.group(1))
        return f"{hit[0].replace('{0}', short(m.group(2), 30))}({short(t, 40)})の結果が「はい」である" if hit else f"{short(t)} の結果が「はい」である"
    return f"{short(t)} が空でなく「はい」である" if re.fullmatch(r"[\w.$]+", t) else f"{short(t)} が成り立つ"


def _closes(t: str) -> int:
    depth = 0
    for k, c in enumerate(t):
        depth += (c in "([{") - (c in ")]}")
        if not depth:
            return k
    return -1


def _split_op(t: str, op: str) -> list[str]:
    out, depth, cur, k, quote = [], 0, "", 0, ""
    while k < len(t):
        c = t[k]
        if quote:
            if c == "\\":
                cur += t[k:k + 2]
                k += 2
                continue
            quote = "" if c == quote else quote
        elif c in "\"'`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if not depth and not quote and t.startswith(op, k) and t[k - 1:k] not in tuple("=!<>-") \
                and t[k + len(op):k + len(op) + 1] not in tuple("=<>"):
            out.append(cur.strip())
            cur, k = "", k + len(op)
            continue
        cur += c
        k += 1
    return [x for x in out + [cur.strip()] if x]


# ---- Python ----
class PythonNarrator:
    def __init__(self, lines: list[str]):
        self.lines = lines
        self.tree, self.off, self.error = try_parse("\n".join(lines) + "\n")

    def src(self, node) -> str:
        try:
            return ast.unparse(node)
        except Exception:  # 珍しい構文でも、図全体は止めない
            return self.lines[node.lineno - 1 - self.off].strip()

    def _line(self, node) -> int:
        return node.lineno - self.off

    def steps(self, body) -> list[Step]:
        out: list[Step] = []
        for n in body:
            s = self._step(n)
            out += s if isinstance(s, list) else [s] if s else []
        return out

    def _code(self, node) -> str:
        return self.lines[self._line(node) - 1].strip()

    def _step(self, n):
        line, code = self._line(n), self._code(n)
        mk = lambda t, text, kids=(), tag="": Step(t, text, line, code, tag, list(kids))
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return mk("def", f"中で使う関数「{n.name}」を用意する")
        if isinstance(n, ast.ClassDef):
            return mk("def", f"中で使うクラス「{n.name}」を用意する")
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            return None
        if isinstance(n, ast.If):
            out = [mk("if", f"もし {self.cond(n.test)}とき", self.steps(n.body))]
            rest = n.orelse
            while len(rest) == 1 and isinstance(rest[0], ast.If) and self._code(rest[0]).startswith("elif"):
                r = rest[0]
                out.append(Step("elif", f"そうでなく、{self.cond(r.test)}とき", self._line(r), self._code(r), "", self.steps(r.body)))
                rest = r.orelse
            if rest:
                out.append(Step("else", "どれにも当てはまらなければ" if len(out) > 1 else "そうでなければ", self._line(rest[0]), "", "", self.steps(rest)))
            return out
        if isinstance(n, (ast.For, ast.AsyncFor)):
            return mk("loop", self._for(n), self.steps(n.body) + ([Step("else", "最後まで繰り返し終えたら", self._line(n.orelse[0]), "", "", self.steps(n.orelse))] if n.orelse else []))
        if isinstance(n, ast.While):
            always = isinstance(n.test, ast.Constant) and n.test.value
            return mk("loop", "止める指示があるまで、ずっと繰り返す" if always else f"{self.cond(n.test)}間、繰り返す", self.steps(n.body))
        if isinstance(n, ast.Try) or type(n).__name__ == "TryStar":
            out = [mk("try", "失敗する可能性のある処理を試す", self.steps(n.body))]
            for h in n.handlers:
                what = short(self.src(h.type)) if h.type else "何らかのエラー"
                out.append(Step("catch", f"失敗したとき({what})", self._line(h), self._code(h), "", self.steps(h.body)))
            if n.orelse:
                out.append(Step("else", "失敗しなかったとき", self._line(n.orelse[0]), "", "", self.steps(n.orelse)))
            if n.finalbody:
                out.append(Step("finally", "成功でも失敗でも、最後に行う", self._line(n.finalbody[0]), "", "", self.steps(n.finalbody)))
            return out
        if isinstance(n, (ast.With, ast.AsyncWith)):
            texts, tag = [], ""
            for i in n.items:
                t, g = self.value(i.context_expr)
                tag = tag or g
                texts.append(t + (f"(以後「{self.src(i.optional_vars)}」と呼ぶ)" if i.optional_vars else ""))
            return mk("do", "、".join(texts) + "。終わったら自動で片付ける", self.steps(n.body), tag)
        if isinstance(n, ast.Match):
            return mk("if", f"{short(self.src(n.subject))} の中身によって処理を分ける", [
                Step("elif", f"{short(self.src(c.pattern))} のとき" if not (isinstance(c.pattern, ast.MatchAs) and not c.pattern.pattern)
                     else "それ以外のとき", c.pattern.lineno - self.off, "", "", self.steps(c.body)) for c in n.cases])
        if isinstance(n, ast.Return):
            if n.value is None:
                return mk("return", "ここで終わる")
            t, tag = self.value(n.value)
            return mk("return", f"{t}。その結果を返して終わる" if self._is_call(n.value) else f"{t} を返して終わる", tag=tag)
        if isinstance(n, ast.Raise):
            return mk("stop", f"エラーとして止める: {short(self.src(n.exc))}" if n.exc else "同じエラーを、呼び出し元にそのまま伝える", tag="停止")
        if isinstance(n, ast.Break):
            return mk("return", "繰り返しをやめる")
        if isinstance(n, ast.Continue):
            return mk("return", "残りを飛ばして、次の繰り返しへ進む")
        if isinstance(n, ast.Pass):
            return mk("do", "何もしない")
        if isinstance(n, ast.Assert):
            return mk("do", f"{self.cond(n.test)}ことを確かめる(違えば止まる)", tag="確認")
        if isinstance(n, ast.Delete):
            return mk("do", f"{short(', '.join(self.src(t) for t in n.targets))} を消す")
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            return mk("do", f"外側の「{'」「'.join(n.names)}」を書き換えられるようにする")
        if isinstance(n, ast.AugAssign):
            verb = {"Add": "を足す(加える)", "Sub": "を引く", "Mult": "を掛ける"}.get(type(n.op).__name__)
            t, tag = self.value(n.value)
            return mk("do", f"「{self.src(n.target)}」に {short(self.src(n.value))} {verb}" if verb else f"「{self.src(n.target)}」を計算し直す", tag=tag)
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            name = "」「".join(short(self.src(t).strip("()"), 40) for t in targets)
            if n.value is None:
                return mk("do", f"「{name}」を使う準備をする")
            t, tag = self.value(n.value)
            if self._is_call(n.value):
                return mk("do", f"{t} → 結果を「{name}」とする", tag=tag)
            if isinstance(n.value, (ast.List, ast.Dict, ast.Set, ast.Tuple)) and not (getattr(n.value, "elts", None) or getattr(n.value, "keys", None)):
                return mk("do", f"「{name}」を空の入れ物として用意する")
            return mk("do", f"「{name}」を {t} にする", tag=tag)
        if isinstance(n, ast.Expr):
            v = n.value
            if isinstance(v, ast.Constant):
                return None
            t, tag = self.value(v)
            return mk("do", t if self._is_call(v) else f"{t} を評価する", tag=tag)
        return mk("do", short(code))

    @staticmethod
    def _is_call(v) -> bool:
        while isinstance(v, (ast.Await, ast.YieldFrom)):
            v = v.value
        return isinstance(v, ast.Call)

    def value(self, v) -> tuple[str, str]:
        if isinstance(v, ast.Await):
            t, tag = self.value(v.value)
            return f"{t}(終わるまで待つ)", tag
        if isinstance(v, (ast.Yield, ast.YieldFrom)):
            return f"{short(self.src(v.value)) if v.value else '値'} を1つ渡して、いったん待つ", ""
        if isinstance(v, ast.Call):
            return call_text(self.src(v.func), [self.src(a) for a in v.args])
        if isinstance(v, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            g = v.generators[0]
            cond = f"({self.cond(g.ifs[0])}ものだけ)" if g.ifs else ""
            return f"{short(self.src(g.iter), 40)} を1つずつ加工して集めたもの{cond}", "計算"
        if isinstance(v, ast.IfExp):
            return f"{self.cond(v.test)}ときは {short(self.src(v.body), 30)}、違えば {short(self.src(v.orelse), 30)}", ""
        if isinstance(v, ast.BinOp):
            return f"計算結果 {short(self.src(v))}", "計算"
        if isinstance(v, ast.Lambda):
            return "小さな関数", ""
        tag = next((known(self.src(c.func))[1] for c in ast.walk(v) if isinstance(c, ast.Call) and known(self.src(c.func))), "")
        return short(self.src(v)), tag

    def cond(self, t) -> str:
        if isinstance(t, ast.BoolOp):
            return ("、かつ " if isinstance(t.op, ast.And) else "、または ").join(self.cond(v) for v in t.values)
        if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
            if isinstance(t.operand, (ast.Name, ast.Attribute)):
                return f"{self.src(t.operand)} が空、または「いいえ」である"
            if isinstance(t.operand, ast.Call):
                said = predicate(self.src(t.operand.func), [self.src(a) for a in t.operand.args], False)
                if said:
                    return said
            return f"「{self.cond(t.operand)}」ではない"
        if isinstance(t, ast.Compare) and len(t.ops) == 1:
            a, b, op = short(self.src(t.left), 40), short(self.src(t.comparators[0]), 40), type(t.ops[0]).__name__
            empty = isinstance(t.comparators[0], ast.Constant) and t.comparators[0].value is None
            if empty and op in ("Is", "Eq"):
                return f"{a} が空(None)である"
            if empty and op in ("IsNot", "NotEq"):
                return f"{a} が空(None)でない"
            if a == "__name__":
                return "このファイルが直接起動された"
            return a + {"Eq": " が {} と等しい", "NotEq": " が {} と違う", "Lt": " が {} より小さい", "LtE": " が {} 以下である",
                        "Gt": " が {} より大きい", "GtE": " が {} 以上である", "In": " が {} に含まれる", "NotIn": " が {} に含まれない",
                        "Is": " が {} である", "IsNot": " が {} でない"}[op].format(b)
        if isinstance(t, ast.Call):
            c = self.src(t.func)
            said = predicate(c, [self.src(a) for a in t.args])
            if said:
                return said
            hit = known(c)
            return f"{hit[0].replace('{0}', short(self.src(t.args[0]), 30) if t.args else '値')}({short(self.src(t), 40)})の結果が「はい」である" if hit else f"{short(self.src(t))} の結果が「はい」である"
        if isinstance(t, (ast.Name, ast.Attribute)):
            return f"{self.src(t)} が空でなく「はい」である"
        return f"{short(self.src(t))} が成り立つ"

    def _for(self, n) -> str:
        v, it = self.src(n.target).strip("()"), n.iter
        if isinstance(it, ast.Call) and self.src(it.func) == "range":
            a = [short(self.src(x), 30) for x in it.args]
            if len(a) == 1:
                return f"{a[0]} 回繰り返す(何回目かは「{v}」、0から数える)"
            return f"「{v}」を {a[0]} から {a[1]} の手前まで{f'、{a[2]} ずつ' if len(a) > 2 else ''}変えながら繰り返す"
        if isinstance(it, ast.Call) and self.src(it.func) == "enumerate" and it.args:
            return f"{short(self.src(it.args[0]))} を、番号を付けながら1つずつ取り出して繰り返す(「{v}」)"
        return f"{short(self.src(it))} から1つずつ取り出し、「{v}」として繰り返す"

    def calls(self, body, skip_defs=True) -> list[Call]:
        out: list[Call] = []

        def callee(f):
            parts = self.src(f)
            m = re.match(r"^(.*)\.(\w+)$", parts, re.S)
            return (m.group(2), m.group(1)) if m else (parts, "")

        def visit(n):
            if skip_defs and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return
            if isinstance(n, ast.Call):
                name, recv = callee(n.func)
                first = n.args[0] if n.args else None
                arg = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else self.src(first) if first is not None else ""
                for c in ([n.func.value] if isinstance(n.func, ast.Attribute) else []):
                    visit(c)
                for c in list(n.args) + [k.value for k in n.keywords]:
                    visit(c)
                out.append(Call(name, recv, self._line(n), arg=arg[:200], full=" ".join(self.src(a) for a in n.args)[:300]))
                for c in list(n.args) + [k.value for k in n.keywords]:
                    if isinstance(c, (ast.Name, ast.Attribute)):
                        a, r = callee(c)
                        out.append(Call(a, r, self._line(c), later=True))
                return
            for c in ast.iter_child_nodes(n):
                visit(c)
        for n in body:
            visit(n)
        return out


# ---- 波かっこの言語 ----
_CALL = re.compile(r"(?<![\w$.])((?:new\s+|await\s+|co_await\s+)*)((?:[A-Za-z_$~][\w$]*(?:\s*<[\w\s,.:*&\[\]]*>)?\s*(?:\?\.|\.|::|->)\s*)*)([A-Za-z_$][\w$]*!?)\s*(?:(?:::)?<[\w\s,.:*&\[\]<>]*>)?\s*\(")
_NOT_CALL = {"if", "for", "while", "switch", "return", "catch", "sizeof", "foreach", "using", "lock", "fn", "function", "match",
             "typeof", "nameof", "new", "await", "throw", "else", "do", "in", "of", "case", "decltype", "static_cast", "dynamic_cast",
             "reinterpret_cast", "const_cast", "Some", "Ok", "Err", "when", "and", "or", "not", "loop", "move", "async", "super", "constructor"}
_QUIET = {"unwrap", "expect", "clone", "then", "arg", "args", "status", "output", "iter", "into_iter", "collect", "ToList", "ToArray", "await",
          "unwrap_or", "unwrap_or_default", "catch", "ok", "map_err", "to_owned", "c_str"}
_INLINE = re.compile(r"(?:=>|\bfunction\b\s*\*?\s*\w*\s*\([^{}]*?\)|(?<!\|)\|[^|{}()]*(?:\([^|{}]*\)[^|{}]*)?\|(?!\|)(?:\s*->\s*[^{;]+)?|\[[&=\w\s,*]*\]\s*(?:\([^{}]*?\))?[^{};()]*)\s*\{")


class BraceNarrator:
    def __init__(self, walker):
        self.w = walker
        self.mask, self.text, self.match, self.fam = walker.mask, walker.text, walker.scan.match, walker.fam
        self.count = 0

    def line(self, a) -> int:
        return self.w.scan.line(a) + 1

    def src(self, a, b) -> str:
        """コメントを除いた元の文面。"""
        return squeeze("".join(self.text[i] if self.mask[i] != " " or self.text[i].isspace() else " " for i in range(a, b)))

    def _skip(self, i, hi):
        while i < hi and (self.mask[i].isspace() or self.mask[i] == ";"):
            i += 1
        return i

    def steps(self, lo, hi, switch=False) -> list[Step]:
        out: list[Step] = []
        for a, b in self.w.statements(lo, hi, "body"):
            self.count += 1
            if self.count > MAX_STEPS:
                break
            if switch:
                a = self._labels(a, b, out)
                if a >= b:
                    continue
            s = self._step(a, b)
            target = out[-1].kids if switch and out and out[-1].type == "elif" else out
            target += s if isinstance(s, list) else [s] if s else []
        return out

    def _labels(self, a, b, out):
        rx = re.compile(r"\s*(case\b|default\s*:)")
        while True:
            m = rx.match(self.mask, a, b)
            if not m:
                return a
            k = m.end()
            if m.group(1).startswith("case"):
                depth = 0
                while k < b and not (self.mask[k] == ":" and not depth and self.mask[k + 1:k + 2] != ":" and self.mask[k - 1] != ":"):
                    depth += (self.mask[k] in "([{") - (self.mask[k] in ")]}")
                    k += 1
                text = f"{short(self.src(m.end(), k))} のとき"
                k += 1
            else:
                text = "それ以外のとき"
            if out and out[-1].type == "elif" and not out[-1].kids:
                out[-1].text = out[-1].text.removesuffix(" のとき") + " または " + text
            else:
                out.append(Step("elif", text, self.line(m.start(1)), self.src(m.start(1), k)))
            a = k

    def _body(self, k, b):
        """(中の手順, 次の位置)。k は本体の先頭。"""
        k = self._skip(k, b)
        if k < b and self.mask[k] == "{" and k in self.match:
            return self.steps(k + 1, self.match[k]), self.match[k] + 1
        e = self.w._end(k, b, "body") if k < b else b
        s = self._step(k, e) if k < b else None
        return (s if isinstance(s, list) else [s] if s else []), e

    def _cond(self, k, b):
        """(条件の文面, 次の位置)。"""
        k = self._skip(k, b)
        if self.fam != "rust" and k < b and self.mask[k] == "(":
            return self.src(k + 1, self.match[k]), self.match[k] + 1
        e = k
        while e < b and self.mask[e] != "{":
            e = self.match[e] + 1 if self.mask[e] in "([" and e in self.match else e + 1
        return self.src(k, e), e

    def _step(self, a, b):
        while b > a and self.mask[b - 1].isspace():
            b -= 1
        if b <= a:
            return None
        line = self.line(a)
        code = short(self.src(a, min(b, a + 400)), 160)
        mk = lambda t, text, kids=(), tag="": Step(t, text, line, code, tag, list(kids))
        m = re.compile(r"(?:'\w+\s*:\s*)?([A-Za-z_]\w*)").match(self.mask, a, b)
        word, k = (m.group(1), m.end()) if m else ("", a)
        if self.mask[a] == "{":
            return self.steps(a + 1, self.match.get(a, b))
        if word in ("if", "else"):
            return self._if(a, b)
        if word in ("for", "foreach"):
            head, k = self._cond(self._after(k, b, ("await",)), b)
            kids, _ = self._body(k, b)
            return mk("loop", self._for(head), kids)
        if word == "while":
            head, k = self._cond(k, b)
            kids, _ = self._body(k, b)
            return mk("loop", "止める指示があるまで、ずっと繰り返す" if head in ("true", "1") else f"{cond_text(head)}間、繰り返す", kids)
        if word == "loop" and self.fam == "rust":
            return mk("loop", "止める指示があるまで、ずっと繰り返す", self._body(k, b)[0])
        if word == "do":
            kids, k = self._body(k, b)
            m = re.compile(r"\s*while").match(self.mask, k, b)
            head = self._cond(m.end(), b)[0] if m else ""
            return mk("loop", f"まず1回行い、{cond_text(head)}間は繰り返す", kids)
        if word in ("switch", "match"):
            head, k = self._cond(k, b)
            k = self._skip(k, b)
            if k in self.match:
                kids = self._arms(k + 1, self.match[k]) if word == "match" else self.steps(k + 1, self.match[k], True)
                return mk("if", f"{short(head)} の中身によって処理を分ける", kids)
        if word == "try" and self.fam != "rust":
            return self._try(a, b, line, code)
        if word in ("using", "lock", "unsafe", "fixed", "checked") and "{" in self.mask[k:b]:
            head, k = self._cond(k, b) if self.mask[self._skip(k, b)] == "(" else ("", k)
            kids, _ = self._body(k, b)
            if not head:
                return kids
            t, tag = self._simple(head)
            return mk("do", (t if word == "using" else f"{head} をほかの処理に触らせずに") + "(終わったら自動で片付ける)", kids, tag)
        if word in ("return", "co_return"):
            return self._return(k, b, mk)
        if word in ("throw", "raise"):
            what = self.src(k, b).rstrip("; ")
            return mk("stop", f"エラーとして止める: {short(what)}" if what else "同じエラーを、呼び出し元にそのまま伝える", tag="停止")
        if word == "break":
            return mk("return", "繰り返し(または分岐)をやめる")
        if word == "continue":
            return mk("return", "残りを飛ばして、次の繰り返しへ進む")
        if word == "import" or self.mask[a] == "#":
            return None
        if self.fam == "js":
            flat, pos = self.w.flat(a, b)
            info = self.w._js(flat, pos, a, b, "body", "")
            if info.get("kind") == "function" and ("open" in info or "=>" in flat) and info.get("name") and not info.get("member"):
                return mk("def", f"中で使う関数「{info['name']}」を用意する")
        text, tag = self._simple(self.src(a, b).rstrip(";"), self.mask[a:b])
        return mk("do", text, self._inline(a, b), tag)

    def _after(self, k, b, words):
        m = re.compile(r"\s*(" + "|".join(words) + r")\b").match(self.mask, k, b)
        return m.end() if m else k

    def _return(self, k, b, mk):
        e = b - 1 if self.mask[b - 1] == ";" else b
        text = self.src(k, e)
        if not text:
            return mk("return", "ここで終わる")
        k2 = self._skip(k, e)
        while k2 < e and self.mask[k2] == "(":
            k2 = self._skip(k2 + 1, e)
        jsx = [x for x in self.w.scan.jsx_spans if x[0] == k2]
        if jsx:
            parts = list(dict.fromkeys(re.findall(r"<([A-Z][\w.]*)", self.text[jsx[0][0]:jsx[0][1]])))
            return mk("return", "画面の部品を組み立てて返す" + (f"(使う部品: {'、'.join(parts[:8])})" if parts else ""), tag="画面")
        t, tag = self._value(text)
        if self.fam == "rust" and text.startswith("Err("):
            return mk("stop", f"失敗として返す: {short(text[4:-1])}", tag="停止")
        kids = self._inline(k, e)
        return mk("return", f"{t[1]}。その結果を返して終わる" if t[0] else f"{t[1]} を返して終わる", kids, tag)

    def _if(self, a, b):
        out, i = [], a
        while i < b:
            i = self._skip(i, b)
            m = re.compile(r"(else\b)?\s*(if\b)?(?:\s*constexpr)?").match(self.mask, i, b)
            if not m or not m.group(0).strip():
                break
            line = self.line(i)
            if m.group(2):
                head, k = self._cond(m.end(), b)
                kids, e = self._body(k, b)
                out.append(Step("elif" if m.group(1) else "if", (f"そうでなく、{cond_text(head)}とき" if m.group(1) else f"もし {cond_text(head)}とき"),
                                line, self.src(i, k), "", kids))
            else:
                kids, e = self._body(m.end(), b)
                out.append(Step("else", "どれにも当てはまらなければ" if len(out) > 1 else "そうでなければ", line, "", "", kids))
            if e <= i:
                break
            i = e
        return out

    def _try(self, a, b, line, code):
        kids, k = self._body(a + 3, b)
        out = [Step("try", "失敗する可能性のある処理を試す", line, code, "", kids)]
        while k < b:
            k = self._skip(k, b)
            m = re.compile(r"(catch|finally)\b").match(self.mask, k, b)
            if not m:
                break
            at, e, what = self.line(k), m.end(), ""
            if m.group(1) == "catch":
                n = self._skip(e, b)
                if self.mask[n:n + 1] == "(":
                    what, e = self.src(n + 1, self.match[n]), self.match[n] + 1
                w = re.compile(r"\s*when\s*(?=\()").match(self.mask, e, b)
                if w:
                    e = self.match[w.end()] + 1
            kids, k2 = self._body(e, b)
            out.append(Step("catch", f"失敗したとき{f'({short(what)})' if what else ''}", at, "", "", kids) if m.group(1) == "catch"
                       else Step("finally", "成功でも失敗でも、最後に行う", at, "", "", kids))
            if k2 <= k:
                break
            k = k2
        return out

    def _arms(self, lo, hi):
        """Rustのmatch。"""
        out, i = [], lo
        while i < hi:
            i = self._skip(i, hi)
            if i < hi and self.mask[i] == ",":
                i += 1
                continue
            k = i
            while k < hi and self.mask[k:k + 2] != "=>":
                k = self.match[k] + 1 if self.mask[k] in "([{" and k in self.match else k + 1
            if k >= hi:
                break
            pat = self.src(i, k)
            e = self._skip(k + 2, hi)
            if e < hi and self.mask[e] == "{" and e in self.match:
                kids, end = self.steps(e + 1, self.match[e]), self.match[e] + 1
            else:
                end = e
                while end < hi and self.mask[end] != ",":
                    end = self.match[end] + 1 if self.mask[end] in "([{" and end in self.match else end + 1
                s = self._step(e, end)
                kids = s if isinstance(s, list) else [s] if s else []
            out.append(Step("elif", "それ以外のとき" if pat == "_" else f"{short(pat)} のとき", self.line(i), pat, "", kids))
            i = max(end, i + 1)
        return out

    def _for(self, head: str) -> str:
        parts = _split_op(head, ";")
        if head.count(";") >= 2 and len(parts) == 3:
            m = re.match(r"(?:[\w:<>*&]+\s+)*(\w+)\s*=\s*(.+)$", parts[0])
            c = re.match(r"(\w+)\s*(<=?|>=?|!=)\s*(.+)$", parts[1])
            if m and c and m.group(1) == c.group(1):
                end = {"<": "の手前まで", "<=": "まで", ">": "の手前まで", ">=": "まで", "!=": "になるまで"}[c.group(2)]
                return f"「{m.group(1)}」を {short(m.group(2), 30)} から {short(c.group(3), 30)} {end}変えながら繰り返す"
            return f"{cond_text(parts[1])}間、繰り返す"
        m = re.match(r"(?:(?:const|let|var|auto|mut|[\w:<>,\[\]]+)\s*[&*]*\s+)*[&*]*\s*(.+?)\s*(?:\bin\b|\bof\b|(?<!:):(?!:))\s*(.+)$", head)
        if m:
            r = re.match(r"^(.+?)\.\.(=?)(.+)$", m.group(2))
            if r and self.fam == "rust":
                return f"「{m.group(1)}」を {r.group(1)} から {r.group(3)} {'まで' if r.group(2) else 'の手前まで'}変えながら繰り返す"
            return f"{short(m.group(2))} から1つずつ取り出し、「{m.group(1)}」として繰り返す"
        return "止める指示があるまで、ずっと繰り返す" if not head.strip("; ") else f"{short(head)} で繰り返す"

    def _value(self, text) -> tuple[tuple[bool, str], str]:
        """((呼び出しか, 説明), 目印)。"""
        t = re.sub(r"^(?:await|new|co_await)\s+", "", text.strip())
        wait = "(終わるまで待つ)" if text.strip().startswith(("await", "co_await")) or text.rstrip("?; ").endswith(".await") else ""
        m = re.match(r"^((?:[A-Za-z_$][\w$]*(?:<[^()<>]*>)?(?:\?\.|\.|::|->))*[A-Za-z_$][\w$]*!?)(?:(?:::)?<[^()]*?>)?\s*\(", t)
        if m and m.group(1) not in _NOT_CALL:
            close = _closes_quoted(t, m.end() - 1)
            rest = t[close + 1:].strip() if close > 0 else ""
            args = split_args(t[m.end():close]) if close > 0 else []
            s, tag = call_text(m.group(1), args)
            tail = re.sub(r"^(?:\?|\.await|\.unwrap\(\)|\.expect\(.*?\)|;|\s)+", "", rest)
            if not tail:
                return (True, s + wait), tag
            names = re.findall(r"(?:\.|::|->)\s*([A-Za-z_]\w*)(?:::<[^()]*?>)?\s*\(", tail)
            if tail.startswith((".", "?.")) and names:
                more = [call_text("x." + n, [])[0] for n in names if n not in _QUIET]
                more = [x for x in more if not x.startswith("「") and x not in s]
                return (True, s + wait + (f"。続けて{'、'.join(dict.fromkeys(more[:3]))}" if more else "")), tag
        tag = next((known(x[1] + x[2])[1] for x in _CALL.findall(_hide(text)) if known(re.sub(r"\s", "", x[1]) + x[2])), "")
        if re.search(r"(?<=[\w)\]])\s*[+\-*/%]\s*(?=[\w(])", _hide(text)):
            return (False, f"計算結果 {short(text)}"), tag or "計算"
        q = _split_op(t, "?")
        if len(q) == 2 and len(_split_op(q[1], ":")) == 2:
            x, y = _split_op(q[1], ":")
            return (False, f"{cond_text(q[0])}ときは {short(x, 30)}、違えば {short(y, 30)}"), tag
        return (False, short(text)), tag

    def _simple(self, text, mask="") -> tuple[str, str]:
        if re.match(r"(?:std::)?(?:cout|cerr|clog)\b", text):
            shown = "、".join(x for x in _split_shift(text, "<<")[1:] if not re.search(r"\bendl\b", x)) or "改行"
            return f"{short(shown, 50)} を画面に表示する", "表示"
        if re.match(r"(?:std::)?cin\b", text):
            return "利用者の入力を受け取る", "読込"
        m = _GETLINE.match(text)
        if m:
            return f"{'利用者の入力' if m.group(1).endswith('cin') else m.group(1)} から1行を読み込み、「{m.group(2)}」に入れる", "読込"
        if self.fam == "cpp":       # ストリームへの書き出しと取り出し。桁のずらしと紛れないよう、単独の文だけを見る
            parts = [_split_shift(text, op) for op in ("<<", ">>")]
            if len(parts[0]) > 1 and re.fullmatch(r"[\w.>\-]+", parts[0][0]):
                what = "、".join(x for x in parts[0][1:] if not re.search(r"\bendl\b|^['\"]\\n['\"]$", x))
                return f"{parts[0][0]} に {short(what or '改行')} を書き出す", "保存" if re.search(r"(?i)out|file|ofs", parts[0][0]) else ""
            if len(parts[1]) > 1 and re.fullmatch(r"[\w.>\-]+", parts[1][0]):
                return f"{parts[1][0]} から値を順に取り出し、{short('、'.join(parts[1][1:]))} に入れる", "読込"
        hidden = _hide(text)
        m = re.match(r"^(?:\+\+|--)?([\w.$\[\]>\-]+?)(?:\+\+|--)?$", hidden)
        if m and ("++" in hidden or "--" in hidden):
            return f"「{m.group(1).strip('+-')}」を1つ{'増やす' if '++' in hidden else '減らす'}", "計算"
        m = re.search(r"(?<![=!<>+\-*/%&|^])(\+|-|\*|/|\|\||\?\?|&&)?=(?![=>])", _outer(hidden))
        if m:
            left, right = text[:m.start()].strip(), text[m.end():].strip()
            left = re.sub(r"^(?:(?:const|let|var|static|auto|mut|final|constexpr|readonly|export|thread_local)\b\s*)+", "", left)
            if self.fam == "js":
                left = re.sub(r"(?<=[\w}\]])\s*:.*$", "", left)
            elif self.fam == "rust":
                left = re.sub(r"\s*:(?!:).*$", "", left)
            else:
                n = re.search(r"((?:\*\s*)?[A-Za-z_]\w*(?:(?:\.|->|::)\w+|\[[^\]]*\])*)$", left)
                left = n.group(1) if n and "[" != left[:1] else left
            if m.group(1):
                op = {"+": "を足す(加える)", "-": "を引く", "*": "を掛ける", "/": "で割る"}.get(m.group(1), "を使って入れ直す")
                return f"「{left}」に {short(right)} {op}", "計算"
            if re.match(r"^(?:async\s+)?(?:\([^()]*\)|\w+)\s*=>|^\[[&=\w\s,*]*\]\s*[({]|^(?:move\s+)?\|", right):
                return f"小さな関数「{left}」を用意する", ""
            (is_call, t), tag = self._value(right)
            s = re.match(r"^\[\s*(\w+)\s*,\s*(\w+)\s*\]$", left)
            if s and "useState" in right:
                return f"画面が覚えておく値「{s.group(1)}」を用意する(書き換えるときは {s.group(2)} を使う)", "画面"
            if right.strip() in ("[]", "{}", "new Map()", "new Set()", "Vec::new()", "vec![]", "String::new()"):
                return f"「{left}」を空の入れ物として用意する", ""
            return (f"{t} → 結果を「{left}」とする" if is_call else f"「{left}」を {t} にする"), tag
        (is_call, t), tag = self._value(text)
        if is_call:
            return t, tag
        m = re.match(r"^(?:[\w:]+(?:<.*>)?[\s*&]+)+([A-Za-z_]\w*)\s*(?:\[[^\]]*\])*\s*(\{.*\}|\(.*\))?$", text)
        if m and self.fam in ("cpp", "cs"):
            kind = known(re.split(r"[\s<]", text)[0])
            if kind and m.group(2):
                return kind[0].replace("{0}", short(m.group(2)[1:-1], 40)) + f"(以後「{m.group(1)}」と呼ぶ)", kind[1]
            return f"「{m.group(1)}」を使う準備をする", ""
        if self.fam == "rust":
            if text.startswith("Ok(") or text.startswith("Err("):
                return ("成功したことを返す" if text.startswith("Ok") else f"失敗として返す: {short(text[4:-1])}"), tag
            return f"{t} を結果とする", tag
        return t, tag

    def _inline(self, a, b) -> list[Step]:
        """引数に書かれた小さな関数の中身。"""
        out, i = [], a
        while i < b and len(out) < 100:
            m = _INLINE.search(self.mask, i, b)
            if not m:
                break
            o = m.end() - 1
            if o not in self.match:
                break
            out += self.steps(o + 1, self.match[o])
            i = self.match[o] + 1
        return out

    def calls(self, a, b, skip=()) -> list[Call]:
        out = []
        for m in _CALL.finditer(self.mask, a, b):
            name = m.group(3)
            if name in _NOT_CALL or any(x <= m.start() < y for x, y in skip):
                continue
            before = re.search(r"([\w$>\]*&]+)\s*$", self.mask[max(a, m.start() - 40):m.start()])
            if before and before.group(1) in ("function", "fn"):
                continue
            if before and self.fam in ("cpp", "cs") and not m.group(1) and not m.group(2) and \
                    before.group(1) not in ("return", "await", "throw", "new", "else", "in", "case", "co_await", "and", "or", "not", "do") \
                    and re.search(r"[A-Za-z_>]$", before.group(1)):
                # 「型 名前(...)」の宣言。型の名前なら、それを作る呼び出しとみなす
                if re.fullmatch(r"[A-Z]\w*", before.group(1)):
                    out.append(Call(before.group(1), "", self.line(m.start(3))))
                continue
            o = m.end() - 1
            arg = self.src(o + 1, self.match[o]) if o in self.match else ""
            first = split_args(arg)[:1]
            recv = re.sub(r"\s+|<[^>]*>", "", m.group(2)).rstrip(".:>-?")
            out.append(Call(name, recv, self.line(m.start(3)), arg=(first[0] if first else "").strip("\"'`$@")[:200], full=arg[:300]))
            if o in self.match:
                for n in re.finditer(r"(?<![\w$.\"])((?:[\w$]+(?:\.|::))*)([A-Za-z_$][\w$]*)\s*(?=[,)])", self.mask[o + 1:self.match[o] + 1]):
                    at = o + 1 + n.start()
                    if not any(x <= at < y for x, y in skip):
                        out.append(Call(n.group(2), n.group(1).rstrip(".:"), self.line(at), later=True))
        for x, y in self.w.scan.jsx_spans:
            if a <= x < b and not any(p <= x < q for p, q in skip):
                part = self.text[x:y]
                for n in re.finditer(r"<([A-Z][\w]*)", part):
                    out.append(Call(n.group(1), "", self.line(x + n.start()), arg="JSX"))
                for n in re.finditer(r"\bon[A-Z]\w*=\{", part):
                    e = part.find("\n", n.end())
                    for c in re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?=\s*(?:\(|\}|\)))", part[n.end():n.end() + min(200, (e if e > 0 else 10**9) - n.end())]):
                        out.append(Call(c, "", self.line(x + n.start()), later=True, arg="操作"))
        out.sort(key=lambda c: c.line)
        return out


def _split_shift(text: str, op: str) -> list[str]:
    """かっこと文字列の外にある << や >> で分ける。"""
    h = _outer(_hide(text))
    if "=" in h:
        return [text]
    cuts = [m.start() for m in re.finditer(re.escape(op), h)]
    at = [0] + [c + 2 for c in cuts]
    return [squeeze(text[a:b]) for a, b in zip(at, cuts + [len(text)])]


def _hide(text: str) -> str:
    """文字列の中身を伏せる。"""
    return re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`", lambda m: STR * len(m.group()), text)


def _outer(text: str) -> str:
    """かっこの中を空白にする。"""
    out, depth = [], 0
    for c in text:
        if c in ")]}":
            depth -= 1
        out.append(" " if depth > 0 else c)
        if c in "([{":
            depth += 1
    return "".join(out)


def _closes_quoted(t: str, at: int) -> int:
    h = _hide(t)
    depth = 0
    for k in range(at, len(h)):
        depth += (h[k] in "([{") - (h[k] in ")]}")
        if not depth:
            return k
    return -1
