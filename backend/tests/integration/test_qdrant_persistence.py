"""显式授权后重启精确项目容器，并保存数值存储持久化证据。"""

import copy
import json
import ntpath
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from qdrant_client import QdrantClient

from engrag.adapters.vector.qdrant import DensePoint, IndexScope, QdrantVectorIndex

PROJECT_ROOT = Path(__file__).resolve().parents[3]
EXPECTED_IMAGE_TAG = "qdrant/qdrant:v1.20.0"
EXPECTED_IMAGE_DIGEST = "sha256:9bfc89f9914fc14876a88c05270685921a55b8877b254a98bcc1cc2f0a424cd2"
EXPECTED_IMAGE = f"{EXPECTED_IMAGE_TAG}@{EXPECTED_IMAGE_DIGEST}"
EXPECTED_VOLUME = "engrag-studio_qdrant_data"
EXPECTED_DOCKER_ENDPOINT = "npipe:////./pipe/dockerDesktopLinuxEngine"


def _validate_url(url: str) -> None:
    parsed = urlsplit(url)
    assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
    assert parsed.port == 6333, "重启验证只能连接被核对容器发布的 6333 端口"
    assert parsed.path in ("", "/") and not parsed.query and not parsed.fragment
    assert parsed.username is None and parsed.password is None


def _validate_container(document: dict, container_id: str) -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", container_id), "必须提供完整容器 ID"
    assert document["Id"] == container_id, "容器 ID 与授权对象不一致"
    labels = document["Config"]["Labels"]
    assert labels["com.docker.compose.project"] == "engrag-studio"
    assert labels["com.docker.compose.service"] == "qdrant"
    assert ntpath.normcase(ntpath.normpath(labels["com.docker.compose.project.working_dir"])) == (
        ntpath.normcase(ntpath.normpath(str(PROJECT_ROOT)))
    ), "Compose 工作目录不是当前项目"
    assert document["Config"]["Image"] in {EXPECTED_IMAGE_TAG, EXPECTED_IMAGE}
    assert document["State"]["Running"] is True
    assert document["State"]["StartedAt"], "缺少容器启动时间"
    assert document["NetworkSettings"]["Ports"]["6333/tcp"] == [
        {"HostIp": "127.0.0.1", "HostPort": "6333"}
    ], "容器发布端口不符合本地范围"
    storage = [mount for mount in document["Mounts"] if mount["Destination"] == "/qdrant/storage"]
    assert len(storage) == 1
    assert storage[0]["Type"] == "volume" and storage[0]["Name"] == EXPECTED_VOLUME
    assert storage[0]["RW"] is True


def _validate_image_identity(container: dict, image: dict) -> None:
    # 旧标签只有在实际镜像匹配批准digest时才可接受，不能仅凭标签重启。
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", container["Image"]), "镜像ID无效"
    assert image["Id"] == container["Image"], "实际镜像ID与容器不一致"
    assert f"qdrant/qdrant@{EXPECTED_IMAGE_DIGEST}" in image.get("RepoDigests", []), (
        "实际镜像RepoDigest不在批准范围"
    )


def _docker(docker_exe: str, context: str, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [docker_exe, "--context", context, *arguments],
        check=True,
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
    )


def _validate_context(document: dict, context: str) -> None:
    assert document["Name"] == context, "Docker 上下文名称与请求不一致"
    assert document["Endpoints"]["docker"]["Host"] == EXPECTED_DOCKER_ENDPOINT, (
        "只允许本机 Docker Desktop Linux Engine，禁止重启远程引擎后验证本机服务"
    )


def _inspect_context(docker_exe: str, context: str) -> dict:
    documents = json.loads(_docker(docker_exe, context, "context", "inspect", context).stdout)
    assert len(documents) == 1
    _validate_context(documents[0], context)
    return documents[0]


