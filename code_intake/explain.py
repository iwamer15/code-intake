"""反映する前と後で、処理の流れがどう変わるかを日本語でまとめる。"""

from __future__ import annotations

import difflib

from .errors import IntakeError
from .languages import language_for
from .narrate import flat_steps
from .textio import TextDoc
from .units import TOP, analyze

_NOTICE = {"保存": "ファイルなどへの書き込み", "削除": "ファイルの削除", "外部": "別のプログラムの起動", "通信": "通信",
           "読込": "データの読み込み", "停止": "エラーで止める処理"}
_WATCH = ("削除", "外部", "通信", "保存")


def _rows(steps) -> list[tuple]:
    return [(d, s.type, s.text, s.line, s.tag, s.code) for d, s in flat_steps(steps)]


def _merge(before, after) -> list[dict]:
    """前後の手順を1本に並べる。mark は same / add / del。"""
    a, b = _rows(before), _rows(after)
    sm = difflib.SequenceMatcher(None, [x[:3] for x in a], [x[:3] for x in b], autojunk=False)
    out = []

    def put(rows, mark):
        for d, t, text, line, tag, code in rows:
            out.append({"depth": d, "type": t, "text": text, "line": line, "tag": tag, "code": code[:300], "mark": mark})
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            put(b[j1:j2], "same")
        else:
            put(a[i1:i2], "del")
            put(b[j1:j2], "add")
    return out


def compare(changes: list[tuple[str, bytes | None, bytes]]) -> dict:
    """(パス, 変更前, 変更後) の一覧から、関数ごとの処理の違いを作る。"""
    out, notes, unread = [], [], []
    for path, before, after in changes:
        if not language_for(path) or language_for(path).family == "css":
            continue
        try:
            old = analyze(path, TextDoc.from_bytes(before).lines if before else [])
            new = analyze(path, TextDoc.from_bytes(after).lines)
        except IntakeError:
            continue
        if new.error or old.error:
            unread.append(path)
            continue
        a, b = {f.key: f for f in old.funcs}, {f.key: f for f in new.funcs}
        for key in list(b) + [k for k in a if k not in b]:
            f, g = a.get(key), b.get(key)
            if f and g and f.code == g.code:
                continue
            rows = _merge(f.steps if f else [], g.steps if g else [])
            x = g or f
            add, gone = sum(r["mark"] == "add" for r in rows), sum(r["mark"] == "del" for r in rows)
            inner = any(k.startswith(key + ".") and (k not in a or k not in b or a[k].code != b[k].code) for k in {*a, *b})
            if f and g and not add and not gone and (key == TOP or inner):
                continue        # 中にある関数だけの変更。その関数の側で示す
            tags = {r["tag"] for r in rows if r["mark"] == "add"} - {r["tag"] for r in rows if r["mark"] != "add"}
            lost = {r["tag"] for r in rows if r["mark"] == "del"} - {r["tag"] for r in rows if r["mark"] != "del"}
            change = "新しく追加" if not f else "なくなる" if not g else "変更"
            say = []
            if f and g:
                say.append("処理の手順は同じです(書き方や説明だけの変更)。" if not add and not gone else
                           f"手順が{add}か所増え、{gone}か所なくなります。" if add and gone else
                           f"手順が{add}か所増えます。" if add else f"手順が{gone}か所なくなります。")
                if f.args != g.args:
                    say.append(f"受け取る値が変わります: ({'、'.join(f.args) or 'なし'}) → ({'、'.join(g.args) or 'なし'})")
            say += [f"{_NOTICE[t]}が加わります。" for t in _NOTICE if t in tags]
            say += [f"{_NOTICE[t]}がなくなります。" for t in _NOTICE if t in lost]
            for t in _WATCH:
                if t in tags:
                    notes.append(f"{path} の {x.qualname}: {_NOTICE[t]}が加わります。")
            out.append({"path": path, "name": x.qualname, "change": change, "doc": x.doc, "gloss": x.gloss,
                        "say": say, "steps": rows, "line": x.start})
    return {"functions": out, "notes": notes, "unread": unread}
