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


def get_kb_metadata(kb_name: str):
    """Resolve KB metadata by name. Placeholder indirection so tests can mock.

    In real usage, reads from database.knowledge_db. Tests mock this function
    directly. The concrete database record is returned as a dict-like object;
    the dispatcher accesses .backend_type via getattr with a default.
    """
    from database.knowledge_db import get_knowledge_record
    rec = get_knowledge_record({"knowledge_name": kb_name})
    if not rec:
        raise FileNotFoundError(kb_name)
    return rec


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
    kb = get_kb_metadata(kb_name)
    # KB metadata may be a dict (from database) or a mock object (in tests)
    if isinstance(kb, dict):
        backend = kb.get("backend_type", "elasticsearch")
    else:
        backend = getattr(kb, "backend_type", "elasticsearch")

    if backend == "agentfs-fs":
        ut = agentfs_service._user_token(tenant, user_id)
        return agentfs_service.kb_search(
            tenant=tenant,
            user_token=ut,
            kb_names=[kb_name],
            query=query,
            top_k=top_k,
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
