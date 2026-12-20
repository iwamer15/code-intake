"""プロジェクトの外へ出る書き込みを防ぐ。"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from .errors import IntakeError

_RESERVED = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])$", re.I)
_BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
SKIP_DIRS = {".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env", "node_modules",
             ".mypy_cache", ".pytest_cache", ".tox", ".idea", ".vscode", "site-packages"}
# 外部の部品や、ビルドでできたもの。流れを読むときだけ飛ばす
BUILT_DIRS = {"vendor", "third_party", "thirdparty", "external", "dist", "build", "out", "target", "bin", "obj", "x64", "coverage", ".next"}


def name_problem(rel: str) -> str | None:
    """相対パスとして使えない理由。問題なければ None。"""
    rel = rel.replace("\\", "/")
    if not rel or not rel.strip("/"):
        return "パスが空です"
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return "絶対パスは使えません"
    for part in rel.rstrip("/").split("/"):
        if part == "..":
            return "「..」で外へ出るパスは使えません"
        if part in ("", "."):
            return "パスの書き方が正しくありません"
        if _BAD_CHARS.search(part):
            return f"Windowsで使えない文字を含みます: {part!r}"
        if part.endswith((" ", ".")):
            return f"末尾が空白かピリオドの名前はWindowsで使えません: {part!r}"
        if _RESERVED.match(part.split(".")[0].rstrip()):
            return f"Windowsの予約名です: {part!r}"
        if len(part.encode("utf-16-le")) // 2 > 255:
            return "名前が長すぎます"
    return None


def _is_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    # Windowsのジャンクションはシンボリックリンク扱いにならないため、属性でも見る
    reparse = getattr(st, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    tag = getattr(st, "st_reparse_tag", 0)
    return stat.S_ISLNK(st.st_mode) or bool(reparse and tag == 0xA0000003)


def project_root(path) -> Path:
    if not str(path).strip():
        raise IntakeError("プロジェクトのフォルダを選んでください。", "project")
    root = Path(path).expanduser()
    if not root.is_absolute() or not root.is_dir():
        raise IntakeError(f"プロジェクトのフォルダが見つかりません: {path}", "project")
    root = root.resolve()
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise IntakeError("ドライブ直下やホームフォルダ全体は選べません。", "project")
    return root


def safe_path(root: Path, rel: str) -> Path:
    """root の中を指すことを確かめたパスを返す。"""
    problem = name_problem(rel)
    if problem:
        raise IntakeError(f"この場所には書き込めません: {problem}", "path")
    parts = rel.replace("\\", "/").rstrip("/").split("/")
    if any(p.lower() == ".git" for p in parts):
        raise IntakeError("この場所には書き込めません: .git の中は変更できません", "path")
    cur = root
    for part in parts:
        cur = cur / part
        if _is_link(cur):
            raise IntakeError(
                f"この場所には書き込めません: シンボリックリンクを経由しています ({part})", "path")
    if not cur.resolve().is_relative_to(root.resolve()):
        raise IntakeError("この場所には書き込めません: プロジェクトの外を指しています", "path")
    return cur


def iter_files(root: Path, suffix: str | None = None, limit: int = 20000):
    """リンクをたどらずにファイルを列挙する。"""
    count = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not _is_link(Path(base) / d))
        for name in sorted(files):
            p = Path(base) / name
            if (suffix and not name.lower().endswith(suffix)) or _is_link(p):
                continue
            count += 1
            if count > limit:
                return
            yield p


def rel_of(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()
