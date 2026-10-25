"""部署配置必须保持回环绑定和数据持久化边界。"""

from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def test_all_published_ports_bind_only_ipv4_loopback() -> None:
    configuration = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))

    for service in configuration["services"].values():
        for port in service.get("ports", []):
            if isinstance(port, dict):
                assert port.get("host_ip") == "127.0.0.1"
            else:
                assert str(port).startswith("127.0.0.1:")


def test_qdrant_uses_fixed_image_and_named_storage_volume() -> None:
    configuration = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    qdrant = configuration["services"]["qdrant"]

    assert qdrant["image"] == (
        "qdrant/qdrant:v1.20.0@"
        "sha256:9bfc89f9914fc14876a88c05270685921a55b8877b254a98bcc1cc2f0a424cd2"
    )
    storage = next(volume for volume in qdrant["volumes"] if ":/qdrant/storage" in volume)
    source = storage.split(":", maxsplit=1)[0]
    assert source in configuration["volumes"]
