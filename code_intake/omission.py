"""AIが書いた「省略」を見つける。"""

from __future__ import annotations

import ast
import io
import re
import tokenize

_PATTERNS = [re.compile(p, re.I) for p in (
    r"^\W*(?:\.{3,}|…+)",
    r"省略(?!時|した場合|する場合|された場合|すると|可|でき|値|形|名|不可|せず|しない)",
    r"(?:既存|元|従来|現状|これまで|以前)(?:の(?:コード|処理|実装|ロジック|内容|メソッド|関数|まま)|と同じ|と同様|のまま)",
    r"(?:以下|以降|残り|その他|ほか|他)(?:の\S{0,12}?)?(?:は|も)?(?:同じ|同様|略|そのまま|変更なし|変更無し)",
    r"(?:変更(?:なし|無し|ありません)|[(（]略[)）]|中略|載せていません|後略|前略|以下略)",
    r"(?:上記|前回|前述|先ほど)と(?:同じ|同様)",
    r"\b(?:rest|remainder) of (?:the |your |my )?\w+",
    r"\b(?:existing|previous|original|other|remaining) (?:\w+ )?(?:code|logic|implementation|methods?|functions?|content|imports?)\b",
    r"\b(?:unchanged|omitted|no changes?|same as (?:before|above|original|previous))\b",
    r"\b(?:remains?|stays?|keep) (?:the )?(?:same|as is|unchanged)\b",
    r"\b(?:your|implementation|code|logic) (?:code )?(?:goes )?here\b",
)]


def is_marker(comment: str) -> bool:
    if re.match(r"//[/!](?!\s*(?:\.{3}|…))", comment.strip()):
        return False              # 文書コメントは説明文や使用例なので、「...」で始まるときだけ目印とみなす
    body = comment.strip().lstrip("#/<!-*; ").strip()
    return bool(body) and any(p.search(body) for p in _PATTERNS)


def comment_tokens(text: str):
    """(行番号0始まり, コメント) を返す。構文が途中で壊れていても、読めた所まで返す。"""
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                yield tok.start[0] - 1, tok.string
    except (tokenize.TokenError, SyntaxError, ValueError):
        return


def is_ellipsis(node: ast.AST) -> bool:
    return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            and node.value.value is Ellipsis)


def find_python(lines: list[str], tree: ast.AST | None, offset: int = 0) -> list[dict]:
    """offset は、解析のために前へ足した行数。"""
    found = {}
    for no, comment in comment_tokens("\n".join(lines) + "\n"):
        if is_marker(comment):
            found[no] = comment.strip()
    for node in ast.walk(tree) if tree else ():
        if is_ellipsis(node):
            no = node.lineno - 1 - offset
            found.setdefault(no, lines[no].strip() if 0 <= no < len(lines) else "...")
    return [{"line": k + 1, "text": v} for k, v in sorted(found.items())]


def find_text(lines: list[str]) -> list[dict]:
    """Python以外、または構文エラーのとき。行の見た目だけで判断する。"""
    out = []
    for i, line in enumerate(lines):
        s = line.strip()
        m = re.search(r"(?:^|\s)(#|//|/\*|<!--|--|;|rem\b|')(.*)$", s, re.I)
        if re.fullmatch(r"(?:\.{3,}|…+)", s) or (m and is_marker(m.group(2))) or (
                re.match(r"(?:\.{3,}|…)(?![\w\[({])", s) and is_marker(s)):
            out.append({"line": i + 1, "text": s})
    return out
