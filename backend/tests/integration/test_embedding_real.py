"""固定真实文本冒烟；不作为通用质量或性能基准。"""

import json
import os
import platform
import resource
import time
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from qdrant_client import QdrantClient

from engrag.adapters.embedding.e5 import DEFAULT_MODEL_DIR, FILES, E5Embedding, fingerprint
from engrag.adapters.vector.qdrant import DensePoint, IndexScope, QdrantVectorIndex


@pytest.mark.embedding
@pytest.mark.qdrant
def test_real_e5_and_qdrant_fixed_texts():
    target = Path(__file__).resolve().parents[3] / ".cache/test-results/b03-a-real.json"
    report = {"status": "running", "kind": "real_onnx_cpu_and_qdrant", "results": []}
    target.write_text(json.dumps(report))
    client = QdrantClient(url=os.environ["ENGRAG_TEST_QDRANT_URL"], timeout=10, trust_env=False)
    collection = f"engrag_e5_smoke_{uuid4().hex}"
    created = False
    try:
        start = time.perf_counter()
        model = E5Embedding()
        report["load_seconds"] = time.perf_counter() - start
        report["identity"] = model.identity
        report["fingerprint"] = fingerprint(model.identity)
        passages = [
            "Java 订单服务通过数据库事务保证库存扣减和订单创建的一致性。",
            "Redis caches frequently accessed data in memory and supports expiration policies.",
            "Qdrant 按向量相似度检索，并通过 payload 过滤知识库和索引版本。",
            "Python pytest fixtures provide reusable setup and teardown for automated tests.",
        ]
        queries = [
            "订单与库存如何保持事务一致？",
            "How does Redis cache data?",
            "怎样限制向量检索的知识库范围？",
            "How can pytest reuse test setup?",
        ]
        start = time.perf_counter()
        vectors = model.encode(passages, "passage")
        qvectors = model.encode(queries, "query")
        report["encode_seconds"] = time.perf_counter() - start
        assert np.linalg.norm(vectors, axis=1) == pytest.approx(np.ones(4), abs=1e-5)
        # 不同 padding 长度不能实质改变同一文本的编码。
        single = model.encode([passages[0]], "passage")[0]
        assert single == pytest.approx(vectors[0], abs=2e-5)
        with pytest.raises(ValueError, match="512"):
            model.encode(["事务 " * 600], "passage")
        index = QdrantVectorIndex(client, collection, 384)
        index.create_collection()
        created = True
        scope = IndexScope(uuid4(), uuid4())
        ids = [uuid4() for _ in passages]
        points = [
            DensePoint(i, v, {"ordinal": n})
            for n, (i, v) in enumerate(zip(ids, vectors, strict=True))
        ]
        index.upsert(scope, points)
        index.upsert(scope, points)
        assert index.count(scope) == 4
        for i, (query, vector) in enumerate(zip(queries, qvectors, strict=True)):
            hits = index.search(scope, vector, limit=4)
            report["results"].append(
                {
                    "query": query,
                    "expected": i,
                    "hits": [{"ordinal": h.metadata["ordinal"], "score": h.score} for h in hits],
                }
            )
            assert hits[0].chunk_id == ids[i]
        report.update(
            status="passed",
            peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            runtime=platform.platform(),
            python=platform.python_version(),
            model_bytes=sum((DEFAULT_MODEL_DIR / n).stat().st_size for n in FILES),
            tokens={
                "passages": [model.token_count(t) for t in passages],
                "queries": [model.token_count(t, "query") for t in queries],
            },
        )
    except BaseException as exc:
        report.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        try:
            if created:
                assert client.delete_collection(collection_name=collection)
        finally:
            client.close()
            target.write_text(json.dumps(report, ensure_ascii=False, indent=2))
