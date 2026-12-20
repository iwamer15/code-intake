"""Pythonの実行トレーサ。利用者が「実行」を押したときだけ、対象のプログラムと同じプロセスで動く。

    python tracer.py script <ファイル> [引数...]
    python tracer.py module <モジュール名> [引数...]

対象のプログラムは変更しない。集めた状況は、環境変数 CODE_INTAKE_TRACE のファイル(JSON)に
0.3秒ごとに書き出す。ソケットやWebSocketは使わない。
対象の環境のPythonで直接動かすため、標準ライブラリだけを使い、Python 3.8 でも動く書き方にする。
(code-flow-viewer の codeflow/tracer.py をもとに作成)

集めるもの:
  * 関数ごとの呼び出し回数 … Python 3.12以降は sys.monitoring(軽い)。それより前は sys.setprofile(数倍遅くなることがある)
  * 関数ごとの時間         … 10ミリ秒ごとにスタックを調べる(累計=スタック上にいた時間、自身=いちばん内側だった時間)
  * いま動いている位置     … メインスレッドのスタック(プロジェクト内の関数だけ)
  * 止まった原因           … 例外の種類と、プロジェクト内で最後に通った場所
"""
import json
import os
import runpy
import sys
import threading
import time
import traceback

_ROOT = os.path.realpath(os.environ.get("CODE_INTAKE_ROOT") or os.getcwd())
_ROOT_N = os.path.normcase(_ROOT)
_SELF_N = os.path.normcase(os.path.realpath(__file__))
_SKIP = {".venv", "venv", "env", "site-packages", "dist-packages", "node_modules", "__pycache__", ".tox", "build", "dist"}
_OUT = os.environ.get("CODE_INTAKE_TRACE", "")
_rel = {}


def rel_of(filename):
    """プロジェクト内のファイルなら相対パス('/' 区切り)、それ以外は ''。"""
    r = _rel.get(filename)
    if r is not None:
        return r
    r = ""
    if filename and not filename.startswith("<"):
        try:
            real = os.path.realpath(filename)
            n = os.path.normcase(real)
            if n.startswith(_ROOT_N + os.sep) and n != _SELF_N:
                rel = os.path.relpath(real, _ROOT).replace(os.sep, "/")
                if not any(p in _SKIP or p.startswith(".") for p in rel.split("/")[:-1]):
                    r = rel
        except (OSError, ValueError):
            r = ""
    _rel[filename] = r
    return r


calls = {}        # (rel, 最初の行, 名前) -> 回数
incl = {}         # -> 累計秒
selft = {}        # -> 自身の秒


def _count(code):
    rel = rel_of(code.co_filename)
    if not rel:
        return False
    k = (rel, code.co_firstlineno, code.co_name)
    calls[k] = calls.get(k, 0) + 1
    return True


def install_counter():
    mon = getattr(sys, "monitoring", None)
    if mon is not None:
        for tid in (mon.PROFILER_ID, 3, 4, 5):
            try:
                mon.use_tool_id(tid, "code-intake")
            except ValueError:
                continue

            def on_start(code, _offset, _mon=mon):
                return None if _count(code) else _mon.DISABLE   # プロジェクトの外は二度と呼ばれない

            mon.register_callback(tid, mon.events.PY_START, on_start)
            mon.set_events(tid, mon.events.PY_START)
            return "count"
    keys = {}

    def prof(frame, event, _arg):
        if event != "call":
            return
        code = frame.f_code
        k = keys.get(code)
        if k is None:
            rel = rel_of(code.co_filename)
            k = keys[code] = (rel, code.co_firstlineno, code.co_name) if rel else False
        if k and not (frame.f_lasti > 0 and code.co_flags & 0x2A0):   # 再開したジェネレータは数えない
            calls[k] = calls.get(k, 0) + 1

    sys.setprofile(prof)
    threading.setprofile(prof)
    return "count"


def stack_of(frame):
    out = []
    while frame is not None:
        code = frame.f_code
        rel = rel_of(code.co_filename)
        if rel:
            out.append([rel, code.co_firstlineno, code.co_name, frame.f_lineno])
        frame = frame.f_back
    out.reverse()
    return out


