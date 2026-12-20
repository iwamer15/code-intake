"""AIの回答文からコードブロックを抜き出す。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .languages import by_name, guess, language_for
from .sections import path_comment, try_parse
from .textio import split_text

_FENCE = re.compile(r"^([ \t]*(?:>[ \t]?)*[ \t]*)(`{3,}|~{3,})[ \t]*(.*?)[ \t]*$")
_PATH = re.compile(r"(?<![\w/\\.:-])((?:[\w.\-]+[/\\])*[\w\-][\w.\-]*\.[A-Za-z][A-Za-z0-9]{0,5})(?![\w/\\])")
_OTHER = {"sh": "bash"}


@dataclass
class Block:
    index: int
    language: str
    code: str
    path_hint: str = ""
    warning: str = ""

    def to_dict(self):
        return asdict(self)


def _hint(info: str, before: list[str], code: list[str]) -> str:
    m = re.search(r"""(?:title|filename|file|path)\s*=\s*["']?([^"'\s}]+)""", info)
    if m:
        return m.group(1)
    if ":" in info and _PATH.fullmatch(info.split(":", 1)[1].strip()):
        return info.split(":", 1)[1].strip()
    m = _PATH.search(info)
    if m:
        return m.group(1)
    for line in code[:2]:
        if path_comment(line):
            return path_comment(line)
    # 直前の見出しや太字に書かれたファイル名
    for line in reversed(before[-3:]):
        if line.strip():
            found = _PATH.findall(line)
            return found[-1] if len(set(found)) == 1 else ""
    return ""


def _language(info: str, hint: str, code: str) -> str:
    word = re.split(r"[\s:{]", info.strip(), maxsplit=1)[0].lower()
    if by_name(word):
        # 「javascript」と書かれていても、ファイル名が .tsx などならそちらが確か
        lang = language_for(hint) if hint else None
        return (lang if lang and lang.family == by_name(word).family else by_name(word)).name
    if word and "." not in word and word not in ("text", "plaintext", "txt", "code"):
        return word
    if language_for(hint):
        return language_for(hint).name
    ext = hint.rsplit(".", 1)[-1].lower() if "." in hint else ""
    if ext:
        return _OTHER.get(ext, ext)
    lang = guess(code)
    return lang.name if lang else ""


def _loose(lines: list[str]) -> list[Block]:
    """囲みの記号が失われた貼り付け。1行目に場所を書いたコメントを手がかりに分ける。"""
    starts = [i for i, x in enumerate(lines) if path_comment(x) and language_for(path_comment(x))]
    if not starts:
        return []
    out = []
    for k, a in enumerate(starts):
        b = starts[k + 1] if k + 1 < len(starts) else len(lines)
        cut = b
        for i in range(a + 1, b):      # 空行のあとの、字下げのない日本語の文は説明とみなす
            x = lines[i]
            if not lines[i - 1].strip() and re.match(r"[^\s#/*<\"'`]", x) and re.search(r"[ぁ-ん]", x) and not re.search(r"[={};]|\w\(", x):
                cut = i
                break
        while cut > a and not lines[cut - 1].strip():
            cut -= 1
        hint = path_comment(lines[a])
        code = "\n".join(lines[a:cut]) + "\n"
        out.append(Block(len(out), _language("", hint, code), code, hint, "コードの囲みがない貼り付けです。範囲が正しいか確かめてください。"))
    return out


def extract_blocks(text: str, filename: str = "") -> list[Block]:
    """囲みがなければ全体を1つのコードとみなす。"""
    lines = split_text(text.lstrip("﻿"))
    whole = "\n".join(lines) + "\n"
    if filename:
        lang = _language("", filename, whole)
        if lang not in ("md", "txt", "markdown"):
            return [Block(0, lang, whole, filename)]
    # 文字列の中に ``` を含む正しいPythonを、誤って分割しない
    if try_parse(whole)[0] is not None and any(x.strip() for x in lines):
        return [Block(0, "python", whole, _hint("", [], lines))]

    blocks: list[Block] = []
    i = 0
    outside: list[str] = []
    while i < len(lines):
        m = _FENCE.match(lines[i])
        if not m or ("`" in m.group(3) and m.group(2)[0] == "`"):
            outside.append(lines[i])
            i += 1
            continue
        prefix, fence, info = m.groups()
        body: list[str] = []
        closed = False
        i += 1
        while i < len(lines):
            c = _FENCE.match(lines[i])
            if c and c.group(2)[0] == fence[0] and len(c.group(2)) >= len(fence) and not c.group(3):
                closed = True
                i += 1
                break
            line = lines[i]
            if prefix and line.startswith(prefix):
                line = line[len(prefix):]
            elif prefix and not line.strip(" \t>"):
                line = ""
            body.append(line)
            i += 1
        hint = _hint(info, outside, body)
        code = "\n".join(body) + "\n"
        warning = "" if closed else "コードブロックが閉じられていません。回答が途中で切れている可能性があります。"
        lang = _language(info, hint, code)
        if lang in ("diff", "patch"):
            warning = "差分形式は扱えません。「変更後の関数を省略せずに全部書いて」とAIに頼み直してください。"
        blocks.append(Block(len(blocks), lang, code, hint, warning))
        outside = []
    if not blocks:
        blocks = _loose(lines)
    if not blocks and whole.strip():
        hint = _hint("", [], lines)
        blocks.append(Block(0, _language("", hint, whole), whole, hint))
    return blocks
