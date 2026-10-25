"""单操作者服务的启动期文档拒绝策略；不是账户 ACL 或动态授权系统。"""

from dataclasses import dataclass

from engrag.core.errors import APIError


@dataclass(frozen=True)
class DocumentReadPolicy:
    blocked_ids: frozenset[str] = frozenset()

    def can_read(self, document_id: str) -> bool:
        return document_id not in self.blocked_ids

    def require(self, document_id: str) -> None:
        if not self.can_read(document_id):
            raise APIError(403, "DOCUMENT_ACCESS_DENIED", "当前服务策略不允许访问此文档")
