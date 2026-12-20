"""波かっこを使う言語の字句解析。

文字列とコメントを伏せた、元と同じ長さの文字列(マスク)を作る。
以後の解析はマスクの上で行うので、文字列の中の { や // に惑わされない。
コードは実行しない。
"""

from __future__ import annotations

import re
from bisect import bisect_right

STR = '"'          # マスクで文字列を表す文字
_WORD = re.compile(r"[A-Za-z_$\u0080-\uffff][\w$]*")
_NUM = re.compile(r"\d(?:'?[\w.])*")
_JS_OPERAND_WORDS = {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do",
                     "yield", "await", "default", "instanceof"}
_OPEN = {"(": ")", "[": "]", "{": "}"}


class LexError(Exception):
    def __init__(self, pos: int, message: str):
        super().__init__(message)
        self.pos, self.message = pos, message


class _NotJSX(Exception):
    pass


class Scan:
    """解析結果。error があるときも、読めた所までの情報は残る。"""

    def __init__(self, text: str, family: str, jsx: bool = False):
        self.text, self.family, self.jsx = text, family, jsx
        self.n = len(text)
        self.out = list(text)
        self.i = 0
        self.prev = ""                       # 直前の語または記号(JSの正規表現とJSXの判定用)
        self.match: dict[int, int] = {}
        self.comments: list[tuple[int, str]] = []    # (行, 内容)
        self.directives: list[tuple[int, int, str]] = []  # (開始行, 終了行の次, 内容)
        self.protected: set[int] = set()     # 文字列の途中から始まる行。字下げを変えない
        self.inside: set[int] = set()        # 文字列やJSXの途中から始まる行
        self.jsx_spans: list[tuple[int, int]] = []
        self.starts = [0] + [m.end() for m in re.finditer("\n", text)]
        self.error: dict | None = None
        try:
            self._code()
        except LexError as e:
            self.error = {"line": self.line(e.pos) + 1, "message": e.message}
        except RecursionError:
            self.error = {"line": 1, "message": "入れ子が深すぎて解析できません"}
        self.mask = "".join(self.out)

    def line(self, pos: int) -> int:
        return bisect_right(self.starts, pos) - 1

    def _fill(self, a: int, b: int, ch: str):
        for k in range(a, min(b, self.n)):
            if self.text[k] != "\n":
                self.out[k] = ch

    def _string(self, a: int, b: int, protect: bool = True):
        self._fill(a, b, STR)
        rows = range(self.line(a) + 1, self.line(max(a, b - 1)) + 1)
        self.inside.update(rows)
        if protect:
            self.protected.update(rows)
        self.prev = ")"
        self.i = b

    def _comment(self, a: int, b: int):
        row = self.line(a)
        for k, part in enumerate(self.text[a:b].split("\n")):
            self.comments.append((row + k, part))
        self._fill(a, b, " ")
        self.i = b

    def _until(self, mark: str, start: int, what: str) -> int:
        end = self.text.find(mark, start)
        if end < 0:
            raise LexError(self.i, f"{what}が閉じられていません")
        return end + len(mark)

    # ---- 本体 ----
    def _code(self, nested: bool = False):
        t, fam = self.text, self.family
        stack: list[int] = []
        while self.i < self.n:
            i, c = self.i, t[self.i]
            if c in " \t\r\n\f\v\u3000\ufeff":
                self.i += 1
                continue
            two = t[i:i + 2]
            if two == "/*":
                self._block_comment()
                continue
            if two == "//" and fam != "css" or two == "//" and self.jsx:
                end = t.find("\n", i)
                self._comment(i, self.n if end < 0 else end)
                continue
            if c == "#" and self._directive():
                continue
            if self._literal(c):
                continue
            m = _WORD.match(t, i)
            if m:
                self.prev, self.i = m.group(), m.end()
                continue
            if c.isdigit():
                self.prev, self.i = ")", _NUM.match(t, i).end() if fam == "cpp" else i + 1
                continue
            if fam == "js" and self._js_special(c):
                continue
            if c in _OPEN:
                stack.append(i)
            elif c in ")]}":
                if not stack:
                    if nested and c == "}":
                        return
                    raise LexError(i, f"対応する開きかっこのない「{c}」があります")
                if _OPEN[t[stack[-1]]] != c:
                    raise LexError(stack[-1], f"「{t[stack[-1]]}」と「{c}」の対応がとれていません")
                self.match[stack.pop()] = i
            self.prev = c
            self.i += 1
        if nested:
            raise LexError(self.n - 1, "式が閉じられていません")
        if stack:
            raise LexError(stack[-1], f"「{t[stack[-1]]}」が閉じられていません(途中で切れている可能性があります)")

    def _block_comment(self):
        t, i = self.text, self.i
        if self.family != "rust":
            return self._comment(i, self._until("*/", i + 2, "コメント"))
        depth, k = 0, i
        while k < self.n:
            if t.startswith("/*", k):
                depth, k = depth + 1, k + 2
            elif t.startswith("*/", k):
                depth, k = depth - 1, k + 2
                if not depth:
                    return self._comment(i, k)
            else:
                k += 1
        raise LexError(i, "コメントが閉じられていません")

    def _directive(self) -> bool:
        i, t = self.i, self.text
        head = t[self.starts[self.line(i)]:i]
        if self.family == "js":
            if i or t[:2] != "#!":
                return False
        elif self.family not in ("cpp", "cs") or head.strip():
            return False
        end = i
        while True:
            end = t.find("\n", end)
            if end < 0:
                end = self.n
                break
            if self.family != "cpp" or not t[:end].rstrip("\r").endswith("\\"):
                break
            end += 1
        seg = t[i:end]
        k = re.search(r"/[/*]", re.sub(r'"[^"\n]*"', lambda m: "_" * len(m.group()), seg))
        if k:      # 行末のコメントは、続きの処理に任せる
            end = i + k.start()
        row = self.line(i)
        self.directives.append((row, self.line(max(i, end - 1)) + 1, t[i:end].rstrip()))
        self._fill(i, end, " ")
        self.i = end
        return True

    # ---- 文字列 ----
    def _literal(self, c: str) -> bool:
        t, i, fam = self.text, self.i, self.family
        if fam == "cs" and c in "$@":
            m = re.compile(r'(\$+@?|@\$?)("+)').match(t, i)
            if m:
                return self._cs_string(i, m)
        if c == '"' and fam == "cs" and t.startswith('"""', i):
            q = re.compile('"+').match(t, i).group()
            self._string(i, self._until(q, i + len(q), "文字列"))
            return True
        if fam == "cpp" and c in "RLuU":
            m = re.compile(r'(?:L|u8|u|U)?R"([^ ()\\\t\n]{0,16})\(').match(t, i)
            if m:
                self._string(i, self._until(f'){m.group(1)}"', m.end(), "文字列"))
                return True
        if fam == "rust" and c in "rbc":
            m = re.compile(r'(?:br|cr|r)(#*)"').match(t, i)
            if m and not (i and (t[i - 1].isalnum() or t[i - 1] == "_")):
                self._string(i, self._until('"' + m.group(1), m.end(), "文字列"))
                return True
        if fam == "css":
            m = re.compile(r"url\(\s*[^\"'\s)][^)]*\)", re.I).match(t, i)
            if m:
                self._string(i, m.end())
                return True
        if fam == "rust" and c == "'":
            m = re.compile(r"'(?:\\(?:u\{[^}]*\}|x..|.)|[^\\'\n])'").match(t, i)
            if m:
                self._string(i, m.end())
            else:                            # ライフタイム 'a
                self.i = re.compile(r"'\w*").match(t, i).end()
                self.prev = "'"
            return True
        if c == "`" and fam == "js":
            self._template()
            return True
        if c in "\"'":
            k = i + 1
            while k < self.n and t[k] != c:
                if t[k] == "\\":
                    k += 1
                elif t[k] == "\n" and fam != "rust":
                    raise LexError(i, "文字列が閉じられていません")
                k += 1
            if k >= self.n:
                raise LexError(i, "文字列が閉じられていません")
            self._string(i, k + 1)
            return True
        return False

    def _cs_string(self, a: int, m) -> bool:
        t, prefix, quotes = self.text, m.group(1), m.group(2)
        if len(quotes) >= 3:
            self._string(a, self._until(quotes, m.end(), "文字列"))
            return True
        self.i = m.start(2) + 1
        while self.i < self.n:
            c = t[self.i]
            if c == '"':
                if "@" in prefix and t[self.i:self.i + 2] == '""':
                    self.i += 2
                    continue
                self._string(a, self.i + 1)
                return True
            if c == "\\" and "@" not in prefix:
                self.i += 2
            elif "$" in prefix and c == "{" and t[self.i:self.i + 2] != "{{":
                self._nested()
            elif c == "{":
                self.i += 2 if "$" in prefix else 1
            elif c == "\n" and "@" not in prefix:
                break
            else:
                self.i += 1
        raise LexError(a, "文字列が閉じられていません")

    def _nested(self):
        self.i += 1
        self.prev = "{"
        self._code(True)
        self.i += 1

    def _template(self):
        a, t = self.i, self.text
        self.i += 1
        while self.i < self.n:
            if t[self.i] == "\\":
                self.i += 2
            elif t[self.i] == "`":
                return self._string(a, self.i + 1)
            elif t.startswith("${", self.i):
                self.i += 1
                self._nested()
            else:
                self.i += 1
        raise LexError(a, "テンプレート文字列が閉じられていません")

    # ---- JavaScriptの正規表現とJSX ----
    def _js_special(self, c: str) -> bool:
        operand = self.prev in _JS_OPERAND_WORDS or self.prev == "" or (
            len(self.prev) == 1 and self.prev in "([{,;=:?&|!~+-*%<>^")
        if not operand:
            return False
        t, i = self.text, self.i
        if c == "/":
            m = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*").match(t, i)
            if m:
                self._string(i, m.end())
                return True
        if c == "<" and self.jsx and re.compile(r"<\s*(?:[A-Za-z_$]|>)").match(t, i):
            keep = (list(self.comments), set(self.protected), set(self.inside))
            try:
                self._jsx()
            except _NotJSX:
                self.i = i
                self.comments, self.protected, self.inside = keep
                return False
            self.jsx_spans.append((i, self.i))
            self._string(i, self.i, protect=False)
            return True
        return False

    def _jsx(self):
        t, a = self.text, self.i
        self.i += 1
        while self.i < self.n:
            c = t[self.i]
            if t.startswith("/>", self.i):
                self.i += 2
                return
            if c == ">":
                self.i += 1
                break
            if c == "{":
                self._nested()
            elif c in "\"'":
                self.i = self._until(c, self.i + 1, "属性の文字列")
            elif c == "<":
                self._jsx()
            elif t.startswith("/*", self.i):
                self._block_comment()
            elif c.isalnum() or c in "_$-:.=" or c.isspace():
                self.i += 1
            else:
                raise _NotJSX
        while self.i < self.n:
            c = t[self.i]
            if c == "{":
                self._nested()
            elif t.startswith("</", self.i):
                self.i = self._until(">", self.i, "JSXのタグ")
                return
            elif c == "<":
                self._jsx()
            else:
                self.i += 1
        raise LexError(a, "JSXのタグが閉じられていません")
