"""ZIPを検査して隔離フォルダに展開し、プロジェクトと比べて分類する。"""

from __future__ import annotations

import io
import shutil
import stat
import unicodedata
import uuid
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .errors import IntakeError
from .paths import SKIP_DIRS, iter_files, name_problem, rel_of, safe_path
from .textio import TextDoc, sha256

MAX_ZIP = 50_000_000
MAX_FILES = 5000
MAX_TOTAL = 200_000_000
MAX_ONE = 50_000_000
KEEP = 5
_JUNK = {".ds_store", "thumbs.db", "desktop.ini"}


def _bad(msg: str):
    return IntakeError(f"このZIPは受け取れません: {msg}", "zip")


def _name(info: zipfile.ZipInfo) -> str:
    """日本語のファイル名を復元する。印がないZIPはUTF-8、CP932の順に試す。"""
    name = info.orig_filename
    if not info.flag_bits & 0x800:
        try:
            raw = name.encode("cp437")
            for enc in ("utf-8", "cp932"):
                try:
                    name = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
        except UnicodeEncodeError:
            pass
    return unicodedata.normalize("NFC", name.replace("\\", "/"))


def inspect(data: bytes) -> tuple[zipfile.ZipFile, list[tuple[zipfile.ZipInfo, str]], list[str]]:
    """展開する前の検査。1つでも問題があればZIP全体を拒否する。"""
    if len(data) > MAX_ZIP:
        raise _bad(f"ファイルが大きすぎます(上限{MAX_ZIP // 1_000_000}MB)")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        infos = z.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError, EOFError, OSError):
        raise _bad("ZIPとして読めません") from None
    if len(infos) > MAX_FILES:
        raise _bad(f"件数が多すぎます({len(infos)}件、上限{MAX_FILES}件)")
    total, entries, skipped, seen = 0, [], [], {}
    for info in infos:
        name = _name(info)
        is_dir = name.endswith("/")
        problem = name_problem(name)
        if problem:
            raise _bad(f"{problem}({name[:100]!r})")
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise _bad(f"シンボリックリンクが含まれています({name})")
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise _bad(f"特殊なファイルが含まれています({name})")
        if info.flag_bits & 0x1:
            raise _bad("パスワード付きです")
        total += info.file_size
        if info.file_size > MAX_ONE or total > MAX_TOTAL:
            raise _bad(f"展開後のサイズが大きすぎます(上限{MAX_TOTAL // 1_000_000}MB)")
        key = name.rstrip("/").casefold()
        if key in seen and not (is_dir and seen[key]):
            raise _bad(f"Windowsで同じ名前になるファイルがあります({name})")
        seen[key] = is_dir
        if is_dir:
            continue
        parts = name.split("/")
        if parts[0] == "__MACOSX" or parts[-1].lower() in _JUNK or parts[-1].startswith("._") or any(
                p.lower() in SKIP_DIRS for p in parts[:-1]):
            skipped.append(name)
        else:
            entries.append((info, name))
    files = {n.casefold() for _, n in entries} | {n.casefold() for n in skipped}
    for n in files:
        parts = n.split("/")
        if any("/".join(parts[:i]) in files for i in range(1, len(parts))):
            raise _bad(f"ファイルとフォルダの名前が重なっています({n})")
    if not entries:
        raise _bad("取り込めるファイルがありません")
    return z, entries, skipped


@dataclass
class Entry:
    path: str           # 置き場所(プロジェクトからの相対パス)
    source: str         # ZIPの中の名前
    status: str         # new / changed / same
    before_sha: str | None
    binary: bool
    note: str = ""


@dataclass
class Bundle:
    id: str
    folder: Path
    names: list[str]
    skipped: list[str]
    root: Path
    entries: dict[str, Entry] = field(default_factory=dict)
    deletes: dict[str, str] = field(default_factory=dict)  # パス → 比べた時点のsha

    def read(self, source: str) -> bytes:
        return (self.folder / source).read_bytes()


