"""Route knowledge-base search requests to the correct backend.

Spec §4.5: `backend_type` column on KB metadata drives routing:
- "agentfs-fs" -> AgentFS sidecar
- "elasticsearch" / "datamate" -> existing vectordatabase_service (legacy path)
"""
from __future__ import annotations

import logging

from services import agentfs_service
from consts.exceptions import UnsupportedBackendError


logger = logging.getLogger(__name__)


def get_kb_metadata(kb_name: str, tenant: str = "", user_token: str = ""):
    """Resolve KB metadata by name via AgentFS.

    Falls back gracefully when called without tenant/user_token (e.g. from
    tests that mock this function directly). Tests should patch this function
    directly rather than the underlying agentfs_service call.

    Returns a dict with at least a ``backend_type`` key derived from the
    AgentFS ``backend`` field. Raises FileNotFoundError when not found.
    """
    try:
        info = agentfs_service.get_kb_info(
            tenant=tenant, user_token=user_token, name=kb_name)
        # Normalise: AgentFS uses "backend"; dispatcher logic reads "backend_type"
        if "backend_type" not in info:
            info = dict(info)
            info["backend_type"] = info.get("backend", "agentfs-fs")
        return info
    except FileNotFoundError:
        raise


def search_knowledge(*, tenant: str, user_id: str, kb_name: str,
                     query: str, top_k: int = 5) -> dict:
    """Route knowledge search to the correct backend by kb.backend_type.

    Args:
        tenant: Tenant identifier.
        user_id: User identifier.
        kb_name: Knowledge base name to search.
        query: Search query string.
        top_k: Maximum number of results to return.

    Returns:
        Dict with at least "total", "hits", "query" keys.

    Raises:
        FileNotFoundError: If the KB is not found.
        UnsupportedBackendError: If backend_type is not recognized.
        NotImplementedError: For backends that are wired through the legacy
            call sites and not yet routed via this dispatcher.
    """
    # Derive a user token for the metadata look-up so get_kb_metadata can
    # reach AgentFS without needing the caller to pre-acquire one.
    try:
        user_token = agentfs_service.get_user_token(tenant, user_id)
    except Exception:
        user_token = ""
    kb = get_kb_metadata(kb_name, tenant=tenant, user_token=user_token)
    # KB metadata may be a dict (from AgentFS) or a mock object (in tests)
    if isinstance(kb, dict):
        backend = kb.get("backend_type", "agentfs-fs")
    else:
        backend = getattr(kb, "backend_type", "agentfs-fs")

    if backend == "agentfs-fs":
        return agentfs_service.kb_search_as_user(
            tenant=tenant, user_id=user_id,
            kb_names=[kb_name], query=query, top_k=top_k,
        )
    elif backend == "elasticsearch":
        # Existing Nexent vectordatabase_service path. For this MR, keep as
        # NotImplementedError placeholder — wiring to existing hybrid_search is
        # deferred. Legacy KB queries continue to work through their original
        # non-dispatcher call sites.
        raise NotImplementedError(
            "elasticsearch backend is wired through the legacy path; "
            "dispatcher does not route to it in this MR"
        )
    elif backend == "datamate":
        raise NotImplementedError(
            "datamate backend is wired through the legacy path; "
            "dispatcher does not route to it in this MR"
        )
    else:
        raise UnsupportedBackendError(f"unknown backend_type: {backend}")
