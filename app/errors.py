import logging
from uuid import uuid4

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class Problem(Exception):
    def __init__(self, status, code, message=None, details=None):
        self.status = status
        self.code = code
        self.message = message or code.replace("_", " ").capitalize()
        self.details = details or {}


def install_errors(app):
    @app.exception_handler(Problem)
    async def problem(request: Request, exc: Problem):
        return JSONResponse(
            {
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                    "request_id": str(uuid4()),
                }
            },
            status_code=exc.status,
        )

    @app.exception_handler(HTTPException)
    async def http(request, exc):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 401: "UNAUTHORIZED"}.get(
            exc.status_code, "HTTP_ERROR"
        )
        return await problem(request, Problem(exc.status_code, code, str(exc.detail)))

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        issues = [{"field": ".".join(map(str, e["loc"])), "type": e["type"]} for e in exc.errors()]
        return await problem(request, Problem(422, "VALIDATION_ERROR", details={"issues": issues}))

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        logging.error("Unhandled %s", type(exc).__name__)
        return await problem(request, Problem(500, "INTERNAL_ERROR"))
