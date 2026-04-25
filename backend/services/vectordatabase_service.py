"""Vector-database primitives for the memory (mem0) subsystem only.

KB management moved to AgentFS (2026-04-24 cut). Everything here is
called from model_management_service during embedding-model lifecycle
(add/remove) and from tool_configuration_service for rerank model lookup.
Do NOT add KB APIs here.
"""
import logging
from typing import Optional

from nexent.core.models.embedding_model import OpenAICompatibleEmbedding, JinaEmbedding
from nexent.core.models.rerank_model import OpenAICompatibleRerank
from nexent.vector_database.base import VectorDatabaseCore
from nexent.vector_database.elasticsearch_core import ElasticSearchCore

from consts.const import ES_API_KEY, ES_HOST, VectorDatabaseType
from database.model_management_db import get_model_records
from utils.config_utils import tenant_config_manager, get_model_name_from_config


logger = logging.getLogger("vectordatabase_service")


def get_vector_db_core(
    db_type: VectorDatabaseType = VectorDatabaseType.ELASTICSEARCH,
    tenant_id: Optional[str] = None,
) -> VectorDatabaseCore:
    """
    Return a VectorDatabaseCore implementation based on the requested type.

    Currently only Elasticsearch is supported (used by the mem0 memory subsystem).
    DataMate support was removed as part of the AgentFS migration (N2.5).

    Args:
        db_type: Target vector database provider. Defaults to Elasticsearch.
        tenant_id: Reserved for future use; ignored for Elasticsearch.

    Returns:
        VectorDatabaseCore: Concrete vector database implementation.

    Raises:
        ValueError: If the requested database type is not supported.
    """
    if db_type == VectorDatabaseType.ELASTICSEARCH:
        return ElasticSearchCore(
            host=ES_HOST,
            api_key=ES_API_KEY,
            verify_certs=False,
            ssl_show_warn=False,
        )

    raise ValueError(f"Unsupported vector database type: {db_type}")


def get_embedding_model(tenant_id: str, model_name: Optional[str] = None):
    """
    Get the embedding model for the tenant, optionally using a specific model name.

    Used by the mem0 memory subsystem to build per-model memory indices during
    the embedding model lifecycle (add/remove in model_management_service).

    Args:
        tenant_id: Tenant ID
        model_name: Optional specific model name to use
                    (format: "model_repo/model_name" or just "model_name").
                    Falls back to the tenant-default embedding model if not found.

    Returns:
        Embedding model instance, or None if no model is configured.
    """
    if model_name:
        try:
            models = get_model_records({"model_type": "embedding"}, tenant_id)
            for model in models:
                model_display_name = (
                    model.get("model_repo") + "/" + model["model_name"]
                    if model.get("model_repo")
                    else model["model_name"]
                )
                if model_display_name == model_name:
                    model_config = {
                        "model_repo": model.get("model_repo", ""),
                        "model_name": model["model_name"],
                        "api_key": model.get("api_key", ""),
                        "base_url": model.get("base_url", ""),
                        "model_type": "embedding",
                        "max_tokens": model.get("max_tokens", 1024),
                        "ssl_verify": model.get("ssl_verify", True),
                    }
                    return OpenAICompatibleEmbedding(
                        api_key=model_config.get("api_key", ""),
                        base_url=model_config.get("base_url", ""),
                        model_name=get_model_name_from_config(model_config) or "",
                        embedding_dim=model_config.get("max_tokens", 1024),
                        ssl_verify=model_config.get("ssl_verify", True),
                    )
        except Exception as e:
            logger.warning(f"Failed to get embedding model by name {model_name}: {e}")

    model_config = tenant_config_manager.get_model_config(
        key="EMBEDDING_ID", tenant_id=tenant_id
    )
    model_type = model_config.get("model_type", "")

    if model_type == "embedding":
        return OpenAICompatibleEmbedding(
            api_key=model_config.get("api_key", ""),
            base_url=model_config.get("base_url", ""),
            model_name=get_model_name_from_config(model_config) or "",
            embedding_dim=model_config.get("max_tokens", 1024),
            ssl_verify=model_config.get("ssl_verify", True),
        )
    elif model_type == "multi_embedding":
        return JinaEmbedding(
            api_key=model_config.get("api_key", ""),
            base_url=model_config.get("base_url", ""),
            model_name=get_model_name_from_config(model_config) or "",
            embedding_dim=model_config.get("max_tokens", 1024),
            ssl_verify=model_config.get("ssl_verify", True),
        )
    else:
        return None


def get_rerank_model(tenant_id: str, model_name: Optional[str] = None):
    """
    Get the rerank model for the tenant, optionally using a specific model name.

    Used by tool_configuration_service when building tool metadata for
    search tools that support reranking.

    Args:
        tenant_id: Tenant ID
        model_name: Optional specific model name to use
                    (format: "model_repo/model_name" or just "model_name").
                    Falls back to the tenant-default rerank model if not found.

    Returns:
        Rerank model instance, or None if no model is configured.
    """
    if model_name:
        try:
            models = get_model_records({"model_type": "rerank"}, tenant_id)
            for model in models:
                model_display_name = (
                    model.get("model_repo") + "/" + model["model_name"]
                    if model.get("model_repo")
                    else model["model_name"]
                )
                if model_display_name == model_name:
                    return OpenAICompatibleRerank(
                        model_name=get_model_name_from_config(model) or "",
                        base_url=model.get("base_url", ""),
                        api_key=model.get("api_key", ""),
                        ssl_verify=model.get("ssl_verify", True),
                    )
        except Exception as e:
            logger.warning(f"Failed to get rerank model by name {model_name}: {e}")

    model_config = tenant_config_manager.get_model_config(
        key="RERANK_ID", tenant_id=tenant_id
    )
    model_type = model_config.get("model_type", "")

    if model_type == "rerank":
        return OpenAICompatibleRerank(
            model_name=get_model_name_from_config(model_config) or "",
            base_url=model_config.get("base_url", ""),
            api_key=model_config.get("api_key", ""),
            ssl_verify=model_config.get("ssl_verify", True),
        )
    else:
        return None
