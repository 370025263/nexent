import logging
from http import HTTPStatus
from typing import Optional

from fastapi import APIRouter, Body, Header, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from consts.const import AGENTFS_DEFAULT_TENANT
from consts.model import ChangeSummaryRequest
from services import agentfs_service
from services.agentfs_service import AgentFSUnavailableError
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
    """Trigger AgentFS to regenerate per-file summaries for the KB.

    AgentFS auto-generates summaries during ingestion. This endpoint
    reprocesses the entire KB so summaries reflect the latest content.
    """
    try:
        user_id, tenant_id, _ = get_current_user_info(
            authorization, http_request)
        tenant_id = tenant_id or AGENTFS_DEFAULT_TENANT
        result = agentfs_service.reprocess_kb_file(
            tenant=tenant_id, user_id=user_id, name=index_name,
            recursive=True,
        )
        return StreamingResponse(
            iter([
                ("data: {\"status\": \"accepted\", "
                 f"\"enqueued\": {result.get('enqueued', 0)}}}\n\n"),
                "data: {\"status\": \"done\"}\n\n",
            ]),
            media_type="text/event-stream",
        )
    except FileNotFoundError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "kb not found")
    except AgentFSUnavailableError as e:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
    except Exception as e:
        logger.error(
            f"Knowledge base summary generation failed: {e}", exc_info=True)
        return StreamingResponse(
            iter([
                "data: {\"status\": \"error\", "
                "\"message\": \"Knowledge base summary generation failed.\"}\n\n",
            ]),
            media_type="text/event-stream",
            status_code=500,
        )


@router.post("/{index_name}/summary")
def change_summary(
        http_request: Request,
        index_name: str = Path(...,
                               description="Name of the KB to update"),
        change_summary_request: ChangeSummaryRequest = Body(
            None, description="knowledge base summary"),
        authorization: Optional[str] = Header(None)
):
    """Set the user-curated summary for a KB.

    AgentFS does not yet expose a PATCH /kb/{name} endpoint for
    description editing; this endpoint accepts the request and logs it
    so the frontend keeps working without errors. Persistence is a
    documented follow-up.
    """
    try:
        user_id, tenant_id, _ = get_current_user_info(
            authorization, http_request)
        summary_result = (change_summary_request.summary_result
                          if change_summary_request else "")
        logger.warning(
            "change_summary is a stub pending AgentFS PATCH /kb/{name}; "
            "user=%s tenant=%s kb=%s len(summary)=%d",
            user_id, tenant_id, index_name, len(summary_result),
        )
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={"status": "accepted",
                     "message": ("Summary update accepted; AgentFS-side "
                                 "persistence pending follow-up.")},
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Knowledge base summary update failed: {str(e)}")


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