def unpack(data: bytes, home: Path, root: Path) -> Bundle:
    z, entries, skipped = inspect(data)
    base = home / "isolated"
    base.mkdir(parents=True, exist_ok=True)
    folder = base / uuid.uuid4().hex
    folder.mkdir()
    total = 0
    try:
        for info, name in entries:
            p = safe_path(folder, name)
            p.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with z.open(info) as src, open(p, "xb") as dst:
                # 申告されたサイズは信用せず、実際に読んだ量で数える
                while chunk := src.read(1 << 16):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_ONE or total > MAX_TOTAL:
                        raise _bad("展開後のサイズが大きすぎます")
                    dst.write(chunk)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, OSError) as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise _bad(f"展開できません({e})") from e
    except IntakeError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    old = sorted((d for d in base.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime)
    for d in old[:-KEEP]:
        shutil.rmtree(d, ignore_errors=True)
    return Bundle(folder.name, folder, [n for _, n in entries], skipped, root)


def suggest_mapping(b: Bundle) -> list[dict]:
    """余分な最上位フォルダの数(strip)と、置き場所のフォルダ(dest)の候補を出す。"""
    split = [n.split("/") for n in b.names]
    depth = 0
    while all(len(p) > depth + 1 for p in split) and len({p[depth] for p in split}) == 1:
        depth += 1
    files = {rel_of(b.root, p) for p in iter_files(b.root)}
    dirs = {""} | {"/".join(f.split("/")[:i]) for f in files for i in range(1, min(4, f.count("/") + 1))}
    out = []
    for strip in range(depth + 1):
        rels = ["/".join(p[strip:]) for p in split]
        hits = Counter()
        for d in dirs:
            hits[d] = sum((f"{d}/{r}" if d else r) in files for r in rels)
        for d, n in hits.items():
            if n or not d:
                out.append({"strip": strip, "dest": d, "hits": n, "removed": "/".join(split[0][:strip])})
    # 一致が同じなら、余分なフォルダを外し、プロジェクト直下に近い方を先にする
    out.sort(key=lambda m: (-m["hits"], -m["strip"] if not m["hits"] else m["strip"], m["dest"].count("/"), m["dest"]))
    for m in out:
        what = f"最上位の「{m['removed']}」を外して" if m["strip"] else "そのままの構成で"
        m["label"] = f"{what}{m['dest'] or 'プロジェクト直下'}に置く({m['hits']}件が既存と一致)"
    return out[:6]


def _same_text(a: bytes, b: bytes) -> bool:
    try:
        return TextDoc.from_bytes(a).lines == TextDoc.from_bytes(b).lines
    except IntakeError:
        return False


def is_text(data: bytes) -> bool:
    try:
        TextDoc.from_bytes(data)
        return True
    except IntakeError:
        return False


def classify(b: Bundle, strip: int, dest: str) -> None:
    dest = dest.replace("\\", "/").strip("/")
    entries: dict[str, Entry] = {}
    for src in b.names:
        parts = src.split("/")
        if not 0 <= strip < len(parts):
            raise IntakeError("外すフォルダの数が正しくありません。", "input")
        rel = "/".join(([dest] if dest else []) + parts[strip:])
        target = safe_path(b.root, rel)
        if rel.casefold() in {k.casefold() for k in entries}:
            raise IntakeError(f"同じ置き場所になるファイルがあります: {rel}", "path")
        new = b.read(src)
        if target.is_dir():
            raise IntakeError(f"同じ名前のフォルダがあります: {rel}", "path")
        text = is_text(new)
        if not target.exists():
            entries[rel] = Entry(rel, src, "new", None, not text)
            continue
        old = target.read_bytes()
        e = Entry(rel, src, "changed", sha256(old), not (text and is_text(old)))
        if old == new:
            e.status = "same"
        elif _same_text(old, new):
            e.status, e.note = "same", "改行や文字コードだけが違うため、同じとみなします"
        entries[rel] = e
    b.entries = entries
    b.deletes = {}
    have = {k.casefold() for k in entries}
    for p in iter_files(b.root):
        rel = rel_of(b.root, p)
        if (not dest or rel.startswith(dest + "/")) and rel.casefold() not in have:
            b.deletes[rel] = sha256(p.read_bytes())