def _inspect(docker_exe: str, context: str, container_id: str) -> dict:
    documents = json.loads(_docker(docker_exe, context, "inspect", container_id).stdout)
    assert len(documents) == 1
    document = documents[0]
    _validate_container(document, container_id)
    images = json.loads(_docker(docker_exe, context, "image", "inspect", document["Image"]).stdout)
    assert len(images) == 1
    _validate_image_identity(document, images[0])
    return document


def _wait_ready(url: str) -> None:
    deadline = time.monotonic() + 30
    with httpx.Client(base_url=url, trust_env=False, follow_redirects=False) as client:
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                if client.get("/readyz", timeout=min(1, remaining)).status_code == 200:
                    return
            except httpx.RequestError:
                pass
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    pytest.fail("容器重启后 30 秒内未就绪")


def _snapshot(client: QdrantClient, collection: str, scope: IndexScope) -> dict:
    records, offset = client.scroll(
        collection_name=collection, limit=20, with_vectors=True, with_payload=True
    )
    assert offset is None
    hits = QdrantVectorIndex(client, collection, 3).search(scope, (1.0, 0.3, 0.1), limit=2)
    return {
        "count": client.count(collection_name=collection, exact=True).count,
        "scope_count": QdrantVectorIndex(client, collection, 3).count(scope),
        "points": sorted(
            [
                {"id": str(record.id), "vector": record.vector, "payload": record.payload}
                for record in records
            ],
            key=lambda point: point["id"],
        ),
        "search": [
            {"chunk_id": str(hit.chunk_id), "score": hit.score, "metadata": hit.metadata}
            for hit in hits
        ],
    }


@pytest.fixture
def valid_container_document() -> dict:
    return {
        "Id": "a" * 64,
        "Image": "sha256:" + "c" * 64,
        "Config": {
            "Image": EXPECTED_IMAGE,
            "Labels": {
                "com.docker.compose.project": "engrag-studio",
                "com.docker.compose.service": "qdrant",
                "com.docker.compose.project.working_dir": str(PROJECT_ROOT),
            },
        },
        "State": {"Running": True, "StartedAt": "2026-10-24T00:00:00Z"},
        "NetworkSettings": {"Ports": {"6333/tcp": [{"HostIp": "127.0.0.1", "HostPort": "6333"}]}},
        "Mounts": [
            {
                "Type": "volume",
                "Name": EXPECTED_VOLUME,
                "Destination": "/qdrant/storage",
                "RW": True,
            }
        ],
    }


def test_restart_guard_accepts_only_matching_project_identity(
    valid_container_document: dict,
) -> None:
    _validate_container(valid_container_document, "a" * 64)


@pytest.mark.parametrize("reference", [EXPECTED_IMAGE_TAG, EXPECTED_IMAGE])
def test_restart_guard_accepts_old_tag_or_new_pin_only_with_verified_repo_digest(
    valid_container_document, reference
):
    valid_container_document["Config"]["Image"] = reference
    _validate_container(valid_container_document, "a" * 64)
    _validate_image_identity(
        valid_container_document,
        {
            "Id": valid_container_document["Image"],
            "RepoDigests": [f"qdrant/qdrant@{EXPECTED_IMAGE_DIGEST}"],
        },
    )


@pytest.mark.parametrize(
    "repo_digests",
    [[], ["qdrant/qdrant@sha256:" + "0" * 64], [f"another/repository@{EXPECTED_IMAGE_DIGEST}"]],
)
def test_restart_guard_rejects_changed_or_unrelated_repo_digest(
    valid_container_document, repo_digests
):
    with pytest.raises(AssertionError, match="RepoDigest"):
        _validate_image_identity(
            valid_container_document,
            {
                "Id": valid_container_document["Image"],
                "RepoDigests": repo_digests,
            },
        )


def test_restart_guard_rejects_image_id_mismatch(valid_container_document):
    with pytest.raises(AssertionError, match="镜像ID"):
        _validate_image_identity(
            valid_container_document,
            {
                "Id": "sha256:" + "b" * 64,
                "RepoDigests": [f"qdrant/qdrant@{EXPECTED_IMAGE_DIGEST}"],
            },
        )


