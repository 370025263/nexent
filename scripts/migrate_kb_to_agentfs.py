#!/usr/bin/env python3
"""One-shot migration: knowledge_record_t → AgentFS KB dirs.

Run once before deploying the new AgentFS+Nexent stack. Idempotent:
re-running skips KBs that already exist on AgentFS.

Usage:
    AGENTFS_URL=http://nexent-agentfs:8080 \\
    AGENTFS_DEFAULT_TENANT=default \\
    python scripts/migrate_kb_to_agentfs.py [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from typing import Any, Dict, List

import httpx

# We must import the soon-to-be-deprecated knowledge_db only inside a try
# because N2.5 already rewrites it to raise ImportError. That shim fires
# when used in production; the migration runs BEFORE the shim lands, from
# a checkout that still has the real DB module. Operators must run migration
# on the pre-switchover branch tag.
#
# NOTE: knowledge_db.py does NOT export get_all_knowledge_records; we provide
# a minimal inline fallback using the same SQLAlchemy session infrastructure.
#
# We never raise SystemExit at module import time so that tests can import
# this module and mock get_all_knowledge_records before calling main().
# The import error is deferred to main() if the DB stack is truly absent.

_IMPORT_ERROR: Exception | None = None

try:
    from backend.database.knowledge_db import get_all_knowledge_records  # type: ignore[attr-defined]
    _IMPORT_ERROR = None
except (ImportError, AttributeError):
    # Fallback: knowledge_db is present but does not export the function yet.
    # We define it inline here using the same DB session and model.
    try:
        from backend.database.client import as_dict, get_db_session
        from backend.database.db_models import KnowledgeRecord

        def get_all_knowledge_records() -> List[Dict[str, Any]]:
            """Return every non-deleted row from knowledge_record_t."""
            with get_db_session() as session:
                rows = session.query(KnowledgeRecord).filter(
                    KnowledgeRecord.delete_flag != "Y"
                ).all()
                return [as_dict(row) for row in rows]

    except ImportError as e:
        # Store the error for diagnostic purposes.
        _IMPORT_ERROR = e

        def get_all_knowledge_records() -> List[Dict[str, Any]]:  # type: ignore[misc]
            """Placeholder that raises at call time with a clear diagnostic.

            In tests this function is replaced by a mock before being called.
            In production (without the mock) it raises SystemExit so the
            operator sees a human-readable error rather than a raw ImportError.
            """
            print(
                "ERROR: knowledge_db DB infrastructure is unavailable. "
                "Ensure psycopg2 and all backend dependencies are installed, "
                "or re-run the migration from the pre-switchover checkout.",
                file=sys.stderr,
            )
            raise SystemExit(2) from _IMPORT_ERROR


logger = logging.getLogger("migrate_kb")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")


AGENTFS_URL = os.environ.get("AGENTFS_URL", "http://nexent-agentfs:8080").rstrip("/")
DEFAULT_TENANT = os.environ.get("AGENTFS_DEFAULT_TENANT", "default")

# Map knowledge_sources values → AgentFS backend ids.
_BACKEND_MAP: dict[str | None, str] = {
    "datamate": "datamate-prod",
    "elasticsearch": "es-prod",
    None: "local",
}

_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _sanitize(name: str) -> str:
    """Convert an arbitrary KB name into a safe AgentFS KB slug."""
    cleaned = _SANITIZE_RE.sub("-", name).strip("-")
    return cleaned[:64]


def _user_token(tenant: str, user_id: str) -> str:
    """Bootstrap a user_token via AgentFS for the given (tenant, user_id) pair."""
    r = httpx.post(
        f"{AGENTFS_URL}/token/new",
        headers={"X-Tenant": tenant, "X-User-Id": user_id},
        timeout=10.0,
    )
    r.raise_for_status()
    return r.json()["user_token"]


def _patch_dir_yml(*, tenant: str, name: str, extra: dict, user_token: str) -> None:
    """Write a sentinel file under the KB with extra metadata.

    AgentFS does not (yet) expose a PATCH /kb/{n}. As a pragmatic workaround
    during migration, we write a sentinel YAML file that the first ES/DataMate
    call can read. This keeps the migration self-contained without widening
    the HTTP API.
    """
    sentinel_path = f"/knowledge/{name}/.agent_file_meta/_migration.yml"
    body = "\n".join(f"{k}: {v}" for k, v in extra.items()) + "\n"
    r = httpx.post(
        f"{AGENTFS_URL}/write",
        headers={
            "X-Tenant": tenant,
            "X-Token": user_token,
            "Content-Type": "application/json",
        },
        json={"path": sentinel_path, "content": body},
        timeout=10.0,
    )
    if r.status_code >= 400:
        logger.warning(
            "failed to write migration sentinel for %s: %s", name, r.text
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Migrate knowledge_record_t rows to AgentFS KB dirs.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions without hitting AgentFS.",
    )
    args = parser.parse_args(argv)
    dry = args.dry_run

    if dry:
        logger.info("[dry-run] mode enabled — no changes will be made to AgentFS")

    records = get_all_knowledge_records()
    if not records:
        logger.info("no records to migrate")
        return

    logger.info("found %d records to migrate", len(records))

    token_cache: dict[tuple[str, str], str] = {}

    for rec in records:
        tenant = rec.get("tenant_id") or DEFAULT_TENANT
        raw_name = rec.get("knowledge_name") or ""
        name = _sanitize(raw_name)
        if not name:
            logger.warning("skip record with unsafe name: %r", raw_name)
            continue

        source_type = rec.get("knowledge_sources")
        backend_id = _BACKEND_MAP.get(source_type, "local")
        description = rec.get("knowledge_describe") or ""
        created_by = rec.get("user_id") or "migrated"

        if dry:
            logger.info(
                "[dry-run] would create kb %s → %s backend (tenant=%s, owner=%s)",
                name,
                backend_id,
                tenant,
                created_by,
            )
            continue

        # Resolve or cache user_token for this (tenant, user_id) tuple.
        key = (tenant, created_by)
        ut = token_cache.get(key)
        if ut is None:
            ut = _user_token(tenant, created_by)
            token_cache[key] = ut

        body = {
            "name": name,
            "description": description,
            "backend": backend_id,
            "tags": ["migrated"],
        }
        r = httpx.post(
            f"{AGENTFS_URL}/kb",
            headers={
                "X-Tenant": tenant,
                "X-Token": ut,
                "Content-Type": "application/json",
            },
            json=body,
            timeout=15.0,
        )
        if r.status_code == 409:
            logger.info("kb %s already exists in AgentFS, skip", name)
            continue
        if r.status_code != 201:
            logger.error("failed to create kb %s: %s", name, r.text)
            continue

        if backend_id == "es-prod":
            _patch_dir_yml(
                tenant=tenant,
                name=name,
                user_token=ut,
                extra={
                    "es_index": rec.get("index_name") or "",
                    "embedding_model_name": rec.get("embedding_model_name") or "",
                },
            )
        elif backend_id == "datamate-prod":
            _patch_dir_yml(
                tenant=tenant,
                name=name,
                user_token=ut,
                extra={
                    "datamate_kb_id": rec.get("index_name") or "",
                },
            )

        logger.info(
            "migrated kb %s → backend=%s (tenant=%s, owner=%s)",
            name,
            backend_id,
            tenant,
            created_by,
        )


if __name__ == "__main__":
    main()
