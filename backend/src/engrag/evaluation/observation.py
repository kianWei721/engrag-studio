"""公开合成语料评测专用HTTP旁观器；不接入生产默认日志或改变调用结果。"""

import base64
import hashlib
import json

import httpx

LIMIT = 1024 * 1024 + 1


class ObservedStream(httpx.AsyncByteStream):
    def __init__(self, inner: httpx.AsyncByteStream, record: dict, notify=None):
        self.inner, self.record = inner, record
        self.data = bytearray()
        self.digest = hashlib.sha256()
        self.notify = notify or (lambda: None)

    async def __aiter__(self):
        try:
            async for part in self.inner:
                self.digest.update(part)
                self.record["observed_byte_count"] += len(part)
                self.data.extend(part[: max(0, LIMIT - len(self.data))])
                self.record.update(
                    bytes=bytes(self.data),
                    observed_bytes_sha256=self.digest.hexdigest(),
                    capture_limit_exceeded=self.record["observed_byte_count"] > LIMIT,
                )
                self.notify()
                yield part
            self.record["stream_complete"] = True
        finally:
            self.record["bytes"] = bytes(self.data)
            self.record["observed_bytes_sha256"] = self.digest.hexdigest()
            self.record["capture_limit_exceeded"] = self.record["observed_byte_count"] > LIMIT
            self.notify()

    async def aclose(self):
        await self.inner.aclose()


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, on_update=None):
        self.inner = inner
        self.records: list[dict] = []
        self.on_update = on_update or (lambda: None)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/chat":
            return await self.inner.handle_async_request(request)
        sent = json.loads(request.content)
        allowed = (
            "model",
            "messages",
            "format",
            "options",
            "stream",
            "think",
            "truncate",
            "shift",
            "keep_alive",
        )
        record = {
            "request": {key: sent[key] for key in allowed if key in sent},
            "stream_complete": False,
            "observed_byte_count": 0,
            "capture_limit_exceeded": False,
            "bytes": b"",
            "request_prepared": True,
        }
        self.records.append(record)
        self.on_update()
        try:
            response = await self.inner.handle_async_request(request)
            record["http_status"] = response.status_code
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=ObservedStream(response.stream, record, self.on_update),
                extensions=response.extensions,
            )
        except BaseException as error:
            record["transport_error_type"] = type(error).__name__
            self.on_update()
            raise

    async def aclose(self):
        await self.inner.aclose()


def export_records(records: list[dict], access_token: str) -> tuple[list[dict], bool]:
    exported = []
    leaked = False
    for record in records:
        raw = record.get("bytes", b"")
        found = access_token.encode() in raw
        leaked |= found
        safe = raw.replace(access_token.encode(), b"[REDACTED_ACCESS_TOKEN]")
        item = {key: value for key, value in record.items() if key != "bytes"}
        item.update(
            raw_base64=base64.b64encode(safe).decode(),
            raw_redacted=found,
            plaintext_original_preserved=not found
            and record["stream_complete"]
            and not record["capture_limit_exceeded"],
        )
        try:
            item["response"] = json.loads(safe)
        except (ValueError, UnicodeError):
            item["response"] = None
        exported.append(item)
    return exported, leaked