def test_container_inspection_checks_actual_image_before_returning(
    valid_container_document, monkeypatch
):
    calls = []

    def docker(docker_exe, context, *arguments):
        from types import SimpleNamespace

        calls.append(arguments)
        if arguments == ("inspect", "a" * 64):
            documents = [valid_container_document]
        else:
            assert arguments == ("image", "inspect", valid_container_document["Image"])
            documents = [
                {
                    "Id": valid_container_document["Image"],
                    "RepoDigests": [f"qdrant/qdrant@{EXPECTED_IMAGE_DIGEST}"],
                }
            ]
        return SimpleNamespace(stdout=json.dumps(documents))

    monkeypatch.setattr(sys.modules[__name__], "_docker", docker)
    assert _inspect("synthetic-docker", "desktop-linux", "a" * 64) == valid_container_document
    assert calls == [("inspect", "a" * 64), ("image", "inspect", valid_container_document["Image"])]


def test_restart_guard_accepts_verified_local_docker_endpoint() -> None:
    _validate_context(
        {"Name": "desktop-linux", "Endpoints": {"docker": {"Host": EXPECTED_DOCKER_ENDPOINT}}},
        "desktop-linux",
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "tcp://127.0.0.1:2375",
        "tcp://remote.example:2376",
        "ssh://remote.example",
        "npipe:////./pipe/docker_engine",
        "unix:///var/run/docker.sock",
    ],
)
def test_restart_guard_rejects_remote_or_unverified_docker_endpoints(endpoint: str) -> None:
    with pytest.raises(AssertionError, match="本机"):
        _validate_context(
            {"Name": "desktop-linux", "Endpoints": {"docker": {"Host": endpoint}}},
            "desktop-linux",
        )


def test_restart_guard_rejects_wrong_context_name() -> None:
    with pytest.raises(AssertionError, match="名称"):
        _validate_context(
            {"Name": "other", "Endpoints": {"docker": {"Host": EXPECTED_DOCKER_ENDPOINT}}},
            "desktop-linux",
        )


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("Id",), "b" * 64),
        (("Config", "Image"), "qdrant/qdrant:latest"),
        (("Config", "Labels", "com.docker.compose.project"), "another-project"),
        (("Config", "Labels", "com.docker.compose.service"), "another-service"),
        (("Config", "Labels", "com.docker.compose.project.working_dir"), "E:\\another-project"),
        (("State", "Running"), False),
        (("NetworkSettings", "Ports", "6333/tcp"), [{"HostIp": "0.0.0.0", "HostPort": "6333"}]),
        (
            ("Mounts",),
            [
                {
                    "Type": "volume",
                    "Name": "another-volume",
                    "Destination": "/qdrant/storage",
                    "RW": True,
                }
            ],
        ),
    ],
)
def test_restart_guard_rejects_mismatched_resources(
    valid_container_document: dict, path: tuple[str, ...], value
) -> None:
    document = copy.deepcopy(valid_container_document)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    with pytest.raises(AssertionError):
        _validate_container(document, "a" * 64)


def test_restart_guard_rejects_container_id_prefix(valid_container_document: dict) -> None:
    with pytest.raises(AssertionError, match="完整"):
        _validate_container(valid_container_document, "a" * 12)


@pytest.mark.parametrize(
    "url",
    [
        "http://remote.example:6333",
        "http://127.0.0.1:16333",
        "http://localhost:6333",
        "http://127.0.0.1:6333/path",
        "http://user:secret@127.0.0.1:6333",
    ],
)
def test_restart_guard_rejects_unrelated_test_endpoints(url: str) -> None:
    with pytest.raises(AssertionError):
        _validate_url(url)


