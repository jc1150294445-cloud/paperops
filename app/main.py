from contextlib import asynccontextmanager
from pathlib import Path

from fastapi.staticfiles import StaticFiles

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import CORS_ORIGINS
from app.core import cache
from app import worker
from app.agent import extraction, workflow
from app.core.db import init_db
from app.core.middleware import REQUEST_ID_HEADER, RequestLoggingMiddleware
from app.routers import agent, documents, experiments, extraction as graph_routes, papers, tasks, workspace, workflows
from app.services import database_health, vector_service


@asynccontextmanager
async def lifespan(app: FastAPI):
    await run_in_threadpool(init_db)
    shutdown = worker.start()
    stop_indexer = vector_service.start()
    stop_workflows = workflow.start()
    stop_extraction = extraction.start()
    try:
        yield
    finally:
        await run_in_threadpool(stop_extraction)
        await run_in_threadpool(stop_workflows)
        await run_in_threadpool(stop_indexer)
        await run_in_threadpool(shutdown)


app = FastAPI(title="PaperOps", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=["*"],
    expose_headers=[REQUEST_ID_HEADER],
)
app.add_middleware(RequestLoggingMiddleware)
app.include_router(papers.router)
app.include_router(workspace.router)
app.include_router(graph_routes.router)
app.include_router(workflows.router)
app.include_router(tasks.router)
app.include_router(experiments.router)
app.include_router(agent.router)
app.mount("/console", StaticFiles(directory=Path(__file__).resolve().parents[1] / "frontend", html=True), name="console")
app.include_router(documents.router)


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


@app.get("/health/cache")
def cache_stats():
    return cache.documents.snapshot()