class Reporter(threading.Thread):
    def __init__(self, main_ident):
        threading.Thread.__init__(self, daemon=True, name="code-intake-trace")
        self.main_ident = main_ident
        self.t0 = time.perf_counter()
        self.stop_ev = threading.Event()
        self.exc = None
        self.how = "sample"
        self.main = ""            # 直接起動したファイル(__main__ として動いたもの)

    def snapshot(self, done=False):
        main = stack_of(sys._current_frames().get(self.main_ident))
        fn = [[k[0], k[1], k[2], calls.get(k, 0), round(incl.get(k, 0.0) * 1000, 1), round(selft.get(k, 0.0) * 1000, 1)]
              for k in set(calls) | set(incl)]
        msg = {"t": round(time.perf_counter() - self.t0, 3), "stack": [] if done else main, "fn": fn, "done": done,
               "how": self.how, "main": self.main, "lang": "python", "version": "%d.%d" % sys.version_info[:2]}
        if self.exc:
            msg["exc"] = self.exc
        return msg

    def write(self, msg):
        if not _OUT:
            return
        try:
            with open(_OUT + ".tmp", "w", encoding="utf-8") as f:
                json.dump(msg, f, ensure_ascii=False)
            os.replace(_OUT + ".tmp", _OUT)
        except OSError:
            pass

    def run(self):
        last_write = 0.0
        last = time.perf_counter()
        while not self.stop_ev.wait(0.01):
            now = time.perf_counter()
            dt, last = now - last, now
            try:
                for tid, fr in list(sys._current_frames().items()):
                    if tid == self.ident:
                        continue
                    st = stack_of(fr)
                    if not st:
                        continue
                    k = tuple(st[-1][:3])
                    selft[k] = selft.get(k, 0.0) + dt
                    for key in {tuple(f[:3]) for f in st}:
                        incl[key] = incl.get(key, 0.0) + dt
                if now - last_write >= 0.3:
                    last_write = now
                    self.write(self.snapshot())
            except Exception:  # noqa: BLE001  記録の失敗で対象のプログラムを止めない
                pass

    def finish(self):
        self.stop_ev.set()
        self.join(1)
        self.write(self.snapshot(done=True))


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("script", "module"):
        print("usage: tracer.py script|module <target> [args...]", file=sys.stderr)
        return 2
    mode, target, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    rep = Reporter(threading.get_ident())
    want = os.environ.get("CODE_INTAKE_COUNT", "auto")      # auto: 軽く数えられる 3.12 以降だけ数える
    if want == "1" or (want == "auto" and hasattr(sys, "monitoring")):
        rep.how = install_counter()
    rep.start()
    code = 0
    try:
        if mode == "script":
            path = os.path.abspath(target)
            rep.main = rel_of(path)
            sys.argv = [path] + args
            sys.path[0] = os.path.dirname(path)
            runpy.run_path(path, run_name="__main__")
        else:
            sys.argv = [target] + args
            sys.path[0] = os.getcwd()
            try:
                import importlib.util
                spec = importlib.util.find_spec(target)
                origin = spec and spec.origin or ""
                if spec and spec.submodule_search_locations:
                    origin = os.path.join(list(spec.submodule_search_locations)[0], "__main__.py")
                rep.main = rel_of(origin)
            except Exception:  # noqa: BLE001
                pass
            runpy.run_module(target, run_name="__main__", alter_sys=True)
    except SystemExit as e:
        c = e.code
        code = c if isinstance(c, int) else (0 if c is None else 1)
        if c is not None and not isinstance(c, int):
            print(c, file=sys.stderr)
    except BaseException as e:  # noqa: BLE001
        where = None
        for fr in reversed(traceback.extract_tb(e.__traceback__)):
            if rel_of(fr.filename):
                where = [rel_of(fr.filename), fr.lineno]
                break
        rep.exc = {"type": type(e).__name__, "msg": str(e)[:500], "where": where}
        lines = traceback.format_exception(type(e), e, e.__traceback__)
        print("".join(x for x in lines if "tracer.py" not in x and "runpy.py" not in x), end="", file=sys.stderr)
        code = 1
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        rep.finish()
    return code


if __name__ == "__main__":
    sys.exit(main())