@pytest.mark.qdrant
@pytest.mark.qdrant_restart
def test_real_data_survives_authorized_container_restart(pytestconfig: pytest.Config) -> None:
    docker_exe = pytestconfig.getoption("--docker-exe")
    context = pytestconfig.getoption("--docker-context")
    container_id = pytestconfig.getoption("--qdrant-container-id")
    url = os.environ.get("ENGRAG_TEST_QDRANT_URL", "http://127.0.0.1:6333")
    collection = f"engrag_test_{uuid4().hex}"
    evidence = {
        "status": "running",
        "kind": "numeric_vector_persistence_not_embedding_quality",
        "collection": collection,
        "container_id": container_id,
        "docker_context": context,
        "image": EXPECTED_IMAGE,
        "volume": EXPECTED_VOLUME,
        "started_at_utc": datetime.now(UTC).isoformat(),
        "cleanup": "not_created",
    }
    created = False
    client = None
    try:
        _validate_url(url)
        assert Path(docker_exe).is_absolute() and Path(docker_exe).is_file()
        inspected_context = _inspect_context(docker_exe, context)
        evidence["docker_endpoint"] = inspected_context["Endpoints"]["docker"]["Host"]
        before_container = _inspect(docker_exe, context, container_id)
        evidence["actual_image_reference"] = before_container["Config"]["Image"]
        evidence["actual_image_id"] = before_container["Image"]
        evidence["container_started_at_before"] = before_container["State"]["StartedAt"]
        client = QdrantClient(url=url, timeout=5, trust_env=False)
        index = QdrantVectorIndex(client, collection, 3)
        index.create_collection()
        created = True
        evidence["cleanup"] = "pending"
        scope = IndexScope(uuid4(), uuid4())
        points = [
            DensePoint(uuid4(), (1.0, 0.0, 0.0), {"title": "持久化甲", "line": 1, "ok": True}),
            DensePoint(uuid4(), (0.0, 1.0, 0.0), {"title": "持久化乙", "ratio": 0.5}),
        ]
        index.upsert(scope, points)
        before = _snapshot(client, collection, scope)
        evidence["before"] = before
        assert before["count"] == before["scope_count"] == 2
        assert [hit["chunk_id"] for hit in before["search"]] == [
            str(point.chunk_id) for point in points
        ]
        client.close()
        client = None

        # 所有身份和端点检查已完成，此处只重启授权的完整 ID，不删除或重建容器。
        _docker(docker_exe, context, "restart", container_id)
        _wait_ready(url)
        after_container = _inspect(docker_exe, context, container_id)
        evidence["container_started_at_after"] = after_container["State"]["StartedAt"]
        assert after_container["State"]["StartedAt"] != before_container["State"]["StartedAt"]

        # 新客户端避免把连接缓存或本地内存数据误当作重启后持久化证据。
        client = QdrantClient(url=url, timeout=5, trust_env=False)
        after = _snapshot(client, collection, scope)
        evidence["after"] = after
        assert after["count"] == after["scope_count"] == 2
        assert after["points"] == before["points"]
        assert len(after["search"]) == len(before["search"])
        for actual, expected in zip(after["search"], before["search"], strict=True):
            assert actual["chunk_id"] == expected["chunk_id"]
            assert actual["metadata"] == expected["metadata"]
            assert actual["score"] == pytest.approx(expected["score"], abs=1e-6)
        evidence["status"] = "passed"
    except BaseException as error:
        evidence["status"] = "failed"
        evidence["error"] = {"type": type(error).__name__, "message": str(error)}
        raise
    finally:
        cleanup_error = None
        try:
            if created:
                if client is None:
                    client = QdrantClient(url=url, timeout=5, trust_env=False)
                assert client.delete_collection(collection_name=collection) is True
                evidence["cleanup"] = "deleted_only_this_test_collection"
        except Exception as error:
            cleanup_error = error
            evidence["status"] = "failed"
            evidence["cleanup"] = {"status": "failed", "error": str(error)}
        finally:
            if client is not None:
                client.close()
            evidence["finished_at_utc"] = datetime.now(UTC).isoformat()
            evidence_path = PROJECT_ROOT / ".cache" / "test-results" / "qdrant-persistence.json"
            evidence_path.parent.mkdir(parents=True, exist_ok=True)
            evidence_path.write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if cleanup_error is not None and sys.exc_info()[0] is None:
            raise cleanup_error
