"""Copilotなど、社外のAIチャットに貼り付ける依頼文を作る。送信はしない。"""

from __future__ import annotations

import re
from pathlib import Path

from .agent import _SECRET
from .errors import IntakeError
from .languages import language_for
from .matching import flatten
from .paths import safe_path
from .planner import KIND_JA
from .textio import TextDoc

KINDS = {
    "fix": ("不具合を直す", "次のコードの不具合を直してください。原因を1〜2行で説明してから、直したコードを出してください。"),
    "add": ("機能を加える", "次のコードに機能を加えてください。"),
    "explain": ("処理を説明してもらう", "次のコードが何をしているかを、プログラムに詳しくない人にも分かるように、処理の順番に沿って日本語で説明してください。"),
    "clean": ("読みやすく整理する", "次のコードを、動作を変えずに読みやすく整理してください。関数名と引数は変えないでください。"),
    "fast": ("速くする", "次のコードを、計算結果を変えずに速くしてください。どこが遅かったのかも説明してください。"),
    "test": ("テストを作る", "次のコードのテストを書いてください。正常な値、境界の値、誤った入力を確かめてください。"),
    "new": ("新しく作る", "次の条件で、新しいコードを作ってください。"),
}
_RULES = """## 回答の書き方(必ず守ってください)

- 変更するファイルごとに、コードブロックを1つに分けてください。
- 各コードブロックの1行目に、ファイルの場所をコメントで書いてください。例: {example}
- 変更する関数・クラスは、途中を省略せず全体を書いてください。「既存のまま」「... 省略 ...」は使わないでください。
- 変更しない関数は書かないでください。
- 差分(diff)形式ではなく、変更後のコードを書いてください。
- 関数の直前に、何をする処理かを日本語のコメントで1行書いてください。
- 新しいライブラリは使わないでください。必要な場合は、コードを書く前に理由とライセンスを説明してください。"""
_EXAMPLE = {"python": "# src/main.py", "css": "/* src/app.css */", "html": "<!-- index.html -->"}

_RISKS = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "秘密鍵"),
    (r"(?i)\b(?:password|passwd|pwd|secret|api_?key|access_?key|token)\b[\"']?\s*[:=]\s*[\"'][^\"'\s]{4,}[\"']", "パスワードや認証キーと思われる値"),
    (r"\b(?:sk|ghp|gho|AKIA|xox[bap])[-_A-Za-z0-9]{16,}", "認証キーと思われる文字列"),
    (r"(?i)[A-Z]:\\\\?Users\\\\?[^\\\s\"']+|/Users/[^/\s\"']+|/home/[^/\s\"']+", "個人のフォルダ名"),
    (r"\\\\\\\\[\w.-]+\\\\[\w$.-]+|(?<![\\\w])\\\\[\w.-]+\\[\w$.-]+", "社内サーバの場所"),
    (r"[\w.+-]+@[\w-]+\.[\w.-]*[A-Za-z]", "メールアドレス"),
    (r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2,3}\b", "社内のIPアドレス"),
    (r"社外秘|機密|部外秘|(?i:confidential)", "機密を示す言葉"),
]


def risks(text: str) -> list[dict]:
    """社外へ渡す前に確かめるべき箇所。値そのものは全部は見せない。"""
    out = []
    for n, line in enumerate(text.split("\n")):
        for rx, what in _RISKS:
            m = re.search(rx, line)
            if m:
                s = m.group()
                out.append({"line": n + 1, "what": what, "text": s[:12] + ("…" if len(s) > 12 else "")})
    return out[:50]


def _read(root: Path, rel: str) -> TextDoc:
    if _SECRET.search(rel.replace("\\", "/")):
        raise IntakeError(f"{rel} は秘密情報の可能性があるため、依頼文に入れられません。", "secret")
    p = safe_path(root, rel)
    if not p.is_file():
        raise IntakeError(f"ファイルが見つかりません: {rel}", "missing")
    if p.stat().st_size > 2_000_000:
        raise IntakeError(f"ファイルが大きすぎます: {rel}", "input")
    return TextDoc.from_bytes(p.read_bytes())


def outline(root: Path, rel: str) -> dict:
    """依頼文に入れる部分を選ぶための一覧。"""
    doc, lang = _read(root, rel), language_for(rel)
    secs = lang.split(doc.lines)[0] if lang else []
    items = []
    for s in flatten(secs):
        if s.kind in ("import", "directive", "other", "docstring") or s.parent and s.kind not in ("method", "property", "rule"):
            continue
        items.append({"id": f"{s.start}-{s.end}", "label": s.label, "kind": s.title or KIND_JA.get(s.kind, ""), "lines": s.end - s.start,
                      "depth": 1 if s.parent else 0, "start": s.start + 1})
    return {"path": rel, "lines": len(doc.lines), "language": lang.label if lang else "", "items": items}


