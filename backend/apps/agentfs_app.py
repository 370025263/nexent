"""HTTP boundary for AgentFS-related endpoints.

Per Nexent CLAUDE.md:
- Parse Pydantic input
- Call service layer
- Map domain exceptions to HTTP status codes
"""
from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile, Path as PathParam
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

import httpx

from services import agentfs_service
from utils.auth_utils import get_current_user_id
from consts.exceptions import (
    AgentFSUnavailableError, AgentFSForbiddenError, UnauthorizedError,
)
from consts.const import (
    AGENTFS_URL, AGENTFS_REQUEST_TIMEOUT,
)


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agentfs")


def require_user(authorization: Optional[str] = Header(None)) -> tuple:
    """FastAPI dependency that returns (user_id, tenant_id) or raises 401."""
    try:
        return get_current_user_id(authorization)
    except UnauthorizedError as e:
        raise HTTPException(HTTPStatus.UNAUTHORIZED, str(e))


class CreateWorkspaceReq(BaseModel):
    name: str


class GrantReq(BaseModel):
    path: str
    grantee_user_id: str
    mode: str
    expires_in: Optional[int] = None


class RevokeReq(BaseModel):
    path: str
    grantee_user_id: str


class KbSearchReq(BaseModel):
    kb_names: list[str]
    query: str
    top_k: int = 5


def _user_token_for(tenant: str, user_id: str) -> str:
    """Retrieve or derive a short-lived user_token for the given tenant/user."""
    return agentfs_service._user_token(tenant, user_id)


# ---------- workspaces ----------

@router.get("/workspaces")
def list_workspaces(user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        ws = agentfs_service.list_workspaces(tenant=tenant_id, user_token=ut)
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"workspaces": ws})


@router.post("/workspaces")
def create_workspace(req: CreateWorkspaceReq,
                     user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        w = agentfs_service.create_workspace(tenant=tenant_id, user_token=ut,
                                             name=req.name)
    except ValueError:
        raise HTTPException(HTTPStatus.CONFLICT, "workspace exists")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.CREATED, content=w)


@router.delete("/workspaces/{user_id}/{name}")
def delete_workspace(user_id: str = PathParam(...),
                     name: str = PathParam(...),
                     user_tenant: tuple = Depends(require_user)):
    caller, tenant_id = user_tenant
    if caller != user_id:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not owner")
    ut = _user_token_for(tenant_id, caller)
    try:
        agentfs_service.delete_workspace(
            tenant=tenant_id, user_token=ut,
            user_id=user_id, name=name)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "workspace not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not owner")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return Response(status_code=HTTPStatus.NO_CONTENT)


# ---------- files ----------

@router.get("/files/list")
def files_list(path: str = Query(...),
               user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        entries = agentfs_service.list_files(tenant=tenant_id, user_token=ut, path=path)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "permission denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"path": path, "entries": entries})


@router.post("/files/upload")
async def files_upload(request: Request,
                       path: str = Query(...),
                       file: UploadFile = File(...),
                       user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    # Forward multipart to agentfs sidecar
    content = await file.read()
    try:
        async with httpx.AsyncClient(base_url=AGENTFS_URL,
                                     timeout=AGENTFS_REQUEST_TIMEOUT) as c:
            r = await c.post(
                "/upload", params={"path": path},
                headers={"X-Tenant": tenant_id, "X-Token": ut},
                files={"file": (file.filename, content, file.content_type)},
            )
    except httpx.HTTPError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    if r.status_code == 404:
        raise HTTPException(HTTPStatus.NOT_FOUND, "path not found")
    if r.status_code == 403:
        raise HTTPException(HTTPStatus.FORBIDDEN, "permission denied")
    if r.status_code == 413:
        raise HTTPException(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "payload too large")
    if r.status_code != 200:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, r.text)
    return JSONResponse(status_code=HTTPStatus.OK, content=r.json())


@router.get("/files/preview")
async def files_preview(path: str = Query(...),
                        range: Optional[str] = Header(None),
                        user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    headers = {"X-Tenant": tenant_id, "X-Token": ut}
    if range:
        headers["Range"] = range
    try:
        async with httpx.AsyncClient(base_url=AGENTFS_URL,
                                     timeout=AGENTFS_REQUEST_TIMEOUT) as c:
            r = await c.get("/preview", params={"path": path}, headers=headers)
    except httpx.HTTPError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    if r.status_code in (200, 206):
        return StreamingResponse(
            iter([r.content]),
            status_code=r.status_code,
            headers={k: v for k, v in r.headers.items()
                     if k.lower() in ("content-type", "content-length",
                                      "content-range", "content-disposition")},
        )
    if r.status_code == 404:
        raise HTTPException(HTTPStatus.NOT_FOUND, "not found")
    if r.status_code == 403:
        raise HTTPException(HTTPStatus.FORBIDDEN, "permission denied")
    raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, r.text)


@router.post("/files/grant")
def files_grant(req: GrantReq, user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        g = agentfs_service.grant(tenant=tenant_id, user_token=ut,
                                  path=req.path,
                                  grantee_user_id=req.grantee_user_id,
                                  mode=req.mode,
                                  expires_in=req.expires_in)
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not owner")
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "path")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=g)


@router.post("/files/revoke")
def files_revoke(req: RevokeReq, user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        agentfs_service.revoke(tenant=tenant_id, user_token=ut,
                               path=req.path,
                               grantee_user_id=req.grantee_user_id)
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not owner")
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "path")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"revoked": True})


@router.get("/files/share_ls")
def files_share_ls(path: str = Query(...),
                   user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        grants = agentfs_service.share_ls(tenant=tenant_id, user_token=ut, path=path)
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not owner")
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "path")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"grants": grants})


@router.get("/files/share_in")
def files_share_in(user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        shared = agentfs_service.share_in(tenant=tenant_id, user_token=ut)
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"shared": shared})


@router.get("/files/meta")
def files_meta(path: str = Query(..., description="One or more file paths"),
               user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    paths = [path] if isinstance(path, str) else list(path)
    try:
        meta = agentfs_service.get_file_meta(
            tenant=tenant_id, user_token=ut, paths=paths)
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"meta": meta})


# ---------- kb ----------

@router.post("/kb/search")
def kb_search(req: KbSearchReq,
              user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        r = agentfs_service.kb_search(tenant=tenant_id, user_token=ut,
                                      kb_names=req.kb_names,
                                      query=req.query, top_k=req.top_k)
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=r)


@router.get("/kb")
def list_kbs(user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        kbs = agentfs_service.list_kbs(tenant=tenant_id, user_token=ut)
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content={"kbs": kbs})
