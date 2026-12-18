"""画面とCLIの共通の入口。"""

from __future__ import annotations

import base64
import binascii
import difflib
import os
import re
import string
import sys
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

from . import agent, callers, extract, llm, optimize, planner, verify, zipintake
from .errors import IntakeError
from .matching import flatten
from .paths import SKIP_DIRS, iter_files, project_root, rel_of, safe_path
from .sections import language_for
from .store import Change, Store
from .textio import TextDoc, sha256, split_text

MAX_SOURCE = 2_000_000


class Service:
    def __init__(self, store: Store | None = None):
        self.store = store or Store()
        self.plans: OrderedDict[str, tuple[Path, planner.Plan]] = OrderedDict()
        self.bundles: OrderedDict[str, zipintake.Bundle] = OrderedDict()
        self.compares: OrderedDict[str, optimize.Compare] = OrderedDict()
        self.agents: OrderedDict[str, agent.Agent] = OrderedDict()
        self.jobs: OrderedDict[str, tuple[Path, verify.Job]] = OrderedDict()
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
            d["targets"] = self.suggest(root, b.code, b.path_hint, b.language) if b.language not in (
                "diff", "patch") else []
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
        lang = language_for("x.py") if language in ("python", "") else None
        want: dict[str, float] = {}
        if lang:
            secs, _, err = lang.split(split_text(code), incoming=True)
            if not err:
                weights = {"function": 1, "method": 1, "class": 1, "constant": .5}
                for s in flatten(secs):
                    if s.kind in weights and s.name not in ("__init__", "main"):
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
            if want and language_for(rel):
                try:
                    if p.stat().st_size > MAX_SOURCE:
                        continue
                    secs, _, _ = lang.split(TextDoc.from_bytes(p.read_bytes()).lines)
                except (OSError, IntakeError):
                    continue
                flat = list(flatten(secs))
                keys = {s.key for s in flat}
                names = {s.name for s in flat if s.kind == "method"}
                hit = [k for k in want if k in keys]
                loose = [k for k in want if k not in keys and "." not in k and k in names]
                part = (sum(want[k] for k in hit) + .6 * sum(want[k] for k in loose)) / sum(want.values())
                if part:
                    score = max(score, .95 * part) if not score else min(1.0, score + .3 * part)
                    shown = ", ".join((hit + loose)[:4])
                    basis.append(f"同じ名前がある: {shown}" + ("ほか" if len(hit + loose) > 4 else ""))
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

    def plan(self, project: str, path: str, code: str, mode: str = "sections") -> dict:
        root = project_root(project)
        if mode not in ("sections", "file"):
            raise IntakeError("照合の方法が正しくありません。")
        return self.keep(root, planner.build_plan(root, path.strip(), code, mode))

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
            if not language_for(path):
                continue
            try:
                new = TextDoc.from_bytes(after)
                old = TextDoc.from_bytes(before) if before is not None else None
            except IntakeError:
                continue
            if old:
                calls += callers.find_callers(root, path, callers.changed_symbols(old.lines, new.lines))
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
        aid = self.store.apply(root, [ch], label or f"{ch.path} に適用")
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
            raise IntakeError("まだ適用できません。\n" + "\n".join(problems), "unresolved", problems)
        if not changes:
            raise IntakeError("適用するファイルを選んでください。", "nothing")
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
        return {"apply": self.store.apply(b.root, changes, f"ZIPから{len(changes)}件を適用"),
                "path": f"{len(changes)}件のファイル"}

    # ---- 検証 ----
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

    def run(self, project: str, name: str) -> dict:
        """利用者が登録したコマンドだけを、明示の操作で実行する。"""
        root = project_root(project)
        c = self.command(root, name)
        with self.lock:
            if any(j.status == "running" and r == root for r, j in self.jobs.values()):
                raise IntakeError("ほかの検証を実行中です。", "busy")
            job = verify.Job(c["command"], root, c["timeout"])
            self.jobs[job.id] = (root, job)
            while len(self.jobs) > 20:
                self.jobs.popitem(last=False)
        return job.to_dict()

    def _job(self, jid: str):
        if jid not in self.jobs:
            raise IntakeError("実行の記録がありません。", "missing")
        return self.jobs[jid]

    def job(self, jid: str) -> dict:
        return self._job(jid)[1].to_dict()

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
            plan.infos.insert(0, "最適化の差分です。機能の変更とは別に適用してください。変わるのはimportの行だけです。")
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
