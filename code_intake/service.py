"""画面とCLIの共通の入口。"""

from __future__ import annotations

import base64
import binascii
import difflib
import os
import re
import shutil
import string
import sys
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

from . import agent, ask, native, callers, explain, extract, flow, launch, llm, optimize, planner, verify, zipintake
from .errors import IntakeError
from .matching import flatten
from .paths import SKIP_DIRS, iter_files, project_root, rel_of, safe_path
from .languages import by_name, guess, language_for, zone_for
from .store import Change, Store
from .textio import TextDoc, sha256, split_text

MAX_SOURCE = 2_000_000
SHELL = ("bash", "sh", "shell", "console", "powershell", "ps1", "cmd", "bat", "batch", "terminal", "text", "plaintext")


# 記録用の写しで先に動かす、ビルドらしいコマンド
_BUILD = re.compile(r"(?:^|[\s/\\])(?:cmake|make|mingw32-make|nmake|ninja|msbuild|devenv|cl|g\+\+|gcc|clang\+\+|clang|meson)(?:\.exe)?\b"
                    r"|\bcargo\s+build\b|\bbuild\.(?:bat|cmd|sh)\b", re.I)
# それだけでビルドから実行まで行うもの
_SELF_BUILD = re.compile(r"\bcargo\s+(?:run|test|bench)\b", re.I)


