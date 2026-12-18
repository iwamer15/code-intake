"""構文チェックと、利用者が登録したコマンドの実行。"""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from .errors import IntakeError
from .paths import iter_files, rel_of
from .sections import check_syntax
from .textio import TextDoc

MAX_LOG = 1_000_000
MAX_TIMEOUT = 3600


def syntax_report(root: Path) -> dict:
    """全Pythonファイルを調べる。実行はしない。"""
    errors, count = [], 0
    for p in iter_files(root, ".py"):
        count += 1
        rel = rel_of(root, p)
        try:
            e = check_syntax(TextDoc.from_bytes(p.read_bytes()).text)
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
        return command.replace("{python}", f'"{sys.executable}"')
    try:
        return [x.replace("{python}", sys.executable) for x in shlex.split(command)]
    except ValueError as e:
        raise IntakeError(f"コマンドの書き方が正しくありません: {e}", "command") from None


def decode_log(data: bytes) -> str:
    for enc in ("utf-8", "cp932"):
        try:
            return data.decode(enc).replace("\r\n", "\n")
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


class Job:
    """1回の実行。時間切れと中止では、子プロセスもまとめて止める。"""

    def __init__(self, command: str, cwd: Path, timeout: float):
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
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} \
            if sys.platform == "win32" else {"start_new_session": True}
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        try:
            self.proc = subprocess.Popen(argv_of(command), cwd=cwd, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **kw)
        except (OSError, ValueError) as e:
            raise IntakeError(f"コマンドを起動できません: {e}", "command") from None
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def _read(self):
        fd = self.proc.stdout.fileno()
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

    def _watch(self):
        status = None
        while self.proc.poll() is None:
            if self._stop.wait(.05):
                status = "stopped"
            elif time.monotonic() - self.started > self.timeout:
                status = "timeout"
            if status:
                self._kill()
                break
        self.code = self.proc.wait()
        self._reader.join(1)
        if self._reader.is_alive():   # 残った子プロセスが出力をつかんでいる
            self._kill()
            self._reader.join(1)
        if not self._reader.is_alive():
            self.proc.stdout.close()
        self.seconds = time.monotonic() - self.started
        self.status = status or ("ok" if self.code == 0 else "failed")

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

    def to_dict(self) -> dict:
        with self.lock:
            text = decode_log(bytes(self.log))
        running = self.status == "running"
        return {"job": self.id, "command": self.command, "status": self.status, "code": self.code,
                "log": ("(前半は省略)\n" if self.dropped else "") + text,
                "seconds": round(time.monotonic() - self.started if running else self.seconds, 2)}


_FRAME = re.compile(r'File "([^"]+)", line (\d+)(?:, in (.+))?')


def ai_message(root: Path, command: str, status: str, log: str, changed: list[tuple[str, str]] = ()) -> str:
    """失敗したときに、AIへ貼り付ける文面を作る。"""
    from .sections import PythonLanguage
    from .matching import flatten
    word = {"timeout": "時間切れで止まりました", "stopped": "途中で中止しました"}.get(status, "失敗しました")
    out = ["次のコマンドが" + word + "。原因を調べて、直したコードを出してください。",
           "変更する関数やクラスは省略せず、全体を書いてください。", "", "## コマンド", "", "```", command, "```", "",
           "## エラー", "", "````", log.strip()[-6000:], "````"]
    seen, blocks = set(), []
    for m in reversed(list(_FRAME.finditer(log))):
        p = Path(m.group(1))
        try:
            p = (p if p.is_absolute() else root / p).resolve()
            rel = p.relative_to(root).as_posix()
            doc = TextDoc.from_bytes(p.read_bytes())
        except (ValueError, OSError, IntakeError):
            continue
        line = int(m.group(2))
        secs, _, _ = PythonLanguage().split(doc.lines)
        inside = [s for s in flatten(secs) if s.start < line <= s.end]
        small = [s for s in inside if not s.children] or inside
        a, b = (small[-1].start, small[-1].end) if small else (max(0, line - 11), line + 10)
        a, b = (a, b) if b - a <= 200 else (max(a, line - 40), min(b, line + 40))
        if (rel, a) in seen or len(blocks) >= 6:
            continue
        seen.add((rel, a))
        blocks.append(f"### {rel}({a + 1}行目から、エラーは{line}行目)\n\n````python\n"
                      + "\n".join(doc.lines[a:b]) + "\n````")
    if blocks:
        out += ["", "## 関連するコード", "", "\n\n".join(blocks)]
    if changed:
        out += ["", "## 直前に適用した変更"]
        for rel, diff in changed:
            out += ["", f"### {rel}", "", "````diff", diff[:6000], "````"]
    return "\n".join(out) + "\n"
