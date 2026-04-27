import logging
from http import HTTPStatus
from typing import Optional

from fastapi import APIRouter, Body, Header, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from consts.const import AGENTFS_DEFAULT_TENANT
from consts.model import ChangeSummaryRequest
from services import agentfs_service
from services.agentfs_service import AgentFSUnavailableError, AgentFSForbiddenError
from services.kb_summary_service import KBSummaryError, stream_auto_summary
from utils.auth_utils import get_current_user_id, get_current_user_info

router = APIRouter(prefix="/summary")
logger = logging.getLogger("knowledge_summary_app")


def _user_token_for(tenant: str, user_id: str) -> str:
    """Bootstrap a user_token from AgentFS (mirrors agentfs_app helper)."""
    return agentfs_service._user_token(tenant, user_id)


@router.post("/{index_name}/auto_summary")
async def auto_summary(
        http_request: Request,
        index_name: str = Path(...,
                               description="Name of the KB to summarize"),
        batch_size: int = Query(
            1000, description="Legacy parameter, ignored by AgentFS"),
        model_id: Optional[int] = Query(
            None, description="Legacy parameter, ignored by AgentFS"),
        authorization: Optional[str] = Header(None)
):
    """Stream a freshly-generated KB summary back via SSE and persist it.

    The previous behaviour only re-enqueued AgentFS ingestion (which
    rebuilds per-file summaries on disk but never returns text). This
    endpoint now reads the per-file artefacts AgentFS already produces,
    feeds them to the configured LLM, streams the response, and writes
    the final summary back as the KB description.
    """
    user_id, tenant_id, _ = get_current_user_info(
        authorization, http_request)
    tenant_id = tenant_id or AGENTFS_DEFAULT_TENANT

    def _generator():
        import json as _json
        try:
            yield from stream_auto_summary(
                tenant=tenant_id, user_id=user_id, name=index_name,
            )
        except KBSummaryError as exc:
            yield "data: " + _json.dumps(
                {"status": "error", "message": str(exc)},
                ensure_ascii=False,
            ) + "\n\n"
        except (FileNotFoundError, AgentFSUnavailableError,
                AgentFSForbiddenError) as exc:
            yield "data: " + _json.dumps(
                {"status": "error", "message": str(exc)},
                ensure_ascii=False,
            ) + "\n\n"
        except Exception as exc:  # pragma: no cover
            logger.error(
                "Knowledge base summary generation failed: %s",
                exc, exc_info=True,
            )
            yield "data: " + _json.dumps(
                {"status": "error",
                 "message": "Knowledge base summary generation failed."},
                ensure_ascii=False,
            ) + "\n\n"

    return StreamingResponse(_generator(), media_type="text/event-stream")


@router.post("/{index_name}/summary")
def change_summary(
        http_request: Request,
        index_name: str = Path(...,
                               description="Name of the KB to update"),
        change_summary_request: ChangeSummaryRequest = Body(
            None, description="knowledge base summary"),
        authorization: Optional[str] = Header(None)
):
    """Persist a user-curated summary as the KB description."""
    user_id, tenant_id, _ = get_current_user_info(
        authorization, http_request)
    tenant_id = tenant_id or AGENTFS_DEFAULT_TENANT
    summary_result = (change_summary_request.summary_result
                      if change_summary_request else "")
    try:
        agentfs_service.update_kb_description(
            tenant=tenant_id, user_id=user_id, name=index_name,
            description=summary_result,
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSForbiddenError:
        raise HTTPException(HTTPStatus.FORBIDDEN, "denied")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    return JSONResponse(
        status_code=HTTPStatus.OK,
        content={"status": "success",
                 "message": "Summary updated."},
    )


@router.get("/{index_name}/summary")
def get_summary(
        http_request: Request,
        index_name: str = Path(...,
                               description="Name of the KB"),
        authorization: Optional[str] = Header(None)
):
    """Return the KB summary (dir.yml.description) from AgentFS."""
    try:
        user_id = get_current_user_id(authorization)[0]
        tenant_id = get_current_user_info(authorization, http_request)[1] \
            or AGENTFS_DEFAULT_TENANT
        ut = _user_token_for(tenant_id, user_id)
        info = agentfs_service.get_kb_info(
            tenant=tenant_id, user_token=ut, name=index_name)
        # Frontend (knowledgeBaseService.getSummary) expects the legacy
        # {status: "success", summary: ...} envelope.
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={"status": "success",
                     "summary": info.get("description") or ""},
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to get knowledge base summary: {str(e)}")
