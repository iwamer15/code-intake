"""対応する言語の一覧と、HTMLの扱い。"""

from __future__ import annotations

import re
from html.parser import HTMLParser

from .braces import CPP, CSHARP, CSS, JS, RUST, SCSS, TS, TSX
from .omission import find_text, is_marker
from .sections import PythonLanguage, Section, leading, try_parse

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_JS_TYPES = {"", "text/javascript", "application/javascript", "module", "text/babel", "text/jsx"}


class _Outline(HTMLParser):
    """タグの位置だけを集める。"""

    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.stack, self.found, self.lost = [], [], []
        self.feed(text)
        self.close()
        self.lost += [(t, p) for t, _, p, _ in self.stack if t not in ("p", "li", "td", "tr", "th", "option", "html", "body", "head", "dt", "dd")]

    def handle_starttag(self, tag, attrs):
        if tag not in _VOID:
            self.stack.append((tag, dict(attrs), self.getpos(), self.get_starttag_text()))

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        for k in range(len(self.stack) - 1, -1, -1):
            if self.stack[k][0] == tag:
                t, attrs, start, head = self.stack[k]
                self.lost += [(x[0], x[2]) for x in self.stack[k + 1:] if x[0] in ("div", "script", "style", "section", "main", "table", "form")]
                del self.stack[k:]
                self.found.append((t, attrs, start, self.getpos(), head))
                return


class HtmlLanguage:
    """idの付いた要素と、script・styleの中身をセクションとして扱う。"""

    name = family = "html"
    label = "HTML"
    suffixes = (".html", ".htm")
    gap = 1
    overloads = False
    zones = {"js": ("script", JS), "css": ("style", CSS)}

    def blocks(self, lines):
        """script / style の中身の行範囲: [(種類, 言語, 開始, 終了)]。"""
        out = []
        for tag, attrs, start, end, head in _Outline("\n".join(lines) + "\n").found:
            if tag not in ("script", "style") or (tag == "script" and ("src" in attrs or (attrs.get("type") or "").lower() not in _JS_TYPES)):
                continue
            a = start[0] - 1 + head.count("\n") + 1
            b = end[0] - 1
            if a < b and not lines[b][:end[1]].strip():      # 1行で書かれたものは分けない
                out.append((tag, JS if tag == "script" else CSS, a, b))
        return sorted(out, key=lambda x: x[2])

    def split(self, lines, incoming=False, zone=""):
        outline = _Outline("\n".join(lines) + "\n")
        secs = []
        for tag, lang, a, b in self.blocks(lines):
            if zone and tag != zone:
                continue
            inner, _, err = lang.split(lines[a:b], incoming)
            if err:
                return [], None, {**err, "line": err["line"] + a}
            for s in _walk(inner):
                s.start, s.core, s.end = s.start + a, s.core + a, s.end + a
                s.header_end = s.header_end and s.header_end + a
                s.body_end = s.body_end and s.body_end + a
                s.zone = tag
            secs += inner
        if not zone:
            for tag, attrs, start, end, _ in outline.found:
                a, b = start[0] - 1, end[0] - 1
                after = lines[b][end[1]:]
                if attrs.get("id") and tag not in ("script", "style", "html", "body") and not lines[a][:start[1]].strip() \
                        and re.fullmatch(r"</[\w-]+\s*>\s*", after):
                    secs.append(Section("element", f"#{attrs['id']}", f"#{attrs['id']}", a, a, b + 1, leading(lines[a]), title=f"要素 <{tag}>"))
        secs.sort(key=lambda s: (s.start, -s.end))
        return secs, outline, None

    def check(self, text):
        lines = text.split("\n")
        o = _Outline(text)
        if o.lost:
            tag, pos = o.lost[0]
            return {"line": pos[0], "message": f"<{tag}> が閉じられていません"}
        for _, lang, a, b in self.blocks(lines):
            e = lang.check("\n".join(lines[a:b]) + "\n")
            if e:
                return {**e, "line": e["line"] + a}
        return None

    def reindent(self, lines, new):
        old = leading(next((x for x in lines if x.strip()), ""))
        if old == new or re.search(r"<(?:pre|textarea)\b", "\n".join(lines), re.I):
            return list(lines)
        return [new + x[len(old):] if x.strip() and x.startswith(old) else x for x in lines]

    def omissions(self, lines):
        found = {o["line"]: o for o in find_text([x if re.search(r"<!--|/\*|//|…|\.\.\.", x) else "" for x in lines])}
        return [found[k] for k in sorted(found)]

    def region(self, lines, secs, zone=""):
        if not zone:
            return 0, len(lines), ""
        area = [(a, b) for t, _, a, b in self.blocks(lines) if t == zone]
        a, b = max(area, key=lambda x: x[1] - x[0])
        return a, b, next((leading(x) for x in lines[a:b] if x.strip()), "")

    def render_imports(self, names, lines):
        return JS.render_imports(names, lines)


