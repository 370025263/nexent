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
    AgentFSUnavailableError, AgentFSForbiddenError, KbExistsError,
)


logger = logging.getLogger(__name__)


# Short-term user_token cache: (tenant, user) -> (token, expires_at)
_USER_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_USER_TOKEN_TTL = 300  # 5 minutes


def _client():
    return httpx.Client(base_url=AGENTFS_URL, timeout=AGENTFS_REQUEST_TIMEOUT)


def _headers(tenant: str, user_id: Optional[str] = None,
             user_token: Optional[str] = None,
             agent_token: Optional[str] = None,
             token: Optional[str] = None) -> dict:
    """Build AgentFS authorization headers.

    Back-compat: ``token=`` is a legacy alias for ``user_token=`` used by
    existing call sites. New code should pass ``user_token=`` and (optionally)
    ``agent_token=`` explicitly.
    """
    h = {"X-Tenant": tenant}
    if token is not None and user_token is None:
        user_token = token
    header_tok: Optional[str] = None
    if user_token and agent_token:
        header_tok = f"{user_token}:{agent_token}"
    elif user_token:
        header_tok = user_token
    if header_tok:
        h["X-Token"] = header_tok
    if user_id:
        h["X-User-Id"] = user_id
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


def get_user_token(tenant: str, user_id: str) -> str:
    """Public service-boundary alias for _user_token.

    App-layer code should call this — not the underscore-prefixed
    private helper — to keep the service API stable.
    """
    return _user_token(tenant, user_id)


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


def list_workspaces_for_user(*, tenant: str, user_id: str) -> list[dict]:
    """List all workspaces owned by user_id. Returns the same dicts as
    list_workspaces. Raises AgentFSUnavailableError on sidecar down."""
    ut = _user_token(tenant, user_id)
    return list_workspaces(tenant=tenant, user_token=ut)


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


# ---------------------------------------------------------------------------
# Internal helpers for the FUSE-redesign Phase 3 migration: each /kb/* helper
# now composes one or more /fs/* POSIX-shape calls instead of hitting the
# deleted RPC handler.  External signatures and return shapes preserved.
# ---------------------------------------------------------------------------


def _spawn_agent_with_user_token(tenant: str, user_token: str,
                                  paths: list[dict],
                                  expires_in: Optional[int] = 60) -> str:
    """Spawn an agent_token directly from a user_token (no user_id required).
    Used by helpers that already have a user_token cached and just need a
    scoped agent_token for a /fs/write or /fs/delete call.
    """
    try:
        with _client() as c:
            r = c.post("/token/spawn", headers=_headers(tenant, token=user_token),
                       json={"paths": paths, "expires_in": expires_in})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 403:
        raise AgentFSForbiddenError(_err_message(r))
    if r.status_code != 200:
        raise AgentFSUnavailableError(f"/token/spawn {r.status_code}: {_err_message(r)}")
    return r.json()["agent_token"]


def _kb_agent_headers(tenant: str, user_token: str, kb_name: str,
                      mode: str = "write") -> dict:
    """Build {X-Tenant, X-Token: <user>:<agent>} for a /fs/* call that needs
    write scope on /knowledge/<kb_name>.
    """
    agent = _spawn_agent_with_user_token(
        tenant, user_token,
        [{"path": f"/knowledge/{kb_name}", "mode": mode}],
    )
    return _headers(tenant, user_token=user_token, agent_token=agent)


# Cache (tenant, user_token) -> (agent_token, expires_at) so we don't spawn
# a fresh agent_token for every read.
_KB_READ_AGENT_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_KB_READ_AGENT_TTL = 30  # short — agentfs default agent_token_ttl is 3600


def _kb_read_headers(tenant: str, user_token: str) -> dict:
    """Build read-scoped /knowledge headers from a bare user_token.

    The /fs/* generic endpoints check ``claims.paths`` against the requested
    vpath; a bare user_token has an empty whitelist, which would surface as
    ENOENT (404) for any /knowledge read.  This helper transparently spawns
    a /knowledge-read agent_token (with a short cache) so legacy /kb/* read
    helpers — which only have a user_token — keep working unchanged.
    """
    now = time.time()
    cached = _KB_READ_AGENT_CACHE.get((tenant, user_token))
    if cached and cached[1] > now:
        return _headers(tenant, user_token=user_token, agent_token=cached[0])
    agent = _spawn_agent_with_user_token(
        tenant, user_token,
        [{"path": "/knowledge", "mode": "read"}],
    )
    _KB_READ_AGENT_CACHE[(tenant, user_token)] = (agent, now + _KB_READ_AGENT_TTL)
    return _headers(tenant, user_token=user_token, agent_token=agent)


