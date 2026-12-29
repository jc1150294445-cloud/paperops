from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from app.schemas.auth import AccountChange, ChangePassword, Login, Membership, NewAccount
from app.services import access, auth_service as accounts


bearer = HTTPBearer(auto_error=False)


async def identify(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    user = await run_in_threadpool(accounts.authenticate, credentials.credentials) if credentials else None
    if not user:
        raise HTTPException(401, "请登录或重新登录", headers={"WWW-Authenticate": "Bearer"})
    handle = access.current.set(user)
    try:
        yield user
    finally:
        access.current.reset(handle)


public = APIRouter(prefix="/auth", tags=["auth"])
router = APIRouter(tags=["accounts"], dependencies=[Depends(identify)])


@public.get("/status")
def status():
    return {"initialized": accounts.initialized()}


@public.post("/login")
def login(body: Login, request: Request, response: Response):
    try:
        result = accounts.login(body, request.client.host if request.client else "local")
    except accounts.Throttled:
        raise HTTPException(429, "尝试次数过多，请稍后重试") from None
    if not result:
        raise HTTPException(401, "用户名或密码错误，或账号已停用")
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/auth/me")
def me():
    u = access.current.get()
    return {"id": u.id, "username": u.username, "admin": u.admin, "roles": u.roles}


@router.post("/auth/logout")
def logout():
    accounts.logout()
    return {"ok": True}


@router.post("/auth/password")
def change_password(body: ChangePassword):
    return accounts.update(access.actor(), body, own=True)


@router.get("/auth/users")
def users():
    return {"items": accounts.accounts()}


@router.post("/auth/users", status_code=201)
def create_user(body: NewAccount):
    return accounts.create(body)


@router.patch("/auth/users/{user_id}")
def update_user(user_id: int, body: AccountChange):
    return accounts.update(user_id, body)


@router.get("/papers/{paper_id}/members")
def members(paper_id: int):
    return {"items": accounts.members(paper_id)}


@router.put("/papers/{paper_id}/members")
def set_member(paper_id: int, body: Membership):
    return {"items": accounts.members(paper_id, change=body)}


@router.delete("/papers/{paper_id}/members/{user_id}")
def remove_member(paper_id: int, user_id: int):
    return {"items": accounts.members(paper_id, remove=user_id)}