def _walk(secs):
    for s in secs:
        yield s
        yield from _walk(s.children)


PYTHON, HTML = PythonLanguage(), HtmlLanguage()
LANGUAGES = [PYTHON, CPP, CSHARP, JS, TSX, TS, RUST, CSS, SCSS, HTML]

# 回答文のコードブロックに書かれる名前
FENCE = {"python": PYTHON, "py": PYTHON, "python3": PYTHON, "py3": PYTHON,
         "cpp": CPP, "c++": CPP, "c": CPP, "cc": CPP, "cxx": CPP, "h": CPP, "hpp": CPP,
         "csharp": CSHARP, "cs": CSHARP, "c#": CSHARP,
         "js": JS, "javascript": JS, "jsx": JS, "mjs": JS, "node": JS, "nodejs": JS, "react": JS,
         "tsx": TSX, "ts": TS, "typescript": TS, "rust": RUST, "rs": RUST,
         "css": CSS, "scss": SCSS, "html": HTML, "htm": HTML, "xhtml": HTML}


def language_for(path: str):
    """対応する解析器。なければ None(ファイル単位の差分で扱う)。"""
    return next((x for x in LANGUAGES if path.lower().endswith(x.suffixes)), None)


def by_name(name: str):
    return FENCE.get((name or "").strip().lower())


def zone_for(target, source) -> str:
    """HTMLファイルに、JavaScriptやCSSだけが届いたときの差し込み先。"""
    if target is HTML and source is not None and source.family in HTML.zones:
        return HTML.zones[source.family][0]
    return ""


_SIGNS = [
    (HTML, r"^\s*<!doctype html|^\s*<(?:html|head|body|div|section|main|form|table|script|style|button|span|p|ul|h[1-6])\b[^>]*>", 5),
    (CPP, r"^\s*#\s*(?:include|pragma|ifndef|define)\b", 5), (CPP, r"\bstd::|\bcout\b|^\s*(?:public|private|protected):\s*$|\w+::~?\w+\s*\(", 3),
    (CPP, r"^\s*template\s*<|\b(?:const\s+)?(?:double|float|int)\s*[*&]\s*\w+", 2),
    (CSHARP, r"^\s*using\s+[A-Z][\w.]*;|^\s*namespace\s+[\w.]+\s*;?$", 5),
    (CSHARP, r"\b(?:public|private|protected|internal)\s+(?:static\s+|async\s+|override\s+|sealed\s+|partial\s+)*[\w<>\[\],]+\s+\w+\s*[({=;]", 3),
    (CSHARP, r"\{\s*get;|\bConsole\.Write|\bstring\.|\bvar\s+\w+\s*=\s*new\b", 2),
    (RUST, r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+\w+|^\s*impl\b|\blet\s+mut\b|^\s*use\s+(?:std|crate|super|\w+)::|^\s*#\[\w+", 4),
    (JS, r"""^\s*import\s.*\bfrom\s*["']|^\s*import\s*["']|\brequire\(|^\s*export\s+(?:default|const|function|class|async)""", 5),
    (JS, r"^\s*(?:const|let)\s+[\w{\[]|=>|\bfunction\s*\w*\s*\(|\bdocument\.|\bconsole\.log|===", 2),
    (CSS, r"^\s*[.#@:\w][^{};()]*\{\s*$", 1), (CSS, r"^\s*[\w-]+\s*:\s*[^;{}()]+;\s*$", 2),
]


def markup(code: str) -> bool:
    """HTMLとして書かれているか。コメントを除いた先頭がタグかどうかで決める。"""
    return bool(re.match(r"(?:\s|\ufeff|<!--.*?-->)*<[!\w]", code, re.S))


def guess(code: str):
    """コードブロックの種類が書かれていないときの推定。決められなければ None。"""
    if code.strip() and try_parse(code)[0] is not None and not re.fullmatch(r"\s*[\w.,\s]*", code):
        return PYTHON
    score: dict = {}
    for lang, rx, weight in _SIGNS:
        n = len(re.findall(rx, code, re.M | (re.I if lang is HTML else 0)))
        if n:
            score[lang] = score.get(lang, 0) + weight * min(n, 4)
    if not markup(code):
        score.pop(HTML, None)      # 文字列の中にタグを書いたJavaScriptなど
    if not score:
        return PYTHON if re.search(r"^\s*(?:def |class |import |from \w+ import)", code, re.M) else None
    if re.search(r"^\s*(?:def \w+\(.*:|from [\w.]+ import )", code, re.M):
        return PYTHON
    best = max(score, key=lambda x: score[x])
    if best is JS and re.search(r"^\s*(?:interface|type)\s+\w+|:\s*(?:string|number|boolean)\b", code, re.M):
        return TSX if re.search(r"</|/>", code) else TS
    return best


__all__ = ["LANGUAGES", "FENCE", "PYTHON", "HTML", "language_for", "by_name", "guess", "markup", "zone_for", "is_marker"]