class Service:
    def __init__(self, store: Store | None = None):
        self.store = store or Store()
        self.plans: OrderedDict[str, tuple[Path, planner.Plan]] = OrderedDict()
        self.bundles: OrderedDict[str, zipintake.Bundle] = OrderedDict()
        self.compares: OrderedDict[str, optimize.Compare] = OrderedDict()
        self.agents: OrderedDict[str, agent.Agent] = OrderedDict()
        self.jobs: OrderedDict[str, tuple[Path, verify.Job]] = OrderedDict()
        self.projects: OrderedDict[Path, flow.Project] = OrderedDict()
        self.lock = threading.RLock()

    def close(self):
        for a in list(self.agents.values()):
            a.stop()
        for c in list(self.compares.values()):
            c.stop()
        for _, job in list(self.jobs.values()):
            job.stop()

    # ---- プロジェクト ----
    def browse(self, path: str = "") -> dict:
        """画面でフォルダを選ぶための一覧。ファイルの中身は読まない。"""
        if not path:
            here = Path.home()
        else:
            here = Path(path)
            if not here.is_absolute() or not here.is_dir():
                raise IntakeError("フォルダが見つかりません。", "project")
        dirs = []
        try:
            for e in os.scandir(here):
                try:
                    if e.is_dir() and not e.name.startswith(".") and e.name not in SKIP_DIRS:
                        dirs.append(e.name)
                except OSError:
                    continue
        except OSError:
            raise IntakeError("このフォルダは開けません。", "project") from None
        drives = []
        if sys.platform == "win32":
            drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
        return {"path": str(here), "parent": str(here.parent) if here.parent != here else "",
                "dirs": sorted(dirs, key=str.lower), "drives": drives,
                "sep": os.sep}

    def open_project(self, path: str) -> dict:
        root = project_root(path)
        recent = [str(root)] + [p for p in self.store.get("recent", []) if p != str(root)]
        self.store.put("recent", recent[:8])
        return {"path": str(root), "name": root.name,
                "files": [rel_of(root, p) for p in iter_files(root, limit=5000)]}

    def sample(self) -> dict:
        """同梱のサンプルを作業用の場所に複製して開く。元のサンプルは変えない。"""
        src = Path(__file__).resolve().parent.parent / "samples"
        dst = self.store.home / "sample" / "cae-demo"
        if not (src / "cae-demo").is_dir():
            raise IntakeError("サンプルが見つかりません。", "missing")
        if not dst.exists():
            shutil.copytree(src / "cae-demo", dst)
        r = self.open_project(str(dst))
        reply = src / "copilot-reply.md"
        return {**r, "reply": reply.read_text("utf-8") if reply.is_file() else ""}

    def recent(self) -> list[str]:
        return [p for p in self.store.get("recent", []) if Path(p).is_dir()]

    # ---- 入力と照合 ----
    def intake(self, project: str, text: str, filename: str = "") -> dict:
        root = project_root(project)
        blocks = extract.extract_blocks(text, filename)
        if not blocks:
            raise IntakeError("コードが見つかりません。", "empty")
        out = []
        for b in blocks:
            d = b.to_dict()
            lang = by_name(b.language)
            d["label"] = lang.label if lang else b.language
            d["usage"] = b.language in SHELL    # 実行方法の説明。ファイルとしては扱わない
            d["targets"] = self.suggest(root, b.code, b.path_hint, b.language) if b.language not in (
                "diff", "patch", *SHELL) or b.path_hint else []
            # 1つに絞れるときだけ最初から選んでおく
            t = d["targets"]
            clear = t and t[0]["score"] >= .5 and (len(t) == 1 or t[0]["score"] - t[1]["score"] >= .25)
            d["target"] = t[0]["path"] if clear else ""
            out.append(d)
        return {"blocks": out}

    def suggest(self, root: Path, code: str, hint: str = "", language: str = "python") -> list[dict]:
        """名前の一致とファイル名から、置き場所のファイルを順位づけする。"""
        hint = hint.replace("\\", "/").strip("/")
        while hint.startswith("./"):
            hint = hint[2:]
        lang = by_name(language) or (guess(code) if not language else None)
        want: dict[str, float] = {}
        if lang:
            secs, _, err = lang.split(split_text(code), incoming=True)
            if not err:
                weights = {"function": 1, "method": 1, "class": 1, "constant": .5, "property": .7, "rule": 1,
                           "element": 1, "call": 1}
                for s in flatten(secs):
                    if s.kind in weights and s.name and s.name not in ("__init__", "main", "html", "body", "*"):
                        want[s.key] = weights[s.kind]
        out = []
        for p in iter_files(root):
            rel = rel_of(root, p)
            score, basis = 0.0, []
            if hint:
                if rel.lower() == hint.lower():
                    score, basis = 1.0, ["パスが一致"]
                elif rel.lower().endswith("/" + hint.lower()) or hint.lower().endswith("/" + rel.lower()):
                    score, basis = .7, ["パスの末尾が一致"]
                elif p.name.lower() == hint.rsplit("/", 1)[-1].lower():
                    score, basis = .5, ["ファイル名が一致"]
            other = language_for(rel) if want else None
            zone = zone_for(other, lang)
            if other and (other.family == lang.family or zone):
                try:
                    if p.stat().st_size > MAX_SOURCE:
                        continue
                    lines = TextDoc.from_bytes(p.read_bytes()).lines
                    secs, _, _ = other.split(lines, zone=zone) if zone else other.split(lines)
                except (OSError, IntakeError):
                    continue
                flat = list(flatten(secs))
                keys = {s.key for s in flat}
                names = {s.name for s in flat if s.kind in ("method", "property") or s.parent and s.kind == "function"}
                hit = [k for k in want if k in keys]
                loose = [k for k in want if k not in keys and "." not in k and k in names]
                part = (sum(want[k] for k in hit) + .6 * sum(want[k] for k in loose)) / sum(want.values())
                if part:
                    score = max(score, .95 * part) if not score else min(1.0, score + .3 * part)
                    shown = ", ".join((hit + loose)[:4])
                    basis.append(f"同じ名前がある: {shown}" + ("ほか" if len(hit + loose) > 4 else ""))
            if score and language_for(rel) is not None and lang is not None and not (
                    language_for(rel).family == lang.family or zone_for(language_for(rel), lang)):
                score *= .5      # 名前は近くても、言語が違う
            if score:
                out.append({"path": rel, "score": round(score, 2), "basis": "、".join(basis), "exists": True})
        out.sort(key=lambda x: (-x["score"], x["path"]))
        if hint and not any(x["path"].lower() == hint.lower() for x in out):
            try:
                safe_path(root, hint)
                out.append({"path": hint, "score": .4, "basis": "コードに書かれたパス(新規作成)", "exists": False})
            except IntakeError:
                pass
        return out[:8]

    def plan(self, project: str, path: str, code: str, mode: str = "sections", language: str = "") -> dict:
        root = project_root(project)
        if mode not in ("sections", "file"):
            raise IntakeError("照合の方法が正しくありません。")
        return self.keep(root, planner.build_plan(root, path.strip(), code, mode, by_name(language)))

    def plan_many(self, project: str, parts: list) -> dict:
        """回答の中の複数のコードを、ファイルごとにまとめて照合する。失敗は1件ずつ返す。"""
        groups: OrderedDict[tuple, list] = OrderedDict()
        root = project_root(project)
        for x in parts:
            if not isinstance(x, dict) or not all(isinstance(x.get(k), str) for k in ("path", "code")):
                raise IntakeError("入力が正しくありません。", "input")
            path = x["path"].strip().replace("\\", "/")
            target = language_for(path)
            lang = by_name(x.get("language", ""))
            # 同じHTMLに入れるJavaScriptとCSSは、行き先が別なので別々に扱う
            groups.setdefault((path.lower(), zone_for(target, lang)), []).append({**x, "path": path, "lang": lang})
        out, seen = [], {}
        for (key, zone), items in groups.items():
            entry = {"path": items[0]["path"], "blocks": [x.get("index", 0) for x in items]}
            try:
                if not key:
                    raise IntakeError("置き場所のファイルを選んでください。", "path")
                if key in seen:
                    raise IntakeError(f"{items[0]['path']} への変更が2種類あります。先の分を反映してから、もう一度読み込んでください。", "twice")
                mode = "file" if any(x.get("mode") == "file" for x in items) else "sections"
                if mode == "file" and len(items) > 1:
                    raise IntakeError("同じファイルに複数のコードがあるときは、全体の置き換えはできません。", "twice")
                code = "\n\n".join(x["code"].rstrip("\r\n") for x in items) + "\n"
                seen[key] = True
                entry["plan"] = self.keep(root, planner.build_plan(root, items[0]["path"], code, mode, items[0]["lang"]))
            except IntakeError as e:
                entry["error"], entry["code"] = e.message, e.code
            out.append(entry)
        return {"files": out}

    def _many(self, items: list) -> tuple[Path, list[tuple]]:
        if not items:
            raise IntakeError("反映するものがありません。", "nothing")
        roots, out, problems = set(), [], []
        for x in items:
            if not isinstance(x, dict) or not isinstance(x.get("plan"), str) or not isinstance(x.get("decisions", {}), dict):
                raise IntakeError("入力が正しくありません。", "input")
            root, p = self._plan(x["plan"])
            roots.add(root)
            try:
                out.append((p, x.get("decisions", {}), planner.compose(p, x.get("decisions", {}))))
            except IntakeError as e:
                if e.code == "nothing":
                    continue                # 全部を却下したファイル
                problems.append(f"{p.path}: {e.message}")
        if problems:
            raise IntakeError("\n".join(problems), "unresolved", problems)
        if not out:
            raise IntakeError("「使う」にした変更がありません。", "nothing")
        if len(roots) != 1:
            raise IntakeError("別のプロジェクトの計画が混ざっています。", "stale")
        return roots.pop(), out

    @staticmethod
    def _key(changes) -> str:
        return sha256(repr([(p.path, p.base_sha, sha256(data)) for p, _, data in changes]).encode())

    def preview_many(self, items: list) -> dict:
        """複数のファイルの仕上がりと、処理の流れの変化。書き込みはしない。"""
        root, changes = self._many(items)
        files = [{"path": p.path, "exists": p.exists,
                  "rows": planner.diff_rows(p.doc.lines, TextDoc.from_bytes(data).lines, context=3)}
                 for p, _, data in changes]
        trio = [(p.path, p.doc.raw if p.exists else None, data) for p, _, data in changes]
        return {"sha": self._key(changes), "files": files, **self._impact(root, trio, [c[0] for c in trio]),
                "flow": explain.compare(trio)}

    def apply_many(self, items: list, sha: str, label: str = "") -> dict:
        """まとめて1回の適用にする。取り消しも1回で済む。"""
        root, changes = self._many(items)
        if self._key(changes) != sha:
            raise IntakeError("確認した内容と選択が変わっています。もう一度確認してください。", "stale")
        names = [p.path for p, _, _ in changes]
        aid = self.store.apply(root, [Change(p.path, p.base_sha, data) for p, _, data in changes],
                               label or (f"{names[0]} に反映" if len(names) == 1 else f"{names[0]} ほか{len(names) - 1}件に反映"))
        with self.lock:
            for x in items:
                self.plans.pop(x["plan"], None)
        return {"apply": aid, "paths": names}

    def keep(self, root: Path, p: planner.Plan) -> dict:
        pid = uuid.uuid4().hex
        with self.lock:
            self.plans[pid] = (root, p)
            while len(self.plans) > 200:
                self.plans.popitem(last=False)
        return {"plan": pid, **p.to_dict()}

    def _plan(self, pid: str):
        with self.lock:
            if pid not in self.plans:
                raise IntakeError("計画が見つかりません。読み込み直してください。", "stale")
            return self.plans[pid]

    def preview(self, pid: str, decisions: dict) -> dict:
        root, p = self._plan(pid)
        r = planner.preview(p, decisions)
        data = planner.compose(p, decisions)
        r.update(self._impact(root, [(p.path, p.doc.raw if p.exists else None, data)]))
        return r

    @staticmethod
    def _impact(root: Path, changes: list[tuple[str, bytes | None, bytes]], extra: list[str] = ()) -> dict:
        """呼び出し元と、未審査の可能性があるimport。"""
        calls, imports = [], []
        for path, before, after in changes:
            lang = language_for(path)
            if not lang:
                continue
            try:
                new = TextDoc.from_bytes(after)
                old = TextDoc.from_bytes(before) if before is not None else None
            except IntakeError:
                continue
            if old:
                symbols = callers.changed_symbols(old.lines, new.lines, lang)
                calls += (callers.find_callers if lang.name == "python" else callers.find_mentions)(root, path, symbols)
            if lang.name != "python":
                imports += [{"path": path, **x} for x in callers.unknown_packages(root, lang, new.lines, path, extra)]
                continue
            imports += [{"path": path, **x} for x in callers.unknown_imports(root, new.text, extra)]
        return {"callers": calls[:300], "imports": imports}

    def change(self, pid: str, decisions: dict, preview_sha: str | None) -> tuple[Path, Change]:
        root, p = self._plan(pid)
        data = planner.compose(p, decisions)
        if preview_sha is not None and sha256(data) != preview_sha:
            raise IntakeError("確認した内容と選択が変わっています。もう一度確認してください。", "stale")
        return root, Change(p.path, p.base_sha, data)

    def apply(self, pid: str, decisions: dict, preview_sha: str | None, label: str = "") -> dict:
        root, ch = self.change(pid, decisions, preview_sha)
        aid = self.store.apply(root, [ch], label or f"{ch.path} に反映")
        with self.lock:
            self.plans.pop(pid, None)
        return {"apply": aid, "path": ch.path}

    def undo(self, aid: int, force: bool = False) -> dict:
        return {"undo": self.store.undo(aid, force)}

    def history(self, project: str = "") -> dict:
        return {"items": self.store.history(project_root(project) if project else None)}

    # ---- ZIP ----
    def zip_open(self, project: str, data: str) -> dict:
        root = project_root(project)
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise IntakeError("ZIPを読み込めません。", "zip") from None
        b = zipintake.unpack(raw, self.store.home, root)
        with self.lock:
            self.bundles[b.id] = b
            while len(self.bundles) > zipintake.KEEP:
                self.bundles.popitem(last=False)
        maps = zipintake.suggest_mapping(b)
        return {"zip": b.id, "count": len(b.names), "skipped": b.skipped, "mappings": maps,
                **self.zip_classify(b.id, maps[0]["strip"], maps[0]["dest"])}

    def _bundle(self, zid: str) -> zipintake.Bundle:
        with self.lock:
            if zid not in self.bundles or not self.bundles[zid].folder.is_dir():
                raise IntakeError("ZIPの情報がありません。読み込み直してください。", "stale")
            return self.bundles[zid]

    def zip_classify(self, zid: str, strip: int, dest: str) -> dict:
        b = self._bundle(zid)
        zipintake.classify(b, strip, dest)
        return {"strip": strip, "dest": dest, "deletes": sorted(b.deletes), "entries": [
            {"path": e.path, "source": e.source, "status": e.status, "binary": e.binary, "note": e.note}
            for e in b.entries.values()]}

    def zip_plan(self, zid: str, path: str, mode: str) -> dict:
        b = self._bundle(zid)
        e = b.entries.get(path)
        if not e:
            raise IntakeError("ZIPの中に見つかりません。", "missing")
        if e.binary:
            raise IntakeError("バイナリファイルのため、差分を表示できません。", "binary")
        p = planner.build_plan(b.root, path, TextDoc.from_bytes(b.read(e.source)).text, mode)
        if p.base_sha != e.before_sha:
            raise IntakeError(f"{path} が変更されています。ZIPを読み込み直してください。", "changed")
        return self.keep(b.root, p)

    def _zip_changes(self, b, items: list, deletes: list) -> list[Change]:
        changes, problems = [], []
        for it in items:
            if not isinstance(it, dict) or it.get("path") not in b.entries:
                raise IntakeError("選択が正しくありません。", "input")
            e = b.entries[it["path"]]
            target = safe_path(b.root, e.path)
            if (sha256(target.read_bytes()) if target.is_file() else None) != e.before_sha:
                raise IntakeError(f"確認した後に {e.path} が変更されています。ZIPを読み込み直してください。", "changed")
            try:
                if it.get("plan"):
                    root, ch = self.change(it["plan"], it.get("decisions") or {}, None)
                    if root != b.root or ch.path != e.path:
                        raise IntakeError("選択が正しくありません。", "input")
                elif e.binary:
                    ch = Change(e.path, e.before_sha, b.read(e.source))
                else:
                    raw = b.read(e.source)
                    if not raw.strip():   # 空の __init__.py など
                        ch = Change(e.path, e.before_sha, raw)
                    else:
                        p = planner.build_plan(b.root, e.path, TextDoc.from_bytes(raw).text, "file")
                        data = planner.compose(p, {})
                        # 新規ファイルは受け取ったバイト列のまま置く
                        ch = Change(e.path, e.before_sha, data if e.before_sha else raw)
                changes.append(ch)
            except IntakeError as x:
                problems.append(f"{e.path}: {x.message}")
        for d in deletes:
            if d not in b.deletes:
                raise IntakeError("削除の選択が正しくありません。", "input")
            changes.append(Change(d, b.deletes[d], None))
        if problems:
            raise IntakeError("まだ反映できません。\n" + "\n".join(problems), "unresolved", problems)
        if not changes:
            raise IntakeError("反映するファイルを選んでください。", "nothing")
        return changes

    def zip_preview(self, zid: str, items: list, deletes: list) -> dict:
        b = self._bundle(zid)
        changes = self._zip_changes(b, items, deletes)
        olds = [(c.path, safe_path(b.root, c.path).read_bytes() if c.before_sha else None, c.data)
                for c in changes if c.data is not None]
        key = sha256(repr([(c.path, c.before_sha, c.data and sha256(c.data)) for c in changes]).encode())
        files = []
        for path, old, new in olds:
            rows = []
            if zipintake.is_text(new) and (old is None or zipintake.is_text(old)):
                rows = planner.diff_rows(TextDoc.from_bytes(old or b"").lines, TextDoc.from_bytes(new).lines, context=3)
            files.append({"path": path, "rows": rows[:2000], "cut": len(rows) > 2000})
        return {"sha": key, "files": files, "deletes": deletes,
                **self._impact(b.root, olds, [c.path for c in changes])}

    def zip_apply(self, zid: str, items: list, deletes: list, sha: str) -> dict:
        b = self._bundle(zid)
        changes = self._zip_changes(b, items, deletes)
        key = sha256(repr([(c.path, c.before_sha, c.data and sha256(c.data)) for c in changes]).encode())
        if key != sha:
            raise IntakeError("確認した内容と選択が変わっています。もう一度確認してください。", "stale")
        return {"apply": self.store.apply(b.root, changes, f"ZIPから{len(changes)}件を反映"),
                "path": f"{len(changes)}件のファイル"}

    # ---- 処理の流れ ----
    def _flow(self, project: str) -> flow.Project:
        root = project_root(project)
        with self.lock:
            p = self.projects.setdefault(root, flow.Project(root))
            self.projects.move_to_end(root)
            while len(self.projects) > 3:
                self.projects.popitem(last=False)
        return p.refresh()

    def flow(self, project: str) -> dict:
        return self._flow(project).overview()

    def flow_story(self, project: str, entry: str) -> dict:
        return self._flow(project).story(entry)

    def flow_detail(self, project: str, fid: str) -> dict:
        return self._flow(project).detail(fid)

    # ---- 依頼文 ----
    def ask_info(self, project: str) -> dict:
        root = project_root(project)
        return {"kinds": [{"id": k, "label": v[0]} for k, v in ask.KINDS.items()], "notes": self.store.get(f"notes:{root}", ""),
                "limit": self.store.get("ask_limit", 8000)}

    def ask_outline(self, project: str, path: str) -> dict:
        return ask.outline(project_root(project), path)

    def ask_build(self, project: str, kind: str, task: str, notes: str, files: list, limit: int) -> dict:
        root = project_root(project)
        if limit and not 1000 <= limit <= 1_000_000:
            raise IntakeError("1回に貼る長さは、1000文字以上にしてください(0なら分けません)。", "input")
        r = ask.build(root, kind, task, notes, files, limit)
        self.store.put(f"notes:{root}", notes)
        self.store.put("ask_limit", limit)
        return r

    # ---- 検証 ----
    def suggest_commands(self, project: str) -> dict:
        """このプロジェクトで使えそうなコマンド。登録するまで実行はできない。"""
        have = {c["command"] for c in self.commands(project)}
        return {"items": [c for c in launch.commands(project_root(project)) if c["command"] not in have]}

    def syntax(self, project: str) -> dict:
        return verify.syntax_report(project_root(project))

    def commands(self, project: str) -> list[dict]:
        return self.store.get(f"commands:{project_root(project)}", [])

    def save_commands(self, project: str, items: list) -> dict:
        root = project_root(project)
        out = []
        for x in items:
            if not isinstance(x, dict) or not all(isinstance(x.get(k), str) and x[k].strip() for k in ("name", "command")):
                raise IntakeError("名前とコマンドを入れてください。", "input")
            t = x.get("timeout", 60)
            if type(t) not in (int, float) or not 1 <= t <= verify.MAX_TIMEOUT:
                raise IntakeError(f"制限時間は1〜{verify.MAX_TIMEOUT}秒にしてください。", "input")
            verify.argv_of(x["command"])
            out.append({"name": x["name"].strip(), "command": x["command"].strip(), "timeout": t})
        if len({x["name"] for x in out}) != len(out):
            raise IntakeError("同じ名前のコマンドがあります。", "input")
        self.store.put(f"commands:{root}", out)
        return {"items": out}

    def command(self, root: Path, name: str) -> dict:
        c = next((x for x in self.commands(str(root)) if x["name"] == name), None)
        if not c:
            raise IntakeError("登録されていないコマンドです。", "command")
        return c

    def trace_plan(self, project: str, name: str) -> dict:
        """C++ / Rust を記録するときの段取り。先に動かすビルドの候補と、前回選んだもの。"""
        root = project_root(project)
        c = self.command(root, name)
        found = native.has_native(root)
        items = [x for x in self.commands(str(root)) if x["name"] != name]
        kept = self.store.get(f"trace_before:{root}", {}).get(name)
        guess = [x["name"] for x in items if _BUILD.search(x["command"]) or "ビルド" in x["name"]]
        return {"native": found, "self_build": bool(_SELF_BUILD.search(c["command"])),
                "candidates": [{"name": x["name"], "command": x["command"], "build": x["name"] in guess} for x in items],
                "before": [n for n in kept if any(x["name"] == n for x in items)] if kept is not None
                else ([] if _SELF_BUILD.search(c["command"]) else guess),
                "copy": str(native.copy_root(self.store.home, root))}

    def run(self, project: str, name: str, trace: bool = False, before: list | None = None, record_native: bool = False) -> dict:
        """利用者が登録したコマンドだけを、明示の操作で実行する。trace なら、どの処理が動いたかも記録する。
        record_native なら、記録用の写しに C++ / Rust の計測を入れ、before のコマンドでビルドしてから写しの中で動かす。"""
        root = project_root(project)
        c = self.command(root, name)
        steps, cwd, sites, info = [], root, None, None
        if record_native:
            for n in before or []:
                b = self.command(root, n)
                steps.append((b["name"], b["command"], b["timeout"]))
            saved = self.store.get(f"trace_before:{root}", {})
            saved[name] = [s[0] for s in steps]
            self.store.put(f"trace_before:{root}", saved)
        with self.lock:
            if any(j.status == "running" and r == root for r, j in self.jobs.values()):
                raise IntakeError("ほかの検証を実行中です。", "busy")
            if record_native:
                cwd = native.copy_root(self.store.home, root)
                try:
                    info = native.sync(root, cwd)
                except OSError as e:
                    raise IntakeError(f"記録用の写しを作れません: {e}", "trace") from None
                sites = native.load_sites(cwd)
            job = verify.Job(c["command"], cwd, c["timeout"], trace or record_native, steps, sites)
            job.name, job.copy = c["name"], (str(cwd) if record_native else "")
            self.jobs[job.id] = (root, job)
            while len(self.jobs) > 20:
                self.jobs.popitem(last=False)
        d = job.to_dict()
        if info:
            d["copy"] = info
        return d

    def _job(self, jid: str):
        if jid not in self.jobs:
            raise IntakeError("実行の記録がありません。", "missing")
        return self.jobs[jid]

    def job(self, jid: str) -> dict:
        root, job = self._job(jid)
        d = job.to_dict()
        if d["traced"] and d["status"] != "running" and not getattr(job, "saved", False):
            snap = job.trace()
            if snap and d["status"] == "ok":
                snap = {**snap, "exc": None}      # 正常に終わったなら、途中の panic は受け止められている
            if snap:      # 最後の実行の記録として残す。流れの画面で重ねて表示する
                self.store.put(f"trace:{root}", {"name": job.name, "status": d["status"], "seconds": d["seconds"],
                                                  "at": time.time(), "snap": snap, "copy": job.copy})
            job.saved = True
        if d["status"] != "running":
            d["recorded"] = bool(d["traced"] and job.trace())     # 書き出す前に止まると、記録は残らない
        if d["stack"]:    # いま動いている処理を、流れの画面と同じ言葉で示す
            p = self.projects.get(root)
            if p:
                d["now"] = p.overlay({"fn": [[r[0], r[1], r[2], 1, 0, 0] + (["native"] if len(r) > 4 else [])
                                             for r in d["stack"] if len(r) >= 3]})["funcs"]
                d["now"] = [{"id": k, **p.brief(k)} for k in d["now"]]
            if not d.get("now"):      # まだ流れを読んでいない。待たせずに、コードの中の名前で示す
                d["now"] = [{"id": f"{r[0]}#{r[2]}", "name": r[2], "qualname": r[2], "path": r[0], "line": r[1], "kind": "function",
                             "doc": "", "gloss": ""} for r in d["stack"] if len(r) >= 3 and not str(r[2]).startswith("<")]
        return d

    def flow_run(self, project: str) -> dict:
        """最後に記録した実行を、今のコードの処理に対応づける。"""
        root = project_root(project)
        rec = self.store.get(f"trace:{root}")
        if not rec:
            return {"run": None}
        p = self._flow(project)
        o = p.overlay(rec["snap"])
        changed = [u.path for u in p.units.values() if (root / u.path).exists() and (root / u.path).stat().st_mtime > rec["at"]]
        exc = rec["snap"].get("exc")
        return {"run": {"name": rec["name"], "status": rec["status"], "seconds": rec["seconds"], "at": rec["at"], "lang": rec["snap"].get("lang"),
                        "changed": changed[:20], "error": exc, "copy": rec.get("copy", ""),
                        "entry": p.ran_entry(o["funcs"], rec["snap"].get("main") or ""), **o}}

    def forget_run(self, project: str) -> dict:
        root = project_root(project)
        rec = self.store.get(f"trace:{root}")
        if rec:
            self.store.put(f"trace_gone:{root}", rec)     # 「元に戻す」のために、直前の1回分だけ残す
        self.store.put(f"trace:{root}", None)
        return {"ok": True}

    def restore_run(self, project: str) -> dict:
        """消した実行の記録を戻す。その後に新しく記録していたら、上書きしない。"""
        root = project_root(project)
        rec = self.store.get(f"trace_gone:{root}")
        if not rec:
            raise IntakeError("戻せる記録がありません。", "missing")
        if self.store.get(f"trace:{root}"):
            raise IntakeError("新しい実行の記録があるため、戻しませんでした。", "busy")
        self.store.put(f"trace:{root}", rec)
        self.store.put(f"trace_gone:{root}", None)
        return {"ok": True}

    def stop(self, jid: str) -> dict:
        job = self._job(jid)[1]
        job.stop()
        return job.to_dict()

    def ai_message(self, jid: str) -> dict:
        root, job = self._job(jid)
        d = job.to_dict()
        changed = []
        last = next((x for x in self.store.history(root, 1) if x["status"] == "applied"), None)
        if last:
            for f in self.store.files_of(last["id"])[1][:10]:
                try:
                    a, b = (TextDoc.from_bytes(f[k] or b"").lines for k in ("before", "after"))
                except IntakeError:
                    continue
                changed.append((f["path"], "\n".join(difflib.unified_diff(a, b, "変更前", "変更後", lineterm=""))))
        return {"text": verify.ai_message(root, d["command"], d["status"], d["log"], changed)}

    # ---- 最適化 ----
    def optimize(self, project: str, path: str) -> dict:
        root = project_root(project)
        r = optimize.analyze(root, path)
        fixed = r.pop("fixed")
        if fixed is not None:
            plan = planner.build_plan(root, path, fixed, "file")
            plan.infos.insert(0, "使っていないimportを消す変更です。機能の変更とは別に反映してください。変わるのはimportの行だけです。")
            plan.items[0].warnings = []
            r["plan"] = self.keep(root, plan)
        return r

    def compare(self, pid: str, decisions: dict, name: str, repeat: int = 3) -> dict:
        """変更の前後で、登録したコマンドの出力と実行時間を比べる。プロジェクト自体には書かない。"""
        root, ch = self.change(pid, decisions, None)
        c = self.command(root, name)
        cmp = optimize.Compare(self.store.home, root, ch, c["command"], c["timeout"], repeat)
        with self.lock:
            self.compares[cmp.id] = cmp
            while len(self.compares) > 10:
                self.compares.popitem(last=False)
        return cmp.to_dict()

    def _compare(self, cid: str):
        if cid not in self.compares:
            raise IntakeError("比較の記録がありません。", "missing")
        return self.compares[cid]

    def compare_status(self, cid: str) -> dict:
        return self._compare(cid).to_dict()

    def compare_stop(self, cid: str) -> dict:
        c = self._compare(cid)
        c.stop()
        return c.to_dict()

    # ---- LLM接続 ----
    def llm_settings(self) -> dict:
        return self.store.get("llm", {}) or {}

    def save_llm(self, s: dict) -> dict:
        clean = {k: str(s.get(k, "")).strip() for k in ("url", "model", "key_env")}
        if clean["url"]:
            llm.OpenAICompatible(clean["url"], clean["model"], clean["key_env"])
        if clean["key_env"] and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", clean["key_env"]):
            raise IntakeError("環境変数の名前が正しくありません。", "input")
        self.store.put("llm", clean if clean["url"] else {})
        return self.llm_info()

    def llm_info(self) -> dict:
        s = self.llm_settings()
        host = urlsplit(s["url"]).hostname if s.get("url") else ""
        return {**s, "connected": bool(s.get("url")), "local": llm.is_local(host) if host else True}

    def agent_start(self, project: str, task: str, max_steps: int = 10) -> dict:
        root = project_root(project)
        if not task.strip():
            raise IntakeError("頼みたいことを書いてください。", "input")
        client = llm.from_settings(self.llm_settings())
        if type(client) is llm.LLM:
            client.complete([])
        a = agent.Agent(self, root, client, task, max_steps)
        with self.lock:
            self.agents[a.id] = a
            while len(self.agents) > 10:
                self.agents.popitem(last=False)[1].stop()
        return a.to_dict()

    def _agent(self, aid: str) -> agent.Agent:
        if aid not in self.agents:
            raise IntakeError("AIの作業が見つかりません。", "missing")
        return self.agents[aid]

    def agent_status(self, aid: str) -> dict:
        return self._agent(aid).to_dict()

    def agent_approve(self, aid: str, pid: str, decisions: dict, sha: str | None) -> dict:
        a = self._agent(aid)
        a.approve(pid, decisions, sha)
        return a.to_dict()

    def agent_reject(self, aid: str, pid: str, reason: str) -> dict:
        a = self._agent(aid)
        a.reject(pid, reason)
        return a.to_dict()

    def agent_stop(self, aid: str) -> dict:
        a = self._agent(aid)
        a.stop()
        return a.to_dict()
