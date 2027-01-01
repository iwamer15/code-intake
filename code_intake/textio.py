"""文字コードと改行を保ったままファイルを扱う。

元のバイト列を行ごとに持ち、変更する行だけを差し替える。
読み直して全体をエンコードし直すと、CP932の重複文字や混在改行が
変わってしまうため、触らない行は元のバイト列をそのまま使う。
"""

from __future__ import annotations

import codecs
import hashlib
import re
from dataclasses import dataclass, field

from .errors import IntakeError

_LINE = re.compile(rb"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+")
_COOKIE = re.compile(rb"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
_SJIS_NAMES = {"shift_jis", "cp932", "shift_jis_2004", "shift_jisx0213"}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split_text(text: str) -> list[str]:
    """改行だけで分ける(str.splitlines は改ページ等でも分かれ、astの行番号とずれる)。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


def declared_encoding(data: bytes) -> str | None:
    for line in re.split(rb"\r\n|\n|\r", data[:1024])[:2]:
        m = _COOKIE.match(line)
        if m:
            try:
                name = codecs.lookup(m.group(1).decode("ascii")).name
            except (LookupError, UnicodeDecodeError):
                return None
            return "cp932" if name in _SJIS_NAMES else name
        if line.strip() and not line.lstrip().startswith(b"#"):
            break
    return None


def detect_encoding(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) or is_binary(data):
        raise IntakeError("テキストとして扱えないファイルです(バイナリまたはUTF-16)。", "binary")
    for enc in filter(None, (declared_encoding(data), "utf-8", "cp932")):
        try:
            data.decode(enc)
            return enc
        except (UnicodeDecodeError, LookupError):
            continue
    raise IntakeError("文字コードを判別できません(UTF-8とCP932に対応しています)。", "encoding")


@dataclass
class TextDoc:
    raw: bytes
    encoding: str = "utf-8"
    newline: str = "\n"
    raw_lines: list[bytes] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)

    @classmethod
    def from_bytes(cls, data: bytes) -> "TextDoc":
        enc = detect_encoding(data)
        raw_lines = _LINE.findall(data)
        crlf = data.count(b"\r\n")
        counts = {"\r\n": crlf, "\n": data.count(b"\n") - crlf, "\r": data.count(b"\r") - crlf}
        newline = max(counts, key=lambda k: counts[k]) if any(counts.values()) else "\n"
        text = data.decode(enc)
        return cls(data, enc, newline, raw_lines if text else [], split_text(text))

    @property
    def text(self) -> str:
        return "\n".join(self.lines) + ("\n" if self.lines else "")

    @property
    def sha(self) -> str:
        return sha256(self.raw)

    def encode(self, text: str) -> bytes:
        enc = "utf-8" if self.encoding == "utf-8-sig" else self.encoding
        try:
            return text.encode(enc)
        except UnicodeEncodeError:
            bad = []
            for ch in text:
                try:
                    ch.encode(enc)
                except UnicodeEncodeError:
                    if ch not in bad:
                        bad.append(ch)
            shown = " ".join(f"「{c}」(U+{ord(c):04X})" for c in bad[:10])
            raise IntakeError(
                f"元のファイルの文字コード({enc})では表せない文字があります: {shown}。"
                "該当の文字を直してください。", "unencodable") from None

    def splice(self, edits: list[tuple[int, int, list[str]]]) -> bytes:
        """(開始行, 終了行, 新しい行) を適用したバイト列を返す。範囲外は1バイトも変えない。"""
        edits = sorted(edits, key=lambda e: (e[0], e[1]))
        bom = codecs.BOM_UTF8 if self.raw.startswith(codecs.BOM_UTF8) else b""
        raw_lines = list(self.raw_lines)
        if bom and raw_lines:
            raw_lines[0] = raw_lines[0][len(bom):]
        n = len(raw_lines)
        no_final_newline = n > 0 and not raw_lines[-1].endswith((b"\n", b"\r"))
        nl = self.newline.encode("ascii")
        out: list[bytes] = []
        pos = 0
        for start, end, new in edits:
            if start < pos or end < start or end > n:
                raise IntakeError("変更する範囲が重なっています。片方を「使わない」にしてください。", "overlap")
            out += raw_lines[pos:start]
            chunk = [self.encode(line) + nl for line in new]
            if chunk and no_final_newline and end == n:
                # 末尾に改行がないファイルは、その状態を保つ
                chunk[-1] = chunk[-1][:-len(nl)]
                if start == n:
                    chunk[0] = nl + chunk[0]
            out += chunk
            pos = end
        out += raw_lines[pos:]
        return bom + b"".join(out)