def _fs_search_dotsearch(tenant: str, user_token: str,
                         kb_names: list[str], query: str,
                         *, timeout: float = 10.0) -> dict:
    """4-step .search/<sid> POSIX flow that replaces the deleted /kb/search
    RPC.  Returns the legacy {"query","total","hits"} shape.
    """
    import json as _json
    import time as _time
    # Need an agent_token scoped to /knowledge so KnowledgeRouter._compute_allow
    # populates a non-empty whitelist; otherwise search returns 0 hits even
    # when the user owns the KB.
    agent = _spawn_agent_with_user_token(
        tenant, user_token,
        [{"path": "/knowledge", "mode": "read"}],
    )
    h = _headers(tenant, user_token=user_token, agent_token=agent)
    try:
        with _client() as c:
            # 1. mint a session id
            r = c.get("/fs/read", params={"path": "/.search/control"}, headers=h)
            if r.status_code != 200:
                raise AgentFSUnavailableError(
                    f"/.search/control {r.status_code}: {_err_message(r)}")
            sid = (r.json().get("content") or "").strip()
            if not sid:
                raise AgentFSUnavailableError(".search/control returned empty sid")
            # 2. write .kb_names so KnowledgeRouter knows the scope
            r = c.post("/fs/write", headers=h, json={
                "path": f"/.search/{sid}/.kb_names",
                "content": _json.dumps(list(kb_names)),
            })
            if r.status_code != 200:
                raise AgentFSUnavailableError(
                    f"/.search write kb_names {r.status_code}: {_err_message(r)}")
            # 3. write the query — triggers async search
            r = c.post("/fs/write", headers=h, json={
                "path": f"/.search/{sid}/query",
                "content": query,
            })
            if r.status_code != 200:
                raise AgentFSUnavailableError(
                    f"/.search write query {r.status_code}: {_err_message(r)}")
            # 4. poll .status
            deadline = _time.time() + timeout
            status = "running"
            while _time.time() < deadline:
                r = c.get("/fs/read",
                          params={"path": f"/.search/{sid}/.status"},
                          headers=h)
                if r.status_code != 200:
                    break
                status = (r.json().get("content") or "").strip()
                if status in ("done", "error"):
                    break
                _time.sleep(0.05)
            # 5. read result TSV and parse hits
            r = c.get("/fs/read",
                      params={"path": f"/.search/{sid}/result"},
                      headers=h)
            raw = (r.json().get("content") or "") if r.status_code == 200 else ""
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    hits = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        kb_path = parts[0] if parts else ""
        score = float(parts[1]) if len(parts) >= 2 and parts[1] else 0.0
        snippet = parts[2] if len(parts) >= 3 else ""
        kb_name, _, rel = kb_path.partition("/")
        hits.append({
            "kb_name": kb_name, "path": rel,
            "snippet": snippet, "score": score,
            "char_start": 0, "char_end": 0,
        })
    return {"query": query, "total": len(hits), "hits": hits}


def kb_search(*, tenant: str, user_token: str, kb_names: list[str],
              query: str, top_k: int = 5) -> dict:
    """Phase 3: composes the .search POSIX flow over /fs/* instead of
    calling the deleted /kb/search RPC.  ``top_k`` is no longer honoured
    server-side (the underlying KnowledgeRouter caps at top_k=5); callers
    typically pass 5 anyway.  External shape preserved.
    """
    return _fs_search_dotsearch(tenant, user_token, kb_names, query)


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
    """Phase 3: GET /fs/list /knowledge then GET /fs/read each <kb>/dir.yml.
    Old shape preserved: list of {name, backend, description, file_count}.
    """
    import yaml as _yaml
    headers = _kb_read_headers(tenant, user_token)
    try:
        with _client() as c:
            r = c.get("/fs/list", params={"path": "/knowledge"},
                      headers=headers)
            if r.status_code == 404:
                return []
            if r.status_code != 200:
                raise AgentFSUnavailableError(
                    f"/fs/list /knowledge {r.status_code}: {_err_message(r)}")
            entries = r.json().get("entries") or []
            kbs: list[dict] = []
            for e in entries:
                name = e.get("name") or ""
                if not e.get("is_dir") or not name or name.startswith("."):
                    continue
                # read dir.yml; skip dirs without one (not a KB)
                rr = c.get("/fs/read",
                           params={"path": f"/knowledge/{name}/dir.yml"},
                           headers=headers)
                if rr.status_code != 200:
                    continue
                try:
                    parsed = _yaml.safe_load(rr.json().get("content", "")) or {}
                except Exception:
                    continue
                if not isinstance(parsed, dict):
                    continue
                kbs.append({
                    "name": parsed.get("name") or name,
                    "backend": parsed.get("backend", ""),
                    "description": parsed.get("description", ""),
                    "file_count": int(parsed.get("file_count") or 0),
                })
            return kbs
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e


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


