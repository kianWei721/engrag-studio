"""确定性字符窗口；原文不归一化，不承诺模型 token 上限。"""

import hashlib
import json
import re
import unicodedata
from array import array
from bisect import bisect_right
from dataclasses import dataclass

from engrag.core.errors import APIError
from engrag.core.security import MAX_UPLOAD_BYTES


@dataclass(frozen=True)
class ChunkParameters:
    size: int = 400
    overlap: int = 64
    version: str = "character-window-v1"

    def as_dict(self) -> dict:
        return {"version": self.version, "size": self.size, "overlap": self.overlap}

    @property
    def fingerprint(self) -> str:
        value = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class SourceChunk:
    ordinal: int
    start_char: int
    end_char: int
    start_byte: int
    end_byte: int
    start_line: int
    end_line: int
    content_sha256: str


def validate_filename(value: str) -> tuple[str, str]:
    name = unicodedata.normalize("NFC", value)
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if (
        not name
        or len(name.encode("utf-8", errors="replace")) > 240
        or name != name.strip()
        or name.endswith(".")
        or any(not char.isprintable() or char in '<>:"/\\|?*' for char in name)
        or name.split(".")[0].rstrip(" .").upper() in reserved
        or name in {".", ".."}
    ):
        raise APIError(400, "INVALID_FILENAME", "文件名不是有效的独立文件名")
    if name.rsplit(".", 1)[-1].lower() not in {"md", "txt"} or "." not in name:
        raise APIError(415, "UNSUPPORTED_FILE", "只允许 Markdown 或 TXT 文件")
    return name, name.casefold()


def decode_document(data: bytes) -> str:
    if len(data) > MAX_UPLOAD_BYTES:
        raise APIError(413, "FILE_TOO_LARGE", "单文件不能超过 1 MiB")
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise APIError(422, "INVALID_ENCODING", "文档必须使用有效 UTF-8 编码") from None
    if not text.lstrip("\ufeff").strip():
        raise APIError(422, "EMPTY_DOCUMENT", "文档不能为空或只有空白")
    if any(unicodedata.category(char) == "Cc" and char not in "\t\r\n" for char in text):
        raise APIError(422, "BINARY_CONTENT", "文档包含不允许的控制字符")
    return text


def split_document(text: str, parameters: ChunkParameters) -> list[SourceChunk]:
    if not 2 <= parameters.size <= 4096 or not 0 <= parameters.overlap <= parameters.size // 2:
        raise ValueError("分块窗口或重叠参数无效")
    if parameters.version != "character-window-v1":
        raise ValueError("不支持的分块算法版本")
    if not text:
        return []
    stride = parameters.size - parameters.overlap
    count = max(1, 1 + (max(0, len(text) - parameters.size) + stride - 1) // stride)
    if count > 4096:
        raise APIError(422, "TOO_MANY_CHUNKS", "当前分块配置产生的块数过多")
    offsets = array("I", [0])
    for char in text:
        offsets.append(offsets[-1] + len(char.encode("utf-8")))
    line_starts = [0, *(match.end() for match in re.finditer(r"\r\n|\r|\n", text))]
    chunks: list[SourceChunk] = []
    start = 0
    while start < len(text):
        end = min(start + parameters.size, len(text))
        segment = text[start:end].encode("utf-8")
        chunks.append(
            SourceChunk(
                len(chunks),
                start,
                end,
                offsets[start],
                offsets[end],
                bisect_right(line_starts, start),
                bisect_right(line_starts, end - 1),
                hashlib.sha256(segment).hexdigest(),
            )
        )
        if end == len(text):
            break
        start = end - parameters.overlap
    return chunks
