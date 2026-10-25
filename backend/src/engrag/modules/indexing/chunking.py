"""保持原文坐标的 token 预算分块，不修改 B02 已有 ChunkSet。"""

import hashlib
import re
from array import array
from bisect import bisect_right

from engrag.adapters.embedding.e5 import Embedding
from engrag.modules.knowledge.chunking import SourceChunk


def split_for_embedding(text: str, embedding: Embedding, config: dict) -> list[SourceChunk]:
    offsets = array("I", [0])
    for char in text:
        offsets.append(offsets[-1] + len(char.encode()))
    lines = [0, *(m.end() for m in re.finditer(r"\r\n|\r|\n", text))]
    result, start = [], 0
    while start < len(text):
        end = min(len(text), start + config["max_characters"])
        # 子串 tokenization 不保证单调；逐次缩小并对最终切片重新计数。
        while embedding.token_count(text[start:end], "passage") > embedding.identity["max_tokens"]:
            if end - start <= 1:
                raise ValueError("单个字符也超出模型 token 预算")
            end = start + max(1, (end - start) // 2)
        result.append(
            SourceChunk(
                len(result),
                start,
                end,
                offsets[start],
                offsets[end],
                bisect_right(lines, start),
                bisect_right(lines, end - 1),
                hashlib.sha256(text[start:end].encode()).hexdigest(),
            )
        )
        if len(result) > 8192:
            raise ValueError("分块数量超过单机预览限制")
        if end == len(text):
            break
        start = end - min(config["overlap_characters"], (end - start) // 2)
    return result
