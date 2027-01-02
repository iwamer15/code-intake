"""プロジェクト全体の流れ。どこから始まり、どの関数がどの順に呼ばれるかをたどる。

コードは実行せず、書かれている内容だけから読み取る。決めきれないつながりは
「名前だけ一致」として区別し、確かなものと混ぜない。
"""

from __future__ import annotations

import posixpath
import re
import sys
import threading
from pathlib import Path

from . import launch
from .errors import IntakeError
from .languages import HTML, language_for
from .narrate import Call, flat_steps
from .paths import BUILT_DIRS, iter_files, rel_of
from .textio import TextDoc
from .units import TOP, Func, Unit, analyze
from .words import known

MAX_FILES = 1500
MAX_BYTES = 1_000_000
_DATA = r"csv|tsv|txt|json|ya?ml|toml|ini|xlsx?|xlsm|inp|odb|bdf|dat|f06|op2|rst|cdb|k|key|stl|step|stp|iges|igs|vtk|vtu|h5|hdf5|npy|npz|png|jpe?g|svg|pdf|docx|pptx|html?|xml|log|db|sqlite|out|res|msh|obj"


def _family(lang):
    return "js" if lang is HTML else lang.family


class Project:
    def __init__(self, root: Path):
        self.root = root
        self.units: dict[str, Unit] = {}
        self.stamp: dict[str, tuple] = {}
        self.lock = threading.RLock()
        self.cut = False

    def refresh(self):
        """変わったファイルだけを読み直す。"""
        with self.lock:
            found, changed = {}, False
            self.cut = False
            for p in iter_files(self.root):
                if not language_for(p.name):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if set(rel_of(self.root, p).lower().split("/")[:-1]) & BUILT_DIRS:
                    continue
                if st.st_size > MAX_BYTES or re.search(r"\.min\.(?:js|css)$", p.name):
                    continue
                if len(found) >= MAX_FILES:
                    self.cut = True
                    break
                found[rel_of(self.root, p)] = (st.st_mtime_ns, st.st_size)
            for rel in set(self.units) - set(found):
                del self.units[rel]
                self.stamp.pop(rel, None)
                changed = True
            for rel, key in found.items():
                if self.stamp.get(rel) == key:
                    continue
                changed = True
                self.stamp[rel] = key
                try:
                    lines = TextDoc.from_bytes((self.root / rel).read_bytes()).lines
                    self.units[rel] = analyze(rel, lines)
                except (OSError, IntakeError, RecursionError) as e:
                    self.units[rel] = Unit(rel, language_for(rel), [], error={"line": 1, "message": getattr(e, "message", "読み取れません")})
            self.units = dict(sorted(self.units.items()))
            if changed or not hasattr(self, "edges"):
                self._link()
            return self

    # ---- つながり ----
    def _link(self):
        self.funcs: dict[str, tuple[Unit, Func]] = {}
        self.by_name: dict[str, list[str]] = {}
        self.owners: dict[str, set[str]] = {}
        self.paths = {p: p for p in self.units}
        self.mods = {}
        for u in self.units.values():
            for f in u.funcs:
                fid = f"{u.path}#{f.key}"
                self.funcs[fid] = (u, f)
                self.by_name.setdefault(f.name, []).append(fid)
                if f.owner:
                    self.owners.setdefault(f.owner.split(".")[-1], set()).add(fid)
        self.targets = self._targets()
        self.routes = [(fid, _route(f.route)) for fid, (_, f) in self.funcs.items() if f.route]
        self.loads = {u.path: list(dict.fromkeys(x for x in (self.module(u, m) for m, _ in u.imports) if x and x != u.path))
                      for u in self.units.values()}
        self.edges: list[dict] = []
        self.out: dict[str, list[dict]] = {}
        self.into: dict[str, list[dict]] = {}
        self.external: list[dict] = []
        self.io: list[dict] = []
        for fid, (u, f) in self.funcs.items():
            seen: dict[str, dict] = {}
            for c in f.calls:
                self._outside(fid, u, c)
                found = self.resolve(u, f, c)
                if found and not c.later and c.full:     # 渡したファイル名は、呼ばれた側の読み書きとみなす
                    tags = self.funcs[found[0][0]][1].tags()
                    way = "保存" if "保存" in tags else "読込" if "読込" in tags else ""
                    for m in re.finditer(rf"""["'`]([^"'`\n]*\.(?:{_DATA}))["'`]""", c.full, re.I) if way else ():
                        self.io.append({"dir": way, "name": posixpath.basename(m.group(1)), "from": fid, "line": c.line})
                for target, sure, via in found:
                    if target in seen:
                        if sure and seen[target]["weak"]:
                            seen[target]["weak"] = False
                        if not c.later:
                            seen[target]["later"] = False
                        continue
                    if target == fid and c.later:
                        continue
                    e = {"from": fid, "to": target, "line": c.line, "later": c.later, "weak": not sure, "via": via}
                    seen[target] = e
                    self.edges.append(e)
                    self.out.setdefault(fid, []).append(e)
                    self.into.setdefault(target, []).append(e)
        self._cross()

    def _cross(self):
        """別のプログラムとして動かしている先も、つながりに加える。"""
        for x in self.external:
            start = next((f"{x['target']}#{k}" for k in ("__main__", "main", TOP) if f"{x['target']}#{k}" in self.funcs), "")
            if not start:
                start = next((i for i, (u, f) in self.funcs.items() if u.path == x["target"] and f.entry), "")
            if start and start != x["from"] and not any(e["to"] == start for e in self.out.get(x["from"], [])):
                e = {"from": x["from"], "to": start, "line": x["line"], "later": False, "weak": False, "via": "別のプログラム"}
                self.edges.append(e)
                self.out.setdefault(x["from"], []).append(e)
                self.out[x["from"]].sort(key=lambda e: e["line"])
                self.into.setdefault(start, []).append(e)

    def _targets(self) -> dict[str, str]:
        """実行ファイルの名前 → 元になるソース。"""
        out = {}
        for p in iter_files(self.root, limit=5000):
            rel = rel_of(self.root, p)
            here = posixpath.dirname(rel)
            if p.name == "CMakeLists.txt":
                for m in re.finditer(r"add_executable\s*\(\s*(\w+)([^)]*)\)", launch.text_of(p)):
                    src = [posixpath.join(here, x) for x in m.group(2).split()]
                    src = [x for x in src if x in self.units]
                    main = next((x for x in src if f"{x}#main" in self.funcs), "")
                    if main:
                        out[m.group(1).lower()] = main
            elif p.name == "Cargo.toml":
                m = re.search(r'^name\s*=\s*"([^"]+)"', launch.text_of(p), re.M)
                if m and posixpath.join(here, "src/main.rs") in self.units:
                    out[m.group(1).lower()] = posixpath.join(here, "src/main.rs")
            elif p.suffix == ".csproj":
                main = next((u.path for u in self.units.values() if u.lang.family == "cs" and u.path.startswith(here) and any(f.entry for f in u.funcs)), "")
                if main:
                    out[p.stem.lower()] = main
        return out

    def module(self, u: Unit, mod: str) -> str:
        """importの相手が、プロジェクトの中のどのファイルか。なければ空。"""
        key = (u.path, mod)
        if key not in self.mods:
            self.mods[key] = self._module(u, mod)
        return self.mods[key]

    def _module(self, u, mod) -> str:
        fam, here = u.lang.family, posixpath.dirname(u.path)
        tries = []
        if fam == "python":
            level = len(mod) - len(mod.lstrip("."))
            rel = mod.lstrip(".").replace(".", "/")
            if level:
                base = here
                for _ in range(level - 1):
                    base = posixpath.dirname(base)
                tries = [posixpath.join(base, rel)] if rel else [base]
            else:
                tries = [posixpath.join(here, rel), rel, "src/" + rel]
            tries = [x for t in tries for x in (t + ".py", posixpath.join(t, "__init__.py"))]
        elif fam in ("js", "html", "css"):
            if mod.startswith("@/"):
                base = ["src/" + mod[2:], mod[2:]]
            elif mod.startswith("/"):
                base = [mod[1:], "public" + mod, posixpath.normpath(posixpath.join(here, mod[1:]))]
            elif mod.startswith("."):
                base = [posixpath.normpath(posixpath.join(here, mod))]
            else:
                return ""
            tries = [b + e for b in base for e in ("", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", "/index.js", "/index.jsx", "/index.ts", "/index.tsx")]
        elif fam == "cpp":
            name = mod.strip('<>"').replace("\\", "/")
            tries = [posixpath.normpath(posixpath.join(here, name)), name]
            hits = [p for p in self.units if p.endswith("/" + name)]
            tries += hits if len(hits) == 1 else []
        elif fam == "rust":
            src = u.path.split("src/")[0] + "src" if "src/" in u.path else here
            if mod.startswith("mod "):
                stem = posixpath.basename(u.path)[:-3]
                base = here if stem in ("main", "lib", "mod") else posixpath.join(here, stem)
                tries = [f"{base}/{mod[4:]}.rs".lstrip("/"), f"{base}/{mod[4:]}/mod.rs".lstrip("/")]
            else:
                parts = [x for x in mod.split("::") if x]
                if parts and parts[0] in ("crate", "super", "self"):
                    base = src if parts[0] == "crate" else here
                    for n in range(len(parts) - 1, 0, -1):
                        tries.append(posixpath.join(base, *parts[1:n + 1]) + ".rs")
                        tries.append(posixpath.join(base, *parts[1:n + 1], "mod.rs"))
        return next((t for t in tries if t in self.units), "")

    def resolve(self, u: Unit, f: Func, c: Call) -> list[tuple[str, bool, str]]:
        name = c.name.rstrip("!")
        if c.arg and c.name in ("fetch", "get", "post", "put", "delete", "request", "axios", "urlopen") and "/" in c.arg:
            path = re.sub(r"^\w+://[^/]+|[?#].*$|\$\{.*$", "", c.arg)
            hit = [fid for fid, rx in self.routes if path and rx.fullmatch(path) and fid.split("#")[0] != u.path or path and rx.fullmatch(path)]
            if hit:
                return [(hit[0], True, f"通信({path})")]
        fam = _family(u.lang)
        ids = [i for i in self.by_name.get(name, []) if _family(self.funcs[i][0].lang) == fam]
        via = "画面の部品" if c.arg == "JSX" else "操作" if c.arg == "操作" else "登録" if c.arg == "登録" else ""
        recv = c.recv.replace("->", ".").replace("::", ".").replace("?.", ".")
        last = recv.split(".")[-1]
        if c.arg == "登録":
            own = [i for i in ids if i.startswith(u.path + "#")]
            return [(next((i for i in own if self.funcs[i][1].start == c.line), own[0]), True, via)] if own else []
        get = lambda i: self.funcs[i]
        near = [i for i in ids if i.startswith(u.path + "#")]
        ctor = self._ctor(name, fam, u)
        if not recv:
            inner = [i for i in near if get(i)[1].qualname == f"{f.qualname}.{name}"]
            parent = f.qualname.rsplit(".", 1)[0] if "." in f.qualname else ""
            side = [i for i in near if parent and get(i)[1].qualname == f"{parent}.{name}"] if fam != "python" or not f.owner else []
            own = [i for i in ids if f.owner and get(i)[1].owner == f.owner] if fam in ("cpp", "cs") else []
            for group in (inner, side, own, [i for i in near if not get(i)[1].owner and "." not in get(i)[1].qualname]):
                if group:
                    return [(group[0], True, via)] if len(group) == 1 or fam in ("cpp", "cs") else [(i, False, via) for i in group[:3]]
            if name in u.names:
                mod, orig = u.names[name]
                path = self.module(u, mod)
                want = name if orig in ("default", "", "*") else orig.replace("type ", "")
                if path:
                    hit = [i for i in self.funcs if i.startswith(path + "#") and (get(i)[1].qualname == want)]
                    if not hit and orig == "default":
                        hit = [i for i in self.funcs if i.startswith(path + "#") and re.match(r"\s*export\s+default", get(i)[1].code)]
                    if hit:
                        return [(hit[0], True, via)]
                    hit = self._ctor(want, fam, self.units[path])
                    if hit:
                        return [(hit, True, "作る")]
                    return []
                if fam in ("python", "js") and not ctor:
                    return []          # 外部の部品の名前
            if ctor:
                return [(ctor, True, "作る")]
            free = [i for i in ids if not get(i)[1].owner and "." not in get(i)[1].qualname and get(i)[1].kind != "call"]
            if c.later and not via:
                return [(free[0], True, via)] if len(free) == 1 and fam == "cpp" else []
            if fam == "python":        # importされていない名前は、ほかのファイルの関数ではない
                star = [i for i in free if any(self.module(u, m) == get(i)[0].path for m, _ in u.imports) and "*" in u.names]
                return [(star[0], True, via)] if len(star) == 1 else []
            if fam == "js" and (u.imports or u.lang is not HTML) and any("export" in get(i)[1].code[:20] for i in free):
                return []
            return [(i, len(free) == 1, via) for i in free[:3]]
        if last in ("self", "this", "cls", "Self", "super()") and f.owner:
            hit = [i for i in ids if get(i)[1].owner == f.owner]
            if hit:
                return [(hit[0], True, via)]
            return [(i, False, via) for i in ids[:3] if get(i)[1].owner] if len(ids) <= 3 else []
        kinds = {t for t in u.types.get(last, ()) if t in self.owners} if last not in self.owners else set()
        if len(kinds) == 1:            # 変数に入っているものの型が、1つに決まる
            hit = [i for i in ids if i in self.owners[next(iter(kinds))]]
            if hit:
                return [(hit[0], len(hit) == 1 or fam in ("cpp", "cs"), via)]
        if last in self.owners:
            hit = [i for i in ids if i in self.owners[last]]
            if hit:
                return [(hit[0], len(hit) == 1 or fam in ("cpp", "cs"), via)]
        if recv in u.names or last in u.names:
            mod, orig = u.names.get(recv) or u.names[last]
            path = self.module(u, mod) or (self.module(u, f"{mod}.{orig}" if not mod.endswith(".") else mod + orig) if orig and fam == "python" else "")
            if fam == "python" and orig and self.module(u, f"{mod}.{orig}" if not mod.endswith(".") else mod + orig):
                path = self.module(u, f"{mod}.{orig}" if not mod.endswith(".") else mod + orig)
            if path:
                hit = [i for i in ids if i.startswith(path + "#")]
                if hit:
                    return [(hit[0], True, via)]
                hit = self._ctor(name, fam, self.units[path])
                return [(hit, True, "作る")] if hit else []
            if fam in ("python", "js") and orig != "default":
                return []
        if fam == "rust":
            hit = [i for i in ids if posixpath.basename(get(i)[0].path)[:-3] == last]
            if hit:
                return [(hit[0], True, via)]
            if "::" in c.recv or last[:1].isupper():
                return []
        # 何に対する呼び出しか分からないもの。よくある名前は結び付けない
        if known(f"{recv}.{name}") or c.later and not via:
            return []
        hit = [i for i in ids if get(i)[1].owner]
        return [(i, False, via) for i in hit] if 1 <= len(hit) <= 3 else []

    def _ctor(self, name, fam, u) -> str:
        hits = [i for i in self.owners.get(name, ()) if self.funcs[i][1].name in ("__init__", "constructor", name)
                and _family(self.funcs[i][0].lang) == fam]
        if name in u.classes:
            hits = [i for i in hits if i.startswith(u.path + "#")] or hits
        return hits[0] if len(hits) == 1 else ""

    def _outside(self, fid, u, c):
        hit = known(f"{c.recv}.{c.name}".strip(".").replace("std.", "std::")) or known(c.name)
        if not hit or c.later:
            return
        arg = (c.full if hit[1] == "外部" else c.arg).strip()
        if hit[1] == "外部":
            names = re.findall(r"""["']([^"']+)["']""", arg) or [arg]
            name = posixpath.basename(names[0].split()[0].replace("\\", "/")) if names[0].split() else "(不明)"
            py = re.search(r"[\w./\\-]+\.(?:py|js|bat|exe|cmd)\b", " ".join(names))
            target = ""
            if py:
                name = posixpath.basename(py.group().replace("\\", "/"))
                target = next((p for p in self.units if posixpath.basename(p) == name), "")
            target = target or self.targets.get(re.sub(r"\.exe$", "", name.lower()), "")
            self.external.append({"from": fid, "line": c.line, "name": name[:60] or "(不明)", "target": target, "what": hit[0].replace("{0}", "").replace("  ", " ")})
        elif hit[1] in ("読込", "保存"):
            m = re.search(rf"[^\s\"'`(),/\\]+\.(?:{_DATA})\b", arg, re.I)
            if m and not re.match(r"^\w+\.(?:json|key|out|res|log|text|k)$", arg) and {"dir": hit[1], "name": m.group(), "from": fid, "line": c.line} not in self.io:
                self.io.append({"dir": hit[1], "name": m.group(), "from": fid, "line": c.line})

    # ---- 起動点 ----
    def entries(self) -> list[dict]:
        out, used = [], set()
        cmds = launch.commands(self.root)
        imported = {x for v in self.loads.values() for x in v}

        def add(kind, title, path, fid, how, command="", rank=5):
            if (path, fid) not in used:
                used.add((path, fid))
                out.append({"id": f"{path}|{fid}", "kind": kind, "title": title, "path": path, "func": fid, "how": how, "command": command, "rank": rank})
        for p in iter_files(self.root, limit=5000):
            rel = rel_of(self.root, p)
            if p.suffix.lower() in launch.SCRIPTS and rel.count("/") <= 2:
                steps = launch.script_steps(self.root, p)
                if any(s["target"] for s in steps):
                    add("起動用ファイル", p.name, rel, "", "ダブルクリックなどで、このファイルから始める", rank=1)
        for fid, (u, f) in self.funcs.items():
            base = posixpath.basename(u.path)
            cmd = next((c["command"] for c in cmds if c["path"] == u.path and c["kind"] == "起動"), "")
            test = bool(re.search(r"(^|/)(tests?/|test_)|[._](?:test|spec)\.\w+$", u.path))
            if f.kind == "main" or f.entry and f.name in ("main", "Main"):
                if not cmd and f.name in ("main", "Main"):
                    cmd = next((c["command"] for c in cmds if c["kind"] == "起動" and c["lang"] == u.lang.label), "")
                add("プログラム", f"{base} を起動", u.path, fid, f.entry, cmd, 9 if test else 2)
            elif f.key == TOP:
                fam = u.lang.family
                if base == "__main__.py" or (fam == "cs" and base.lower() == "program.cs"):
                    add("プログラム", f"{posixpath.dirname(u.path) or base} を起動", u.path, fid, "起動すると、上から順に動く", cmd, 2)
                elif fam == "js" and u.path not in imported and not test and not re.search(r"\.config\.\w+$", base):
                    add("プログラム", f"{base} を起動", u.path, fid, "読み込まれると、上から順に動く", cmd, 3)
                elif fam == "python" and u.path not in imported and f"{u.path}#__main__" not in self.funcs and not test:
                    add("プログラム", f"{base} を起動", u.path, fid, "起動すると、上から順に動く", f"{{python}} {u.path}", 4)
        for u in self.units.values():
            if u.lang is HTML:
                fid = next((f"{u.path}#{k}" for k in (TOP, "(画面の操作)") if f"{u.path}#{k}" in self.funcs), "")
                add("画面", f"{posixpath.basename(u.path)} を開く", u.path, fid, "ブラウザで開くと、画面が表示される", rank=3)
        out.sort(key=lambda e: (e["rank"], e["path"].count("/"), e["path"]))
        return out

    def _starts(self, e: dict) -> list[str]:
        """起動点から最初に動くもの。"""
        path, out = e["path"], []
        if not e["func"] and path not in self.units:
            for s in launch.script_steps(self.root, self.root / path):
                if s["target"]:
                    out += self._file_starts(s["target"])
            return list(dict.fromkeys(out))
        return self._file_starts(path) if e["func"] == "" or language_for(path) is HTML else self._file_starts(path, e["func"])

    def _reach(self, starts: list[str]) -> set[str]:
        mine: set[str] = set()
        stack = list(starts)
        while stack:
            x = stack.pop()
            if x not in mine:
                mine.add(x)
                stack += [y["to"] for y in self.out.get(x, [])]
        return mine

    def ran_entry(self, ran: dict, main: str = "") -> str:
        """記録した実行が始まった起動点。最初の処理が動いていないものは選ばず、見つからなければ空。"""
        best, top = "", None
        for e in self.entries():
            script = not e["func"] and e["path"] not in self.units
            if script:       # 起動用ファイルは、そこから始まるプログラムの入り口が動いたかで見る
                heads = [self._file_starts(s["target"])[-1:] for s in launch.script_steps(self.root, self.root / e["path"]) if s["target"]]
                heads = [x for h in heads for x in h]
            else:
                heads = [e["func"]]
            if not any(x in ran for x in heads):
                continue
            # 記録したのはプログラムそのものなので、それを起動用ファイルより先に選ぶ。同じなら、動いた処理を多く含むもの
            score = (bool(main) and e["path"] == main, not script, len(self._reach(self._starts(e)) & ran.keys()))
            if top is None or score > top:
                best, top = e["id"], score
        return best

    def _file_starts(self, path: str, fid: str = "") -> list[str]:
        out = []
        for p in reversed(self.chain(path)):      # 先に読み込まれるものから
            if f"{p}#{TOP}" in self.funcs:
                out.append(f"{p}#{TOP}")
        for k in ("__main__", "main", "(画面の操作)"):
            if not fid and f"{path}#{k}" in self.funcs:
                out.append(f"{path}#{k}")
                break
        if fid and fid not in out:
            out.append(fid)
        return out

    def chain(self, path: str) -> list[str]:
        """読み込まれるファイルを、手前から順に。"""
        out: list[str] = []

        def visit(p):
            if p in out or p not in self.units:
                return
            out.append(p)
            for q in self.loads.get(p, []):
                visit(q)
        visit(path)
        return out

    def story(self, entry_id: str, limit: int = 150) -> dict:
        e = next((x for x in self.entries() if x["id"] == entry_id), None)
        if not e:
            raise IntakeError("起動点が見つかりません。読み込み直してください。", "missing")
        rows, seen = [], set()

        def visit(fid, depth, edge, trail):
            if len(rows) >= limit:
                return
            again = fid in seen
            rows.append({"id": fid, "depth": depth, "again": again, "loop": fid in trail, "later": bool(edge and edge["later"]),
                         "weak": bool(edge and edge["weak"]), "via": edge["via"] if edge else "", **self.brief(fid)})
            if again or depth >= 12:
                return
            seen.add(fid)
            for x in self.out.get(fid, []):
                visit(x["to"], depth + 1, x, trail | {fid})
        script = launch.script_steps(self.root, self.root / e["path"]) if e["path"] not in self.units else []
        # 起動するファイル自身(画面なら、直接読み込むスクリプト)から始める。ほかは読み込まれるだけなので、準備として分ける
        own = {s["target"] for s in script if s["target"]} or {e["path"]}
        own |= {q for p in own if p in self.units and self.units[p].lang is HTML for q in self.loads.get(p, [])}
        starts = self._starts(e)
        if not any(s.split("#")[0] in own for s in starts):
            own = {s.split("#")[0] for s in starts}
        prep = [s for s in starts if s.split("#")[0] not in own]
        for s in starts:
            if s not in seen and s not in prep:
                visit(s, 0, None, frozenset())
        files: list[str] = []
        for p in ([s["target"] for s in script if s["target"]] if script else [e["path"]]):
            files += [x for x in self.chain(p) if x not in files]
        needs: dict[str, list[str]] = {}
        for p in files:
            for m, _ in self.units[p].imports:
                n = self._package(self.units[p], m)
                if n:
                    needs.setdefault(n, []).append(p)
        return {"entry": e, "script": script, "rows": rows, "prep": [{"id": s, **self.brief(s)} for s in prep], "cut": len(rows) >= limit,
                "files": [{"path": p, **self.file_brief(p)} for p in files[:80]],
                "needs": [{"name": k, "std": _standard(k, self.units[v[0]].lang.family), "files": v} for k, v in needs.items()],
                "external": [x for x in self.external if x["from"] in seen], "io": [x for x in self.io if x["from"] in seen]}

    def _package(self, u, mod) -> str:
        if self.module(u, mod) or mod.startswith((".", "/", "crate", "super", "self", "mod ", '"', "http")):
            return ""
        fam = u.lang.family
        if fam == "python":
            top = mod.split(".")[0]
            return "" if any(x.removesuffix(".py") == top for p in self.units for x in p.split("/")) else top
        if fam == "js":
            return "/".join(mod.split("/")[:2 if mod.startswith("@") else 1])
        if fam == "rust":
            return mod.split("::")[0]
        if fam == "cpp":
            return mod.strip("<>")
        return mod

    # ---- 画面に渡す形 ----
    def brief(self, fid: str) -> dict:
        u, f = self.funcs[fid]
        return {"name": f.name, "qualname": f.qualname, "path": u.path, "line": f.start, "kind": f.kind, "doc": f.doc, "gloss": f.gloss,
                "tags": f.tags(), "route": f.route, "lang": u.lang.label, "owner": f.owner, "size": sum(1 for _ in flat_steps(f.steps))}

    def file_brief(self, path: str) -> dict:
        u = self.units[path]
        tags: dict[str, int] = {}
        for f in u.funcs:
            for t in f.tags():
                tags[t] = tags.get(t, 0) + 1
        top = sorted(tags, key=lambda t: -tags[t])[:4]
        return {"lang": u.lang.label, "doc": u.doc, "tags": top, "lines": len(u.lines), "count": len(u.funcs), "error": u.error}

    def overview(self) -> dict:
        entries = self.entries()
        reached: set[str] = set()
        for e in entries:
            mine = self._reach(self._starts(e))
            reached |= mine
            e["size"] = len(mine)
            e["doc"] = self.units[e["path"]].doc if e["path"] in self.units else ""
        entries.sort(key=lambda e: (e["rank"], not e["size"]))
        files = []
        for p, u in self.units.items():
            files.append({"path": p, **self.file_brief(p), "loads": self.loads.get(p, []),
                          "funcs": [{"id": f"{p}#{f.key}", **self.brief(f"{p}#{f.key}"), "end": f.end, "entry": f.entry,
                                     "reached": f"{p}#{f.key}" in reached} for f in u.funcs]})
        return {"files": files, "edges": self.edges, "entries": entries, "external": self.external, "io": self.io, "cut": self.cut,
                "commands": launch.commands(self.root)}

    def overlay(self, snap: dict) -> dict:
        """実行の記録を、処理(fid)に対応づける。{fid: {calls, ms, self, error}}"""
        by_path: dict[str, list] = {}
        for fid, (u, f) in self.funcs.items():
            by_path.setdefault(u.path, []).append((fid, f))
        out: dict[str, dict] = {}
        lost = 0

        def inner(path, line):
            hit = [(fid, f) for fid, f in by_path.get(path, []) if f.start <= line <= f.end and f.key != TOP]
            return min(hit, key=lambda x: x[1].end - x[1].start)[0] if hit else ""

        def add(fid, calls, ms, own):
            r = out.setdefault(fid, {"calls": 0, "ms": 0.0, "self": 0.0})
            r["calls"] += calls
            r["ms"] = max(r["ms"], ms)            # 同じ処理に対応した記録は、長い方を使う
            r["self"] += own
        # 無名関数は後に、上の行から見る。処理の回数にするのはいちばん外側の1つだけで、その中の無名関数は足さない
        def order(r):
            anon = isinstance(r, list) and len(r) >= 6 and r[2] in ("(anonymous)", "<lambda>") and isinstance(r[1], int)
            return (1, r[1]) if anon else (0, 0)
        named: set[str] = set()
        for row in sorted(snap.get("fn", []), key=order):
            if not (isinstance(row, list) and len(row) >= 6 and isinstance(row[0], str) and isinstance(row[1], int)):
                continue
            path, line, name, calls, ms, own = row[:6]
            fid = ""
            if len(row) >= 7 and row[6] == "native":     # C++ / Rust は差し込んだ位置(関数の開始行)で決まる
                fid = next((fid for fid, f in by_path.get(path, []) if f.start == line and f.key != TOP), "")
            elif name == "<module>":
                fid = f"{path}#{TOP}" if f"{path}#{TOP}" in self.funcs else ""
                if snap.get("main") == path and f"{path}#__main__" in self.funcs:
                    add(f"{path}#__main__", 1, ms, 0)
            elif name in ("(anonymous)", "<lambda>"):
                fid = inner(path, line)
                if fid in named:
                    out[fid]["self"] += own
                    continue
            elif not name.startswith("<"):
                same = [(fid, f) for fid, f in by_path.get(path, []) if f.name.split(".")[-1] == name and f.start - 15 <= line <= f.end]
                fid = min(same, key=lambda x: abs(x[1].start - line))[0] if same else ""
            if fid:
                named.add(fid)
                add(fid, calls or (1 if ms else 0), ms, own)
            elif not name.startswith("<") and not (path in self.units and name in self.units[path].classes):
                lost += 1
        exc = snap.get("exc") if isinstance(snap.get("exc"), dict) else None
        at = ""
        if exc and isinstance(exc.get("where"), list) and len(exc["where"]) == 2:
            at = inner(*exc["where"]) or (f"{exc['where'][0]}#{TOP}" if f"{exc['where'][0]}#{TOP}" in self.funcs else "")
            if at:
                out.setdefault(at, {"calls": 1, "ms": 0.0, "self": 0.0})["error"] = f"{exc.get('type', '')}: {exc.get('msg', '')}"
                out[at]["line"] = exc["where"][1]
        return {"funcs": out, "lost": lost, "error_at": at, "counted": snap.get("how") == "count"}

    def detail(self, fid: str) -> dict:
        if fid not in self.funcs:
            raise IntakeError("この処理は見つかりません。読み込み直してください。", "missing")
        u, f = self.funcs[fid]
        flat = [s for _, s in flat_steps(f.steps)]
        links: dict[int, list] = {}
        for e in self.out.get(fid, []):
            k = max((i for i, s in enumerate(flat) if s.line <= e["line"]), default=None)
            if k is not None:
                links.setdefault(k, []).append({**e, **self.brief(e["to"])})
        rows = [{"depth": d, "type": s.type, "text": s.text, "line": s.line, "tag": s.tag, "code": s.code[:300], "links": links.get(i, [])}
                for i, (d, s) in enumerate(flat_steps(f.steps))]
        return {"id": fid, **self.brief(fid), "args": list(f.args), "entry": f.entry, "end": f.end, "steps": rows, "code": f.code[:60000],
                "calls": [{**e, **self.brief(e["to"])} for e in self.out.get(fid, [])],
                "callers": [{**e, **self.brief(e["from"])} for e in self.into.get(fid, [])],
                "external": [x for x in self.external if x["from"] == fid], "io": [x for x in self.io if x["from"] == fid]}


def _route(path: str):
    return re.compile(re.sub(r"\\?:\w+|<[^>]+>|\\\{[^}]*\\\}", "[^/]+", re.sub(r"([.+?^$()\[\]{}|\\])", r"\\\1", path)))


def _standard(name: str, fam: str) -> bool:
    from .callers import _NODE
    if fam == "python":
        return name in sys.stdlib_module_names
    if fam == "js":
        return name in _NODE or name.startswith("node:")
    if fam == "rust":
        return name in ("std", "core", "alloc")
    if fam == "cs":
        return name.split(".")[0] in ("System", "Microsoft")
    return "/" not in name and not name.endswith((".h", ".hpp")) or name in (
        "stdio.h", "stdlib.h", "string.h", "math.h", "time.h", "stdint.h", "windows.h", "assert.h", "ctype.h", "stddef.h", "stdbool.h", "limits.h", "float.h")
