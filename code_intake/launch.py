"""起動とビルドのしかたを、プロジェクトのファイルから読み取る。実行はしない。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import IntakeError
from .paths import iter_files, rel_of
from .textio import TextDoc

SCRIPTS = (".bat", ".cmd", ".command", ".sh", ".ps1")


def text_of(p: Path) -> str:
    try:
        return TextDoc.from_bytes(p.read_bytes()).text if p.stat().st_size < 500_000 else ""
    except (OSError, IntakeError):
        return ""


_PY_ARGS = re.compile(r"^(?:py(?:\s+-3[\d.]*)?|python3?)\s+\"?([\w./\\-]+\.py)\"?\s+(\S.*)$")


def _q(path: str) -> str:
    return f'"{path}"' if " " in path else path


def commands(root: Path) -> list[dict]:
    """登録の候補。利用者が登録するまで実行できない。"""
    out: list[dict] = []
    files = {rel_of(root, p): p for p in iter_files(root, limit=5000)}
    names = {}
    for rel in files:
        names.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)

    def add(name, command, why, lang, kind="確認", timeout=120, path=""):
        if not any(x["command"] == command for x in out):
            base, n = name, 2
            while any(x["name"] == name for x in out):
                name, n = f"{base} {n}", n + 1
            out.append({"name": name, "command": command, "why": why, "lang": lang, "kind": kind, "timeout": timeout, "path": path})
    tests = [r for r in files if re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", r)]
    if tests:
        uses = any("import pytest" in text_of(files[r]) for r in tests[:20])
        add("Pythonのテスト", "{python} -m pytest -q" if uses else "{python} -m unittest discover" if not any("/" in r for r in tests) or "tests/__init__.py" not in files
            else "{python} -m unittest", "テスト用のファイルがある", "Python", path=tests[0])
    for rel, p in files.items():              # 起動用ファイルに書かれた引数も、そのまま使えるようにする
        if "/" in rel or not rel.lower().endswith(SCRIPTS):
            continue
        for x in text_of(p).split("\n"):
            m = _PY_ARGS.match(x.strip())
            if m and m.group(1).replace("\\", "/") in files and not re.search(r"[%$`&|<>]", m.group(2)):
                add(f"{Path(m.group(1)).name} を起動({rel} と同じ)", f"{{python}} {_q(m.group(1))} {m.group(2).strip()}".replace("\\", "/"),
                    f"{rel} に書かれている起動のしかた", "Python", "起動", 3600, rel)
    for rel in sorted(names.get("__main__.py", [])):
        if "/" in rel and "/" not in rel.rsplit("/", 1)[0]:
            add(f"{rel.split('/')[0]} を起動", f"{{python}} -m {rel.split('/')[0]}", "まとめて起動できる形(パッケージ)になっている", "Python", "起動", 3600, rel)
    for rel, p in files.items():
        if rel.endswith(".py") and "/" not in rel and rel not in tests and re.search(r"^if\s+__name__\s*==\s*['\"]__main__['\"]", text_of(p), re.M):
            add(f"{rel} を起動", f"{{python}} {_q(rel)}", "直接起動するための書き方がある", "Python", "起動", 3600, rel)
    for rel in names.get("package.json", []):
        try:
            d = json.loads(text_of(files[rel]))
            scripts = d.get("scripts") if isinstance(d, dict) else None
        except ValueError:
            continue
        where = rel.rsplit("/", 1)[0] if "/" in rel else ""
        pre = f"npm --prefix {_q(where)}" if where else "npm"
        if d.get("dependencies") or d.get("devDependencies"):
            add("部品を入れる (npm install)", f"{pre} install", "package.json に外部の部品が書かれている。社内の審査が必要な場合があります", "Node.js", "準備", 900, rel)
        for k in scripts or {}:
            if isinstance(scripts[k], str):
                word = {"build": "ビルド", "test": "テスト", "lint": "書き方の点検", "dev": "開発用に起動", "start": "起動", "preview": "仕上がりを表示"}.get(k, k)
                add(f"{word} (npm)", f"{pre} run {k}", f"中身: {scripts[k][:100]}", "Node.js", "起動" if k in ("dev", "start", "preview", "serve") else "確認",
                    3600 if k in ("dev", "start", "preview", "serve") else 600, rel)
    for rel in names.get("Cargo.toml", []):
        opt = "" if "/" not in rel else f" --manifest-path {_q(rel)}"
        add("Rustの点検", f"cargo check{opt}", "Cargo.toml がある", "Rust", timeout=900, path=rel)
        add("Rustのテスト", f"cargo test{opt}", "Cargo.toml がある", "Rust", timeout=900, path=rel)
        if any(x.startswith(rel[:-10]) and x.endswith("src/main.rs") for x in files):
            add("Rustのプログラムを起動", f"cargo run{opt}", "src/main.rs がある", "Rust", "起動", 3600, rel)
    for rel in names.get("CMakeLists.txt", []):
        if rel == "CMakeLists.txt" or "CMakeLists.txt" not in files:
            src = _q(rel.rsplit("/", 1)[0]) if "/" in rel else "."
            if sum(x["lang"] == "C/C++" for x in out) < 2:
                add("C++のビルド準備", f"cmake -S {src} -B build", "CMakeLists.txt がある(build フォルダができます)", "C/C++", "準備", 600, rel)
                add("C++のビルド", "cmake --build build", "準備のあとに行う", "C/C++", timeout=1800, path=rel)
    sln = [r for r in files if r.lower().endswith((".sln", ".slnx"))]
    for rel in (sln or [r for r in files if r.lower().endswith(".csproj")])[:3]:
        add("C#のビルド", f"dotnet build {_q(rel)}", f"{rel} がある", "C#", timeout=900, path=rel)
    for rel in [r for r in files if r.lower().endswith(".csproj")][:3]:
        if re.search(r"<OutputType>\s*(?:Win)?Exe", text_of(files[rel])):
            add(f"{Path(rel).stem} を起動", f"dotnet run --project {_q(rel)}", "起動できる形のプロジェクト", "C#", "起動", 3600, rel)
    return out


_LINES = [
    (r"^@?echo\s+off$|^set -[eu]+|^chcp\b|^setlocal|^endlocal|^goto\b|^:\w+$|^exit\b|^fi$|^done$|^then$|^else$|^\)$|^\($", None),
    (r'^@?cd\s+(?:/d\s+)?(.+)$', "このファイルのある場所へ移動する"),
    (r"^(?:set|export)\s+(?:/\w\s+)?\"?(\w+)=(.*?)\"?$", "設定「{0}」を {1} にする"),
    (r"^(?:call\s+)?(\S*activate\S*)$|^source\s+(\S+)", "Pythonの専用環境を使う"),
    (r"^(?:(?:exec|start(?:\s+\"[^\"]*\")?|call)\s+)?\"?(?:py(?:\s+-3[\d.]*)?|python3?|pythonw|%PY\w*%|\$\w*[Pp][Yy]\w*|\"\$\w+\")\"?\s+-m\s+pip\s+install\s+(.+)$", "Pythonの部品を入れる: {0}"),
    (r"^(?:(?:exec|start(?:\s+\"[^\"]*\")?|call)\s+)?\"?(?:py(?:\s+-3[\d.]*)?|python3?|pythonw|%PY\w*%|\$\w*[Pp][Yy]\w*|\"\$\w+\")\"?\s+(?:-[uBOI]\s+)*-m\s+([\w.]+)(.*)$", "Pythonのプログラム {0} を起動する"),
    (r"^(?:(?:exec|start(?:\s+\"[^\"]*\")?|call)\s+)?\"?(?:py(?:\s+-3[\d.]*)?|python3?|pythonw|%PY\w*%|\$\w*[Pp][Yy]\w*|\"\$\w+\")\"?\s+(?:-[uBOI]\s+)*\"?([^\s\"]+\.pyw?)\"?(.*)$", "Pythonのプログラム {0} を起動する"),
    (r"^(?:(?:call|start|exec)\s+)?npm\s+(?:run\s+)?(.+)$", "Node.jsの作業「{0}」を行う"),
    (r"^(?:(?:call|start|exec)\s+)?node\s+\"?([^\s\"]+)\"?(.*)$", "Node.jsのプログラム {0} を起動する"),
    (r"^(?:call|start)\s+\"?([^\s\"]+\.(?:bat|cmd|exe))\"?(.*)$", "別のファイル {0} を動かす"),
    (r"^\"?([^\s\"]+\.exe)\"?(.*)$", "プログラム {0} を動かす"),
    (r"^pause$|^read\b", "キーが押されるまで、画面を開いたまま待つ"),
    (r"^if\b(.*)$", "条件を確かめる: {0}"), (r"^for\b(.*)$", "繰り返す: {0}"),
    (r"^@?echo\b\.?\s*(.*)$", "メッセージを表示する: {0}"),
]


def script_steps(root: Path, p: Path) -> list[dict]:
    """起動用スクリプトの各行の意味。target は、起動される側のファイル。"""
    out = []
    files = {rel_of(root, x) for x in iter_files(root, limit=5000)}
    base = p.parent.relative_to(root).as_posix()
    for n, raw in enumerate(text_of(p).split("\n")):
        x = re.sub(r"\s*(?:>|2>|>>|\|\|).*$", "", raw.strip()).strip()
        if not x or re.match(r"^(?:rem\b|::|#)", x, re.I):
            continue
        text, target = f"コマンドを動かす: {x[:100]}", ""
        for rx, ja in _LINES:
            m = re.match(rx, x, re.I)
            if not m:
                continue
            text = ja
            if ja:
                for k, g in enumerate(m.groups()):
                    text = text.replace(f"{{{k}}}", (g or "").strip()[:80])
                if "プログラム" in ja or "別のファイル" in ja:
                    name = re.sub(r"^(?:%~dp0|\$\w+/|\./|\.\\)", "", m.group(1)).replace("\\", "/")
                    for c in (name, name.replace(".", "/") + "/__main__.py", name.replace(".", "/") + ".py"):
                        for full in (c, f"{base}/{c}"):
                            if full in files and not target:
                                target = full
            break
        if text:
            out.append({"line": n + 1, "text": text, "code": raw.strip()[:200], "target": target})
    return out
