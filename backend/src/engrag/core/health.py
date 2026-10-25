"""使用有界 HTTP 探测区分进程存活与 Qdrant 就绪。"""

import httpx


class QdrantProbe:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def ready(self) -> bool:
        try:
            # 不跟随重定向，任何非成功状态都视为当前依赖未就绪。
            response = await self._client.get("/readyz")
            return response.status_code == 200
        except httpx.RequestError:
            # 不将连接地址、响应内容或底层异常暴露给健康检查调用者。
            return False
