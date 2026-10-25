"""离线契约与故障检查；假隐藏状态不代表真实模型质量。"""

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from engrag.adapters.embedding.e5 import E5Embedding, mean_pool, validate_vectors, verify_files


@pytest.mark.parametrize(
    "bad",
    [
        [[float("nan"), 1]],
        [[float("inf"), 1]],
        [[1e308, 1e308]],
        [[0, 0]],
        [[1]],
        [[True, False]],
        [["a", "b"]],
    ],
)
def test_invalid_vectors(bad):
    with pytest.raises(ValueError):
        validate_vectors(bad, 1, 2)


def test_pooling_excludes_padding_and_normalizes():
    assert mean_pool(np.array([[[3.0, 4.0], [100.0, 200.0]]]), [[1, 0]], 2)[0] == pytest.approx(
        (0.6, 0.8)
    )


@pytest.mark.parametrize(
    "hidden,mask",
    [
        ([[[1.0, 2.0]]], [[0]]),
        ([[[0.0, 0.0]]], [[1]]),
        ([[[float("nan"), 2.0]]], [[1]]),
        ([[[1.0, 2.0]]], [[2]]),
        ([[1.0, 2.0]], [[1]]),
    ],
)
def test_invalid_pooling(hidden, mask):
    with pytest.raises(ValueError):
        mean_pool(hidden, mask, 2)


def test_missing_model_fails_without_download(tmp_path):
    with pytest.raises(ValueError, match="缺失"):
        verify_files(tmp_path)


def test_prefix_limit_and_output_validation_without_model():
    recorded = []
    model = E5Embedding.__new__(E5Embedding)
    model._lock = threading.RLock()

    def encode(text):
        recorded.append(text)
        return SimpleNamespace(ids=list(range(512 if "boundary" in text else 513)))

    model._tokenizer = SimpleNamespace(encode=encode)
    model._session = SimpleNamespace(run=lambda *args: [np.ones((1, 512, 384), np.float32)])
    assert model.token_count("boundary", "query") == 512
    assert recorded[-1] == "query: boundary"
    assert len(model.encode(["boundary"], "passage")[0]) == 384
    assert recorded[-1] == "passage: boundary"
    with pytest.raises(ValueError, match="512"):
        model.encode(["overflow"], "passage")
    with pytest.raises(ValueError):
        model.encode([""], "query")
    with pytest.raises(ValueError):
        model.encode(["text"], "invalid")
    assert model.encode([], "query") == []
