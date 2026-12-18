"""「読む・直す・試す」の繰り返し。書き込みと実行は、1回ごとに利用者の承認を待つ。"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

from .errors import IntakeError
from .llm import LLM
from .paths import iter_files, rel_of, safe_path
from .textio import TextDoc

MAX_STEPS = 50
_SECRET = re.compile(r"(^|/)(\.env[^/]*|.*\.(pem|key|pfx|p12)|id_rsa[^/]*|.*credentials[^/]*|.*secret[^/]*)$", re.I)

SYSTEM = """あなたはPythonのプロジェクトを直す助手です。1回の返答では、次のJSONを1つだけ返してください。
{"action": "list"}  ファイルの一覧を見る
{"action": "read", "path": "相対パス"}  ファイルを読む
{"action": "write", "path": "相対パス", "code": "変更する関数やクラスの全体"}  書き込みを提案する(利用者が確認する)
{"action": "run", "name": "登録済みのコマンド名"}  テストを実行する(利用者が承認する)
{"action": "done", "message": "結果の説明"}  終わる
writeのcodeは省略せずに書いてください。「...」や「既存のまま」のような省略は受け付けられません。
使えるコマンド: {commands}"""


def parse_action(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("JSONがありません")
    d = json.loads(m.group(0))
    if not isinstance(d, dict) or d.get("action") not in ("list", "read", "write", "run", "done"):
        raise ValueError("actionが正しくありません")
    for k in {"read": ["path"], "write": ["path", "code"], "run": ["name"]}.get(d["action"], []):
        if not isinstance(d.get(k), str) or not d[k]:
            raise ValueError(f"{k}がありません")
    return d


class Agent:
    def __init__(self, service, root: Path, llm: LLM, task: str, max_steps: int = 10):
        self.id = uuid.uuid4().hex
        self.svc, self.root, self.llm = service, root, llm
        self.max_steps = max(1, min(int(max_steps), MAX_STEPS))
        self.steps = 0
        self.status = "thinking"   # thinking / approve / running / done / failed / stopped / limit
        self.pending: dict | None = None
        self.events: list[dict] = []
        self.lock = threading.RLock()
        self.stopped = False
        names = [c["name"] for c in service.commands(str(root))]
        self.messages = [{"role": "system", "content": SYSTEM.replace("{commands}", "、".join(names) or "なし")},
                         {"role": "user", "content": task}]
        self.log("依頼", task)
        self._next()

    def log(self, kind: str, text: str, **extra):
        self.events.append({"kind": kind, "text": text[:20000], "time": time.strftime("%H:%M:%S"), **extra})

    def _next(self, feedback: str | None = None):
        if feedback is not None:
            self.messages.append({"role": "user", "content": feedback})
        threading.Thread(target=self._think, daemon=True).start()

    def _think(self):
        with self.lock:
            if self.stopped:
                return
            if self.steps >= self.max_steps:
                self.status = "limit"
                self.log("終了", f"上限の{self.max_steps}回に達したため止めました。")
                return
            self.steps += 1
            self.status = "thinking"
        try:
            reply = self.llm.complete(list(self.messages))
        except IntakeError as e:
            with self.lock:
                self.status = "failed"
                self.log("エラー", e.message)
            return
        with self.lock:
            if self.stopped:
                return
            self.messages.append({"role": "assistant", "content": reply})
            try:
                act = parse_action(reply)
            except (ValueError, json.JSONDecodeError) as e:
                self.log("エラー", f"返答を読み取れません({e})。")
                return self._next(f"返答の形式が正しくありません({e})。JSONを1つだけ返してください。")
            self._handle(act)

    def _handle(self, act: dict):
        a = act["action"]
        if a == "done":
            self.status = "done"
            self.log("完了", act.get("message", ""))
        elif a == "list":
            files = [rel_of(self.root, p) for p in iter_files(self.root, limit=500)]
            self.log("一覧", f"{len(files)}件")
            self._next("\n".join(f for f in files if not _SECRET.search(f)))
        elif a == "read":
            self.log("読む", act["path"])
            self._next(self._read(act["path"]))
        elif a == "write":
            try:
                plan = self.svc.plan(str(self.root), act["path"], act["code"])
            except IntakeError as e:
                self.log("提案を受け付けず", f"{act['path']}: {e.message}")
                return self._next(f"書き込みの提案を受け付けられません: {e.message}")
            self.pending = {"id": uuid.uuid4().hex, "type": "write", "plan": plan}
            self.status = "approve"
            self.log("書き込みの承認待ち", act["path"])
        elif a == "run":
            try:
                c = self.svc.command(self.root, act["name"])
            except IntakeError as e:
                return self._next(e.message)
            self.pending = {"id": uuid.uuid4().hex, "type": "run", "name": c["name"], "command": c["command"]}
            self.status = "approve"
            self.log("実行の承認待ち", f"{c['name']}: {c['command']}")

    def _read(self, rel: str) -> str:
        if _SECRET.search(rel.replace("\\", "/")):
            return "このファイルは秘密情報の可能性があるため読めません。"
        try:
            p = safe_path(self.root, rel)
            data = p.read_bytes()
            if len(data) > 200_000:
                return "ファイルが大きすぎます。"
            return TextDoc.from_bytes(data).text
        except (IntakeError, OSError) as e:
            return f"読めません: {getattr(e, 'message', e)}"

    def approve(self, pid: str, decisions: dict | None = None, sha: str | None = None) -> dict:
        with self.lock:
            p = self._take(pid)
            if p["type"] == "write":
                if not isinstance(sha, str) or not sha:
                    self.pending, self.status = p, "approve"
                    raise IntakeError("仕上がりを確認してから承認してください。", "stale")
                try:
                    r = self.svc.apply(p["plan"]["plan"], decisions or {}, sha, f"AI接続: {p['plan']['path']}")
                except IntakeError:
                    self.pending, self.status = p, "approve"   # 選び直せるよう、承認待ちに戻す
                    raise
                self.log("書き込み", f"{p['plan']['path']} に適用しました", apply=r["apply"])
                self._next(f"{p['plan']['path']} に適用しました。")
                return r
            self.status = "running"
            self.log("実行", p["command"])
        threading.Thread(target=self._run, args=(p["name"],), daemon=True).start()
        return {}

    def _run(self, name: str):
        try:
            j = self.svc.run(str(self.root), name)
            job = self.svc.jobs[j["job"]][1]
            job.thread.join()
            d = job.to_dict()
        except IntakeError as e:
            d = {"status": "failed", "code": None, "log": e.message}
        with self.lock:
            if self.stopped:
                return
            self.log("実行結果", f"{d['status']} (終了コード {d['code']})\n{d['log'][-4000:]}")
            self._next(f"実行結果: {d['status']}、終了コード {d['code']}\n{d['log'][-8000:]}")

    def reject(self, pid: str, reason: str = "") -> dict:
        with self.lock:
            p = self._take(pid)
            self.log("却下", reason or "利用者が却下しました")
            self._next(f"利用者が{'書き込み' if p['type'] == 'write' else '実行'}を却下しました。{reason}")
            return {}

    def _take(self, pid: str) -> dict:
        if self.status != "approve" or not self.pending or self.pending["id"] != pid:
            raise IntakeError("承認待ちのものがありません。", "stale")
        p, self.pending = self.pending, None
        self.status = "thinking"
        return p

    def stop(self):
        with self.lock:
            self.stopped = True
            self.pending = None
            if self.status not in ("done", "failed", "limit"):
                self.status = "stopped"
                self.log("中止", "利用者が止めました。")

    def to_dict(self) -> dict:
        with self.lock:
            return {"agent": self.id, "status": self.status, "steps": self.steps, "max": self.max_steps,
                    "pending": self.pending, "events": list(self.events)}
