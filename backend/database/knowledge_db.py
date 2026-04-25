"""Deprecated: knowledge_record_t is retired as of 2026-04-24.

KB metadata now lives in AgentFS under
<tenant_root>/<tenant>/knowledge/<kb>/dir.yml.

This module remains as a shim so any un-migrated call site fails loudly
rather than returning stale data. Remove in the next release once all
staging/prod environments have completed the migration (see
scripts/migrate_kb_to_agentfs.py).
"""
raise ImportError(
    "knowledge_db is retired as of 2026-04-24; "
    "use agentfs_service instead. See scripts/migrate_kb_to_agentfs.py."
)
