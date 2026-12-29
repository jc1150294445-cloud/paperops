from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from app.schemas.agent import LiteratureQuery
from app.schemas.document import LiteratureImport, ImportBatch, ReferenceComparison
from app.services import access
from app.services import comparison_service, vector_service
from app.services import import_service
from app import worker
from app.services import fulltext_service
from app.services import literature_service
from app.schemas.document import DocumentCreate, SearchRequest, NonBlankText, SectionFilters
from app.services import PaperNotFoundError, document_service, file_service


router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("/preview")
async def preview_document(request: Request, kind: Literal["pdf", "docx", "txt", "md"]):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > file_service.MAX_BYTES:
            raise HTTPException(413, "文件超过 10 MiB，请拆分后导入。")
        raw.extend(chunk)
    if not raw:
        raise HTTPException(422, "请选择非空文件。")
    try:
        return await run_in_threadpool(file_service.preview, kind, bytes(raw))
    except file_service.PreviewError as error:
        raise HTTPException(422, str(error)) from None
    except file_service.ParserBusy:
        raise HTTPException(503, "解析器暂不可用，请检查依赖或稍后重试。") from None


@router.post("", status_code=201)
def create_document(document: DocumentCreate):
    access.require(document.paper_id, "editor")
    try:
        return document_service.create_document(document)
    except PaperNotFoundError:
        raise HTTPException(status_code=404, detail="找不到该论文") from None


@router.get("")
def list_documents(paper_id: int | None = None, doc_type: NonBlankText | None = None):
    items = document_service.list_documents(paper_id, doc_type)
    return {"total": len(items), "items": items}


@router.post("/search")
def search_documents(search: SearchRequest):
    params = search.model_dump(exclude={"verify_evidence"})
    if search.verify_evidence:
        items, report = document_service.verified_search(**params)
        return {"total": len(items), "items": items, "verification": report}
    items = document_service.search_documents(**params)
    return {"total": len(items), "items": items}


@router.post("/compare")
def compare_references(body: ReferenceComparison):
    access.require(body.paper_id)
    items = comparison_service.compare_references(body.paper_id, body.document_ids)
    if items is None:
        raise HTTPException(404, "当前论文中找不到所选参考文献，请刷新后重新选择。")
    return {"paper_id": body.paper_id, "items": items}


@router.get("/retrieval/status")
def retrieval_status(paper_id: int | None = None):
    result = vector_service.status(paper_id)
    if result is None:
        raise HTTPException(404, "无效的项目编号")
    return result


@router.get("/{doc_id}")
def get_document(doc_id: int):
    access.resource("document", doc_id)
    document = document_service.get_document(doc_id)
    if document is None:
        raise HTTPException(status_code=404, detail="找不到该文档")
    return document


@router.get("/{doc_id}/outline")
def get_document_outline(doc_id: int):
    access.resource("document", doc_id)
    outline = document_service.get_document_outline(doc_id)
    if outline is None:
        raise HTTPException(status_code=404, detail="找不到该文档")
    return outline


@router.get("/{doc_id}/chunks")
def get_document_chunks(doc_id: int, filters: Annotated[SectionFilters, Query()]):
    access.resource("document", doc_id)
    items = document_service.read_document_section(doc_id, **filters.model_dump())
    if items is None:
        raise HTTPException(status_code=404, detail="找不到该文档或指定片段")
    return {"total": len(items), "items": items}


@router.delete("/{doc_id}")
def delete_document(doc_id: int):
    access.resource("document", doc_id, "owner")
    deleted_id = document_service.delete_document(doc_id)
    if deleted_id is None:
        raise HTTPException(status_code=404, detail="找不到该文档")
    return {"message": "删除成功", "deleted_id": deleted_id}


@router.post("/literature")
def literature(search: LiteratureQuery):
    try:
        items = literature_service.search_literature(**search.model_dump())
    except literature_service.LiteratureUnavailable:
        raise HTTPException(503, "Crossref 暂时不可用，请稍后重试") from None
    return {"items": items, "total": len(items)}


@router.post("/literature/import")
def import_literature(body: LiteratureImport):
    access.require(body.paper_id, "editor")
    if not body.approved:
        raise HTTPException(403, "请先确认导入文献")
    try:
        return fulltext_service.import_work(body.paper_id, body.doi)
    except PaperNotFoundError:
        raise HTTPException(404, "找不到目标论文") from None
    except fulltext_service.ImportFailure as error:
        raise HTTPException(422, str(error)) from None


@router.post("/literature/jobs", status_code=202)
def submit_imports(body: ImportBatch):
    access.require(body.paper_id, "editor")
    if not body.approved:
        raise HTTPException(403, "请先确认导入文献")
    try:
        ids = import_service.enqueue(body.paper_id, body.dois)
    except PaperNotFoundError:
        raise HTTPException(404, "找不到目标论文") from None
    worker.wake.set()
    return {"job_ids": ids}


@router.get("/literature/jobs")
def list_imports(paper_id: int | None = None):
    return {"items": import_service.recent(paper_id)}
