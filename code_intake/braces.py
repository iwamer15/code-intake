"""C/C++、C#、JavaScript(JSX・TypeScript)、Rust、CSSをセクションに分ける。

完全な構文解析ではない。かっこの対応が取れないときはエラーを返し、
呼び出し側はファイル全体の差分に切り替える(推測で適用しない)。
"""

from __future__ import annotations

import re

from .lexer import STR, Scan
from .omission import is_marker
from .sections import Section, leading, path_comment

_ID = r"[A-Za-z_$\u0080-\uffff][\w$]*"
_CONTROL = re.compile(r"^\s*(?:if|for|while|do|switch|try|return|else|match|loop|throw|foreach|using\(\)|lock|break|continue)\b")


def squeeze(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _angle(text: str, i: int) -> int:
    """text[i] が < のとき、対応する > の次。なければ i。"""
    depth = 0
    for k in range(i, len(text)):
        if text[k] == "<":
            depth += 1
        elif text[k] == ">" and text[k - 1] not in "-=":
            depth -= 1
            if not depth:
                return k + 1
        elif text[k] in ";{":
            break
    return i


def split_args(text: str) -> list[str]:
    """かっこの外のカンマで分ける。"""
    out, depth, cur = [], 0, ""
    for k, c in enumerate(text):
        if c in "([{<":
            depth += 1
        elif c in ")]}" or (c == ">" and text[k - 1:k] not in ("-", "=")):
            depth -= 1
        if c == "," and depth <= 0:
            out.append(cur)
            cur = ""
        else:
            cur += c
    return [x.strip() for x in out + [cur] if x.strip()]


class Walker:
    """1つの解析結果(Scan)を、宣言の並びに分ける。"""

    def __init__(self, lang, lines: list[str], incoming: bool = False):
        self.lang, self.lines, self.incoming = lang, lines, incoming
        self.text = "\n".join(lines) + "\n"
        self.scan = Scan(self.text, lang.family, lang.jsx)
        self.mask, self.fam = self.scan.mask, lang.family
        self.ml = self.mask.split("\n")
        self.spaces: list[tuple[str, int, int, str]] = []   # 名前空間: (名前, 開始, 終了, 中の字下げ)
        self.file_ns = ""
        self.pre = {n for a, b, _ in self.scan.directives for n in range(a, b)}

    # ---- 文の切り出し ----
    def statements(self, lo: int, hi: int, ctx: str):
        i, mask = lo, self.mask
        while i < hi:
            if mask[i].isspace() or mask[i] in ";," and (mask[i] == ";" or ctx == "class"):
                i += 1
                continue
            j = self._end(i, hi, ctx)
            yield i, j
            i = max(j, i + 1)

    def _next(self, i: int, hi: int) -> int:
        while i < hi and self.mask[i].isspace():
            i += 1
        return i

    def _end(self, a: int, hi: int, ctx: str) -> int:
        mask, fam = self.mask, self.fam
        if fam == "cpp":
            m = re.compile(r"(?:public|private|protected)(?:\s+(?:slots|Q_SLOTS))?\s*:(?!:)|(?:signals|Q_SIGNALS)\s*:(?!:)").match(mask, a, hi)
            if m and ctx == "class":
                return m.end()
            m = re.compile(r"[A-Z][A-Z0-9_]{2,}(\([^()\n]*\))?[ \t]*(?=\n)").match(mask, a, hi)
            if m:
                k = self._next(m.end(), hi)
                if k >= hi or mask[k] not in "{;=:,.(":
                    return m.end()
        if fam in ("rust", "cs"):
            m = re.compile(r"#!\s*\[|\[\s*(?:assembly|module)\s*:").match(mask, a, hi)
            if m:
                return self.scan.match.get(mask.index("[", a), hi - 1) + 1
        i = a
        if fam == "js":
            while i < hi and mask[i] == "@":        # デコレータ
                i = re.compile(r"@[\w.$]*").match(mask, i).end()
                i = self._next(i, hi)
                if i < hi and mask[i] == "(":
                    i = self._next(self.scan.match[i] + 1, hi)
        while i < hi:
            c = mask[i]
            if c in "([" and i in self.scan.match:
                i = self.scan.match[i] + 1
                continue
            if c == ";":
                return i + 1
            if c == "{" and i in self.scan.match:
                i = self.scan.match[i] + 1
                k = self._next(i, hi)
                if self._block_done(a, i, k, hi, ctx):
                    return k + 1 if k < hi and mask[k] == ";" and fam != "css" else i
                continue
            if c == "," and fam == "rust" and ctx == "class":
                return i + 1
            if c == "\n" and fam == "js" and self._asi(a, i, hi, ctx):
                return i
            i += 1
        return hi

    def flat(self, a: int, b: int) -> tuple[str, list[int]]:
        """かっこの中身を除いた文面と、元の位置。"""
        out, pos, i = [], [], a
        while i < b:
            c = self.mask[i]
            out.append(c)
            pos.append(i)
            if c in "([{" and i in self.scan.match:
                i = self.scan.match[i]
                out.append(self.mask[i])
                pos.append(i)
            i += 1
        return "".join(out), pos

    def _block_done(self, a, i, k, hi, ctx) -> bool:
        """「}」の直後で文が終わるか。i は } の次、k は次の文字。"""
        nx = self.mask[k] if k < hi else ""
        fam = self.fam
        if fam == "css":
            return True
        head = self.flat(a, i)[0]
        if fam == "js":
            if self._blockish(head, ctx):
                word = re.compile(r"\w+").match(self.mask, k)
                word = word.group() if word else ""
                if word in ("else", "catch", "finally") or (word == "while" and re.match(r"\s*do\b", head)):
                    return False
                return nx != "{"
            return nx == ";" and k < hi
        if nx == ";":
            return True
        body = re.sub(r"operator\s*[^\s\w(]+|[=!<>]=|=>", "  ", head)
        if fam == "rust":
            if re.match(r"\s*(?:\[?\]?\s*)?(?:#\[\]\s*)*(?:pub(?:\(\))?\s*)?(?:const|static|let|use)\b(?!\s+(?:unsafe\s+)?fn\b)", body):
                return False
            return not re.match(r"else\b", self.mask[k:k + 5])
        if nx and nx in ",{":
            return False
        if nx == "=" and fam == "cs":
            return False
        t = re.search(r"\btemplate\s*<", body)
        if t:
            e = _angle(body, t.end() - 1)
            body = body[:t.start()] + " " * (e - t.start()) + body[e:]
        if re.search(r"(?<![=!<>+\-*/%&|^])=(?!=)", body) or (fam == "cs" and "=>" in head):
            return False
        if re.match(r"(?:else|catch|finally)\b", self.mask[k:k + 8]) or (
                re.match(r"\s*do\b", head) and self.mask.startswith("while", k)):
            return False
        if fam == "cpp" and re.match(r"\s*(?:typedef\b|(?:class|struct|union|enum)\b)", body) and "(" not in body:
            return False
        return True

    @staticmethod
    def _blockish(head: str, ctx: str) -> bool:
        h = re.sub(r"^\s*(?:@[\w.$]*(?:\(\))?\s*)+", "", head)
        if re.match(r"\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
                    r"(?:function|class|interface|enum|namespace|module|if|for|while|switch|try|do|with|else)\b(?!\s*[=.:(]\s*\w*\s*=)", h):
            return True
        if re.match(r"\s*\{", h):
            return True
        if ctx == "class":
            return not re.search(r"(?<![=!<>])=(?![=>])", h)
        return bool(re.match(rf"\s*(?:async\s+)?\*?\s*{_ID}\s*\(\)\s*\{{", h))     # 単独で書かれたメソッド

    def _asi(self, a, i, hi, ctx) -> bool:
        """JavaScriptで、改行が文の終わりになるか。"""
        mask = self.mask
        if self.scan.line(i) + 1 in self.scan.inside and self.scan.line(i) + 1 < len(self.ml) \
                and mask[i - 1] == STR and mask[i + 1:i + 2] in (STR, "\n"):
            return False
        before = mask[a:i].rstrip()
        if not before:
            return False
        k = self._next(i, hi)
        if k >= hi:
            return True
        nx = mask[k]
        if before[-1] in "=,(+-*/%&|?:<!~^.[{" and not before.endswith(("++", "--")) or before.endswith("=>"):
            return False
        last = re.search(r"[\w$]+$", before)
        if last and last.group() in ("extends", "implements", "const", "let", "var", "return", "of", "in", "typeof",
                                     "new", "default", "export", "as", "from", "import", "function", "class", "else"):
            return False
        word = re.compile(r"[\w$]+").match(mask, k)
        if word and word.group() in ("instanceof", "in", "extends", "implements", "as", "from", "satisfies", "else"):
            return False
        head = self.flat(a, i)[0]
        if nx == "{":
            return not self._blockish(head + "{", ctx)
        if re.match(r"\s*(?:if|for|while)\s*(?:await\s*)?\(\)\s*$", head):
            return False
        if ctx == "class":
            return nx not in ".?:&|=,+-/"
        return nx not in ".?:&|=,([*/+-<>%^"

    # ---- 宣言の並び ----
    def walk(self, lo, hi, ctx="top", parent="", ns="", cond=""):
        rows = []
        top, bottom = self.scan.line(lo), self.scan.line(max(lo, hi - 1)) + 1
        for a, b in self.statements(lo, hi, ctx):
            while b > a and self.mask[b - 1].isspace():
                b -= 1
            if b > a:
                rows.append([self.scan.line(a), self.scan.line(b - 1) + 1, [(a, b)], None])
        groups = []
        for r in rows:                       # 行を共有する文はまとめる
            if groups and r[0] < groups[-1][1]:
                groups[-1][1] = max(groups[-1][1], r[1])
                groups[-1][2] += r[2]
            else:
                groups.append(r)
        if ctx != "body":
            for x, y, text in self.scan.directives:
                if top <= x and y <= bottom and not any(g[0] <= x < g[1] for g in groups):
                    groups.append([x, y, [], text])
        groups.sort(key=lambda g: g[0])
        out: list[Section] = []
        prev_end, access, conds = top, "", []
        if ctx == "class" and self.fam == "cpp":
            access = "public" if cond == "struct" else "private"
            cond = ""
        guard = ""
        for x, y, parts, directive in groups:
            start = x
            while start > prev_end:
                n = start - 1
                if self.ml[n].strip() or not self.lines[n].strip() or n in self.pre or n in self.scan.inside:
                    break
                if self.incoming and (is_marker(self.lines[n].strip()) or (n == 0 and path_comment(self.lines[n]))):
                    break
                start -= 1
            # 行末のコメントだけの行は、前の宣言の続きとはみなさない
            base = dict(start=start, core=x, end=y, indent=leading(self.lines[x]), parent=parent)
            made = None
            if directive is not None:
                made = self._directive(directive, base, parent, conds, guard)
                m = re.match(r"#\s*ifndef\s+(\w+)", directive)
                guard = m.group(1) if m else guard
            elif len(parts) > 1:
                made = Section("other", "", self._pre(parent) + f"(文 {x + 1}行目)", **base)
            else:
                a, b = parts[0]
                if ctx == "class" and self.fam == "cpp":
                    m = re.match(r"(public|private|protected|signals|Q_SIGNALS)\b[^:]*:$", self.mask[a:b])
                    if m:
                        access = m.group(1)
                        prev_end = y
                        continue
                made = self._declare(a, b, ctx, parent, ns, base)
            if isinstance(made, list):       # 名前空間は中身だけを取り出す
                for s in made:
                    s.cond = s.cond or " ".join(c for c in conds if c)
                out += made
                prev_end = y
                continue
            made.ns, made.access = ns or self.file_ns, access
            made.cond = " ".join(c for c in conds if c)
            out.append(made)
            prev_end = y
        return out

    def _pre(self, parent):
        return parent + "." if parent else ""

    def _directive(self, text, base, parent, conds, guard):
        word = re.match(r"#\s*(\w*)\s*(\S*)", text)
        w, arg = (word.group(1), word.group(2)) if word else ("", "")
        pre = self._pre(parent)
        if w in ("if", "ifdef", "ifndef"):
            # ファイル全体を囲む二重取り込み防止は、条件とみなさない
            is_guard = w == "ifndef" and bool(re.search(rf"^\s*#\s*define\s+{re.escape(arg)}\b", self.text, re.M))
            conds.append("" if is_guard else squeeze(text)[:60])
        elif w == "endif" and conds:
            conds.pop()
        if w in ("include", "import"):
            name = squeeze(re.sub(r"^#\s*", "#", text))
            return Section("import", name, pre + name, imports=((None, re.sub(r"\s+", "", name), None),), **base)
        if w == "define" and arg and arg.split("(")[0] != guard:
            name = arg.split("(")[0]
            return Section("constant", name, pre + name, title="マクロ", **base)
        name = squeeze(text)
        return Section("directive", name, pre + name, **base)

    # ---- 宣言の種類と名前 ----
    def _declare(self, a, b, ctx, parent, ns, base):
        flat, pos = self.flat(a, b)
        orig = self.text[a:b]
        info = getattr(self, "_" + self.fam)(flat, pos, a, b, ctx, parent)
        pre = self._pre(parent)
        if info.get("ns") is not None:
            name = info["ns"]
            o = pos[flat.index("{")]
            c = self.scan.match[o]
            full = ".".join(x for x in (ns or self.file_ns, name) if x)
            kids = self.walk(o + 1, c, "top", parent, full)
            if self._open_line(o) and self._close_line(c):
                ind = next((k.indent for k in kids), leading(self.lines[self.scan.line(o)]))
                self.spaces.append((full, self.scan.line(o) + 1, self.scan.line(c), ind))
            return kids
        if "file_ns" in info:
            self.file_ns = info["file_ns"]
            return Section("directive", squeeze(orig), pre + squeeze(orig), title="名前空間", **base)
        kind = info.get("kind", "other")
        name = info.get("name", "")
        if kind == "other" and not name:
            return Section("other", "", pre + f"(文 {base['core'] + 1}行目)", **base)
        s = Section(kind, name.rsplit(".", 1)[-1] if kind in ("function", "method", "declaration") else name,
                    pre + name, args=tuple(info.get("args", ())), variant=info.get("variant", ""),
                    title=info.get("title", ""), imports=tuple(info.get("imports", ())),
                    member=info.get("member", False), decorators=tuple(info.get("decorators", ())),
                    props=tuple(info.get("props", ())), **base)
        o = info.get("open")
        if o is None:
            return s
        c = self.scan.match[o]
        s.body = (o, c)
        if kind == "class" and info.get("split", True):
            if self._open_line(o) and self._close_line(c):
                s.children = self.walk(o + 1, c, "class" if self.fam != "css" else "top", s.qualname, ns,
                                       info.get("access", ""))
                s.header_end, s.body_end = self.scan.line(o) + 1, self.scan.line(c)
        elif self.fam == "js" and kind in ("function", "method"):
            # Reactの部品など、関数の中の関数も候補として探せるようにする
            s.children = [k for k in self.walk(o + 1, c, "body", s.qualname, ns)
                          if k.kind in ("function", "class")]
        return s

    def _open_line(self, o):
        row = self.scan.line(o)
        return not self.mask[o + 1:self.scan.starts[row + 1]].strip()

    def _close_line(self, c):
        return not self.mask[self.scan.starts[self.scan.line(c)]:c].strip()

    def _params(self, flat, pos, k) -> str:
        """flat[k] の開きかっこの中身(コメントは除く)。"""
        o = pos[k]
        c = self.scan.match[o]
        return "".join(self.text[i] if self.mask[i] != " " or self.text[i].isspace() else " " for i in range(o + 1, c))

    @staticmethod
    def _types(text: str) -> list[str]:
        out = []
        for x in split_args(text):
            x = squeeze(re.sub(r"=.*$", "", x, flags=re.S))
            x = re.sub(r"^(?:\[[^\]]*\]\s*)+", "", x)
            m = re.match(r"(.*[\s*&>\]])(\w+)((?:\[\d*\])*)$", x)
            if m and m.group(2) not in ("int", "long", "short", "char", "double", "float", "bool", "const", "unsigned", "void"):
                x = m.group(1).strip() + m.group(3)
            x = re.sub(r"\s*([*&<>,:])\s*", r"\1", x)
            if x and x != "void":
                out.append(x)
        return out

    @staticmethod
    def _eq(flat: str) -> int:
        m = re.search(r"(?<![=!<>+\-*/%&|^])=(?![=>])", re.sub(r"operator\s*[^\s\w(]+", lambda m: "_" * len(m.group()), flat))
        return m.start() if m else len(flat)

    def _cpp(self, flat, pos, a, b, ctx, parent):
        f = re.sub(r"\[\[\]\]|\[\](?=\s*(?:\w|\[))", lambda m: " " * len(m.group()), flat) if flat.startswith("[") else flat
        m = re.match(r"\s*(?:extern\s+\"+\s*)(?=\{)", f)
        if m:
            return {"ns": ""}
        m = re.match(r"\s*(?:inline\s+)?namespace\b([^{;=]*)\{", f)
        if m:
            return {"ns": squeeze(m.group(1)).replace("::", ".")}
        if _CONTROL.match(f):
            return {}
        while True:
            m = re.match(r"\s*template\s*<", f)
            if not m:
                break
            e = _angle(f, m.end() - 1)
            if e == m.end() - 1:
                break
            f = " " * e + f[e:]
        f = re.sub(r"\b(?:__declspec|__attribute__|alignas|explicit|noexcept|requires)\s*\(\)", lambda m: " " * len(m.group()), f)
        text = squeeze(self.text[a:b])
        if re.match(r"\s*using\b", f) and "=" not in f:
            return {"kind": "import", "name": text, "imports": [(None, text.replace(" ", ""), None)]}
        m = re.match(rf"\s*using\s+({_ID})", f)
        if m:
            return {"kind": "constant", "name": m.group(1), "title": "型の別名"}
        if re.match(r"\s*typedef\b", f):
            m = re.search(rf"({_ID})\s*(?:\(\)|\[\])*\s*;$", f)
            return {"kind": "constant", "name": m.group(1), "title": "型の別名"} if m else {}
        eq = self._eq(f)
        m = re.match(r"\s*(?:(?:static|const|constexpr|inline|friend|extern)\s+)*(class|struct|union|enum(?:\s+(?:class|struct))?)\b", f)
        if m and "(" not in f[:f.find("{") if "{" in f else len(f)] and f.find("{") < eq:
            brace = f.find("{")
            head = f[m.end():brace if brace >= 0 else f.rfind(";")]
            head = re.split(r"(?<!:):(?!:)", head, maxsplit=1)[0]
            names = re.findall(rf"((?:{_ID}\s*::\s*)*{_ID}(?:\s*<.*>)?)", re.sub(r"\bfinal\b", "", head))
            word = m.group(1).split()[0]
            title = {"class": "クラス", "struct": "構造体", "union": "共用体", "enum": "列挙型"}[word]
            if brace >= 0 and names:
                return {"kind": "class", "name": squeeze(names[-1]).replace("::", "."), "title": title, "open": pos[brace],
                        "split": word != "enum", "access": "struct" if word != "class" else "class"}
            if brace < 0 and len(names) == 1:
                return {"kind": "declaration", "name": squeeze(names[0]), "variant": "宣言", "title": title}
        m = re.search(rf"((?:{_ID}(?:\s*<[^()]*?>)?\s*::\s*)*(?:~\s*{_ID}|operator\s*(?:\(\)|\[\]|[^\s\w(]+|\w[\w\s*&:]*?)|{_ID}))\s*\(\)", f)
        if m and m.start() < eq:
            raw = m.group(1)
            if re.fullmatch(r"[A-Z][A-Z0-9_]*", raw) and not f[:m.start()].strip():      # TEST(名前, 名前) など
                o = pos[m.end() - 2]
                name = squeeze(self.text[a:self.scan.match[o] + 1])
                body = f.find("{", m.end())
                return {"kind": "function" if body >= 0 else "constant", "name": name.replace(".", "・"),
                        **({"open": pos[body]} if body >= 0 else {})}
            name = squeeze(re.sub(r"<[^()]*?>(?=\s*::)", "", raw)) if "operator" not in raw else squeeze(raw)
            name = re.sub(r"\s*::\s*", ".", name)
            args = self._types(self._params(f, pos, m.end() - 2))
            tail = f[m.end():]
            if re.match(r"\s*(?:\w+\s+)*const\b", tail):
                args.append("const")
            brace = f.find("{", m.end())
            if brace >= 0:
                last = f.rfind("{")
                return {"kind": "method" if ctx == "class" else "function", "name": name, "args": args, "open": pos[last]}
            return {"kind": "declaration", "name": name, "args": args, "variant": "宣言", "title": "宣言"}
        stop = min(x for x in (eq, f.find("{") % (len(f) + 1), f.rfind(";") % (len(f) + 1), len(f)))
        m = re.search(rf"((?:{_ID}\s*::\s*)*{_ID})\s*(?:\[\]\s*)*(?::\s*\w+\s*)?$", f[:stop])
        if m and re.search(r"[\w*&>\]]\s+[*&]*$|[*&>]\s*$", f[:m.start()]):
            return {"kind": "constant", "name": re.sub(r"\s*::\s*", ".", m.group(1)), "title": "変数"}
        return {}

    def _attrs(self, flat, pos, mark):
        """先頭の属性 [X] / #[x] を読み飛ばす。"""
        out, f, k = [], flat, 0
        rx = re.compile(r"\s*" + re.escape(mark) + r"\[\]")
        while True:
            m = rx.match(f, k)
            if not m:
                break
            o = pos[m.end() - 2]
            out.append(squeeze(self.text[o - len(mark):self.scan.match[o] + 1]))
            k = m.end()
        return out, " " * k + f[k:]

    def _cs(self, flat, pos, a, b, ctx, parent):
        decos, f = self._attrs(flat, pos, "")
        base = {"decorators": decos}
        text = squeeze(self.text[a:b])
        m = re.match(r"\s*namespace\s+([\w.]+)\s*([{;])", f)
        if m:
            return {"ns": m.group(1)} if m.group(2) == "{" else {"file_ns": m.group(1)}
        if re.match(r"\s*(?:global\s+)?using\s+(?:static\s+)?[\w.]+(?:\s*=\s*[\w.<>, ]+)?\s*;$", f) and ctx == "top":
            return {"kind": "import", "name": text, "imports": [(None, text, None)]}
        if _CONTROL.match(f):
            return {}
        mods = re.match(r"\s*((?:(?:public|private|protected|internal|static|sealed|abstract|partial|readonly|ref|unsafe|"
                        r"virtual|override|async|extern|new|const|volatile|required|file|event)\s+)*)", f)
        rest = f[mods.end():]
        member = ctx == "top" and bool(re.search(r"public|private|protected|internal|override|virtual", mods.group(1)))
        m = re.match(rf"(class|struct|interface|enum|record(?:\s+(?:class|struct))?)\s+({_ID})(\s*<[^>{{]*>)?", rest)
        if m:
            brace = f.find("{", mods.end() + m.end())
            title = {"class": "クラス", "struct": "構造体", "interface": "インターフェース", "enum": "列挙型",
                     "record": "レコード"}[m.group(1).split()[0]]
            return {"kind": "class", "name": m.group(2) + squeeze(m.group(3) or ""), "title": title, **base,
                    **({"open": pos[brace], "split": m.group(1) != "enum"} if brace >= 0 else {})}
        eq = self._eq(f)
        arrow = f.find("=>") % (len(f) + 1)
        m = re.search(rf"(operator\s*(?:[^\s\w(]+|\w+)|~?{_ID}(?:\.{_ID})*)\s*(?:<[^()]*?>)?\s*\(\)", f)
        if m and m.start() < min(eq, arrow) and (parent or f[mods.end():m.start()].strip() or mods.group(1)):
            brace = f.find("{", m.end())
            args = self._types(self._params(f, pos, f.index("(", m.start(1) + len(m.group(1)))))
            return {"kind": "method" if ctx == "class" else "function", "name": squeeze(m.group(1)), "args": args,
                    "member": member, **base, **({"open": pos[brace]} if brace >= 0 else {})}
        brace = f.find("{") % (len(f) + 1)
        if re.search(r"\bthis\s*\[\]", f[:min(brace, arrow)]):
            return {"kind": "property", "name": "this[]", "member": member, **base}
        m = re.search(rf"({_ID})\s*$", f[mods.end():min(brace, arrow, eq)])
        if m and f[mods.end():mods.end() + m.start()].strip() and (brace < eq or arrow < eq):
            return {"kind": "property", "name": m.group(1), "member": member, **base,
                    **({"open": pos[brace]} if brace < len(f) else {})}
        m = re.search(rf"({_ID})\s*;?$", f[mods.end():eq].rstrip("; ") if eq < len(f) else f[mods.end():].rstrip("; "))
        if m and f[mods.end():mods.end() + m.start()].strip():
            return {"kind": "constant", "name": m.group(1), "title": "フィールド" if ctx == "class" else "変数",
                    "member": member, **base}
        return {}

    def _rust(self, flat, pos, a, b, ctx, parent):
        decos, f = self._attrs(flat, pos, "#")
        base = {"decorators": decos}
        f0 = f
        f = re.sub(r"^(\s*)pub(\s*\(\))?", lambda m: " " * len(m.group()), f)
        text = squeeze(self.text[a:b])
        if re.match(r"\s*#!", f):
            return {"kind": "directive", "name": text}
        if re.match(r"\s*use\b", f):
            body = squeeze(self.text[pos[f.index("use")] + 3:b]).rstrip("; ")
            if f0 != f:
                return {"kind": "import", "name": text, "imports": [(None, text, None)]}
            return {"kind": "import", "name": "use " + body, "imports": _use_tree(body)}
        if _CONTROL.match(f):
            return {}
        brace = f.find("{")
        m = re.match(rf"\s*mod\s+({_ID})\s*([{{;])", f)
        if m:
            return {"ns": m.group(1)} if m.group(2) == "{" else {"kind": "constant", "name": "mod " + m.group(1), "title": "モジュール宣言"}
        m = re.match(rf"\s*(?:default\s+|const\s+|async\s+|unsafe\s+|extern\s+(?:\"+\s*)?)*fn\s+({_ID})", f)
        if m:
            args = split_args(self._params(f, pos, f.index("(", m.end()))) if "(" in f[m.end():] else []
            return {"kind": "method" if ctx == "class" else "function", "name": m.group(1), **base,
                    "args": [squeeze(x.split(":")[0]).replace("mut ", "") for x in args],
                    "member": ctx == "top" and bool(args) and bool(re.match(r"&?\s*(?:'\w+\s+)?(?:mut\s+)?self\b", args[0])),
                    **({"open": pos[f.rfind("{")]} if brace >= 0 else {})}
        m = re.match(r"\s*(?:unsafe\s+)?(impl\b|(?:trait|struct|enum|union)\b)", f)
        if m:
            word = m.group(1)
            if word == "impl":
                k = m.end()
                if f[k:].lstrip().startswith("<"):
                    k = _angle(f, f.index("<", k))
                name = "impl " + squeeze(re.split(r"\bwhere\b", f[k:brace if brace >= 0 else len(f)])[0])
            else:
                n = re.match(rf"\s*({_ID})", f[m.end():])
                if not n:
                    return {}
                name = n.group(1)
            title = {"impl": "処理のまとまり", "trait": "トレイト", "struct": "構造体", "enum": "列挙型", "union": "共用体"}[word]
            return {"kind": "class", "name": name, "title": title, **base,
                    **({"open": pos[brace], "split": word != "enum"} if brace >= 0 else {})}
        m = re.match(rf"\s*macro_rules!\s*({_ID})", f)
        if m:
            return {"kind": "constant", "name": m.group(1) + "!", "title": "マクロ"}
        m = re.match(rf"\s*(?:const|static|type)\s+(?:mut\s+)?({_ID})", f) or (
            re.match(rf"\s*({_ID})\s*:", f) if ctx == "class" else None)
        if m:
            return {"kind": "constant", "name": m.group(1), **base}
        return {}

    def _js(self, flat, pos, a, b, ctx, parent):
        f = re.sub(r"^\s*(?:@[\w.$]*(?:\(\))?\s*)+", lambda m: " " * len(m.group()), flat)
        decos = re.findall(r"@[\w.$]+", flat[:len(f) - len(f.lstrip())])
        base = {"decorators": decos}
        text = squeeze(self.text[a:b])
        if ctx == "class":
            return {**base, **self._js_member(f, pos, a, b)}
        if re.match(r"\s*import\b(?!\s*[.(])", f):
            names = _js_import(text)
            return {"kind": "import", "name": text.rstrip(";"), "imports": names}
        if re.match(r"\s*export\s*(?:type\s*)?[{*]", f):
            return {"kind": "constant", "name": text.rstrip(";"), "title": "公開の指定"}
        m = re.match(r"\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?", f)
        k = m.end()
        rest = f[k:]
        is_default = "default" in m.group()
        m = re.match(rf"(?:async\s+)?function\s*\*?\s*({_ID})?", rest)
        if m:
            o = f.find("(", k)
            brace = f.find("{", o)
            return {"kind": "function", "name": m.group(1) or ("default" if is_default else "(無名の関数)"),
                    "args": self._js_params(f, pos, o), **base, **({"open": pos[f.rfind("{")]} if brace >= 0 else {})}
        m = re.match(rf"class\b\s*({_ID})?", rest)
        if m:
            brace = f.find("{", k)
            name = m.group(1) if m.group(1) not in (None, "extends") else "default"
            return {"kind": "class", "name": name, **base, **({"open": pos[brace]} if brace >= 0 else {})}
        m = re.match(rf"(interface|enum|const\s+enum|namespace|type)\s+({_ID})", rest)
        if m:
            brace = f.find("{", k)
            title = {"interface": "型", "type": "型", "enum": "列挙型", "namespace": "名前空間"}[m.group(1).split()[-1]]
            return {"kind": "class" if m.group(1) != "type" else "constant", "name": m.group(2), "title": title,
                    "split": False, **({"open": pos[brace]} if brace >= 0 else {})}
        m = re.match(rf"(?:const|let|var)\s+({_ID})", rest)
        eq = self._eq(f)
        if m:
            return {**base, **self._js_value(m.group(1), f, pos, eq)}
        if re.match(r"(?:const|let|var)\b", rest):
            target = squeeze(self.text[a:pos[eq] if eq < len(f) else b])
            return {"kind": "constant", "name": re.sub(r"^(?:export )?(?:const|let|var) ", "", target)}
        if _CONTROL.match(rest) or re.match(r"\s*\{", rest):
            return {}
        if is_default:
            return {"kind": "constant", "name": "export default", "title": "公開の指定"}
        m = re.match(rf"((?:{_ID}\.)*{_ID})\s*=(?!=)", rest)
        if m:
            return self._js_value(m.group(1), f, pos, eq)
        m = re.match(rf"((?:{_ID}\.)*{_ID})\s*\(\)", rest)
        if m:
            o = pos[f.index("(", k)]
            if f[k:].rstrip("; \n").endswith("{}") and "." not in m.group(1):      # 単独で書かれたメソッド
                return {"kind": "function", "name": m.group(1), "member": True, "open": pos[f.rfind("{")]}
            arg = re.compile(r"\s*([\"'`][^\"'`\n]*[\"'`])").match(self.text, o + 1)
            if arg:
                return {"kind": "call", "name": f"{m.group(1)}({arg.group(1)})"}
        if re.match(rf'\s*{STR}+\s*;?$', rest):
            return {"kind": "directive", "name": text}
        return {}

    def _js_value(self, name, f, pos, eq):
        value = f[eq + 1:]
        m = re.match(rf"\s*(?:async\s+)?(?:function\b|(?:<[^>]*>\s*)?\(\)\s*(?::[^=]*)?=>|{_ID}\s*=>)", value)
        if m:
            o = f.find("(", eq)
            brace = f.rfind("{")
            args = self._js_params(f, pos, o) if 0 <= o < eq + 1 + m.end() else re.findall(rf"({_ID})\s*=>", m.group())
            real = brace > eq and re.match(r"\s*(?:\{|\(\))?.*", f[eq + 1 + m.end():], re.S)
            return {"kind": "function", "name": name, "args": args, **({"open": pos[brace]} if real else {})}
        if re.match(r"\s*(?:[\w$]+\.)*(?:memo|forwardRef|useCallback|lazy|observer|connect)\s*(?:<[^()]*>)?\s*\(\)", value):
            return {"kind": "function", "name": name}
        return {"kind": "constant", "name": name}

    def _js_params(self, f, pos, o):
        if o < 0:
            return []
        out = []
        for x in split_args(self._params(f, pos, o)):
            x = squeeze(x)
            out.append(squeeze(re.split(r"=", x)[0]) if x[:1] in "{[" else re.split(r"[=:?]", x)[0].strip())
        return out

    def _js_member(self, f, pos, a, b):
        m = re.match(r"\s*((?:(?:public|private|protected|readonly|static|abstract|override|declare|async|get|set)\s+(?=[\w$#*\[]))*)"
                     rf"\*?\s*(#?{_ID}|\[\])", f)
        if not m:
            return {}
        name = m.group(2)
        mods = m.group(1).split()
        variant = "get" if "get" in mods else "set" if "set" in mods else ""
        eq = self._eq(f)
        after = f[m.end():]
        if re.match(r"\s*(?:<[^()]*>)?\s*\(\)", after):
            o = f.index("(", m.end())
            brace = f.rfind("{")
            return {"kind": "method", "name": name, "variant": variant, "args": self._js_params(f, pos, o),
                    **({"open": pos[brace]} if brace > o else {})}
        info = self._js_value(name, f, pos, eq) if eq < len(f) else {"kind": "constant", "name": name}
        if info["kind"] == "function":
            info["kind"] = "method"
        else:
            info["title"] = "フィールド"
        return info

    def _css(self, flat, pos, a, b, ctx, parent):
        brace = flat.find("{")
        text = squeeze(self.text[a:b])
        if brace < 0:
            if re.match(r"@(?:import|charset|use|forward)\b", text):
                return {"kind": "import", "name": text.rstrip(";"), "imports": [(None, text.rstrip("; "), None)]}
            m = re.match(r"([$\-\w]+)\s*:", text)
            return {"kind": "constant", "name": m.group(1)} if m else {}
        o = pos[brace]
        name = squeeze("".join(self.text[i] if self.mask[i] != " " else " " for i in range(a, o)))
        name = re.sub(r"\s*([,>])\s*", lambda m: {",": ", ", ">": " > "}[m.group(1)], name)
        if re.match(r"@(?:media|supports|layer|container)\b", name):
            return {"kind": "class", "name": name, "title": "条件つきの見た目", "open": o}
        inner, _ = self.flat(o + 1, self.scan.match[o])
        props = [p for p in re.findall(r"(?:^|[;{}])\s*([\w\-$]+)\s*:", inner)]
        return {"kind": "rule", "name": name, "open": o, "props": props, "title": "動き" if name.startswith("@keyframes") else ""}


def _use_tree(body: str, prefix: str = "") -> list[tuple]:
    """use a::{b, c as d}; を1つずつに開く。"""
    m = re.match(r"^(.*?)\{(.*)\}$", body, re.S)
    if m:
        out = []
        for x in split_args(m.group(2)):
            out += _use_tree(x, prefix + m.group(1).strip())
        return out
    m = re.match(r"^(.*?)\s+as\s+(\w+)$", body.strip())
    path, alias = (m.group(1), m.group(2)) if m else (body.strip(), None)
    full = re.sub(r"\s+", "", prefix + path)
    return [("use", re.sub(r"::self$", "", full), alias)]


def _js_import(text: str) -> list[tuple]:
    m = re.match(r"""import\s+(type\s+)?(?:(.*?)\s*\bfrom\s*)?["']([^"']+)["']""", text)
    if not m:
        return [(None, text, None)]
    kind, what, mod = m.groups()
    if not what:
        return [(mod, "", None)]
    out = []
    braces = re.search(r"\{(.*)\}", what)
    for x in (split_args(braces.group(1)) if braces else []):
        n = re.match(r"(type\s+)?(\S+)(?:\s+as\s+(\S+))?", x)
        out.append((mod, ("type " if kind or n.group(1) else "") + n.group(2), n.group(3)))
    for x in split_args(re.sub(r"\{.*\}", "", what)):
        n = re.match(r"\*\s+as\s+(\S+)", x)
        out.append((mod, "*", n.group(1)) if n else (mod, "default", x))
    return out


class BraceLanguage:
    """波かっこの言語の共通部分。"""

    def __init__(self, name, family, label, suffixes, jsx=False, overloads=False):
        self.name, self.family, self.label, self.suffixes = name, family, label, suffixes
        self.jsx, self.overloads, self.gap = jsx, overloads, 1

    def walker(self, lines, incoming=False) -> Walker:
        return Walker(self, lines, incoming)

    def split(self, lines, incoming=False):
        w = self.walker(lines, incoming)
        if w.scan.error:
            return [], None, w.scan.error
        return w.walk(0, len(w.text)), w, None

    def check(self, text):
        return Scan(text, self.family, self.jsx).error

    def reindent(self, lines, new):
        old = leading(next((x for x in lines if x.strip()), ""))
        if old == new:
            return list(lines)
        keep = Scan("\n".join(lines) + "\n", self.family, self.jsx).protected
        out = []
        for i, x in enumerate(lines):
            if i in keep or not x.strip():
                out.append(x)
            elif x.startswith(old):
                out.append(new + x[len(old):])
            else:                      # 1行目だけ字下げが失われた貼り付けなど
                out.append(new + x.lstrip() if len(leading(x)) < len(old) else x)
        return out

    def omissions(self, lines):
        s = Scan("\n".join(lines) + "\n", self.family, self.jsx)
        found = {n: t.strip() for n, t in s.comments if is_marker(re.sub(r"\*/\s*$", "", t))}
        for n, x in enumerate(s.mask.split("\n")):
            if re.fullmatch(r"\s*(?:\.{3,}|…+)\s*;?", x):
                found.setdefault(n, x.strip())
        return [{"line": k + 1, "text": v} for k, v in sorted(found.items())]

    def region(self, lines, secs, zone=""):
        """(先頭に足す位置, 末尾に足す位置, 字下げ)。"""
        mask = Scan("\n".join(lines) + "\n", self.family, self.jsx)
        rows = mask.mask.split("\n")
        top = 0
        for s in secs:
            if s.kind != "directive" and not (s.kind == "constant" and s.title == "マクロ"):
                break
            if s.kind == "directive" and re.match(r"#\s*(?:if|ifdef|region|undef)\b", s.name):
                break
            top = s.end
        if not top:                   # 先頭の説明コメントの後ろ
            while top < len(lines) and lines[top].strip() and not rows[top].strip():
                top += 1
            if top >= len(lines) or lines[top].strip():
                top = 0
        end = len(lines)
        if secs and re.match(r"#\s*endif\b", secs[-1].name) and any(re.match(r"#\s*ifndef\b", s.name) for s in secs[:3]):
            end = secs[-1].start     # 二重取り込み防止の内側
        return min(top, end), end, ""

    def render_imports(self, names, lines):
        text = "\n".join(lines)
        if self.family == "rust":
            return [f"use {n}{f' as {a}' if a else ''};" for _, n, a in names]
        if self.family == "js" and names[0][0] is not None:
            q = "'" if "'" in text else '"'
            end = ";" if text.rstrip().endswith(";") else ""
            mod = names[0][0]
            parts = [a for _, n, a in names if n == "default"] + [f"* as {a}" for _, n, a in names if n == "*"]
            named = [n + (f" as {a}" if a else "") for _, n, a in names if n not in ("default", "*", "")]
            if named:
                parts.append("{ " + ", ".join(named) + " }")
            return [f"import {', '.join(parts)} from {q}{mod}{q}{end}"]
        return list(lines)


CPP = BraceLanguage("cpp", "cpp", "C/C++", (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh", ".hxx", ".inl", ".ipp"), overloads=True)
CSHARP = BraceLanguage("csharp", "cs", "C#", (".cs",), overloads=True)
JS = BraceLanguage("javascript", "js", "JavaScript / React", (".js", ".jsx", ".mjs", ".cjs"), jsx=True)
TSX = BraceLanguage("tsx", "js", "TypeScript / React", (".tsx",), jsx=True)
TS = BraceLanguage("typescript", "js", "TypeScript", (".ts", ".mts", ".cts"))
RUST = BraceLanguage("rust", "rust", "Rust", (".rs",))
CSS = BraceLanguage("css", "css", "CSS", (".css",))
SCSS = BraceLanguage("scss", "css", "SCSS", (".scss",), jsx=True)
