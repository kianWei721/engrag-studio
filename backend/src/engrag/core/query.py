"""查询输入的共同约束；不解释或执行输入中的任何指令。"""

import unicodedata


def validate_query_text(value: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 8192 or not value.strip():
        raise ValueError("查询必须是1至8192个字符的非空文本")
    if any(unicodedata.category(c) in {"Cc", "Cs"} and c not in "\t\r\n" for c in value):
        raise ValueError("查询不能包含非法控制字符或Unicode代理码点")
    return value
