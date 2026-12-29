from fastapi import APIRouter, HTTPException

from app.agent.workflow import wake
from app.schemas.workflow import FlowAction, StartFlow
from app.services import access
from app.services import PaperNotFoundError, workflow_service as flows


router = APIRouter(prefix="/workflows", tags=["workflows"])


@router.post("", status_code=201)
def create_workflow(body: StartFlow):
    access.require(body.paper_id, "editor")
    if not body.approved:
        raise HTTPException(403, "请确认本轮工作流使用范围")
    try:
        row = flows.create(body)
    except PaperNotFoundError:
        raise HTTPException(404, "找不到目标论文") from None
    wake.set()
    return row


@router.get("")
def list_workflows(paper_id: int):
    access.require(paper_id)
    return {"items": flows.recent(paper_id)}


@router.get("/{flow_id}")
def get_workflow(flow_id: int, paper_id: int):
    access.require(paper_id)
    row = flows.get(flow_id, paper_id)
    if not row:
        raise HTTPException(404, "未找到当前项目的工作流")
    return row


@router.post("/{flow_id}/actions")
def act(flow_id: int, paper_id: int, body: FlowAction):
    access.require(paper_id, "editor")
    if body.action in ("select", "approve") and not body.approved:
        raise HTTPException(403, "请确认本次操作")
    try:
        row = flows.command(flow_id, paper_id, body)
    except flows.FlowConflict as exc:
        raise HTTPException(409, str(exc)) from None
    if not row:
        raise HTTPException(404, "未找到当前项目的工作流")
    wake.set()
    return row
