"""固定官方 ONNX 模型；运行时不联网、不加载远程代码、不静默截断。"""

import hashlib
import importlib.metadata
import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Protocol

import numpy as np

MODEL_ID = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
FILES = {
    "model.onnx": (470268510, "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665"),
    "tokenizer.json": (
        17082730,
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
}
DEFAULT_MODEL_DIR = Path(__file__).resolve().parents[5] / ".cache/models/e5" / REVISION
Kind = Literal["query", "passage"]


def fingerprint(value: dict | list) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


class Embedding(Protocol):
    @property
    def identity(self) -> dict: ...

    def token_count(self, text: str, kind: Kind = "passage") -> int: ...

    def encode(self, texts: Sequence[str], kind: Kind) -> list[tuple[float, ...]]: ...


def validate_vectors(vectors, count: int, dimension: int) -> list[tuple[float, ...]]:
    values = np.asarray(vectors)
    if values.shape != (count, dimension) or values.dtype.kind not in "fi":
        raise ValueError("Embedding 输出形状或数值类型无效")
    with np.errstate(over="ignore", invalid="ignore"):
        norms = np.linalg.norm(values, axis=1)
    if not np.isfinite(values).all() or not np.isfinite(norms).all() or np.any(norms <= 1e-12):
        raise ValueError("Embedding 输出包含非有限值或零向量")
    return [tuple(float(x) for x in row) for row in values]


def mean_pool(hidden, mask, dimension: int) -> list[tuple[float, ...]]:
    hidden, mask = np.asarray(hidden), np.asarray(mask)
    if (
        hidden.shape != (*mask.shape, dimension)
        or mask.ndim != 2
        or hidden.dtype.kind != "f"
        or not np.isfinite(hidden).all()
        or not np.isin(mask, [0, 1]).all()
        or (mask.sum(axis=1) == 0).any()
    ):
        raise ValueError("模型隐藏状态或 attention mask 无效")
    pooled = (hidden * mask[..., None]).sum(axis=1) / mask.sum(axis=1)[:, None]
    norms = np.linalg.norm(pooled, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms <= 1e-12).any():
        raise ValueError("池化结果不能归一化")
    return validate_vectors(pooled / norms, len(mask), dimension)


def verify_files(directory: Path) -> None:
    for name, (size, digest) in FILES.items():
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError("本地模型文件缺失或长度不匹配，请显式准备模型")
        with path.open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != digest:
            raise ValueError("本地模型文件哈希不匹配")


class E5Embedding:
    def __init__(self, directory: Path = DEFAULT_MODEL_DIR, *, threads: int = 2) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if not 1 <= threads <= 8:
            raise ValueError("CPU 线程数必须在 1 到 8 之间")
        verify_files(directory)
        self._tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(directory / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._session.disable_fallback()
        inputs = self._session.get_inputs()
        if {x.name for x in inputs} != {"input_ids", "attention_mask", "token_type_ids"} or any(
            x.type != "tensor(int64)" for x in inputs
        ):
            raise ValueError("官方 ONNX 输入契约发生变化")
        self._lock = threading.RLock()
        self._identity = {
            "model_id": MODEL_ID,
            "revision": REVISION,
            "dimension": 384,
            "model_sha256": FILES["model.onnx"][1],
            "tokenizer_id": MODEL_ID,
            "tokenizer_revision": REVISION,
            "tokenizer_sha256": FILES["tokenizer.json"][1],
            "query_prefix": "query: ",
            "passage_prefix": "passage: ",
            "max_tokens": 512,
            "special_tokens": True,
            "truncation": False,
            "pooling": "attention-mask-mean-v1",
            "normalization": "l2",
            "provider": "CPUExecutionProvider",
            "precision": "fp32",
            "threads": threads,
            "runtime_versions": {
                x: importlib.metadata.version(x) for x in ("onnxruntime", "tokenizers", "numpy")
            },
        }

    @property
    def identity(self) -> dict:
        return json.loads(json.dumps(self._identity))

    @staticmethod
    def _input(text: str, kind: Kind) -> str:
        if (
            kind not in {"query", "passage"}
            or not isinstance(text, str)
            or not text
            or (kind == "query" and not text.strip())
        ):
            raise ValueError("编码种类和非空文本必须明确")
        if len(text) > 1024 * 1024:
            raise ValueError("编码文本过大")
        return f"{kind}: {text}"

    def token_count(self, text: str, kind: Kind = "passage") -> int:
        with self._lock:
            return len(self._tokenizer.encode(self._input(text, kind)).ids)

    def encode(self, texts: Sequence[str], kind: Kind) -> list[tuple[float, ...]]:
        if isinstance(texts, (str, bytes)) or len(texts) > 256:
            raise ValueError("编码必须提供至多 256 条文本的序列")
        if not texts:
            return []
        result = []
        with self._lock:
            # 小批 CPU 推理；先检查所有输入，避免后半批超长时做无用推理。
            encodings = [self._tokenizer.encode(self._input(t, kind)) for t in texts]
            if any(len(item.ids) > 512 for item in encodings):
                raise ValueError("输入含前缀与特殊 token 超过 512 tokens，禁止静默截断")
            for start in range(0, len(encodings), 8):
                batch = encodings[start : start + 8]
                length = max(len(item.ids) for item in batch)
                ids = np.full((len(batch), length), 1, dtype=np.int64)
                mask = np.zeros_like(ids)
                for i, item in enumerate(batch):
                    ids[i, : len(item.ids)] = item.ids
                    mask[i, : len(item.ids)] = 1
                values = self._session.run(
                    None,
                    {
                        "input_ids": ids,
                        "attention_mask": mask,
                        "token_type_ids": np.zeros_like(ids),
                    },
                )
                if not values:
                    raise ValueError("模型未返回隐藏状态")
                result.extend(mean_pool(values[0], mask, 384))
        return result
