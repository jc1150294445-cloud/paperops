import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.agent import grounded_reply, orchestrator, planning, skills
from app.agent.context import RUN
from app.agent.llm_client import LLMUnavailableError
from app.schemas.agent import AgentChat, ConfirmAction
from app.services import access
from app.services import agent_service, paper_service


router = APIRouter(prefix="/agent", tags=["agent"])


def chat_context(body, preview=False):
    if access.projects() is not None and body.paper_id is None:
        raise HTTPException(422, "请选择可编辑的项目后再使用 Agent")
    access.require(body.paper_id, "editor")
    target = planning.route(body.message) if body.agent_mode == "auto" else None
    try:
        skill = skills.select(body.agent_mode, body.message, body.skill, target)
    except skills.SkillUnavailable as error:
        raise HTTPException(503, str(error)) from None
    if skill and body.agent_mode == "auto":
        target = orchestrator.auto_route(body.message, skill)
    if body.agent_mode == "auto" and not preview:
        if target == "literature":
            raise HTTPException(409, "请确认联网后使用找文献模式。")
        if target == "review":
            raise HTTPException(409, "请选择 2–5 篇参考文献后再生成综述。")
        if target == "planning" and body.paper_id is None:
            raise HTTPException(422, "请先选择目标论文，再制定计划。")
        if target == "planning" and len(set(RUN.findall(body.message.upper()))) > 5:
            raise HTTPException(422, "请将实验范围缩小到 5 个编号以内。")
    if body.paper_id is not None and paper_service.get_paper(body.paper_id) is None:
        raise HTTPException(status_code=404, detail="找不到该论文")
    return {"conversation_id": body.conversation_id, "paper_id": body.paper_id, "agent_mode": body.agent_mode,
            **({"document_ids": body.document_ids} if body.agent_mode == "review" else {}),
            **({"skill": skill} if skill else {})}


@router.get("/skills")
def list_skills():
    return skills.catalog()


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: UUID, paper_id: int | None = None):
    items = agent_service.conversation_runs(conversation_id, paper_id)
    return {"items": items, "total": len(items)}


@router.post("/plan")
def plan(body: AgentChat):
    context = chat_context(body, preview=True)
    result = orchestrator.preview_plan(body.message, **context)
    if skill := context.get("skill"):
        result["skill"] = skill.meta
    return result


@router.post("/chat")
def chat(body: AgentChat, request: Request):
    try:
        return orchestrator.run_agent(body.message, getattr(request.state, "request_id", ""), **chat_context(body))
    except grounded_reply.IncompleteReply as error:
        return JSONResponse(status_code=503, content={"detail": str(error), "answer": error.answer,
                                                       "run_id": error.run_id, "status": "failed"})
    except LLMUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None


@router.post("/chat/stream", response_class=StreamingResponse,
             responses={200: {"content": {"text/event-stream": {}}}})
def stream_chat(body: AgentChat, request: Request):
    context = chat_context(body)
    request_id = request.state.request_id

    def events():
        for event, payload in orchestrator.run_agent_stream(body.message, request_id, **context):
            yield f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@router.post("/actions/{action_id}/confirm")
def confirm(action_id: int, body: ConfirmAction):
    try:
        action = orchestrator.confirm_action(action_id, body.approved)
    except agent_service.ActionAlreadyDecidedError:
        raise HTTPException(status_code=409, detail="该动作已审批") from None
    if action is None:
        raise HTTPException(status_code=404, detail="找不到该审批动作")
    return action


@router.get("/runs")
def list_runs(limit: int = Query(default=20, ge=1, le=100)):
    items = agent_service.list_runs(limit)
    return {"total": len(items), "items": items}


@router.get("/runs/{run_id}")
def get_run(run_id: int):
    run = agent_service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="找不到该 Agent 运行记录")
    return run