# ---------------------------------------------------------------------------
# KB management methods (N1)
# ---------------------------------------------------------------------------

def _err_message(r) -> str:
    """Extract a human-readable error string from an httpx response."""
    try:
        return r.json().get("error") or r.text
    except Exception:
        return r.text


def create_kb(*, tenant: str, user_token: str, name: str,
              description: Optional[str] = None,
              backend: Optional[str] = None,
              processing: Optional[dict] = None,
              tags: Optional[list] = None) -> dict:
    """Phase 3: POST /fs/write /knowledge/<name>/dir.yml.
    The agentfs server intercepts dir.yml writes and triggers
    KnowledgeRouter.create_kb() server-side.
    """
    import yaml as _yaml
    import time as _time
    if not name:
        raise ValueError("name is required")
    # The agentfs server's KB-create hook calls router.create_kb() which
    # writes a canonical dir.yml — but then falls through to overwrite it
    # with our payload.  So we have to send a *complete* dir.yml or the
    # KnowledgeRouter will later fail to parse it (DirYml requires
    # created_at, created_by, updated_at, file_count, total_size_bytes,
    # backend).  Fill in safe defaults for fields the caller didn't pass.
    now = int(_time.time())
    dir_yml: dict = {
        "schema_version": 1,
        "name": name,
        "description": description if description is not None else "",
        "created_at": now,
        "created_by": "",  # server overrides with claims.user_id in router.create_kb
        "updated_at": now,
        "file_count": 0,
        "total_size_bytes": 0,
        "backend": backend or "local",
        "source_type": "agentfs",
        "processing": processing,
        "tags": list(tags or []),
    }
    content = _yaml.safe_dump(dir_yml, allow_unicode=True)
    headers = _kb_agent_headers(tenant, user_token, name, mode="write")
    try:
        with _client() as c:
            r = c.post("/fs/write", headers=headers, json={
                "path": f"/knowledge/{name}/dir.yml", "content": content,
            })
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code in (200, 201):
        # Synthesise the legacy 201 response shape for callers.
        import time as _time
        return {
            "name": name,
            "backend": backend or "local",
            "path": f"/knowledge/{name}",
            "created_at": int(_time.time()),
            "created_by": "",  # server fills from claims; client doesn't see it
            "file_count": 0,
        }
    if r.status_code == 409:
        raise KbExistsError("kb exists")
    if r.status_code == 400:
        raise ValueError(_err_message(r))
    raise AgentFSUnavailableError(
        f"POST /fs/write dir.yml {r.status_code}: {_err_message(r)}")


