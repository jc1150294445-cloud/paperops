from fastapi import APIRouter, HTTPException, Query

from app.agent.extraction import wake
from app.schemas.extraction import BuildRequest, ReviewRequest
from app.services import access
from app.services import extraction_service as jobs


router = APIRouter(prefix="/papers/{paper_id}/graph", tags=["graph"])


def required(row):
    if row is None:
        raise HTTPException(404, "当前项目未找到对应记录")
    return row


@router.get("/extraction")
def status(paper_id: int, offset: int = Query(0, ge=0)):
    access.require(paper_id)
    return required(jobs.overview(paper_id, offset))


@router.post("/extraction", status_code=202)
def start(paper_id: int, body: BuildRequest):
    access.require(paper_id, "editor")
    if not body.approved:
        raise HTTPException(403, "请确认所选原文可发送至模型以及调用预算")
    if not jobs.available():
        raise HTTPException(503, "请先配置对话模型，仍可使用本地图谱。")
    try:
        result = required(jobs.begin(paper_id, body))
    except jobs.BuildConflict as error:
        raise HTTPException(409, str(error)) from None
    wake.set()
    return result


@router.post("/extraction/stop")
def stop(paper_id: int):
    access.require(paper_id, "editor")
    return required(jobs.stop(paper_id))


@router.patch("/relations/{relation_id}")
def review(paper_id: int, relation_id: int, body: ReviewRequest):
    access.require(paper_id, "editor")
    return required(jobs.review(paper_id, relation_id, body.review))
