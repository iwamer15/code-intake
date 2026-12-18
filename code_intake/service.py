"""画面とCLIの共通の入口。"""

from __future__ import annotations

import os
import string
import sys
import threading
import uuid
from collections import OrderedDict
from pathlib import Path

from . import extract, planner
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
        self.lock = threading.RLock()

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
        return planner.preview(self._plan(pid)[1], decisions)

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
