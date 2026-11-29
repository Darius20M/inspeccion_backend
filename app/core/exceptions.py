from fastapi import HTTPException


class AuthRejected(HTTPException):
    """An expected authentication rejection that retains security counters."""

    def __init__(self, status: int, code: str, *, headers: dict[str, str] | None = None):
        super().__init__(status, detail={"code": code}, headers=headers)
