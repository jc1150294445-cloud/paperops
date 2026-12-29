from fastapi import APIRouter, HTTPException

from app.schemas.paper import PaperCreate, PaperUpdate
from app.services import access
from app.services import PaperCodeConflictError, paper_service


router = APIRouter(prefix="/papers", tags=["papers"])


@router.post("", status_code=201)
def create_paper(paper: PaperCreate):
    try:
        # 交给论文服务创建记录。
        return paper_service.create_paper(paper)
    except PaperCodeConflictError as error:
        raise HTTPException(status_code=409, detail="论文代码已存在") from error


@router.get("")
def list_papers():
    # 查询论文列表并返回总数。
    items = paper_service.list_papers()
    return {"total": len(items), "items": items}


@router.get("/{paper_id}")
def get_paper(paper_id: int):
    access.require(paper_id)
    # 查询指定论文，将缺失结果映射到 404。
    paper = paper_service.get_paper(paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="找不到该论文")
    return paper


@router.patch("/{paper_id}")
def update_paper(paper_id: int, paper: PaperUpdate):
    access.require(paper_id, "editor")
    try:
        # 将校验后的补丁交给论文服务。
        result = paper_service.update_paper(paper_id, paper)
    except PaperCodeConflictError as error:
        raise HTTPException(status_code=409, detail="论文代码已存在") from error
    if result is None:
        raise HTTPException(status_code=404, detail="找不到该论文")
    return result
