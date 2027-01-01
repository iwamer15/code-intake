"""照合結果から計画を作り、利用者の選択に従って新しい内容を組み立てる。書き込みはしない。"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

from . import omission
from .errors import IntakeError
from .matching import Candidate, Match, Matcher
from .paths import safe_path
from .languages import HTML, guess, language_for, markup, zone_for
from .sections import check_syntax, path_comment, try_parse
from .textio import TextDoc, declared_encoding, sha256, split_text

KIND_JA = {"import": "import", "constant": "定数", "function": "関数", "class": "クラス",
           "method": "メソッド", "main": "__main__", "docstring": "説明文", "other": "文",
           "file": "ファイル全体", "declaration": "宣言", "property": "プロパティ", "rule": "スタイル",
           "element": "要素", "call": "登録", "directive": "指示"}
_BLOCK = ("function", "method", "class", "main", "property", "rule", "element", "call")


def diff_rows(old: list[str], new: list[str], old_no: int = 1, new_no: int = 1,
              context: int | None = None) -> list[list]:
    """左右比較の行。[種類, 旧行番号, 旧, 新行番号, 新]"""
    sm = difflib.SequenceMatcher(None, old, new, autojunk=len(old) + len(new) > 4000)
    rows: list[list] = []
    ops = sm.get_opcodes()
    for k, (tag, a, b, c, d) in enumerate(ops):
        if tag == "equal":
            pairs = list(range(b - a))
            if context is not None and len(pairs) > context * 2 + 1:
                head = pairs[:context] if k else []
                tail = pairs[-context:] if k + 1 < len(ops) else []
                for x in head:
                    rows.append(["equal", old_no + a + x, old[a + x], new_no + c + x, new[c + x]])
                rows.append(["skip", None, f"({len(pairs) - len(head) - len(tail)}行は同じ)", None, ""])
                pairs = tail
            for x in pairs:
                rows.append(["equal", old_no + a + x, old[a + x], new_no + c + x, new[c + x]])
            continue
        for x in range(max(b - a, d - c)):
            o, n = a + x < b, c + x < d
            rows.append(["replace" if o and n else "delete" if o else "insert",
                         old_no + a + x if o else None, old[a + x] if o else "",
                         new_no + c + x if n else None, new[c + x] if n else ""])
    return rows


@dataclass
class Item:
    id: str
    kind: str
    label: str
    lines: list[str]
    candidates: list[Candidate]
    choice: int | None
    status: str
    warnings: list[str]
    omissions: list[dict]
    start_line: int = 1
    header_only: bool = False
    title: str = ""

    def decision(self) -> str | None:
        """最初の状態。迷う余地のないものだけ採用にしておく。"""
        if self.status == "same":
            return "reject"
        return "accept" if self.choice is not None and not self.omissions else None


@dataclass
class Plan:
    path: str
    mode: str
    doc: TextDoc
    exists: bool
    items: list[Item] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    base_ok: bool = True
    python: bool = False
    lang: object = None      # 対象ファイルの言語
    source: object = None    # 受け取ったコードの言語(HTMLにJavaScriptを入れるときなどに違う)

    @property
    def base_sha(self) -> str | None:
        return self.doc.sha if self.exists else None

    def to_dict(self) -> dict:
        items = []
        for it in self.items:
            cands = []
            for n, c in enumerate(it.candidates):
                new = _render(self, it.lines, c, it.kind)
                cands.append({
                    "id": n, "action": c.action, "label": c.label, "basis": c.basis, "score": c.score,
                    "rows": diff_rows(self.doc.lines[c.start:c.end], new, c.start + 1, c.start + 1)
                    if c.action != "none" else []})
            items.append({
                "id": it.id, "kind": it.kind, "kindLabel": it.title or KIND_JA[it.kind], "label": it.label,
                "status": it.status, "choice": it.choice, "decision": it.decision(),
                "warnings": it.warnings, "omissions": it.omissions, "text": "\n".join(it.lines),
                "candidates": cands})
        return {"path": self.path, "mode": self.mode, "exists": self.exists, "items": items,
                "infos": self.infos, "encoding": self.doc.encoding, "python": self.python,
                "language": self.lang.label if self.lang else "",
                "newline": {"\r\n": "CRLF", "\n": "LF", "\r": "CR"}[self.doc.newline]}


def _render(plan, lines: list[str], c: Candidate, kind: str) -> list[str]:
    return list(lines) if kind == "file" else plan.source.reindent(lines, c.indent)


def build_plan(root, path: str, code: str, mode: str = "sections", source=None) -> Plan:
    """mode: sections(セクション単位) / file(ファイル全体)。source は受け取ったコードの言語。"""
    target = safe_path(root, path)
    path = path.replace("\\", "/")
    if target.is_dir():
        raise IntakeError("フォルダが指定されています。ファイル名まで入れてください。", "path")
    exists = target.exists()
    doc = TextDoc.from_bytes(target.read_bytes()) if exists else TextDoc(b"")
    lines = split_text(code.lstrip("﻿"))
    if not any(x.strip() for x in lines):
        raise IntakeError("コードが空です。", "empty")
    lang = language_for(path)
    seen = guess(code) if exists and lang else None
    if lang is HTML and not zone_for(lang, source) and seen is not None and seen is not HTML:
        source = seen              # 言語名がなくても、HTML全体をJavaScriptなどで置き換えてしまわない
    zone = zone_for(lang, source) if exists else ""
    # 推定だけでは間違えることがある。付いていた言語名とも一致するときか、HTMLにタグのないコードが来たときに止める
    if lang is HTML and exists and not zone and not markup(code):
        raise IntakeError(f"受け取ったコードは{f' {seen.label} のようで、' if seen else ''}HTMLではないため、このHTMLには入れられません。置き場所を確かめてください。", "language")
    if seen is not None and not zone and seen.family != lang.family and source is not None and source.family == seen.family:
        raise IntakeError(f"受け取ったコードは {seen.label} のようですが、置き場所は {lang.label} のファイルです。置き場所を確かめてください。", "language")
    plan = Plan(path, mode, doc, exists, python=lang is not None and lang.name == "python", lang=lang,
                source=source if zone else lang)
    if not lang:
        if mode != "file" and exists:
            plan.infos.append("この種類のファイルはセクションに分けられないため、ファイル全体の差分で扱います。")
        return _file_plan(plan, lines, omission.find_text(lines))
    if zone:
        mode = "sections"
        if not any(t == zone for t, *_ in HTML.blocks(doc.lines)):
            raise IntakeError(f"このHTMLには <{zone}> の部分がないため、入れる場所がありません。"
                              "HTMLごと出し直してもらうか、別のファイルを選んでください。", "place")

    secs, walker, err = plan.source.split(lines, incoming=True)
    if err:
        near = lines[err["line"] - 1].strip() if err["line"] <= len(lines) else ""
        msg = f"受け取ったコードに構文エラーがあります({err['line']}行目: {err['message']})。"
        if omission.find_text(lines):
            msg += "省略された箇所が原因の可能性があります。"
        if plan.python or mode != "file" and exists:
            more = "" if plan.python else "コピー漏れがなければ「ファイル全体を置き換え」も選べます。"
            raise IntakeError(msg + "直してから読み込み直してください。" + more, "syntax", {**err, "text": near})
        plan = _file_plan(plan, lines, plan.source.omissions(lines))
        plan.items[0].choice = None
        plan.items[0].warnings.insert(0, msg + "このまま使うかどうかを確かめてください。")
        return plan
    if lang is HTML and not zone and mode != "file" and exists:
        tops = [x for x in lines if x.strip()]
        ids = [x for x in secs if x.kind == "element"]
        whole = any("<html" in x.lower() or "<!doctype" in x.lower() for x in lines)
        loose = [i for i, x in enumerate(lines) if x.strip() and not any(e.start <= i < e.end for e in ids)]
        if whole or not ids or loose or not tops:
            plan.infos.append("HTMLは、idの付いた要素だけなら部分ごとに照合できます。今回はファイル全体の差分で扱います。")
            return _file_plan(plan, lines, plan.source.omissions(lines))
        # 入れ子の内側は、外側の要素と一緒に置き換わる
        secs = [x for x in ids if not any(y is not x and y.start <= x.start and x.end <= y.end for y in ids)]
    old_secs, old_walker, old_err = lang.split(doc.lines, zone=zone) if zone else lang.split(doc.lines)
    if old_err:
        plan.base_ok = False
        plan.infos.append(f"既存のファイルを解析できないため({old_err['line']}行目: "
                          f"{old_err['message']})、ファイル全体の差分で扱います。")
        if zone:
            raise IntakeError(plan.infos[-1].split("、ファイル全体")[0] + "、差し込めません。", "syntax", old_err)
    if mode == "file" or old_err or not exists:
        return _file_plan(plan, lines, plan.source.omissions(lines))

    plan.mode = "sections"
    matcher = Matcher(lines, secs, doc.lines, old_secs, plan.source, getattr(old_walker, "spaces", ()),
                      lang.region(doc.lines, old_secs, zone))
    matches = matcher.run()
    plan.infos += matcher.infos
    covered = {n for s in secs for n in range(s.start, s.end)} - {
        n for s in secs if s.kind == "class" and s.header_end
        for n in range(s.header_end, s.end)} | {
        n for m in matches if not m.header_only for n in range(m.section.start, m.section.end)}
    comments = [(i, x) for i, x in enumerate(lines) if x.strip().startswith("#")] if plan.python else (
        list(walker.scan.comments) if hasattr(walker, "scan") else [])
    for i, line in comments:
        if i in covered or (not plan.python and lines[i].strip() != line.strip()) or not line.strip(" \t*/"):
            continue
        if i == 0 and path_comment(line):
            continue       # 置き場所を書いただけの行
        what = "省略の目印とみなし、" if omission.is_marker(line) else "どのセクションにも属さないため、"
        plan.infos.append(f"{i + 1}行目のコメント「{line.strip()[:60]}」は、{what}反映しません。")
    for n, m in enumerate(matches):
        plan.items.append(_item(plan, f"s{n}", m, lines))
    if not plan.items:
        raise IntakeError("反映できるコードが見つかりません(コメントや省略だけのようです)。", "empty")
    return plan


def _item(plan: Plan, iid: str, m: Match, lines: list[str]) -> Item:
    s = m.section
    body = m.lines or (lines[s.start:s.header_end] if m.header_only else lines[s.start:s.end])
    om = [] if m.status == "same" else plan.source.omissions(body)
    label = s.label + (" の見出し" if m.header_only else "")
    return Item(iid, s.kind, label, body, m.candidates, m.choice, m.status, m.warnings, om,
                s.start + 1, m.header_only, s.title)


def _file_plan(plan: Plan, lines: list[str], om: list[dict]) -> Plan:
    n = len(plan.doc.lines)
    same = plan.exists and lines == plan.doc.lines
    cand = Candidate("replace" if plan.exists else "insert", 0, n, "",
                     "ファイル全体を置き換え" if plan.exists else "新しいファイルを作成",
                     "利用者がファイル全体を指定" if plan.mode == "file" else
                     "セクションに分けられない" if plan.exists else "ファイルがまだない", 1.0)
    warn = []
    auto = not plan.exists or plan.mode == "file"
    if plan.exists and not same:
        warn.append("ファイル全体が置き換わります。一部だけのコードの場合、残りは消えます。")
    plan.mode = "file"
    plan.items = [Item("s0", "file", plan.path, lines, [cand], 0 if auto or same else None,
                       "same" if same else "replace" if plan.exists else "new", warn,
                       [] if same else om)]
    return plan


def _resolve(plan: Plan, decisions: dict):
    """選択を確かめ、適用するものだけを (項目, 候補, 行) で返す。"""
    chosen, problems = [], []
    unknown = set(decisions) - {i.id for i in plan.items}
    if unknown:
        raise IntakeError("計画と選択が食い違っています。読み込み直してください。", "stale")
    for it in plan.items:
        d = decisions.get(it.id) or {}
        verdict = d.get("decision", it.decision())
        if verdict == "reject":
            continue
        if verdict != "accept":
            problems.append(f"{it.label}: 「使う」か「使わない」を選んでください")
            continue
        n = d.get("candidate", it.choice)
        if type(n) is not int or not 0 <= n < len(it.candidates):
            problems.append(f"{it.label}: 置き場所を選んでください")
            continue
        cand = it.candidates[n]
        lines, om = it.lines, it.omissions
        if d.get("text") is not None and split_text(d["text"]) != it.lines:
            lines = split_text(d["text"])
            if not any(x.strip() for x in lines):
                problems.append(f"{it.label}: 内容が空です。不要なら「使わない」を選んでください")
                continue
            if plan.source:
                if not it.header_only and (plan.python or plan.mode != "file"):
                    text = "\n".join(lines) + "\n"
                    err = try_parse(text)[2] if plan.python else plan.source.check(text)
                    if err:
                        problems.append(f"{it.label}: 編集後の{err['line']}行目に構文エラーがあります"
                                        f"({err['message']})")
                        continue
                om = plan.source.omissions(lines)
            else:
                om = omission.find_text(lines)
        if om and d.get("ack") is not True:
            problems.append(f"{it.label}: 省略が残っています({om[0]['text'][:40]})。"
                            "中身を補うか、省略ではないことを確認してください")
            continue
        if cand.action != "none":
            chosen.append((it, cand, lines))
    if problems:
        raise IntakeError("まだ反映できません。\n" + "\n".join(problems), "unresolved", problems)
    return chosen


def _blank_run(lines, i, step) -> int:
    n = 0
    while 0 <= i < len(lines) and not lines[i].strip():
        n += 1
        i += step
    return n


def compose(plan: Plan, decisions: dict) -> bytes:
    chosen = _resolve(plan, decisions)
    if not chosen:
        raise IntakeError("「使う」にしたものがありません。", "nothing")
    old = plan.doc.lines
    if plan.mode == "file":
        it, c, lines = chosen[0]
        return _whole(plan, lines)
    edits: list[tuple[int, int, list[str]]] = []
    inserts: dict[int, list] = {}
    targets: dict[tuple, str] = {}
    for it, c, lines in chosen:
        new = _render(plan, lines, c, it.kind)
        if c.action == "replace":
            key = (c.section.start, c.section.end, c.end)
            if key in targets:
                raise IntakeError(f"「{targets[key]}」と「{it.label}」が同じ場所を置き換えようとしています。"
                                  "どちらかを「使わない」にしてください。", "overlap")
            targets[key] = it.label
            edits.append((c.start, c.end, new))
        else:
            inserts.setdefault(c.start, []).append((it, c, new))
    gap = plan.lang.gap
    for pos, group in inserts.items():
        out: list[str] = []
        # 同じ位置への追加は、内側(字下げの深い方)から並べる
        group.sort(key=lambda g: -len(g[1].indent.expandtabs(8)))
        prev_sep = 0
        for k, (it, c, new) in enumerate(group):
            block = it.kind in _BLOCK
            sep = (1 if c.indent else gap) if block else 0
            if k:
                out += [""] * max(sep, prev_sep)
            elif pos and sep:
                opening = old[pos - 1].rstrip().endswith((":", "{", ">")) and c.indent
                out += [""] * (0 if opening else max(0, sep - _blank_run(old, pos - 1, -1)))
            out += new
            prev_sep = sep
        if pos < len(old) and prev_sep:
            # 次に来る行の深さに合わせて空ける
            nxt = next((x for x in old[pos:] if x.strip()), "")
            want = prev_sep if nxt[:1] in (" ", "\t") else gap
            if nxt.strip().startswith(("}", "</")):
                want = 0
            out += [""] * max(0, want - _blank_run(old, pos, 1))
        edits.append((pos, pos, out))
    data = plan.doc.splice(edits)
    _verify(plan, data)
    return data


def _whole(plan: Plan, lines: list[str]) -> bytes:
    doc = plan.doc
    if not plan.exists:
        # 文字コード宣言があれば従う
        head = ("\n".join(lines[:2])).encode("utf-8", "replace")
        enc = declared_encoding(head) or "utf-8"
        doc = TextDoc(b"", enc)
        data = doc.splice([(0, 0, lines)])
    else:
        sm = difflib.SequenceMatcher(None, doc.lines, lines, autojunk=False)
        data = doc.splice([(a, b, lines[c:d]) for tag, a, b, c, d in sm.get_opcodes() if tag != "equal"])
    _verify(plan, data)
    return data


def _verify(plan: Plan, data: bytes):
    if plan.exists and data == plan.doc.raw:
        raise IntakeError("変更はありません。", "nothing")
    if plan.lang and (plan.python or plan.mode != "file"):
        text = TextDoc.from_bytes(data).text
        check = check_syntax if plan.python else plan.lang.check
        err = check(text)
        if err and (not plan.base_ok or check(plan.doc.text)) and plan.mode != "file":
            return
        if err:
            raise IntakeError(f"組み立てた結果が構文エラーになるため、反映を止めました"
                              f"({err['line']}行目: {err['message']})。置き場所を確かめてください。", "result_syntax",
                              err)


def preview(plan: Plan, decisions: dict) -> dict:
    data = compose(plan, decisions)
    new = TextDoc.from_bytes(data)
    return {"sha": sha256(data), "rows": diff_rows(plan.doc.lines, new.lines, context=3)}
