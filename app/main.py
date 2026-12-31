from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi.staticfiles import StaticFiles

from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import CORS_ORIGINS
from app.core import cache, db_pool, metrics
from app import worker
from app.agent import extraction, workflow
from app.core.db import init_db
from app.core.middleware import REQUEST_ID_HEADER, RequestLoggingMiddleware
from app.routers import auth, agent, documents, experiments, extraction as graph_routes, papers, tasks, workspace, workflows
from app.services import access, database_health, vector_service


@asynccontextmanager
async def lifespan(app: FastAPI):
    await run_in_threadpool(init_db)
    async with AsyncExitStack() as stack:
        await run_in_threadpool(db_pool.start_pool)
        # 退出时逆序清理，先停后台任务，再关连接池。启动中途失败也会清理。
        stack.push_async_callback(run_in_threadpool, db_pool.stop_pool)
        for start in (worker.start, vector_service.start, workflow.start, extraction.start):
            stack.push_async_callback(run_in_threadpool, start())
        with metrics.exporter():
            yield


app = FastAPI(title="PaperOps", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=["*"],
    expose_headers=[REQUEST_ID_HEADER],
)
app.add_middleware(RequestLoggingMiddleware)
protected = [Depends(auth.identify)]
app.include_router(auth.public)
app.include_router(auth.router)
for business in (papers, workspace, graph_routes, workflows, tasks, experiments, agent, documents):
    app.include_router(business.router, dependencies=protected)


@app.exception_handler(db_pool.PoolBusy)
async def database_busy(request, error):
    return JSONResponse(status_code=503, content={"detail": "数据库繁忙，请稍后重试。"})


@app.exception_handler(access.NotVisible)
async def invisible(request, error):
    return JSONResponse({"detail": "当前范围内找不到对应记录"}, status_code=404)


@app.exception_handler(access.Forbidden)
async def forbidden(request, error):
    return JSONResponse({"detail": "没有此操作权限，请核对项目角色或当前密码"}, status_code=403)


@app.exception_handler(access.Conflict)
async def conflict(request, error):
    return JSONResponse({"detail": str(error)}, status_code=409)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    if request.url.path.startswith("/auth/"):
        return JSONResponse({"detail": "请检查用户名格式及密码长度"}, status_code=422)
    return await request_validation_exception_handler(request, error)


app.mount("/console", StaticFiles(directory=Path(__file__).resolve().parents[1] / "frontend", html=True), name="console")



@app.exception_handler(Exception)
async def internal_server_error(request: Request, error: Exception):
    request_id = request.state.request_id
    # 全局异常响应在 CORS 中间件外生成，也要允许受信任的前端读取链路编号。
    headers = {REQUEST_ID_HEADER: request_id}
    origin = request.headers.get("origin")
    if origin and origin in CORS_ORIGINS:
        headers.update({
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Expose-Headers": REQUEST_ID_HEADER,
            "Vary": "Origin",
        })
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误", "request_id": request_id},
        headers=headers,
    )


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/docs")


@app.get("/health")
def health():
    # 通过服务层检查数据库是否可连接。
    if not database_health():
        raise HTTPException(status_code=503, detail="数据库不可用")
    return {"status": "ok"}


@app.get("/health/cache", dependencies=protected)
def cache_stats():
    return cache.documents.snapshot()
