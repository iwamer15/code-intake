"""復元点、履歴、設定。対象プロジェクトの外(既定ではツールの work フォルダ)に置く。"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .errors import IntakeError
from .paths import safe_path
from .textio import sha256

_SCHEMA = """
CREATE TABLE IF NOT EXISTS applies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, created TEXT NOT NULL,
  label TEXT NOT NULL, status TEXT NOT NULL, undo_of INTEGER, new_dirs TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS files(
  apply_id INTEGER NOT NULL REFERENCES applies(id), path TEXT NOT NULL,
  before BLOB, after BLOB, PRIMARY KEY(apply_id, path));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def default_home() -> Path:
    env = os.environ.get("CODE_INTAKE_HOME")
    return Path(env).expanduser() if env else Path(__file__).resolve().parent.parent / "work"


@dataclass
class Change:
    """1ファイルの書き込み。before_sha が None なら新規、data が None なら削除。"""
    path: str
    before_sha: str | None
    data: bytes | None


def _read(p: Path) -> bytes | None:
    try:
        return p.read_bytes()
    except FileNotFoundError:
        return None


def _sha(data: bytes | None) -> str | None:
    return None if data is None else sha256(data)


def _write(p: Path, data: bytes | None):
    """途中で止まっても壊れないよう、別名で書いてから入れ替える。"""
    if data is None:
        p.unlink(missing_ok=True)
        return
    mode = stat.S_IMODE(p.stat().st_mode) if p.exists() else None
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".intake-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is None:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Store:
    def __init__(self, home: Path | None = None):
        self.home = Path(home or default_home())
        self.home.mkdir(parents=True, exist_ok=True)
        self.db = self.home / "intake.db"
        self.lock = threading.RLock()
        with self._open() as c:
            c.executescript(_SCHEMA)

    @contextmanager
    def _open(self):
        c = sqlite3.connect(self.db, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    # ---- 設定 ----
    def get(self, key: str, default=None):
        with self._open() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value):
        with self._open() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",
                      (key, json.dumps(value, ensure_ascii=False)))

    # ---- 適用と取り消し ----
    def apply(self, root: Path, changes: list[Change], label: str, undo_of: int | None = None) -> int:
        """全ファイルを確かめ、復元点を保存してから書く。失敗したら書いた分を戻す。"""
        if not changes:
            raise IntakeError("書き込むものがありません。", "nothing")
        with self.lock:
            seen: set[str] = set()
            items = []
            for ch in changes:
                p = safe_path(root, ch.path)
                if ch.path.lower() in seen:
                    raise IntakeError(f"同じファイルが2回指定されています: {ch.path}", "path")
                seen.add(ch.path.lower())
                before = _read(p)
                if _sha(before) != ch.before_sha:
                    raise IntakeError(f"確認した後に {ch.path} が変更されています。"
                                      "書き込みを中止しました。読み込み直してください。", "changed")
                items.append((ch, p, before))
            new_dirs = []
            for ch, p, _ in items:
                d = p.parent
                while ch.data is not None and d != root and not d.exists():
                    rel = d.relative_to(root).as_posix()
                    if rel not in new_dirs:
                        new_dirs.append(rel)
                    d = d.parent
            with self._open() as c:
                aid = c.execute(
                    "INSERT INTO applies(project,created,label,status,undo_of,new_dirs) VALUES(?,?,?,?,?,?)",
                    (str(root), datetime.now().isoformat(timespec="seconds"), label, "writing",
                     undo_of, json.dumps(new_dirs))).lastrowid
                c.executemany("INSERT INTO files VALUES(?,?,?,?)",
                              [(aid, ch.path, before, ch.data) for ch, _, before in items])
            done = []
            try:
                for ch, p, before in items:
                    safe_path(root, ch.path)
                    if _sha(_read(p)) != ch.before_sha:
                        raise IntakeError(f"書き込む直前に {ch.path} が変更されました。"
                                          "書き込みを中止しました。", "changed")
                    if ch.data is not None:
                        p.parent.mkdir(parents=True, exist_ok=True)
                    _write(p, ch.data)
                    done.append((p, before))
            except (OSError, IntakeError) as e:
                failed = []
                for p, before in reversed(done):
                    try:
                        _write(p, before)
                    except OSError:
                        failed.append(p.name)
                self._remove_dirs(root, new_dirs)
                self._status(aid, "writing" if failed else "failed")
                if failed:
                    raise IntakeError("書き込みに失敗し、一部を戻せませんでした: " + ", ".join(failed)
                                      + "。履歴から元に戻してください。", "write") from e
                if isinstance(e, IntakeError):
                    raise
                raise IntakeError(f"書き込めませんでした({e.strerror or e})。変更はすべて元に戻しました。"
                                  "ほかのソフトで開いていないか確かめてください。", "write") from e
            self._status(aid, "applied")
            return aid

    def _status(self, aid: int, status: str):
        with self._open() as c:
            c.execute("UPDATE applies SET status=? WHERE id=?", (status, aid))

    @staticmethod
    def _remove_dirs(root: Path, dirs: list[str]):
        for rel in sorted(dirs, key=lambda d: -d.count("/")):
            try:
                safe_path(root, rel).rmdir()
            except (OSError, IntakeError):
                pass  # 利用者が何か置いたフォルダは残す

    def undo(self, aid: int, force: bool = False) -> int:
        with self.lock:
            with self._open() as c:
                row = c.execute("SELECT * FROM applies WHERE id=?", (aid,)).fetchone()
                files = c.execute("SELECT * FROM files WHERE apply_id=?", (aid,)).fetchall()
            if not row:
                raise IntakeError("履歴が見つかりません。", "missing")
            if row["status"] not in ("applied", "writing"):
                raise IntakeError("この反映は、すでに元に戻してあります。", "undone")
            root = Path(row["project"])
            if not root.is_dir():
                raise IntakeError(f"プロジェクトのフォルダが見つかりません: {root}", "project")
            edited, changes = [], []
            for f in files:
                now = _read(safe_path(root, f["path"]))
                if now == f["before"]:
                    continue
                if now != f["after"]:
                    edited.append(f["path"])
                changes.append(Change(f["path"], _sha(now), f["before"]))
            if edited and not force:
                raise IntakeError("反映した後に変更されたファイルがあります: " + ", ".join(edited)
                                  + "。元に戻すと、その変更も消えます。", "edited", edited)
            # 取り消しも書き込みなので復元点を作る。手で編集した内容もここに残る
            # 「元に戻した: 元に戻した: …」と重ならないよう、戻したものを戻すときは「もう一度反映」にする
            name, head = row["label"], "元に戻した: "
            label = "もう一度反映: " + name[len(head):] if name.startswith(head) else head + name.removeprefix("もう一度反映: ")
            uid = self.apply(root, changes, label, aid) if changes else 0
            self._remove_dirs(root, json.loads(row["new_dirs"]))
            self._status(aid, "undone")
            return uid

    def history(self, root: Path | None = None, limit: int = 50) -> list[dict]:
        q = "SELECT * FROM applies" + (" WHERE project=?" if root else "") + " ORDER BY id DESC LIMIT ?"
        with self._open() as c:
            rows = [dict(r) for r in c.execute(q, ((str(root),) if root else ()) + (limit,))]
            for r in rows:
                r["files"] = [x["path"] for x in c.execute(
                    "SELECT path FROM files WHERE apply_id=? ORDER BY path", (r["id"],))]
                r.pop("new_dirs")
        return rows

    def files_of(self, aid: int) -> tuple[Path, list[dict]]:
        with self._open() as c:
            row = c.execute("SELECT project FROM applies WHERE id=?", (aid,)).fetchone()
            if not row:
                raise IntakeError("履歴が見つかりません。", "missing")
            return Path(row["project"]), [dict(x) for x in c.execute(
                "SELECT * FROM files WHERE apply_id=? ORDER BY path", (aid,))]
