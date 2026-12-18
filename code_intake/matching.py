"""受け取ったセクションを、既存のどこに当てはめるか決める。

自動で確定するのは、完全修飾名が1対1で一致したときと、
置き場所が明らかな新規追加だけ。それ以外は候補を出して利用者に選ばせる。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

from .sections import Section, reindent

SIMILAR = 0.72


@dataclass
class Candidate:
    action: str            # replace / insert / none
    start: int
    end: int
    indent: str
    label: str
    basis: str             # 根拠
    score: float           # 確度 0〜1
    section: Section | None = None
    scope: str = ""


@dataclass
class Match:
    section: Section
    candidates: list[Candidate] = field(default_factory=list)
    choice: int | None = None      # 自動で決めた候補。None は利用者が選ぶ
    status: str = "choose"         # replace / new / same / choose
    warnings: list[str] = field(default_factory=list)
    header_only: bool = False
    lines: list[str] | None = None  # importの差分など、元と違う文面にするとき


def flatten(secs):
    for s in secs:
        yield s
        yield from flatten(s.children)


def ratio(a: list[str], b: list[str]) -> float:
    a = [x.strip() for x in a if x.strip()]
    b = [x.strip() for x in b if x.strip()]
    if not a or not b:
        return 0.0
    m = difflib.SequenceMatcher(None, "\n".join(a)[:8000], "\n".join(b)[:8000], autojunk=False)
    if m.real_quick_ratio() < .4 or m.quick_ratio() < .4:
        return 0.0
    return m.ratio()


def _context(lines, s: Section) -> list[str]:
    before = [x for x in lines[:s.start] if x.strip()][-3:]
    after = [x for x in lines[s.end:] if x.strip()][:3]
    return before + after


class Matcher:
    def __init__(self, new_lines, new_secs, old_lines, old_secs):
        self.nl, self.ns, self.ol, self.os = new_lines, new_secs, old_lines, old_secs
        self.old_all = list(flatten(old_secs))
        self.by_key: dict[str, list[Section]] = {}
        for s in self.old_all:
            self.by_key.setdefault(s.key, []).append(s)
        self.new_count: dict[str, int] = {}
        for s in flatten(new_secs):
            self.new_count[s.key] = self.new_count.get(s.key, 0) + 1
        self.old_imports = {i: s for s in self.old_all if not s.parent for i in s.imports}
        self.used: set[int] = set()
        self.infos: list[str] = []

    def run(self) -> list[Match]:
        for s in flatten(self.ns):
            hit = self.by_key.get(s.key, [])
            if len(hit) == 1:
                self.used.add(id(hit[0]))
        out: list[Match] = []
        self._level(self.ns, self.os, None, out)
        return out

    # ---- 1階層ぶんの照合 ----
    def _level(self, news, olds, cls: Section | None, out):
        for i, s in enumerate(news):
            if s.placeholder and (cls or s.placeholder == "..."):
                if s.placeholder == "...":
                    self.infos.append(f"{s.start + 1}行目の「...」は、ほかの部分の省略とみなして適用しません。")
                continue
            if s.kind == "import":
                m = self._import(s, cls)
            else:
                m = self._section(s, news, i, olds, cls, out)
            if m:
                out.append(m)

    def _same(self, s: Section, o: Section, header=False) -> bool:
        lead = s.start < s.core
        a = self.nl[s.start:s.header_end if header else s.end]
        b = self.ol[o.start if lead else o.core:o.header_end if header else o.end]
        return reindent(a, o.indent) == b

    def _section(self, s, news, i, olds, cls, out) -> Match | None:
        m = Match(s)
        exact = [] if s.kind == "other" else self.by_key.get(s.key, [])
        if len(exact) == 1 and self.new_count[s.key] == 1 and exact[0].kind == s.kind:
            o = exact[0]
            if self._same(s, o):
                m.status, m.choice = "same", 0
                m.candidates = [self._replace(s, o, "完全修飾名が一致し、内容も同じ", 1.0)]
                return m
            if s.kind == "class" and s.header_end and o.header_end:
                self._class(s, o, out)
                return None
            m.candidates = [self._replace(s, o, "完全修飾名が一致", 1.0)]
            m.status, m.choice = "replace", 0
            self._compare(m, s, o)
            return m
        if s.kind == "other":
            for o in self.old_all:
                if o.kind == "other" and o.parent == s.parent and self._same(s, o):
                    m.status, m.choice = "same", 0
                    m.candidates = [self._replace(s, o, "同じ文がすでにある", 1.0)]
                    return m

        found: dict[int, Candidate] = {}
        for o in exact:
            found[id(o)] = self._replace(s, o, self._why("完全修飾名は同じですが、複数あります", s, o),
                                         .6 + .35 * self._near(s, o))
        if s.kind in ("function", "method", "class"):
            kinds = ("class",) if s.kind == "class" else ("function", "method")
            for o in self.old_all:
                if id(o) not in found and o.kind in kinds and o.name == s.name and o.variant == s.variant:
                    found[id(o)] = self._replace(
                        s, o, self._why("名前が同じ", s, o), .4 + .4 * self._near(s, o))
        if not found:
            for o in self.old_all:
                same_kind = o.kind == s.kind or {o.kind, s.kind} == {"function", "method"}
                if not same_kind or id(o) in self.used or s.kind == "main":
                    continue
                r = ratio(self.nl[s.core:s.end], self.ol[o.core:o.end])
                short = sum(len(x.strip()) for x in self.nl[s.core:s.end]) < 80
                if r >= (.9 if short else SIMILAR):  # 短い関数は偶然似やすい
                    found[id(o)] = self._replace(s, o, f"本文が似ている({r:.0%})", .7 * r)
        replaces = sorted(found.values(), key=lambda c: -c.score)[:8]
        inserts = self._places(s, news, i, olds, cls)
        m.candidates = replaces + inserts
        bare_method = not s.parent and s.kind == "function" and s.args[:1] in (("self",), ("cls",))
        if self.new_count[s.key] > 1 and s.kind != "other":
            m.warnings.append("受け取ったコードの中に同じ名前が複数あります。使うものを選んでください。")
        elif not replaces and inserts and s.kind != "other" and not bare_method:
            m.status, m.choice = "new", 0
        if s.kind == "other":
            m.warnings.append("名前のない文です。使用例の可能性もあるため、入れるかどうかを選んでください。")
        if bare_method and not replaces:
            m.warnings.append("引数がself/clsで始まるため、クラスのメソッドと思われます。入れるクラスを選んでください。")
        return m

    def _class(self, s, o, out):
        lead = s.start < s.core
        if not self._same(s, o, True):
            m = Match(s, header_only=True, status="replace", choice=0)
            m.candidates = [Candidate("replace", o.start if lead else o.core, o.header_end, o.indent,
                                      f"{o.label} の見出し({o.core + 1}行目)",
                                      "クラス名が一致(class文とデコレータだけを置き換え)", 1.0, o)]
            self._decorators(m, s, o)
            out.append(m)
        missing = [c.name for c in o.children if c.kind in ("method", "class")
                   and c.key not in {x.key for x in s.children}]
        if missing:
            self.infos.append(f"{o.qualname} の {', '.join(dict.fromkeys(missing))} は"
                              "受け取ったコードにありません。既存のまま残します。")
        self._level(s.children, o.children, o, out)

    def _import(self, s, cls) -> Match | None:
        m = Match(s)
        names = [n for n in s.imports if n not in self.old_imports]
        if cls is None and not names:
            o = self.old_imports[s.imports[0]]
            m.status, m.choice = "same", 0
            m.candidates = [Candidate("none", o.start, o.start, o.indent, o.label,
                                      "すでにimportされている", 1.0, o)]
            return m
        if len(names) < len(s.imports) and cls is None:
            mod = names[0][0]
            body = ", ".join(n + (f" as {a}" if a else "") for _, n, a in names)
            m.lines = [f"from {mod} import {body}" if mod is not None else f"import {body}"]
            m.warnings.append("既存にない名前だけを追加します。")
        bound = {(a or n): (mod, n) for mod, n, a in self.old_imports}
        for mod, n, a in names:
            if n != "*" and (a or n) in bound and bound[a or n] != (mod, n):
                m.warnings.append(f"「{a or n}」は、既存では別の場所からimportされています。")
        future = s.imports[0][0] == "__future__"
        if cls is None:
            m.candidates = [self._import_place(future)]
        else:
            m.candidates = self._places(s, [s], 0, cls.children, cls)
        m.status, m.choice = "new", 0
        return m

    # ---- 候補の作成 ----
    def _replace(self, s, o, basis, score) -> Candidate:
        # 受け取った側に直前のコメントがなければ、既存のコメントは残す
        start = o.start if s.start < s.core else o.core
        return Candidate("replace", start, o.end, o.indent,
                         f"{o.label}({o.core + 1}〜{o.end}行目)を置き換え", basis, round(score, 2), o)

    def _near(self, s, o) -> float:
        a, b = set(s.args) - {"self", "cls"}, set(o.args) - {"self", "cls"}
        args = len(a & b) / len(a | b) if a | b else 1.0
        ctx = ratio(_context(self.nl, s), _context(self.ol, o))
        body = ratio(self.nl[s.core:s.end], self.ol[o.core:o.end])
        return .4 * args + .2 * ctx + .4 * body

    def _why(self, head, s, o) -> str:
        why = [head]
        if s.args == o.args and s.kind != "class":
            why.append("引数も同じ")
        why.append(f"本文の一致 {ratio(self.nl[s.core:s.end], self.ol[o.core:o.end]):.0%}")
        return "、".join(why)

    def _compare(self, m, s, o):
        if s.args != o.args:
            m.warnings.append(f"引数が変わります: ({', '.join(o.args)}) → ({', '.join(s.args)})。"
                              "呼び出し元も確認してください。")
        self._decorators(m, s, o)
        if s.kind == "class":
            lost = [c.name for c in o.children if c.kind == "method"
                    and c.name not in {x.name for x in s.children}]
            if lost:
                m.status, m.choice = "choose", None
                m.warnings.append(f"クラス全体を置き換えるため、{', '.join(lost)} が消えます。")

    @staticmethod
    def _decorators(m, s, o):
        lost = [d for d in o.decorators if d not in s.decorators]
        if lost:
            m.warnings.append("既存のデコレータがなくなります: " + ", ".join("@" + d for d in lost))

    def _top(self) -> int:
        """説明文、またはシバンと文字コード宣言の後ろ。"""
        if self.os and self.os[0].kind == "docstring":
            return self.os[0].end
        i = 0
        while i < min(2, len(self.ol)) and self.ol[i].startswith("#") and (
                self.ol[i].startswith("#!") or "coding" in self.ol[i]):
            i += 1
        return i

    def _import_place(self, future=False) -> Candidate:
        imps = [s for s in self.os if s.kind == "import"]
        if future:
            imps = [s for s in imps if s.imports[0][0] == "__future__"]
        pos = imps[-1].end if imps else self._top()
        return Candidate("insert", pos, pos, "", f"{pos + 1}行目(importの並び)", "既存にないimport", .95)

    def _places(self, s, news, i, olds, cls) -> list[Candidate]:
        out: list[Candidate] = []
        indent = ""
        scope = ""
        if cls is not None:
            scope = cls.qualname
            indent = next((c.indent for c in olds), cls.indent + "    ")

        def add(pos, label, basis, score, ind=indent, sc=scope):
            if not any(c.start == pos and c.indent == ind for c in out):
                out.append(Candidate("insert", pos, pos, ind, label, basis, score, scope=sc))

        blockish = s.kind in ("function", "method", "class")

        def anchor(x):
            hit = [o for o in olds if o.key == x.key and o.kind == x.kind]
            if len(hit) != 1 or (blockish and x.kind in ("import", "docstring", "constant")):
                return None
            return hit[0]

        if s.kind == "docstring":
            pos = cls.header_end if cls is not None else (0 if not olds else self._top())
            add(pos, f"{pos + 1}行目", "説明文の位置", .9)
            return out
        if s.kind != "main":
            for x in reversed(news[:i]):
                a = anchor(x)
                if a:
                    add(a.end, f"{a.label} の後({a.end}行目の次)", "受け取ったコードでの並び順", .8)
                    break
            for x in news[i + 1:]:
                a = anchor(x)
                if a:
                    add(a.start, f"{a.label} の前({a.start + 1}行目)", "受け取ったコードでの並び順", .75)
                    break
        if cls is not None:
            if not blockish:
                attrs = [o for o in olds if o.kind in ("constant", "docstring")]
                pos = attrs[-1].end if attrs else cls.header_end
                add(pos, f"{cls.qualname} の先頭側({pos + 1}行目)", "クラス変数の並び", .7)
            add(cls.end, f"{cls.qualname} の末尾({cls.end}行目の次)", "同じクラスの中", .7)
            return out
        if s.kind == "constant":
            head = [o for o in olds if o.kind in ("import", "constant")]
            block = [o for o in olds if o.kind in ("function", "class", "main")]
            if block:
                head = [o for o in head if o.start < block[0].start]
            pos = head[-1].end if head else self._top()
            add(pos, f"{pos + 1}行目(定数の並び)", "最初の関数やクラスより前", .7)
        if s.kind == "function" and s.args[:1] in (("self",), ("cls",)):
            for c in self.old_all:
                if c.kind == "class" and c.header_end:
                    ind = next((x.indent for x in c.children), c.indent + "    ")
                    add(c.end, f"クラス {c.qualname} の末尾", "引数がself/clsで始まる", .5, ind, c.qualname)
        main = next((o for o in olds if o.kind == "main"), None)
        if main and s.kind != "main":
            add(main.start, f"__main__ の前({main.start + 1}行目)", "該当なし(新規)", .6)
        n = len(self.ol)
        add(n, "ファイルの末尾", "該当なし(新規)", .55)
        return out
