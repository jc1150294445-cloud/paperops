from datetime import date

from fastapi import APIRouter, HTTPException

from app.schemas.workspace import CSVImport, Memory
from app.services import access
from app.services import PaperNotFoundError, csv_service, graph_service, workspace_service


router = APIRouter(tags=["workspace"])


def required(result):
    if result is None:
        raise HTTPException(404, "找不到对应的项目或记录")
    return result


@router.get("/papers/{paper_id}/graph")
def project_graph(paper_id: int):
    access.require(paper_id)
    return required(graph_service.project_graph(paper_id))


@router.post("/experiments/csv")
def import_csv(body: CSVImport):
    access.require(body.paper_id, "editor")
    try:
        return csv_service.import_rows(body)
    except PaperNotFoundError:
        raise HTTPException(404, "找不到目标论文") from None
    except csv_service.CSVError as error:
        raise HTTPException(422, str(error)) from None
    except csv_service.DuplicateRuns as error:
        raise HTTPException(409, str(error)) from None


@router.get("/papers/{paper_id}/memories")
def list_memories(paper_id: int):
    access.require(paper_id)
    return {"items": workspace_service.memories(paper_id)}


@router.post("/papers/{paper_id}/memories", status_code=201)
def save_memory(paper_id: int, body: Memory):
    access.require(paper_id, "editor")
    return required(workspace_service.change_memory(paper_id, body))


@router.put("/papers/{paper_id}/memories/{memory_id}")
def replace_memory(paper_id: int, memory_id: int, body: Memory):
    access.require(paper_id, "editor")
    return required(workspace_service.change_memory(paper_id, body, memory_id))


@router.delete("/papers/{paper_id}/memories/{memory_id}")
def forget(paper_id: int, memory_id: int):
    access.require(paper_id, "owner")
    return required(workspace_service.change_memory(paper_id, None, memory_id))


@router.get("/papers/{paper_id}/weekly")
def report(paper_id: int, day: date | None = None):
    access.require(paper_id)
    return required(workspace_service.weekly(paper_id, day or date.today()))