def get_kb_info(*, tenant: str, user_token: str, name: str) -> dict:
    """Phase 3: GET /fs/read /knowledge/<n>/dir.yml + optional _status.yml.
    Raises FileNotFoundError on 404.  Server-side merge of global processing
    defaults is gone — callers fall back to the dir.yml-stored ``processing``
    or empty dict.
    """
    import yaml as _yaml
    headers = _kb_read_headers(tenant, user_token)
    try:
        with _client() as c:
            r = c.get("/fs/read",
                      params={"path": f"/knowledge/{name}/dir.yml"},
                      headers=headers)
            if r.status_code == 404:
                raise FileNotFoundError(name)
            if r.status_code != 200:
                raise AgentFSUnavailableError(
                    f"GET /fs/read dir.yml {r.status_code}: {_err_message(r)}")
            try:
                d = _yaml.safe_load(r.json().get("content", "")) or {}
            except Exception as exc:
                raise AgentFSUnavailableError(f"invalid dir.yml: {exc}") from exc
            if not isinstance(d, dict):
                raise AgentFSUnavailableError("dir.yml is not a mapping")
            # Optional _status.yml
            status = None
            try:
                rs = c.get("/fs/read", params={
                    "path": f"/knowledge/{name}/.agent_file_meta/_status.yml",
                }, headers=headers)
                if rs.status_code == 200:
                    sy = _yaml.safe_load(rs.json().get("content", "")) or {}
                    if isinstance(sy, dict):
                        status = {
                            "status": sy.get("status"),
                            "progress": sy.get("progress"),
                            "files_total": sy.get("files_total"),
                            "files_done": sy.get("files_done"),
                            "chunks_total": sy.get("chunks_total"),
                            "chunks_embedded": sy.get("chunks_embedded"),
                            "last_updated": sy.get("last_updated"),
                            "error": sy.get("error"),
                        }
            except httpx.HTTPError:
                pass
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    proc = d.get("processing") or {}
    return {
        "name": d.get("name") or name,
        "description": d.get("description", ""),
        "backend": d.get("backend", ""),
        "created_at": d.get("created_at"),
        "created_by": d.get("created_by", ""),
        "updated_at": d.get("updated_at"),
        "file_count": int(d.get("file_count") or 0),
        "total_size_bytes": int(d.get("total_size_bytes") or 0),
        "tags": d.get("tags") or [],
        "processing": {
            "chunk_size": proc.get("chunk_size", 512),
            "chunk_overlap": proc.get("chunk_overlap", 50),
            "enable_summary": proc.get("enable_summary", True),
            "enable_outline": proc.get("enable_outline", True),
        },
        "status": status,
    }


def delete_kb(*, tenant: str, user_token: str, name: str,
              force: bool = True) -> None:
    """Phase 3: DELETE /fs/delete /knowledge/<n>.  ``force`` is no longer
    a wire parameter — the agentfs server's KB delete hook always cascades
    via KnowledgeRouter.delete_kb().
    """
    headers = _kb_agent_headers(tenant, user_token, name, mode="write")
    try:
        with _client() as c:
            r = c.delete("/fs/delete",
                         params={"path": f"/knowledge/{name}"},
                         headers=headers)
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200 or r.status_code == 204:
        return
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code == 403:
        raise AgentFSForbiddenError("not owner")
    raise AgentFSUnavailableError(
        f"DELETE /fs/delete /knowledge/{name} {r.status_code}: {_err_message(r)}")


def sync_kb(*, tenant: str, user_token: str, name: str,
            force: bool = False) -> dict:
    """Trigger a sync of a KB directory. Returns the enqueue response."""
    try:
        with _client() as c:
            r = c.post("/kb/sync",
                       headers=_headers(tenant, user_token=user_token),
                       json={"name": name, "force": force})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 202:
        return r.json()
    if r.status_code == 404:
        raise FileNotFoundError(name)
    raise AgentFSUnavailableError(f"POST /kb/sync {r.status_code}: {_err_message(r)}")


def get_kb_status(*, tenant: str, user_token: str, name: str) -> dict:
    """Phase 3: GET /fs/read /knowledge/<n>/.agent_file_meta/_status.yml."""
    import yaml as _yaml
    headers = _kb_read_headers(tenant, user_token)
    try:
        with _client() as c:
            r = c.get("/fs/read", params={
                "path": f"/knowledge/{name}/.agent_file_meta/_status.yml",
            }, headers=headers)
            if r.status_code == 404:
                # Fresh KB with no processing yet — return a sane default.
                # Verify the KB itself exists; if not, raise FileNotFoundError.
                rk = c.get("/fs/read",
                           params={"path": f"/knowledge/{name}/dir.yml"},
                           headers=headers)
                if rk.status_code == 404:
                    raise FileNotFoundError(name)
                return {
                    "status": "pending", "progress": 0.0,
                    "files_total": 0, "files_done": 0,
                    "chunks_total": 0, "chunks_embedded": 0,
                    "last_updated": 0, "error": None,
                }
            if r.status_code != 200:
                raise AgentFSUnavailableError(
                    f"GET /fs/read _status.yml {r.status_code}: {_err_message(r)}")
            try:
                sy = _yaml.safe_load(r.json().get("content", "")) or {}
            except Exception as exc:
                raise AgentFSUnavailableError(f"invalid _status.yml: {exc}") from exc
            if not isinstance(sy, dict):
                raise AgentFSUnavailableError("_status.yml is not a mapping")
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    return {
        "status": sy.get("status", "pending"),
        "progress": sy.get("progress", 0.0),
        "files_total": sy.get("files_total", 0),
        "files_done": sy.get("files_done", 0),
        "chunks_total": sy.get("chunks_total", 0),
        "chunks_embedded": sy.get("chunks_embedded", 0),
        "last_updated": sy.get("last_updated", 0),
        "error": sy.get("error"),
    }