def _selected(doc, lang, picks) -> str:
    """選んだ部分は全文、ほかの部分は見出しの行だけ。"""
    keep: set[int] = set()
    for x in picks:
        m = re.fullmatch(r"(\d+)-(\d+)", str(x))
        if m:
            keep.update(range(int(m.group(1)), int(m.group(2))))
    secs = lang.split(doc.lines)[0] if lang else []
    heads: set[int] = set()
    for s in flatten(secs):
        if s.kind in ("import", "directive", "docstring") or s.header_end:
            keep.update(range(s.start, s.header_end or s.end))
            if s.header_end and s.body_end < s.end:
                keep.add(s.end - 1)
        elif s.kind not in ("other",) and not any(n in keep for n in range(s.core, s.end)) and not (s.parent and s.kind == "function"):
            heads.add(s.core)
    out = []
    for n, x in enumerate(doc.lines):
        if n in keep:
            out.append(x)
        elif n in heads:
            out.append(x + "   " + _mark(lang, "中身は今回の依頼に関係ないので、載せていません"))
        elif not x.strip() and out and out[-1].strip():
            out.append(x)
    return "\n".join(out).strip("\n")


def _mark(lang, text):
    return f"# {text}" if lang and lang.name == "python" else f"/* {text} */" if not lang or lang.family != "html" else f"<!-- {text} -->"


def build(root: Path, kind: str, task: str, notes: str, files: list, limit: int = 0) -> dict:
    if kind not in KINDS:
        raise IntakeError("依頼の種類を選んでください。", "input")
    if not task.strip() and kind in ("fix", "add", "new"):
        raise IntakeError("してほしいことを書いてください。", "input")
    blocks, langs = [], []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("path"), str):
            raise IntakeError("ファイルの選択が正しくありません。", "input")
        doc, lang = _read(root, f["path"]), language_for(f["path"])
        if lang and lang.label not in langs:
            langs.append(lang.label)
        picks = f.get("picks")
        code = _selected(doc, lang, picks) if isinstance(picks, list) and picks else "\n".join(doc.lines)
        fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", code)), default=0) + 1)
        blocks.append(f"### {f['path']}{'(関係する部分だけ)' if picks else ''}\n\n{fence}{lang.name if lang else ''}\n{code}\n{fence}")
    out = [KINDS[kind][1], ""]
    if task.strip():
        out += ["## してほしいこと", "", task.strip(), ""]
    env = [f"- 言語: {'、'.join(langs)}"] if langs else []
    env.append("- 動かす環境: Windows。社内の審査があるため、ライブラリは自由に追加できません")
    if notes.strip():
        env += [x if x.startswith("-") else "- " + x for x in notes.strip().split("\n") if x.strip()]
    out += ["## 前提", "", *env, ""]
    if kind != "explain":
        first = language_for(files[0]["path"]) if files else None
        out += [_RULES.replace("{example}", _EXAMPLE.get(first.family if first else "", "// src/main.cpp" if first and first.family == "cpp" else "// src/App.jsx" if first else "# src/main.py")), ""]
    head = "\n".join(out)
    text = head + "\n" * bool(blocks) + ("## 今のコード\n\n" + "\n\n".join(blocks) + "\n" if blocks else "")
    return {"parts": _parts(head, blocks, limit) if limit and len(text) > limit else [text], "chars": len(text), "risks": risks(text)}


def _parts(head: str, blocks: list[str], limit: int) -> list[str]:
    """1回に貼れる長さを超えるとき、続き番号を付けて分ける。"""
    room = max(500, limit - 200)
    pieces: list[str] = []
    for b in [head] + blocks:
        rows, cur = b.split("\n"), ""
        fence = next((re.match(r"`{3,}.*", r).group() for r in rows if r.startswith("```")), "")
        for r in rows:
            while len(r) > room:
                r, rest = r[:room], r[room:]
                pieces.append(cur) if cur.strip() else None
                pieces.append(r)
                cur, r = "", rest
            if len(cur) + len(r) + 1 > room:
                if fence and cur.count(re.match(r"`+", fence).group()) % 2:
                    cur += re.match(r"`+", fence).group() + "\n"
                    pieces.append(cur)
                    cur = "(同じファイルの続き)\n" + fence + "\n"
                else:
                    pieces.append(cur)
                    cur = ""
            cur += r + "\n"
        if cur.strip():
            if pieces and len(pieces[-1]) + len(cur) < room:
                pieces[-1] += "\n" + cur
            else:
                pieces.append(cur)
    n = len(pieces)
    return [f"({i + 1}/{n}) " + ("これで全部です。ここまでの内容をまとめて読んで、回答してください。" if i + 1 == n else
            "長いので分けて送ります。まだ回答せず、「続きをどうぞ」とだけ返してください。") + "\n\n" + p for i, p in enumerate(pieces)]
