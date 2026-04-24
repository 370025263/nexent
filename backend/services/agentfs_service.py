"""Business logic for AgentFS sidecar integration.

Per Nexent CLAUDE.md:
- No HTTP concerns (raise domain exceptions)
- No direct env reads (config imported from consts.const)
- Short-term user_token cache to avoid re-deriving for every request.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

import httpx

from consts.const import (
    AGENTFS_URL, AGENTFS_REQUEST_TIMEOUT, AGENTFS_DEFAULT_TENANT,
)
from consts.exceptions import (
    AgentFSUnavailableError, AgentFSForbiddenError,
)


logger = logging.getLogger(__name__)


# Short-term user_token cache: (tenant, user) -> (token, expires_at)
_USER_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_USER_TOKEN_TTL = 300  # 5 minutes


def _client():
    return httpx.Client(base_url=AGENTFS_URL, timeout=AGENTFS_REQUEST_TIMEOUT)


def _headers(tenant: str, user_id: Optional[str] = None,
             token: Optional[str] = None) -> dict:
    h = {"X-Tenant": tenant}
    if user_id:
        h["X-User-Id"] = user_id
    if token:
        h["X-Token"] = token
    return h


def _user_token(tenant: str, user_id: str) -> str:
    """Get or derive a short-lived user_token. Raises AgentFSUnavailableError
    on sidecar failure."""
    now = time.time()
    cached = _USER_TOKEN_CACHE.get((tenant, user_id))
    if cached and cached[1] > now:
        return cached[0]
    try:
        with _client() as c:
            r = c.post("/token/new", headers=_headers(tenant, user_id))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"token/new {r.status_code}: {r.text}")
    tok = r.json()["user_token"]
    _USER_TOKEN_CACHE[(tenant, user_id)] = (tok, now + _USER_TOKEN_TTL)
    return tok


def derive_tokens(*, tenant: str, user_id: str,
                  paths: list[dict],
                  expires_in: Optional[int]) -> tuple[str, str]:
    """Return (user_token, agent_token). Raises on sidecar down / forbidden."""
    ut = _user_token(tenant, user_id)
    try:
        with _client() as c:
            r = c.post("/token/spawn", headers=_headers(tenant, token=ut),
                       json={"paths": paths, "expires_in": expires_in})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 403:
        raise AgentFSForbiddenError(r.json().get("error", ""))
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"token/spawn {r.status_code}: {r.text}")
    return ut, r.json()["agent_token"]


def list_workspaces(*, tenant: str, user_token: str) -> list[dict]:
    try:
        with _client() as c:
            r = c.get("/workspaces", headers=_headers(tenant, token=user_token))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"workspaces {r.status_code}")
    return r.json()["workspaces"]


def create_workspace(*, tenant: str, user_token: str,
                     name: str) -> dict:
    try:
        with _client() as c:
            r = c.post("/workspaces",
                       headers=_headers(tenant, token=user_token),
                       json={"name": name})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 409:
        raise ValueError("workspace exists")
    if r.status_code != 201:
        raise AgentFSUnavailableError(f"POST /workspaces {r.status_code}")
    return r.json()


def delete_workspace(*, tenant: str, user_token: str,
                     user_id: str, name: str) -> None:
    try:
        with _client() as c:
            r = c.request("DELETE",
                          f"/workspaces/{user_id}/{name}",
                          headers=_headers(tenant, token=user_token))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code == 403:
        raise AgentFSForbiddenError("not owner")
    if r.status_code != 204:
        raise AgentFSUnavailableError(f"DELETE /workspaces {r.status_code}")


def _scoped_agent_token(*, tenant: str, user_id: str,
                        path: str, need_write: bool) -> str:
    """Spawn a short-lived (60s) agent_token scoped to one specific path.

    Used by the HTTP proxy layer to call sidecar file-content endpoints
    (/list, /preview, /upload, /grant, /revoke) on behalf of a user_token
    holder. The sidecar rejects bare user_tokens on those endpoints since
    Task 7, so we construct a fresh agent_token per request with a tight
    scope and tight TTL.

    Returns the combined "user_token:agent_token" string ready for X-Token.
    """
    mode = "write" if need_write else "read"
    # If the path is under /workspaces/<owner>/<ws>/..., scope to that specific
    # workspace prefix so the token is valid for the target and still respects
    # the umbrella ban (whitelist must be >= 3 segments under /workspaces/).
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "workspaces":
        scope = f"/workspaces/{parts[1]}/{parts[2]}"
    else:
        # Non-workspace path (e.g. /knowledge/...), use it directly
        scope = path
    ut, at = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": scope, "mode": mode}],
        expires_in=60,
    )
    return f"{ut}:{at}"


def list_files(*, tenant: str, user_id: str, path: str) -> list[dict]:
    tok = _scoped_agent_token(tenant=tenant, user_id=user_id,
                              path=path, need_write=False)
    try:
        with _client() as c:
            r = c.get("/list", params={"path": path},
                      headers=_headers(tenant, token=tok))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 404:
        raise FileNotFoundError(path)
    if r.status_code == 403:
        raise AgentFSForbiddenError("permission denied")
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/list {r.status_code}")
    return r.json()["entries"]


def grant(*, tenant: str, user_id: str, path: str,
          grantee_user_id: str, mode: str, expires_in: Optional[int]) -> dict:
    tok = _scoped_agent_token(tenant=tenant, user_id=user_id,
                              path=path, need_write=True)
    try:
        with _client() as c:
            r = c.post("/grant", headers=_headers(tenant, token=tok),
                       json={"path": path, "grantee_user_id": grantee_user_id,
                             "mode": mode, "expires_in": expires_in})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 403:
        raise AgentFSForbiddenError(r.json().get("error", ""))
    if r.status_code == 404:
        raise FileNotFoundError(path)
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/grant {r.status_code}")
    return r.json()


def revoke(*, tenant: str, user_id: str, path: str,
           grantee_user_id: str) -> None:
    tok = _scoped_agent_token(tenant=tenant, user_id=user_id,
                              path=path, need_write=True)
    try:
        with _client() as c:
            r = c.post("/revoke", headers=_headers(tenant, token=tok),
                       json={"path": path, "grantee_user_id": grantee_user_id})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 403:
        raise AgentFSForbiddenError("not owner")
    if r.status_code == 404:
        raise FileNotFoundError(path)
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/revoke {r.status_code}")


def share_ls(*, tenant: str, user_id: str, path: str) -> list[dict]:
    tok = _scoped_agent_token(tenant=tenant, user_id=user_id,
                              path=path, need_write=False)
    try:
        with _client() as c:
            r = c.get("/share_ls", params={"path": path},
                      headers=_headers(tenant, token=tok))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 403:
        raise AgentFSForbiddenError("not owner")
    if r.status_code == 404:
        raise FileNotFoundError(path)
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/share_ls {r.status_code}")
    return r.json()["grants"]


def share_in(*, tenant: str, user_id: str) -> list[dict]:
    """Return the list of grants where user_id is the grantee. Used by
    _build_agent_env to expand grants into the agent_token whitelist."""
    ut = _user_token(tenant, user_id)
    try:
        with _client() as c:
            r = c.get("/share_in", headers=_headers(tenant, token=ut + ":"))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/share_in {r.status_code}")
    return r.json().get("shared", [])


def kb_search(*, tenant: str, user_token: str, kb_names: list[str],
              query: str, top_k: int = 5) -> dict:
    try:
        with _client() as c:
            r = c.post("/kb/search",
                       headers=_headers(tenant, token=user_token),
                       json={"kb_names": kb_names, "query": query, "top_k": top_k})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/kb/search {r.status_code}: {r.text}")
    return r.json()


def kb_search_as_user(*, tenant: str, user_id: str, kb_names: list[str],
                      query: str, top_k: int = 5) -> dict:
    """Higher-level wrapper: acquire/cache user_token for (tenant, user_id)
    and delegate to kb_search.

    Dispatchers that only know (tenant, user_id) should use this instead of
    calling _user_token directly.
    """
    ut = _user_token(tenant, user_id)
    return kb_search(tenant=tenant, user_token=ut, kb_names=kb_names,
                     query=query, top_k=top_k)


def list_kbs(*, tenant: str, user_token: str) -> list[dict]:
    try:
        with _client() as c:
            r = c.get("/kb", headers=_headers(tenant, token=user_token))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/kb {r.status_code}")
    return r.json()["kbs"]


def get_file_meta(*, tenant: str, user_token: str, paths: list[str]) -> list[dict]:
    """Fetch meta for the given paths. Returns a list of dicts; entries
    without meta in the registry come back with only `path` set."""
    if not paths:
        return []
    try:
        with _client() as c:
            params = [("path", p) for p in paths]
            r = c.get("/files/meta", params=params,
                      headers=_headers(tenant, token=user_token))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/files/meta {r.status_code}")
    return r.json()["meta"]
