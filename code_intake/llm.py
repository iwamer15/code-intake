"""LLMとの接続。小さなインターフェースに閉じ込め、既定は「接続なし」。"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .errors import IntakeError

MAX_REPLY = 2_000_000


class LLM:
    """messages([{role, content}]) を受け取り、返答の文字列を返す。"""

    name = "接続なし"

    def complete(self, messages: list[dict]) -> str:
        raise IntakeError("LLMに接続していません。「AI接続」で接続先を設定してください。", "llm_off")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 別の場所へ送り直されないようにする


def is_local(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return all(ipaddress.ip_address(i[4][0].split("%")[0]).is_private or
               ipaddress.ip_address(i[4][0].split("%")[0]).is_loopback for i in infos)


class OpenAICompatible(LLM):
    """OpenAI互換の /chat/completions。llama.cpp、Ollama、LM Studio、vLLMなどを想定。"""

    def __init__(self, url: str, model: str, key_env: str = "", timeout: float = 120):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise IntakeError("接続先のURLが正しくありません(例: http://127.0.0.1:8080/v1)。", "llm_config")
        self.url = url.rstrip("/") + "/chat/completions"
        self.model, self.key_env, self.timeout = model, key_env, timeout
        self.name = f"{parts.hostname}:{parts.port or ''} {model}"
        # 社内のプロキシ設定に関係なく、指定した接続先へ直接つなぐ
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def complete(self, messages: list[dict]) -> str:
        body = json.dumps({"model": self.model, "messages": messages, "temperature": 0}).encode()
        headers = {"Content-Type": "application/json"}
        key = os.environ.get(self.key_env, "") if self.key_env else ""
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(self.url, body, headers, method="POST")
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                data = r.read(MAX_REPLY + 1)
        except urllib.error.HTTPError as e:
            raise IntakeError(f"LLMがエラーを返しました(HTTP {e.code})。", "llm") from None
        except (urllib.error.URLError, OSError) as e:
            raise IntakeError(f"LLMに接続できません({getattr(e, 'reason', e)})。", "llm") from None
        if len(data) > MAX_REPLY:
            raise IntakeError("LLMの返答が大きすぎます。", "llm")
        try:
            return json.loads(data)["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError):
            raise IntakeError("LLMの返答を読み取れません(OpenAI互換の形式ではありません)。", "llm") from None


def from_settings(s: dict | None) -> LLM:
    if not s or not s.get("url"):
        return LLM()
    return OpenAICompatible(s["url"], s.get("model", ""), s.get("key_env", ""), float(s.get("timeout", 120)))
