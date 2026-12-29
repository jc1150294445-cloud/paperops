import json
import logging
import time
import traceback
import uuid

from app.core import metrics
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send


logger = logging.getLogger("uvicorn.error.paperops.requests")
REQUEST_ID_HEADER = "X-Request-ID"


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started_at = time.perf_counter()
        request = Request(scope)
        request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        request.state.request_id = request_id
        status_code = None

        async def send_with_request_id(message: Message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
                status_code = message["status"]
            await send(message)

        fields = (json.dumps(request_id), json.dumps(request.method), json.dumps(scope["path"]))
        log_format = "request_id=%s method=%s path=%s status_code=%d duration_ms=%.2f"
        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as error:
            duration_ms = (time.perf_counter() - started_at) * 1000
            # 仅记录堆栈位置和错误类型，避免将异常消息中的敏感数据写入请求日志。
            stack = "".join(
                f'  File "{frame.f_code.co_filename}", line {line}, in {frame.f_code.co_name}\n'
                for frame, line in traceback.walk_tb(error.__traceback__)
            )
            logger.error(
                log_format + " error_type=%s stack=%s",
                *fields, status_code or 500, duration_ms, type(error).__name__,
                json.dumps(stack),
            )
            raise
        else:
            duration_ms = (time.perf_counter() - started_at) * 1000
            logger.info(log_format, *fields, status_code or 500, duration_ms)
        finally:
            metrics.record_http(scope, status_code or 500, time.perf_counter() - started_at)