def reprocess_kb_file(*, tenant: str, user_id: str, name: str,
                      path: Optional[str] = None,
                      recursive: bool = False) -> dict:
    """Re-trigger processing for a file (or all files) in a KB.

    Requires a scoped agent_token for the ``/knowledge/<name>`` directory.
    """
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    body: dict = {}
    if path is not None:
        body["path"] = path
    if recursive:
        body["recursive"] = True
    try:
        with _client() as c:
            r = c.post(f"/kb/{name}/reprocess",
                       headers=_headers(tenant, user_token=ut, agent_token=agent),
                       json=body)
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 202:
        return r.json()
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(f"POST /kb/{name}/reprocess {r.status_code}: {_err_message(r)}")


def upload_kb_file(*, tenant: str, user_id: str, name: str,
                   filename: str, content: bytes,
                   content_type: str = "application/octet-stream") -> dict:
    """Upload a file into ``/knowledge/<name>/`` via the AgentFS /upload endpoint."""
    from urllib.parse import quote
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    target = f"/knowledge/{name}/{filename.lstrip('/')}"
    qs = quote(target, safe="")
    headers = _headers(tenant, user_token=ut, agent_token=agent)
    headers["Content-Type"] = content_type
    try:
        with _client() as c:
            r = c.post(f"/upload?path={qs}", headers=headers, content=content)
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200:
        return r.json() if r.text else {"uploaded": [{"path": target,
                                                      "size": len(content)}]}
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(f"POST /upload {r.status_code}: {_err_message(r)}")


def list_kb_files(*, tenant: str, user_token: str, name: str,
                  path: str = "/") -> list[dict]:
    """Phase 3: GET /fs/list /knowledge/<n>/<path>.  Filters out the
    KB-internal ``dir.yml`` and ``.agent_file_meta`` like the old endpoint.
    Each entry gets a synthesised ``path`` field (relative to the KB root)
    that some callers expect.
    """
    rel = (path or "/").lstrip("/")
    target = f"/knowledge/{name}" + (f"/{rel}" if rel else "")
    headers = _kb_read_headers(tenant, user_token)
    try:
        with _client() as c:
            r = c.get("/fs/list", params={"path": target},
                      headers=headers)
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code != 200:
        raise AgentFSUnavailableError(
            f"GET /fs/list {target} {r.status_code}: {_err_message(r)}")
    base_rel = rel.rstrip("/")
    out: list[dict] = []
    for e in r.json().get("entries") or []:
        n = e.get("name") or ""
        if not n or n == "dir.yml" or n == ".agent_file_meta":
            continue
        entry_path = f"{base_rel}/{n}" if base_rel else n
        out.append({
            "name": n,
            "path": entry_path,
            "is_dir": bool(e.get("is_dir")),
            "size": int(e.get("size") or 0),
            "mtime": int(e.get("mtime") or 0),
        })
    return out


def list_kb_chunks(*, tenant: str, user_token: str, name: str,
                   path: str) -> list[dict]:
    """List chunks for a single file via AgentFS GET /kb/{n}/chunks."""
    from urllib.parse import quote
    qs = quote(path, safe="")
    try:
        with _client() as c:
            r = c.get(f"/kb/{name}/chunks?path={qs}",
                      headers=_headers(tenant, user_token=user_token))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200:
        body = r.json()
        return body.get("chunks") or []
    if r.status_code == 404:
        raise FileNotFoundError(name)
    raise AgentFSUnavailableError(
        f"GET /kb/{name}/chunks {r.status_code}: {_err_message(r)}")


def create_kb_chunk(*, tenant: str, user_id: str, name: str,
                    path: str, text: str) -> dict:
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    try:
        with _client() as c:
            r = c.post(f"/kb/{name}/chunks",
                       headers=_headers(tenant, user_token=ut, agent_token=agent),
                       json={"path": path, "text": text})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code in (200, 201):
        return r.json() if r.text else {"created": True}
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(
        f"POST /kb/{name}/chunks {r.status_code}: {_err_message(r)}")


