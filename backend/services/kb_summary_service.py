"""KB auto-summary service.

Demo-grade single-shot summarisation:
  1. Pull every file's per-file summary.md from AgentFS (already produced
     during ingest by ProcessingWorker).
  2. If no per-file summaries exist, fall back to the first ~6000 chars of
     each file's chunks.jsonl text.
  3. Concatenate, hard-cap input characters, and ask an OpenAI-compatible
     LLM for a 4-8 bullet KB-level overview.
  4. Persist the result as the KB's description via AgentFS POST
     /kb/{name}/description.

The streaming variant yields raw text tokens for an SSE endpoint.
"""
from __future__ import annotations

import json
import logging
from typing import Iterator

from consts.const import (
    KB_SUMMARY_LLM_API_KEY,
    KB_SUMMARY_LLM_BASE_URL,
    KB_SUMMARY_LLM_MAX_INPUT_CHARS,
    KB_SUMMARY_LLM_MAX_OUTPUT_TOKENS,
    KB_SUMMARY_LLM_MODEL,
    KB_SUMMARY_LLM_TIMEOUT_SECONDS,
)
from consts.exceptions import AgentFSUnavailableError
from services import agentfs_service

logger = logging.getLogger(__name__)


_SUMMARY_PROMPT = (
    "You are a knowledge-base curator. Read the document excerpts below and "
    "produce a concise overview of the entire knowledge base in 4-8 bullet "
    "points. Use the same primary language as the source. Output plain "
    "markdown bullets (no preamble, no closing remark)."
)


class KBSummaryError(Exception):
    """Raised when the KB summary cannot be produced."""


def _gather_corpus(*, tenant: str, user_token: str, name: str,
                   max_chars: int) -> str:
    """Concatenate per-file summary.md files (preferred) or extracted text.

    AgentFS keeps per-file artefacts under
    ``/knowledge/<kb>/.agent_file_meta/<relpath>/summary.md`` etc.
    Direct read via /kb/{name}/file returns the FILE bytes, not metadata,
    so we list files first, then probe the meta dir via /kb/{n}/files at
    the relpath ``.agent_file_meta/<relpath>``.
    """
    pieces: list[str] = []
    used = 0

    try:
        entries = agentfs_service.list_kb_files(
            tenant=tenant, user_token=user_token, name=name, path="/")
    except FileNotFoundError as exc:
        raise KBSummaryError("kb not found") from exc

    real_files = [
        e for e in entries
        if not e.get("is_dir")
        and not e["name"].startswith("dir.yml")
        and not e["name"].startswith(".agent_file_meta")
    ]
    if not real_files:
        raise KBSummaryError("kb has no documents")

    for entry in real_files:
        relpath = entry.get("path") or entry["name"]
        # Try per-file summary first
        try:
            content = agentfs_service.read_kb_file(
                tenant=tenant, user_token=user_token, name=name,
                path=f".agent_file_meta/{relpath}/summary.md",
            )
            text = content.decode("utf-8", errors="replace").strip()
            if text:
                snippet = (
                    f"\n\n# {entry['name']}\n{text}"
                )[: max_chars - used]
                pieces.append(snippet)
                used += len(snippet)
                if used >= max_chars:
                    break
                continue
        except (FileNotFoundError, AgentFSUnavailableError):
            pass

        # Fallback to chunks.jsonl
        try:
            content = agentfs_service.read_kb_file(
                tenant=tenant, user_token=user_token, name=name,
                path=f".agent_file_meta/{relpath}/chunks.jsonl",
            )
            chunk_texts: list[str] = []
            for line in content.decode("utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    chunk_texts.append(json.loads(line).get("text", ""))
                except json.JSONDecodeError:
                    continue
            if chunk_texts:
                joined = "\n".join(chunk_texts)
                snippet = (
                    f"\n\n# {entry['name']}\n{joined}"
                )[: max_chars - used]
                pieces.append(snippet)
                used += len(snippet)
                if used >= max_chars:
                    break
        except (FileNotFoundError, AgentFSUnavailableError):
            continue

    corpus = "".join(pieces).strip()
    if not corpus:
        raise KBSummaryError(
            "no per-file summary or chunks available; reprocess the KB first"
        )
    return corpus[:max_chars]


def _llm_client():
    if not KB_SUMMARY_LLM_API_KEY:
        raise KBSummaryError(
            "KB_SUMMARY_LLM_API_KEY is empty; "
            "set it in the nexent-config environment"
        )
    from openai import OpenAI  # local import to keep optional dep light
    return OpenAI(
        base_url=KB_SUMMARY_LLM_BASE_URL,
        api_key=KB_SUMMARY_LLM_API_KEY,
        timeout=KB_SUMMARY_LLM_TIMEOUT_SECONDS,
    )


def stream_auto_summary(*, tenant: str, user_id: str,
                        name: str) -> Iterator[str]:
    """Yield SSE-encoded chunks while streaming the LLM response, then
    persist the final summary as the KB description."""
    user_token = agentfs_service.get_user_token(tenant, user_id)
    corpus = _gather_corpus(
        tenant=tenant, user_token=user_token, name=name,
        max_chars=KB_SUMMARY_LLM_MAX_INPUT_CHARS,
    )

    client = _llm_client()
    completion = client.chat.completions.create(
        model=KB_SUMMARY_LLM_MODEL,
        messages=[
            {"role": "system", "content": _SUMMARY_PROMPT},
            {"role": "user", "content": corpus},
        ],
        max_tokens=KB_SUMMARY_LLM_MAX_OUTPUT_TOKENS,
        timeout=KB_SUMMARY_LLM_TIMEOUT_SECONDS,
        stream=True,
    )

    # Frontend SSE consumer (knowledgeBaseService.summaryIndex) expects the
    # legacy {status: "success"|"completed"|"error", message: str} shape.
    final_parts: list[str] = []
    for event in completion:
        try:
            delta = event.choices[0].delta.content or ""
        except (AttributeError, IndexError):
            delta = ""
        if not delta:
            continue
        final_parts.append(delta)
        yield "data: " + json.dumps(
            {"status": "success", "message": delta},
            ensure_ascii=False,
        ) + "\n\n"

    summary = "".join(final_parts).strip()
    if summary:
        try:
            agentfs_service.update_kb_description(
                tenant=tenant, user_id=user_id, name=name,
                description=summary,
            )
        except Exception as exc:  # pragma: no cover - best-effort
            logger.warning(
                "auto-summary persisted-write failed for kb=%s: %s",
                name, exc,
            )
    yield "data: " + json.dumps(
        {"status": "completed", "message": ""},
        ensure_ascii=False,
    ) + "\n\n"
