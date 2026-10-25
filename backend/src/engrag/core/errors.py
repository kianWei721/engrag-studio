"""业务错误只携带安全信息，不暴露底层异常、令牌或文档正文。"""

from dataclasses import dataclass

from starlette.exceptions import HTTPException


@dataclass
class APIError(HTTPException):
    status: int
    code: str
    message: str
    attempt_id: str | None = None

    def __post_init__(self) -> None:
        super().__init__(status_code=self.status, detail=self.message)

    def payload(self, request_id: str) -> dict:
        error = {
            "code": self.code,
            "message": self.message,
            "request_id": request_id,
            "trace_id": request_id,
        }
        if self.attempt_id is not None:
            error["attempt_id"] = self.attempt_id
        return {"error": error}
