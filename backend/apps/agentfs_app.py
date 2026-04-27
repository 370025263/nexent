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
    AgentFSUnavailableError, AgentFSForbiddenError, UnauthorizedError, KbExistsError,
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
    return agentfs_service.get_user_token(tenant, user_id)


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
    try:
        entries = agentfs_service.list_files(tenant=tenant_id, user_id=user_id, path=path)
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
    tok = agentfs_service._scoped_agent_token(
        tenant=tenant_id, user_id=user_id, path=path, need_write=True)
    # Forward multipart to agentfs sidecar
    content = await file.read()
    try:
        async with httpx.AsyncClient(base_url=AGENTFS_URL,
                                     timeout=AGENTFS_REQUEST_TIMEOUT) as c:
            r = await c.post(
                "/upload", params={"path": path},
                headers={"X-Tenant": tenant_id, "X-Token": tok},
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
    tok = agentfs_service._scoped_agent_token(
        tenant=tenant_id, user_id=user_id, path=path, need_write=False)
    headers = {"X-Tenant": tenant_id, "X-Token": tok}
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
    try:
        g = agentfs_service.grant(tenant=tenant_id, user_id=user_id,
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
    try:
        agentfs_service.revoke(tenant=tenant_id, user_id=user_id,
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
    try:
        grants = agentfs_service.share_ls(tenant=tenant_id, user_id=user_id, path=path)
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
    try:
        shared = agentfs_service.share_in(tenant=tenant_id, user_id=user_id)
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


# ---------- kb management (N1) ----------

class CreateKbReq(BaseModel):
    name: str
    description: Optional[str] = None
    backend: Optional[str] = None
    processing: Optional[dict] = None
    tags: Optional[list] = None


class SyncKbReq(BaseModel):
    name: str
    force: bool = False


class ReprocessReq(BaseModel):
    path: Optional[str] = None
    recursive: bool = False


@router.post("/kb", status_code=HTTPStatus.CREATED)
def create_kb(req: CreateKbReq, user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        meta = agentfs_service.create_kb(
            tenant=tenant_id, user_token=ut,
            name=req.name, description=req.description,
            backend=req.backend, processing=req.processing, tags=req.tags,
        )
    except KbExistsError:
        raise HTTPException(HTTPStatus.CONFLICT, "kb exists")
    except ValueError as e:
        raise HTTPException(HTTPStatus.BAD_REQUEST, str(e))
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.CREATED, content=meta)


@router.get("/kb/{name}/status")
def kb_status(name: str = PathParam(...),
              user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        s = agentfs_service.get_kb_status(tenant=tenant_id, user_token=ut, name=name)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=s)


@router.get("/kb/{name}")
def get_kb(name: str = PathParam(...),
           user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        meta = agentfs_service.get_kb_info(tenant=tenant_id, user_token=ut, name=name)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=meta)


@router.delete("/kb/{name}")
def delete_kb(name: str = PathParam(...), force: bool = True,
              user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        agentfs_service.delete_kb(tenant=tenant_id, user_token=ut,
                                  name=name, force=force)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not owner")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.post("/kb/sync", status_code=HTTPStatus.ACCEPTED)
def sync_kb(req: SyncKbReq, user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        r = agentfs_service.sync_kb(tenant=tenant_id, user_token=ut,
                                    name=req.name, force=req.force)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.ACCEPTED, content=r)


@router.post("/kb/{name}/reprocess", status_code=HTTPStatus.ACCEPTED)
def reprocess_kb(name: str, req: ReprocessReq,
                 user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    try:
        r = agentfs_service.reprocess_kb_file(
            tenant=tenant_id, user_id=user_id, name=name,
            path=req.path, recursive=req.recursive,
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.ACCEPTED, content=r)


@router.get("/kb/{name}/files")
def kb_file_list(name: str, path: str = "/",
                 user_tenant: tuple = Depends(require_user)):
    """List files inside a KB directory. Reads dir.yml-backed metadata
    via the AgentFS /kb/{name}/files endpoint."""
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        entries = agentfs_service.list_kb_files(
            tenant=tenant_id, user_token=ut, name=name, path=path,
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK,
                        content={"entries": entries})


@router.post("/kb/{name}/files/upload")
async def kb_file_upload(name: str, file: UploadFile = File(...),
                         user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    content = await file.read()
    try:
        r = agentfs_service.upload_kb_file(
            tenant=tenant_id, user_id=user_id, name=name,
            filename=file.filename, content=content,
            content_type=file.content_type or "application/octet-stream",
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=r)


@router.get("/kb/{name}/chunks")
def kb_chunks_list(name: str,
                   path: str = Query(..., description="File path within the KB"),
                   user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        chunks = agentfs_service.list_kb_chunks(
            tenant=tenant_id, user_token=ut, name=name, path=path)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK,
                        content={"chunks": chunks, "total": len(chunks)})


class CreateChunkReq(BaseModel):
    path: str
    text: str


@router.post("/kb/{name}/chunks", status_code=HTTPStatus.CREATED)
def kb_chunks_create(name: str, req: CreateChunkReq,
                     user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    try:
        r = agentfs_service.create_kb_chunk(
            tenant=tenant_id, user_id=user_id, name=name,
            path=req.path, text=req.text)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.CREATED, content=r)


class UpdateChunkReq(BaseModel):
    text: str


@router.put("/kb/{name}/chunks/{chunk_id}")
def kb_chunks_update(name: str, chunk_id: str, req: UpdateChunkReq,
                     path: str = Query(...,
                                       description="File path within the KB"),
                     user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    try:
        r = agentfs_service.update_kb_chunk(
            tenant=tenant_id, user_id=user_id, name=name,
            path=path, chunk_id=chunk_id, text=req.text)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "chunk not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=r)


@router.delete("/kb/{name}/chunks/{chunk_id}")
def kb_chunks_delete(name: str, chunk_id: str,
                     path: str = Query(...,
                                       description="File path within the KB"),
                     user_tenant: tuple = Depends(require_user)):
    user_id, tenant_id = user_tenant
    try:
        r = agentfs_service.delete_kb_chunk(
            tenant=tenant_id, user_id=user_id, name=name,
            path=path, chunk_id=chunk_id)
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "chunk not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=r)


@router.delete("/kb/{name}/file")
def kb_file_delete(name: str,
                   path: str = Query(..., description="File path within the KB"),
                   user_tenant: tuple = Depends(require_user)):
    """Remove a file plus its sibling .agent_file_meta entry."""
    user_id, tenant_id = user_tenant
    try:
        r = agentfs_service.delete_kb_file(
            tenant=tenant_id, user_id=user_id, name=name, path=path,
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, f"file not found: {path}")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(status_code=HTTPStatus.OK, content=r)


@router.get("/kb/{name}/file")
def kb_file_read(name: str,
                 path: str = Query(..., description="File path within the KB"),
                 filename: Optional[str] = Query(None),
                 download: Optional[str] = Query(None),
                 range_header: Optional[str] = Header(None, alias="Range"),
                 user_tenant: tuple = Depends(require_user)):
    """Stream the bytes of a single KB file with optional Range support.

    AgentFS exposes /kb/{name}/file but does not implement HTTP Range; the
    proxy buffers the full file once and slices according to the Range
    header so the FilePreviewDrawer chunked reader works unchanged.
    """
    import mimetypes

    user_id, tenant_id = user_tenant
    ut = _user_token_for(tenant_id, user_id)
    try:
        content = agentfs_service.read_kb_file(
            tenant=tenant_id, user_token=ut, name=name, path=path,
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, f"file not found: {path}")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))

    actual_name = filename or path.rsplit("/", 1)[-1] or name
    ctype = mimetypes.guess_type(actual_name)[0] or "application/octet-stream"
    disposition = (
        f'attachment; filename="{actual_name}"' if download else "inline"
    )
    total = len(content)

    if range_header and range_header.startswith("bytes="):
        try:
            s, _, e = range_header[6:].partition("-")
            start = int(s) if s else 0
            end = int(e) if e else total - 1
        except ValueError:
            raise HTTPException(HTTPStatus.BAD_REQUEST, "invalid Range header")
        if start >= total:
            raise HTTPException(
                HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                "range out of bounds",
            )
        end = min(end, total - 1)
        chunk = content[start:end + 1]
        return Response(
            content=chunk,
            status_code=HTTPStatus.PARTIAL_CONTENT,
            headers={
                "Content-Type": ctype,
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Disposition": disposition,
                "Accept-Ranges": "bytes",
            },
        )

    return Response(
        content=content,
        status_code=HTTPStatus.OK,
        headers={
            "Content-Type": ctype,
            "Content-Length": str(total),
            "Content-Disposition": disposition,
            "Accept-Ranges": "bytes",
        },
    )
