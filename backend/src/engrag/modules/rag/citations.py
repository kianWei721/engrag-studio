"""由本次入模Evidence构建原文引用；不推断回答事实是否受到支持。"""

import hashlib

from engrag.core.errors import APIError
from engrag.modules.rag.schemas import AnswerCitation
from engrag.modules.retrieval.schemas import Evidence


def build_citations(
    citation_ids: list[str], selected: tuple[Evidence, ...], kb_id: str, generation_id: str
) -> tuple[AnswerCitation, ...]:
    aliases = {f"C{i}": item for i, item in enumerate(selected, 1)}
    if len(set(citation_ids)) != len(citation_ids) or any(
        item not in aliases for item in citation_ids
    ):
        raise APIError(502, "MODEL_CITATION_INVALID", "模型引用不属于本次有效上下文或重复")
    for item in selected:
        try:
            data = item.text.encode("utf-8")
        except UnicodeError:
            raise APIError(503, "ANSWER_EVIDENCE_CORRUPT", "入模来源文本无效") from None
        position = item.position
        if (
            str(item.knowledge_base_id) != str(kb_id)
            or str(item.generation_id) != str(generation_id)
            or not item.text.strip()
            or hashlib.sha256(data).hexdigest() != item.chunk_sha256
            or len(item.text) != position.end_char - position.start_char
            or len(data) != position.end_byte - position.start_byte
        ):
            raise APIError(503, "ANSWER_EVIDENCE_CORRUPT", "入模来源身份、范围或哈希不符")
    # 完整保留入模片段，不截取、翻译或规范化换行；原文件哈希由原有最终复核再次验证。
    return tuple(
        AnswerCitation(id=key, quote=aliases[key].text, evidence=aliases[key])
        for key in citation_ids
    )
