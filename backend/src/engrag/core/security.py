"""在任何业务请求体解析之前统一校验令牌和字节上限。"""

import asyncio
import logging
import secrets
import time
from uuid import uuid4

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from engrag.core.config import Settings
from engrag.core.errors import APIError

MAX_UPLOAD_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)


class BusinessGuard:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started = False

        async def safe_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-request-id", request_id.encode()),
                    (b"x-trace-id", request_id.encode()),
                    (b"x-content-type-options", b"nosniff"),
                ]
            await send(message)

        try:
            protected = scope["path"] == "/api/v1" or scope["path"].startswith("/api/v1/")
            if protected:
                self._authenticate(scope)
                declared = [v for k, v in scope["headers"] if k.lower() == b"content-length"]
                if len(declared) > 1:
                    raise APIError(400, "INVALID_LENGTH", "请求长度声明无效")
                if declared:
                    if len(declared[0]) > 20 or not declared[0].isdigit():
                        raise APIError(400, "INVALID_LENGTH", "请求长度声明无效")
                    if int(declared[0]) > MAX_UPLOAD_BYTES:
                        raise APIError(413, "FILE_TOO_LARGE", "请求内容不能超过 1 MiB")
            received = 0
            deadline = time.monotonic() + self.settings.upload_timeout_seconds

            async def bounded_receive() -> Message:
                nonlocal received
                try:
                    async with asyncio.timeout(
                        max(0, deadline - time.monotonic()) if protected else None
                    ):
                        message = await receive()
                except TimeoutError:
                    raise APIError(408, "UPLOAD_TIMEOUT", "读取请求内容超时") from None
                if protected and message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > MAX_UPLOAD_BYTES:
                        raise APIError(413, "FILE_TOO_LARGE", "请求内容不能超过 1 MiB")
                return message

            await self.app(scope, bounded_receive, safe_send)
        except APIError as error:
            if started:
                raise
            headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else {}
            await JSONResponse(error.payload(request_id), error.status, headers=headers)(
                scope, receive, safe_send
            )
        except Exception as error:
            if started:
                raise
            # 仅记录类型与请求身份，不记录异常字符串、参数或正文。
            logger.error("业务请求失败 request_id=%s type=%s", request_id, type(error).__name__)
            failure = APIError(500, "INTERNAL_ERROR", "服务处理失败")
            await JSONResponse(failure.payload(request_id), 500)(scope, receive, safe_send)

    def _authenticate(self, scope: Scope) -> None:
        configured = self.settings.access_token
        if configured is None:
            raise APIError(503, "AUTH_NOT_CONFIGURED", "业务访问尚未配置")
        values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
        if len(values) != 1:
            raise APIError(401, "UNAUTHORIZED", "需要有效的访问令牌")
        scheme, separator, supplied = values[0].partition(b" ")
        if (
            not separator
            or scheme.lower() != b"bearer"
            or not secrets.compare_digest(supplied, configured.get_secret_value().encode("ascii"))
        ):
            raise APIError(401, "UNAUTHORIZED", "需要有效的访问令牌")
        scope["state"]["authenticated"] = True
