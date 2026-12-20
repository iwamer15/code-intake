"""C++ と Rust の実行を記録するための「記録用の写し」。

元のプロジェクトは書き換えない。ツールの作業フォルダにプロジェクトを写し、
写しの C++ / Rust の関数の先頭に計測の1文を差し込む(行番号は変えない)。
ビルドと実行は、利用者が「実行」を押したときに写しの中で行う。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from .braces import CPP, RUST
from .paths import SKIP_DIRS
from .textio import TextDoc

TRACERS = Path(__file__).resolve().parent / "tracers"
PROBE_DIR = ".code-intake-probe"
# ビルドでできるもの。写さない(写しの中で作り直す)
OUTPUT_DIRS = {"build", "target", "obj", "x64", "out", "coverage", ".next", "Debug", "Release"}
# 外部の部品。写すが、計測は入れない
FOREIGN_DIRS = {"vendor", "third_party", "thirdparty", "external", "extern", "deps", "3rdparty"}
CPP_SUFFIXES = (".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".inl", ".ipp")
MAX_SOURCE = 2_000_000
_NAKED = re.compile(r"\bnaked\b")    # アセンブリだけを書く関数には、ほかの文を置けない
_CONSTEXPR = re.compile(r"\b(?:constexpr|consteval)\b")
_RUST_SKIP = re.compile(r"\b(?:const|async)\s+(?:unsafe\s+)?(?:extern\s+(?:\"[^\"]*\"\s*)?)?fn\b")
_PCH = re.compile(r'^\s*#\s*include\s*["<]\s*(?:stdafx|pch|precomp\w*)\.h\s*[">]', re.I)


def copy_root(home: Path, root: Path) -> Path:
    return Path(home) / "trace" / hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:12]


def has_native(root: Path) -> dict:
    """記録できる C++ / Rust があるか。{"cpp": bool, "rust": bool}"""
    found = {"cpp": False, "rust": False}
    for p in _walk(root):
        n = p.name.lower()
        if n.endswith(CPP_SUFFIXES):
            found["cpp"] = True
        elif n.endswith(".rs") and _crate_of(root, p):
            found["rust"] = True
        if all(found.values()):
            break
    return found


def _walk(root: Path):
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and d not in OUTPUT_DIRS and d != PROBE_DIR
                         and not d.startswith("cmake-build-") and not os.path.islink(os.path.join(base, d)))
        for name in sorted(files):
            p = Path(base) / name
            if not p.is_symlink():
                yield p


def _foreign(rel: str) -> bool:
    return any(part in FOREIGN_DIRS for part in rel.split("/")[:-1])


def _crate_of(root: Path, p: Path) -> Path | None:
    """p が属する Cargo の crate のフォルダ(src/ の中のファイルだけ)。"""
    d = p.parent
    while d != root and d.parent != d:
        if d.name == "src" and (d.parent / "Cargo.toml").is_file():
            return d.parent
        d = d.parent
    return None


# ---- 差し込み ----
def functions(lang, text: str):
    """(本体の { の位置, 開始行(1始まり), 名前, 見出しの文字列) を返す。"""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    secs, w, err = lang.split(lines)
    if err or w is None:
        return []
    out = []

    def rec(ss):
        for s in ss:
            if s.kind in ("function", "method", "main") and s.body:
                o = s.body[0]
                head = w.mask[w.scan.starts[s.core]:o]
                out.append((o, s.core + 1, s.name, head, s.body[1]))
            rec(s.children)
    rec(secs)
    return out


def instrument_cpp(text: str, rel: str, first_id: int):
    """C++ のファイルに計測を入れる。(新しい文字列, [(rel, 行, 名前)])"""
    sites, edits = [], []
    for o, line, name, head, close in functions(CPP, text):
        if _CONSTEXPR.search(head) or re.search(r"=\s*(?:default|delete)\s*$", head) or _NAKED.search(head):
            continue
        sites.append((rel, line, name))
        edits.append((o + 1, f"ci_probe::Guard ci_g_({first_id + len(sites) - 1});"))
    if not sites:
        return text, []
    for pos, add in sorted(edits, reverse=True):
        text = text[:pos] + add + text[pos:]
    up = "../" * rel.count("/")
    inc = f'#include "{up}{PROBE_DIR}/ci_probe.hpp"'
    lines = text.split("\n")
    at = 0
    for i, x in enumerate(lines[:200]):         # プリコンパイル済みヘッダは先頭のまま
        if _PCH.match(x):
            at = i + 1
            break
    lines[at:at] = [inc, f"#line {at + 1}"]
    return "\n".join(lines), sites


def instrument_rust(text: str, rel: str, first_id: int, root_file: str = ""):
    """Rust のファイルに計測を入れる。root_file は crate ルートに足す mod の #[path]。"""
    if re.search(r"#!\s*\[\s*no_std\s*\]", text):
        return text, []
    sites, edits = [], []
    for o, line, name, head, close in functions(RUST, text):
        if _RUST_SKIP.search(head) or "macro_rules" in head:
            continue
        after = text[o + 1:close].lstrip()
        if after.startswith("#!"):              # 本体の先頭の属性より前には置けない
            continue
        sites.append((rel, line, name))
        edits.append((o + 1, f" let _ci_g = crate::ci_probe::enter({first_id + len(sites) - 1});"))
    for pos, add in sorted(edits, reverse=True):
        text = text[:pos] + add + text[pos:]
    if root_file:
        end = "" if text.endswith("\n") else "\n"
        # 末尾に足すので、元の行番号は変わらない
        text += f'{end}#[allow(warnings)] #[path = "{root_file}"] mod ci_probe;\n'
    return text, sites


def _rust_roots(crate: Path) -> set[Path]:
    src = crate / "src"
    roots = {src / "main.rs", src / "lib.rs"}
    b = src / "bin"
    if b.is_dir():
        roots |= set(b.glob("*.rs")) | set(b.glob("*/main.rs"))
    return {r for r in roots if r.is_file()}


# ---- 同期 ----
def sync(root: Path, dest: Path) -> dict:
    """root を dest に写し、C++ / Rust に計測を入れる。変わったファイルだけ書く。"""
    root, dest = Path(root).resolve(), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    files = list(_walk(root))
    has_c = any(p.suffix.lower() == ".c" for p in files)
    seen: set[str] = set()
    sites: list[tuple] = []
    crates: dict[Path, int] = {}
    rust_tags: list[tuple] = []
    plan = []
    for p in files:
        rel = p.relative_to(root).as_posix()
        seen.add(rel)
        n = p.name.lower()
        kind = ""
        if not _foreign(rel) and p.stat().st_size <= MAX_SOURCE:
            if n.endswith(CPP_SUFFIXES) or (n.endswith(".h") and not has_c):
                kind = "cpp"
            elif n.endswith(".rs") and n != "build.rs":
                crate = _crate_of(root, p)
                if crate:
                    kind = "rust"
                    crates.setdefault(crate, len(crates))
        plan.append((p, rel, kind))
    copied = written = 0
    main_ids: dict[str, int] = {}
    for p, rel, kind in plan:
        target = dest / rel
        if not kind:
            st = p.stat()
            try:
                t = target.stat()
                if t.st_size == st.st_size and t.st_mtime_ns == st.st_mtime_ns:
                    continue
            except OSError:
                pass
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
            copied += 1
            continue
        raw = p.read_bytes()
        try:
            doc = TextDoc.from_bytes(raw)
        except (UnicodeDecodeError, ValueError):
            doc = None
        new = raw
        if doc is not None:
            text = doc.text
            if kind == "cpp":
                text, found = instrument_cpp(text, rel, len(sites))
            else:
                crate = _crate_of(root, p)
                tag = f"rs{crates[crate]}"
                is_root = p in _rust_roots(crate)
                back = os.path.relpath(dest / PROBE_DIR / f"ci_probe_{tag}.rs", target.parent).replace(os.sep, "/")
                text, found = instrument_rust(text, rel, len(sites), back if is_root else "")
                for i, s in enumerate(found):
                    if s[2] == "main" and (p.name == "main.rs" or p.parent.name == "bin"):
                        main_ids.setdefault(tag, len(sites) + i)
                if is_root:
                    rust_tags.append(tag)
            if found or text != doc.text:
                sites.extend(found)
                new = doc.encode(text.replace("\n", doc.newline)) if doc.newline != "\n" else doc.encode(text)
                if raw.startswith(b"\xef\xbb\xbf") and not new.startswith(b"\xef\xbb\xbf"):
                    new = b"\xef\xbb\xbf" + new
        if _write_if_changed(target, new):
            written += 1
    # 消えたファイルを写しからも消す(写しの中でできたビルドの出力は残す)
    removed = 0
    for q in list(_walk(dest)):
        rel = q.relative_to(dest).as_posix()
        if rel not in seen and not rel.startswith(PROBE_DIR + "/"):
            q.unlink()
            removed += 1
    # 計測の本体
    probe = dest / PROBE_DIR
    probe.mkdir(exist_ok=True)
    n = max(len(sites), 1)
    hpp = (TRACERS / "ci_probe.hpp").read_text("utf-8").replace("/*__N__*/1", str(n))
    _write_if_changed(probe / "ci_probe.hpp", hpp.encode("utf-8"))
    for tag in sorted(set(rust_tags)):
        rs = (TRACERS / "ci_probe.rs").read_text("utf-8").replace("/*__N__*/1", str(n)) \
            .replace("/*__TAG__*/", tag).replace("/*__MAIN__*/usize::MAX", str(main_ids.get(tag, "usize::MAX")))
        _write_if_changed(probe / f"ci_probe_{tag}.rs", rs.encode("utf-8"))
    _write_if_changed(probe / "sites.json", json.dumps([list(s) for s in sites], ensure_ascii=False).encode("utf-8"))
    return {"dest": str(dest), "sites": len(sites), "copied": copied, "written": written, "removed": removed,
            "cpp": any(k == "cpp" for _, _, k in plan), "rust": bool(crates)}


def _write_if_changed(path: Path, data: bytes) -> bool:
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".ci-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def load_sites(dest: Path) -> list:
    try:
        return json.loads((Path(dest) / PROBE_DIR / "sites.json").read_text("utf-8"))
    except (OSError, ValueError):
        return []


def merge(snap: dict | None, trace_dir: Path, sites: list) -> dict | None:
    """Python / Node の記録に、C++ / Rust の記録を合わせる。"""
    natives = []
    for f in sorted(Path(trace_dir).glob("native-*.json")):
        try:
            d = json.loads(f.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("fn"), list):
            natives.append(d)
    if not natives:
        return snap
    out = dict(snap or {"fn": [], "stack": [], "how": "count", "lang": natives[0].get("lang")})
    out["fn"] = list(out.get("fn", []))
    out["stack"] = list(out.get("stack", []))

    def site(i):
        return sites[i] if isinstance(i, int) and 0 <= i < len(sites) else None
    for d in natives:
        for row in d["fn"]:
            if isinstance(row, list) and len(row) >= 4:
                s = site(row[0])
                if s:
                    out["fn"].append([s[0], s[1], s[2], row[1], row[2], row[3], "native"])
        if not d.get("done"):
            out["stack"] += [[s[0], s[1], s[2], s[1], "native"] for s in map(site, d.get("stack", [])) if s]
        e = d.get("exc")
        if isinstance(e, dict):
            s = site(e.get("site"))
            where = None
            if d.get("lang") == "rust" and e.get("file") and isinstance(e.get("line"), int):
                where = _rust_where(sites, s, e["file"], e["line"])
            if not where and s:
                where = [s[0], s[1]]
            out["exc"] = {"type": _cpp_type(str(e.get("type", ""))), "msg": str(e.get("msg", ""))[:500], "where": where}
    out["how"] = "count"
    return out


def _rust_where(sites, s, file: str, line: int):
    f = file.replace("\\", "/")
    rels = {x[0] for x in sites}
    if f in rels:
        return [f, line]
    hit = [r for r in rels if r.endswith("/" + f.lstrip("./"))]
    if s and s[0] in hit:
        return [s[0], line]
    return [hit[0], line] if len(hit) == 1 else None


def _cpp_type(t: str) -> str:
    # gcc / clang の型名は崩れた形(St13runtime_error など)で来る
    m = re.fullmatch(r"(?:N?St)?(\d+)(\w+?)E?", t)
    if m and len(m.group(2)) >= int(m.group(1)):
        return "std::" + m.group(2)[:int(m.group(1))]
    return re.sub(r"^(?:class|struct)\s+", "", t)
