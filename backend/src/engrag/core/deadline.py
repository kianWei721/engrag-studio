"""请求共享截止时间；过期后不得发布结果。"""

import time

from engrag.core.errors import APIError


def remaining_seconds(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise APIError(504, "RAG_TIMEOUT", "问答处理超过截止时间")
    return remaining