def update_kb_chunk(*, tenant: str, user_id: str, name: str,
                    path: str, chunk_id: str, text: str) -> dict:
    from urllib.parse import quote
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    qs = quote(path, safe="")
    try:
        with _client() as c:
            r = c.put(f"/kb/{name}/chunks/{chunk_id}?path={qs}",
                      headers=_headers(tenant, user_token=ut, agent_token=agent),
                      json={"text": text})
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200:
        return r.json() if r.text else {"updated": chunk_id}
    if r.status_code == 404:
        raise FileNotFoundError(chunk_id)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(
        f"PUT /kb/{name}/chunks/{chunk_id} {r.status_code}: {_err_message(r)}")


def delete_kb_chunk(*, tenant: str, user_id: str, name: str,
                    path: str, chunk_id: str) -> dict:
    from urllib.parse import quote
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    qs = quote(path, safe="")
    try:
        with _client() as c:
            r = c.delete(f"/kb/{name}/chunks/{chunk_id}?path={qs}",
                         headers=_headers(tenant, user_token=ut, agent_token=agent))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200:
        return r.json() if r.text else {"deleted": chunk_id}
    if r.status_code == 404:
        raise FileNotFoundError(chunk_id)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(
        f"DELETE /kb/{name}/chunks/{chunk_id} {r.status_code}: {_err_message(r)}")


def update_kb_description(*, tenant: str, user_id: str, name: str,
                          description: str) -> dict:
    """Phase 3: POST /fs/write /knowledge/<n>/dir.yml.description (the
    AfsFuse partial-write virtual path persists just that one field)."""
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    try:
        with _client() as c:
            r = c.post("/fs/write",
                       headers=_headers(tenant, user_token=ut, agent_token=agent),
                       json={
                           "path": f"/knowledge/{name}/dir.yml.description",
                           "content": description,
                       })
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200:
        return {"updated": True, "description": description}
    if r.status_code == 404:
        raise FileNotFoundError(name)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(
        f"POST /fs/write dir.yml.description {r.status_code}: {_err_message(r)}")


def delete_kb_file(*, tenant: str, user_id: str, name: str,
                   path: str) -> dict:
    """Phase 3: DELETE /fs/delete /knowledge/<n>/<path>."""
    ut, agent = derive_tokens(
        tenant=tenant, user_id=user_id,
        paths=[{"path": f"/knowledge/{name}", "mode": "write"}],
        expires_in=60,
    )
    target = f"/knowledge/{name}/{path.lstrip('/')}"
    try:
        with _client() as c:
            r = c.delete("/fs/delete", params={"path": target},
                         headers=_headers(tenant, user_token=ut, agent_token=agent))
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code in (200, 204):
        return {"deleted": path}
    if r.status_code == 404:
        raise FileNotFoundError(path)
    if r.status_code == 403:
        raise AgentFSForbiddenError("denied")
    raise AgentFSUnavailableError(
        f"DELETE /fs/delete {target} {r.status_code}: {_err_message(r)}")


def read_kb_file(*, tenant: str, user_token: str, name: str,
                 path: str) -> bytes:
    """Phase 3: GET /fs/read /knowledge/<n>/<path>.

    The new endpoint always returns ``{content: <utf-8-string>}`` because
    /fs/read JSON-encodes the body.  For text files this matches the old
    raw-bytes API after .encode().  For binary files (PDF, images) the
    content goes through utf-8 decode-with-replacement, so binary fidelity
    is lost — callers that previewed binaries via /kb/<n>/file should
    fetch via /upload-side endpoints instead.
    """
    target = f"/knowledge/{name}/{path.lstrip('/')}"
    headers = _kb_read_headers(tenant, user_token)
    try:
        with _client() as c:
            r = c.get("/fs/read", params={"path": target},
                      headers=headers)
    except httpx.HTTPError as e:
        raise AgentFSUnavailableError(str(e)) from e
    if r.status_code == 200:
        try:
            return (r.json().get("content") or "").encode("utf-8")
        except Exception:
            return r.content
    if r.status_code == 404:
        raise FileNotFoundError(path)
    raise AgentFSUnavailableError(
        f"GET /fs/read {target} {r.status_code}: {_err_message(r)}")
