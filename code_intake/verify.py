"""構文チェックと、利用者が登録したコマンドの実行。"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import tempfile
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from .errors import IntakeError
from .paths import BUILT_DIRS, iter_files, rel_of
from .textio import TextDoc

MAX_LOG = 1_000_000
TRACERS = Path(__file__).resolve().parent / "tracers"
_PY = re.compile(r"^(?:py|python[\d.]*|pythonw?|python\d?\.exe|py\.exe)$", re.I)
MAX_TIMEOUT = 3600


def syntax_report(root: Path) -> dict:
    """対応する言語の全ファイルを調べる。実行はしない。Python以外は、かっこや文字列の閉じ忘れだけを見る。"""
    from .languages import language_for
    errors, count = [], 0
    for p in iter_files(root):
        lang = language_for(p.name)
        rel = rel_of(root, p)
        if not lang or lang.name != "python" and (set(rel.lower().split("/")[:-1]) & BUILT_DIRS or p.stat().st_size > 1_000_000 or ".min." in p.name):
            continue
        count += 1
        try:
            e = lang.check(TextDoc.from_bytes(p.read_bytes()).text)
        except (IntakeError, OSError) as x:
            e = {"line": 1, "message": str(x)}
        if e:
            errors.append({"path": rel, **e})
    return {"count": count, "errors": errors}


def argv_of(command: str):
    """シェルは通さない。{python} は今動いているPythonに置き換える。"""
    command = command.strip()
    if not command:
        raise IntakeError("コマンドが空です。", "command")
    if sys.platform == "win32":
        return windows_command(command, shutil.which)
    try:
        return [x.replace("{python}", sys.executable) for x in shlex.split(command)]
    except ValueError as e:
        raise IntakeError(f"コマンドの書き方が正しくありません: {e}", "command") from None


def trace_argv(command: str, platform: str = sys.platform) -> list[str] | None:
    """進み具合を記録できるコマンドなら、トレーサを通す形にして返す。できなければ None。
    対象: Pythonのファイルかモジュール({python} x.py、python -m x)と、Node.jsのファイル(node x.js)。"""
    try:
        parts = shlex.split(command.strip(), posix=platform != "win32")
    except ValueError:
        return None
    parts = [x[1:-1] if len(x) > 1 and x[0] == x[-1] == '"' else x for x in parts]
    if not parts:
        return None
    exe = parts[0].replace("{python}", sys.executable)
    name = re.split(r"[\\/]", exe)[-1]
    rest = parts[1:]
    if parts[0] == "{python}" or _PY.match(name) or os.path.realpath(exe) == os.path.realpath(sys.executable):
        if name.lower().startswith("py") and not name.lower().startswith("python") and rest[:1] and re.fullmatch(r"-[23][\d.]*", rest[0]):
            exe, rest = exe, rest[1:]          # py -3 x.py
            pre = [parts[0], parts[1]]
        else:
            pre = [exe]
        while rest and rest[0] in ("-u", "-B", "-O", "-OO", "-E", "-s", "-I"):
            rest = rest[1:]
        if rest[:1] == ["-m"] and len(rest) > 1:
            return pre + [str(TRACERS / "tracer.py"), "module", rest[1], *rest[2:]]
        if rest and rest[0].lower().endswith((".py", ".pyw")):
            return pre + [str(TRACERS / "tracer.py"), "script", rest[0], *rest[1:]]
        return None
    if re.fullmatch(r"node(?:\.exe)?", name, re.I) and rest and rest[0].lower().endswith((".js", ".mjs", ".cjs")):
        return [exe, "--require", str(TRACERS / "tracer_node.js"), *rest]
    return None


def windows_command(command: str, which) -> str:
    """Windowsの npm などは npm.cmd なので、名前だけでは起動できない。実体の場所に置き換える。"""
    command = command.replace("{python}", f'"{sys.executable}"')
    m = re.match(r'\s*(?:"([^"]+)"|(\S+))(.*)$', command, re.S)
    if not m:
        return command
    name = m.group(1) or m.group(2)
    found = which(name)
    return f'"{found}"{m.group(3)}' if found and found.lower().endswith((".cmd", ".bat")) else command


def decode_log(data: bytes) -> str:
    for enc in ("utf-8", "cp932"):
        try:
            return data.decode(enc).replace("\r\n", "\n")
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


class Job:
    """1回の実行。先に動かす手順(ビルドなど)があれば順に動かし、失敗したらそこで止める。
    時間切れと中止では、子プロセスもまとめて止める。

    trace: Python / Node の本番の手順を、トレーサを通して動かす。
    native: C++ / Rust の記録用の写しの計測表(sites)。あれば本番の手順に記録先を渡す。
    """

    def __init__(self, command: str, cwd: Path, timeout: float, trace: bool = False,
                 before: list | tuple = (), native: list | None = None):
        self.id = uuid.uuid4().hex
        self.command, self.cwd = command, cwd
        self.timeout = min(max(float(timeout), .1), MAX_TIMEOUT)
        self.log = bytearray()
        self.dropped = False
        self.status = "running"     # running / ok / failed / timeout / stopped
        self.code: int | None = None
        self.started = time.monotonic()
        self.seconds = 0.0
        self.lock = threading.Lock()
        self._stop = threading.Event()
        # (名前, コマンド, 制限時間)。最後が本番
        self.steps = [(str(n), str(c), min(max(float(t), .1), MAX_TIMEOUT)) for n, c, t in before] + [("", command, self.timeout)]
        self.step = 0
        self.failed_step = ""
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        self.trace_file: Path | None = None
        self.native_sites = native
        self._snap, self._snap_at, self._final = None, 0, None
        self._tmp: Path | None = None
        if (trace and trace_argv(command)) or native is not None:
            # 進み具合は一時ファイルでやり取りする。ポートは開かない
            self._tmp = Path(tempfile.mkdtemp(prefix="code-intake-trace-"))
            if trace and trace_argv(command):
                self.trace_file = self._tmp / "trace.json"
        self.proc = self._spawn(0)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @property
    def traced(self) -> bool:
        return bool(self.trace_file) or self.native_sites is not None

    def _spawn(self, i: int):
        name, command, _ = self.steps[i]
        argv, env = argv_of(command), dict(self.env)
        if i == len(self.steps) - 1:
            if self.trace_file:
                env.update({"CODE_INTAKE_ROOT": str(self.cwd), "CODE_INTAKE_TRACE": str(self.trace_file), "FORCE_COLOR": "0",
                            "CODE_INTAKE_COUNT": "1"})   # どの処理が動いたかを確実に残すため、回数を数える
                argv = trace_argv(command)
            if self.native_sites is not None:
                env["CODE_INTAKE_TRACE_DIR"] = str(self._tmp)
        if len(self.steps) > 1:
            with self.lock:
                self.log += f"{'' if i == 0 else chr(10)}▶ {name or '本番'}: {command}\n".encode("utf-8")
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} \
            if sys.platform == "win32" else {"start_new_session": True}
        try:
            return subprocess.Popen(argv, cwd=self.cwd, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **kw)
        except FileNotFoundError:
            exe = argv_of(command)[0] if sys.platform != "win32" else command.split()[0]
            raise IntakeError(f"「{exe}」が見つかりません。このPCに入っているか、名前が正しいかを確かめてください。", "command") from None
        except (OSError, ValueError) as e:
            raise IntakeError(f"コマンドを起動できません: {e}", "command") from None

    def _read(self, proc):
        fd = proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 1 << 16)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:
                self.log += chunk
                if len(self.log) > MAX_LOG:
                    del self.log[:len(self.log) - MAX_LOG]
                    self.dropped = True

    def _run(self):
        status = None
        for i in range(len(self.steps)):
            if i:
                try:
                    self.proc = self._spawn(i)
                except IntakeError as e:
                    with self.lock:
                        self.log += f"{e}\n".encode("utf-8")
                    self.code, status = None, "failed"
                    break
            self.step = i
            status = self._wait(self.proc, self.steps[i][2])
            if status or self.code != 0:
                if i < len(self.steps) - 1:
                    self.failed_step = self.steps[i][0]
                break
        self.seconds = time.monotonic() - self.started
        if self._tmp:
            self._final = self.trace()    # 最後の状況を読んでから、一時ファイルを片付ける
            shutil.rmtree(self._tmp, ignore_errors=True)
        self.status = status or ("ok" if self.code == 0 else "failed")

    def _wait(self, proc, limit: float):
        status, began = None, time.monotonic()
        reader = threading.Thread(target=self._read, args=(proc,), daemon=True)
        reader.start()
        while proc.poll() is None:
            if self._stop.wait(.05):
                status = "stopped"
            elif time.monotonic() - began > limit:
                status = "timeout"
            if status:
                self._kill()
                break
        self.code = proc.wait()
        reader.join(1)
        if reader.is_alive():   # 残った子プロセスが出力をつかんでいる
            self._kill()
            reader.join(1)
        if not reader.is_alive():
            proc.stdout.close()
        return status

    def _kill(self):
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True)
            if self.proc.poll() is None:
                self.proc.kill()
            return
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def stop(self):
        self._stop.set()
        self.thread.join(5)

    def trace(self) -> dict | None:
        """トレーサが書き出した最新の状況。書き換え中や壊れたものは読み飛ばす。"""
        if self._final is not None or not self._tmp:
            return self._final
        f = self.trace_file
        if f:
            try:
                at = f.stat().st_mtime_ns
                if at != self._snap_at:
                    snap = json.loads(f.read_text("utf-8"))
                    if isinstance(snap, dict) and isinstance(snap.get("fn"), list):
                        self._snap, self._snap_at = snap, at
            except (OSError, ValueError):
                pass
        if self.native_sites is None:
            return self._snap
        from .native import merge
        return merge(self._snap, self._tmp, self.native_sites)

    def to_dict(self) -> dict:
        with self.lock:
            text = decode_log(bytes(self.log))
        running = self.status == "running"
        d = {"job": self.id, "command": self.command, "status": self.status, "code": None if running else self.code,   # 途中は、前の段の終了コードを出さない
             "log": ("(前半は省略)\n" if self.dropped else "") + text,
             "seconds": round(time.monotonic() - self.started if running else self.seconds, 2),
             "traced": self.traced, "stack": (self.trace() or {}).get("stack", []) if running else []}
        if len(self.steps) > 1:
            d["step"] = self.steps[self.step][0] or "本番"
            d["failed_step"] = self.failed_step
        return d


_FRAMES = [re.compile(x, re.M) for x in (
    r'File "(?P<path>[^"]+)", line (?P<line>\d+)',                                       # Python
    r"^\s*(?P<path>(?:[A-Za-z]:)?[^:\n(]+?\.\w+):(?P<line>\d+)(?::\d+)?:\s*(?:fatal )?(?:error|エラー)",     # gcc / clang
    r"^\s*(?P<path>(?:[A-Za-z]:)?[^:\n(]+?\.\w+)\((?P<line>\d+)(?:,\d+)*\)\s*:\s*(?:fatal )?(?:error|エラー)",   # MSVC / C# / tsc
    r"-->\s*(?P<path>[^:\n]+\.rs):(?P<line>\d+):\d+",                                          # Rust
    r"(?:\(|at |file://)(?P<path>(?:/|[A-Za-z]:[\\/])[^():\n]+\.[cm]?[jt]sx?):(?P<line>\d+)(?::\d+)?")]      # Node.js


def frames(log: str) -> list[tuple[str, int]]:
    """ログに出てくるエラーの場所。出てきた順。"""
    hits = sorted((m.start(), m.group("path").strip(), int(m.group("line"))) for rx in _FRAMES for m in rx.finditer(log))
    return [(p, n) for _, p, n in hits]


def ai_message(root: Path, command: str, status: str, log: str, changed: list[tuple[str, str]] = ()) -> str:
    """失敗したときに、AIへ貼り付ける文面を作る。"""
    from .languages import language_for
    from .matching import flatten
    word = {"timeout": "時間切れで止まりました", "stopped": "途中で中止しました"}.get(status, "失敗しました")
    out = ["次のコマンドが" + word + "。原因を調べて、直したコードを出してください。",
           "変更する関数やクラスは省略せず、全体を書いてください。コードブロックの1行目に、ファイルの場所をコメントで書いてください。", "", "## コマンド", "", "```", command, "```", "",
           "## エラー", "", "````", log.strip()[-6000:], "````"]
    seen, blocks = set(), []
    places = frames(log)
    # Pythonは最後の行が原因に近く、コンパイラは最初のエラーが原因に近い
    for name, line in reversed(places) if "Traceback" in log else places:
        p = Path(name)
        try:
            p = (p if p.is_absolute() else root / p).resolve()
            rel = p.relative_to(root).as_posix()
            doc = TextDoc.from_bytes(p.read_bytes())
        except (ValueError, OSError, IntakeError):
            continue
        lang = language_for(rel)
        secs = lang.split(doc.lines)[0] if lang else []
        inside = [s for s in flatten(secs) if s.start < line <= s.end]
        small = [s for s in inside if not s.children] or inside
        a, b = (small[-1].start, small[-1].end) if small else (max(0, line - 11), line + 10)
        a, b = (a, b) if b - a <= 200 else (max(a, line - 40), min(b, line + 40))
        if (rel, a) in seen or len(blocks) >= 6:
            continue
        seen.add((rel, a))
        blocks.append(f"### {rel}({a + 1}行目から、エラーは{line}行目)\n\n````{lang.name if lang else ''}\n"
                      + "\n".join(doc.lines[a:b]) + "\n````")
    if blocks:
        out += ["", "## 関連するコード", "", "\n\n".join(blocks)]
    if changed:
        out += ["", "## 直前に適用した変更"]
        for rel, diff in changed:
            out += ["", f"### {rel}", "", "````diff", diff[:6000], "````"]
    return "\n".join(out) + "\n"
