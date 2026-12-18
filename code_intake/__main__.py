"""コマンドの入口。引数なしなら画面を開く。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .errors import IntakeError
from .service import Service
from .store import Store
from .textio import TextDoc


def _read(path: str) -> str:
    data = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
    return TextDoc.from_bytes(data).text


def _intake(svc: Service, a):
    blocks = svc.intake(a.project, _read(a.input), "" if a.input == "-" else Path(a.input).name)["blocks"]
    if a.block is None and len(blocks) > 1:
        for b in blocks:
            print(f"[{b['index']}] {b['language'] or '不明'} {len(b['code'].splitlines())}行 → {b['target'] or '未定'}")
        raise IntakeError("コードが複数あります。--block で番号を選んでください。")
    n = a.block or 0
    if not 0 <= n < len(blocks):
        raise IntakeError("その番号のコードはありません。")
    b = blocks[n]
    target = a.target or b["target"]
    if not target:
        for t in b["targets"]:
            print(f"  {t['score']:.2f} {t['path']} … {t['basis']}")
        raise IntakeError("置き場所を決められません。--target でファイルを指定してください。")
    return svc.plan(a.project, target, b["code"], a.mode)


def _show(p: dict):
    print(f"対象: {p['path']} ({'既存' if p['exists'] else '新規'}, {p['encoding']}, {p['newline']})")
    for i in p["infos"]:
        print(f"  ・{i}")
    state = {"same": "同じ", "replace": "置換", "new": "新規", "choose": "要選択"}
    for it in p["items"]:
        print(f"\n[{it['id']}] {it['kindLabel']} {it['label']} … {state[it['status']]}")
        for w in it["warnings"]:
            print(f"    注意: {w}")
        for o in it["omissions"]:
            print(f"    省略の疑い: {o['text']}")
        for c in it["candidates"]:
            mark = "*" if c["id"] == it["choice"] else " "
            print(f"   {mark}{c['id']}: {c['label']} 確度{c['score']:.2f} … {c['basis']}")


def _decisions(p: dict, a) -> dict:
    d = {}
    for x in a.accept:
        iid, _, cand = x.partition("=")
        d[iid] = {"decision": "accept", **({"candidate": int(cand)} if cand.isdigit() else {})}
    for x in a.reject:
        d[x] = {"decision": "reject"}
    for x in a.ack:
        d.setdefault(x, {"decision": "accept"})["ack"] = True
    return d


def _diff(rows):
    for tag, _, old, _, new in rows:
        if tag == "skip":
            print("  " + old)
        elif tag == "equal":
            print("  " + old)
        else:
            if tag != "insert":
                print("- " + old)
            if tag != "delete":
                print("+ " + new)


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(prog="code_intake", description="AIが出力したコードの受け取り")
    sub = ap.add_subparsers(dest="cmd")
    sv = sub.add_parser("serve", help="画面を開く(既定)")
    sv.add_argument("--port", type=int, default=0)
    sv.add_argument("--no-browser", action="store_true")
    for name, text in (("plan", "照合して候補を表示する(書き込まない)"), ("apply", "差分を表示して適用する")):
        p = sub.add_parser(name, help=text)
        p.add_argument("project")
        p.add_argument("input", help="コードや回答文のファイル。- で標準入力")
        p.add_argument("--target", help="置き場所(プロジェクトからの相対パス)")
        p.add_argument("--block", type=int, help="回答文に複数のコードがあるときの番号")
        p.add_argument("--mode", choices=["sections", "file"], default="sections")
        if name == "apply":
            p.add_argument("--accept", action="append", default=[], metavar="ID[=候補]")
            p.add_argument("--reject", action="append", default=[], metavar="ID")
            p.add_argument("--ack", action="append", default=[], metavar="ID", help="省略ではないと確認した")
            p.add_argument("--yes", action="store_true", help="確認を省く")
    h = sub.add_parser("history", help="適用の履歴")
    h.add_argument("project", nargs="?", default="")
    u = sub.add_parser("undo", help="適用1回分を取り消す")
    u.add_argument("id", type=int)
    u.add_argument("--force", action="store_true", help="後から変更されていても戻す")
    a = ap.parse_args(argv)
    try:
        svc = Service(Store())
        if getattr(a, "project", ""):
            a.project = str(Path(a.project).resolve())
        if a.cmd in (None, "serve"):
            from .server import serve
            serve(svc, getattr(a, "port", 0), not getattr(a, "no_browser", False))
        elif a.cmd == "history":
            for x in svc.history(a.project)["items"]:
                print(f"{x['id']:>4} {x['created']} {x['status']:<8} {x['label']} [{', '.join(x['files'])}]")
        elif a.cmd == "undo":
            svc.undo(a.id, a.force)
            print("元に戻しました。")
        else:
            p = _intake(svc, a)
            _show(p)
            if a.cmd == "apply":
                d = _decisions(p, a)
                pv = svc.preview(p["plan"], d)
                print()
                _diff(pv["rows"])
                if not a.yes:
                    if a.input == "-" or not sys.stdin.isatty():
                        raise IntakeError("確認できないため中止しました。--yes を付けると適用します。")
                    if input("\n適用しますか? [y/N] ").strip().lower() != "y":
                        print("中止しました。")
                        return 1
                r = svc.apply(p["plan"], d, pv["sha"])
                print(f"適用しました。取り消すには: undo {r['apply']}")
        return 0
    except IntakeError as e:
        print(f"エラー: {e.message}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
