import threading
import logging
from typing import List, Optional
from urllib.parse import urljoin
from datetime import datetime

from jinja2 import Template, StrictUndefined
from nexent.core.utils.observer import MessageObserver
from nexent.core.agents.agent_model import AgentRunInfo, ModelConfig, AgentConfig, ToolConfig, ExternalA2AAgentConfig
from nexent.memory.memory_service import search_memory_in_levels

from services.file_management_service import get_llm_model
from services.vectordatabase_service import get_rerank_model
from services.remote_mcp_service import get_remote_mcp_server_list

from database.a2a_agent_db import PROTOCOL_JSONRPC
from services.memory_config_service import build_memory_context
from services.image_service import get_vlm_model
from database.agent_db import search_agent_info_by_agent_id, query_sub_agents_id_list
from database.agent_version_db import query_current_version_no
from database.tool_db import search_tools_for_sub_agent
from database.model_management_db import get_model_records, get_model_by_model_id
from database.client import minio_client
from utils.model_name_utils import add_repo_to_name
from utils.prompt_template_utils import get_agent_prompt_template
from utils.config_utils import tenant_config_manager, get_model_name_from_config
from consts.const import LOCAL_MCP_SERVER, MODEL_CONFIG_MAPPING, LANGUAGE, DATA_PROCESS_SERVICE
import re

logger = logging.getLogger("create_agent_info")
logger.setLevel(logging.DEBUG)


def _get_skills_for_template(
    agent_id: int,
    tenant_id: str,
    version_no: int = 0
) -> List[dict]:
    """Get skills list for prompt template injection.

    Args:
        agent_id: Agent ID
        tenant_id: Tenant ID
        version_no: Version number

    Returns:
        List of skill dicts with name and description
    """
    try:
        from services.skill_service import SkillService
        skill_service = SkillService()
        enabled_skills = skill_service.get_enabled_skills_for_agent(
            agent_id=agent_id,
            tenant_id=tenant_id,
            version_no=version_no
        )
        return [
            {"name": s.get("name", ""), "description": s.get("description", "")}
            for s in enabled_skills
        ]
    except Exception as e:
        logger.warning(f"Failed to get skills for template: {e}")
        return []


def _extract_url_from_card(raw_card: Optional[dict]) -> str:
    """Extract http-json-rpc URL from Agent Card supportedInterfaces."""
    if not raw_card:
        return ""

    supported_interfaces = raw_card.get("supportedInterfaces", [])
    if not supported_interfaces:
        return raw_card.get("url", "")

    # Prefer http-json-rpc protocol
    for iface in supported_interfaces:
        protocol_binding = iface.get("protocolBinding", "").lower()
        if protocol_binding in ("http-json-rpc", "jsonrpc", "httpjsonrpc"):
            url = iface.get("url", "")
            if url:
                return url

    # Fallback to first interface with a URL
    for iface in supported_interfaces:
        url = iface.get("url", "")
        if url:
            return url

    return raw_card.get("url", "")


def _build_external_agent_config(agent: dict, agent_url: str) -> ExternalA2AAgentConfig:
    """Build an ExternalA2AAgentConfig from agent data."""
    return ExternalA2AAgentConfig(
        agent_id=str(agent.get("external_agent_id", "")),
        name=agent.get("name", "Unknown"),
        description=agent.get("description", "External A2A agent"),
        url=agent_url,
        api_key=None,
        transport_type=agent.get("transport_type", "http-streaming"),
        protocol_version=agent.get("protocol_version", "1.0"),
        protocol_type=agent.get("protocol_type", PROTOCOL_JSONRPC),
        timeout=300.0,
        raw_card=agent.get("raw_card"),
    )


def _get_external_a2a_agents(
    agent_id: int,
    tenant_id: str,
    version_no: int = 0
) -> List[ExternalA2AAgentConfig]:
    """Get external A2A agent configurations for an agent.

    Args:
        agent_id: Agent ID
        tenant_id: Tenant ID
        version_no: Version number

    Returns:
        List of ExternalA2AAgentConfig for external A2A sub-agents
    """
    logger.info(f"[_get_external_a2a_agents] START - agent_id={agent_id}, tenant_id={tenant_id}")
    try:
        from database import a2a_agent_db

        external_agents = a2a_agent_db.query_external_sub_agents(
            local_agent_id=agent_id,
            tenant_id=tenant_id,
            version_no=version_no,
        )
        logger.info(f"[_get_external_a2a_agents] DB query returned {len(external_agents)} agents")
        logger.debug(f"[_get_external_a2a_agents] agent details: {external_agents}")

        result = []
        for agent in external_agents:
            agent_url = agent.get("agent_url", "") or _extract_url_from_card(agent.get("raw_card"))
            if not agent_url:
                logger.warning(
                    f"[_get_external_a2a_agents] Skipping agent '{agent.get('name')}' - no URL available"
                )
                continue

            result.append(_build_external_agent_config(agent, agent_url))

        logger.info(f"[_get_external_a2a_agents] returning {len(result)} ExternalA2AAgentConfig")
        for i, config in enumerate(result):
            logger.info(f"  [{i}] name={config.name}, description={config.description}")
        return result
    except Exception as e:
        logger.error(f"[_get_external_a2a_agents] FAILED: {e}", exc_info=True)
        return []


def _get_skill_script_tools(
    agent_id: int,
    tenant_id: str,
    version_no: int = 0
) -> List[ToolConfig]:
    """Get tool config for skill script execution and skill reading.

    Args:
        agent_id: Agent ID for filtering available skills in error messages.
        tenant_id: Tenant ID for filtering available skills in error messages.
        version_no: Version number for filtering available skills.

    Returns:
        List of ToolConfig for skill execution and reading tools
    """
    from consts.const import CONTAINER_SKILLS_PATH

    skill_context = {
        "agent_id": agent_id,
        "tenant_id": tenant_id,
        "version_no": version_no,
    }

    try:
        return [
            ToolConfig(
                class_name="RunSkillScriptTool",
                name="run_skill_script",
                description="Execute a skill script with given parameters. Use this to run Python or shell scripts that are part of a skill.",
                inputs='{"skill_name": "str", "script_path": "str", "params": "dict"}',
                output_type="string",
                params={"local_skills_dir": CONTAINER_SKILLS_PATH},
                source="builtin",
                usage="builtin",
                metadata=skill_context,
            ),
            ToolConfig(
                class_name="ReadSkillMdTool",
                name="read_skill_md",
                description="Read skill execution guide and optional additional files. Always reads SKILL.md first, then optionally reads additional files.",
                inputs='{"skill_name": "str", "additional_files": "list[str]"}',
                output_type="string",
                params={"local_skills_dir": CONTAINER_SKILLS_PATH},
                source="builtin",
                usage="builtin",
                metadata=skill_context,
            ),
            ToolConfig(
                class_name="ReadSkillConfigTool",
                name="read_skill_config",
                description="Read the config.yaml file from a skill directory. Returns JSON containing configuration variables needed for skill workflows.",
                inputs='{"skill_name": "str"}',
                output_type="string",
                params={"local_skills_dir": CONTAINER_SKILLS_PATH},
                source="builtin",
                usage="builtin",
                metadata=skill_context,
            ),
            ToolConfig(
                class_name="WriteSkillFileTool",
                name="write_skill_file",
                description="Write content to a file within a skill directory. Creates parent directories if they do not exist.",
                inputs='{"skill_name": "str", "file_path": "str", "content": "str"}',
                output_type="string",
                params={"local_skills_dir": CONTAINER_SKILLS_PATH},
                source="builtin",
                usage="builtin",
                metadata=skill_context,
            )
        ]
    except Exception as e:
        logger.warning(f"Failed to load skill script tool: {e}")
        return []


_KB_SEARCH_CLASS_NAMES = {
    "KnowledgeBaseSearchTool",
    "AgentFSSearchKbTool",
}


def _build_kb_summary(tool_list: list, tenant_id: str, user_id: str) -> str:
    """Fetch KB descriptions from AgentFS for all KB search tools in tool_list.

    Collects unique KB names from KnowledgeBaseSearchTool and
    AgentFSSearchKbTool tool params, then calls agentfs_service.get_kb_info for
    each to retrieve the ``description`` field. Failures per-KB are logged
    with a warning and skipped rather than crashing the agent-info build.

    Returns an empty string if there are no KB search tools, if no KB names
    can be resolved, or if AgentFS is unavailable.
    """
    try:
        from services import agentfs_service
    except ImportError:
        return ""

    # Collect unique KB names from the relevant tools.
    kb_names: list[str] = []
    seen: set[str] = set()
    for tool in tool_list:
        try:
            cls = getattr(tool, "class_name", None)
        except Exception:
            continue
        if cls not in _KB_SEARCH_CLASS_NAMES:
            continue
        params = getattr(tool, "params", {}) or {}
        # KnowledgeBaseSearchTool uses "index_names" (legacy name list).
        # AgentFSSearchKbTool uses "kb_names" (or no pre-configured list).
        names = params.get("kb_names") or params.get("index_names") or []
        for name in names:
            if name and name not in seen:
                seen.add(name)
                kb_names.append(name)

    if not kb_names:
        return ""

    # Obtain a user token for AgentFS requests.
    try:
        user_token = agentfs_service.get_user_token(tenant_id, user_id)
    except Exception as e:
        logger.warning(f"Failed to obtain AgentFS token for KB summary: {e}")
        return ""

    parts: list[str] = []
    for kb_name in kb_names:
        try:
            info = agentfs_service.get_kb_info(
                tenant=tenant_id, user_token=user_token, name=kb_name)
            description = info.get("description") or ""
            if description:
                parts.append(f"**{kb_name}**: {description}")
        except FileNotFoundError:
            logger.warning(f"KB {kb_name!r} not found in AgentFS; skipping summary")
        except Exception as e:
            logger.warning(f"Failed to fetch AgentFS summary for KB {kb_name!r}: {e}")

    return "\n\n".join(parts) + "\n\n" if parts else ""


async def create_model_config_list(tenant_id):
    records = get_model_records({"model_type": "llm"}, tenant_id)
    model_list = []
    for record in records:
        model_list.append(
            ModelConfig(cite_name=record["display_name"],
                        api_key=record.get("api_key", ""),
                        model_name=add_repo_to_name(
                                model_repo=record["model_repo"],
                                model_name=record["model_name"],
                            ),
                        url=record["base_url"],
                        ssl_verify=record.get("ssl_verify", True),
                        model_factory=record.get("model_factory")))
    # fit for old version, main_model and sub_model use default model
    main_model_config = tenant_config_manager.get_model_config(
        key=MODEL_CONFIG_MAPPING["llm"], tenant_id=tenant_id)
    model_list.append(
        ModelConfig(cite_name="main_model",
                    api_key=main_model_config.get("api_key", ""),
                    model_name=get_model_name_from_config(main_model_config) if main_model_config.get(
                        "model_name") else "",
                    url=main_model_config.get("base_url", ""),
                    ssl_verify=main_model_config.get("ssl_verify", True),
                    model_factory=main_model_config.get("model_factory")))
    model_list.append(
        ModelConfig(cite_name="sub_model",
                    api_key=main_model_config.get("api_key", ""),
                    model_name=get_model_name_from_config(main_model_config) if main_model_config.get(
                        "model_name") else "",
                    url=main_model_config.get("base_url", ""),
                    ssl_verify=main_model_config.get("ssl_verify", True),
                    model_factory=main_model_config.get("model_factory")))

    return model_list


async def create_agent_config(
    agent_id,
    tenant_id,
    user_id,
    language: str = LANGUAGE["ZH"],
    last_user_query: str = None,
    allow_memory_search: bool = True,
    version_no: int = 0,
    workspace_id: Optional[str] = None,
):
    agent_info = search_agent_info_by_agent_id(
        agent_id=agent_id, tenant_id=tenant_id, version_no=version_no)

    # create sub agent
    sub_agent_id_list = query_sub_agents_id_list(
        main_agent_id=agent_id, tenant_id=tenant_id, version_no=version_no)
    managed_agents = []
    for sub_agent_id in sub_agent_id_list:
        # Get the current published version for this sub-agent (from draft version 0)
        sub_agent_version_no = query_current_version_no(
            agent_id=sub_agent_id, tenant_id=tenant_id) or 0
        sub_agent_config = await create_agent_config(
            agent_id=sub_agent_id,
            tenant_id=tenant_id,
            user_id=user_id,
            language=language,
            last_user_query=last_user_query,
            allow_memory_search=allow_memory_search,
            version_no=sub_agent_version_no,
        )
        managed_agents.append(sub_agent_config)

    # create external A2A agents (synchronous function, no await needed)
    external_a2a_agents = _get_external_a2a_agents(agent_id, tenant_id, version_no)

    tool_list = await create_tool_config_list(agent_id, tenant_id, user_id, version_no=version_no)

    # Build system prompt: prioritize segmented fields, fallback to original prompt field if not available
    duty_prompt = agent_info.get("duty_prompt", "")
    constraint_prompt = agent_info.get("constraint_prompt", "")
    few_shots_prompt = agent_info.get("few_shots_prompt", "")

    # Get template content (use manager template if has any sub-agents)
    is_manager = len(managed_agents) > 0 or len(external_a2a_agents) > 0
    prompt_template = get_agent_prompt_template(is_manager=is_manager, language=language)

    # Get app information
    default_app_description = 'Nexent 是一个开源智能体SDK和平台' if language == 'zh' else 'Nexent is an open-source agent SDK and platform'
    app_name = tenant_config_manager.get_app_config(
        'APP_NAME', tenant_id=tenant_id) or "Nexent"
    app_description = tenant_config_manager.get_app_config(
        'APP_DESCRIPTION', tenant_id=tenant_id) or default_app_description

    # Get memory list
    memory_context = build_memory_context(user_id, tenant_id, agent_id, skip_query=not allow_memory_search)
    memory_list = []
    if allow_memory_search and memory_context.user_config.memory_switch:
        logger.debug("Retrieving memory list...")
        memory_levels = ["tenant", "agent", "user", "user_agent"]
        if memory_context.user_config.agent_share_option == "never":
            memory_levels.remove("agent")
        if memory_context.agent_id in memory_context.user_config.disable_agent_ids:
            memory_levels.remove("agent")
        if memory_context.agent_id in memory_context.user_config.disable_user_agent_ids:
            memory_levels.remove("user_agent")

        try:
            search_res = await search_memory_in_levels(
                query_text=last_user_query,
                memory_config=memory_context.memory_config,
                tenant_id=memory_context.tenant_id,
                user_id=memory_context.user_id,
                agent_id=memory_context.agent_id,
                memory_levels=memory_levels,
            )
            memory_list = search_res.get("results", [])
            logger.debug(f"Retrieved memory list: {memory_list}")
        except Exception as e:
            # Bubble up to streaming layer so it can emit <MEM_FAILED> and fall back
            raise Exception(f"Failed to retrieve memory list: {e}")

    # Build KB summary by fetching the description field from AgentFS for
    # each KB name referenced in the agent's KB search tools.
    knowledge_base_summary = _build_kb_summary(
        tool_list=tool_list, tenant_id=tenant_id, user_id=user_id)

    # Assemble system_prompt
    # Get skills list for prompt template
    skills = _get_skills_for_template(agent_id, tenant_id, version_no)

    # AgentFS workspace context (Phase 1 ergonomic). When the chat request
    # carries an active workspace name, look up its actual path on the
    # AgentFS sidecar so the system prompt shows the real absolute prefix.
    # The workspace's agent_id segment is whatever the user picked when
    # creating the workspace — it does NOT have to match the chat agent's
    # variable name. Looking it up here avoids guessing.
    agentfs_workspace_path = ""
    if workspace_id:
        try:
            from services import agentfs_service
            # Use the same tenant the chat request belongs to. The AgentFS
            # sidecar partitions data by this exact string; do not substitute
            # AGENTFS_DEFAULT_TENANT here because that may not match what
            # the workspace was created under.
            ut = agentfs_service.get_user_token(tenant_id, user_id)
            workspaces = agentfs_service.list_workspaces(
                tenant=tenant_id, user_token=ut,
            )
            match = next((w for w in workspaces if w.get("name") == workspace_id), None)
            if match:
                agentfs_workspace_path = match["path"]
            else:
                logger.warning(
                    f"workspace_id={workspace_id!r} not found among user's "
                    f"{len(workspaces)} workspaces (tenant={tenant_id}, user={user_id})"
                )
                agentfs_workspace_path = f"/workspaces/{user_id}/{workspace_id}"
        except Exception as e:
            logger.warning(f"AgentFS workspace lookup failed: {e}")
            agentfs_workspace_path = f"/workspaces/{user_id}/{workspace_id}"

    # Detect whether this agent has any retrieval tool — used by the prompt
    # template to conditionally include the `[[a1]]` citation rules.
    _SEARCH_CLASS_NAMES = {
        "KnowledgeBaseSearchTool", "ExaSearchTool", "TavilySearchTool",
        "LinkupSearchTool", "DifySearchTool", "DataMateSearchTool",
        "IdataSearchTool", "AgentFSSearchKbTool",
    }
    has_search_tool = any(
        getattr(t, "class_name", None) in _SEARCH_CLASS_NAMES for t in tool_list
    )

    render_kwargs = {
        "agent_id": agent_id,
        "agent_name": agent_info.get("name") or "",
        "agent_description": agent_info.get("description") or "",
        "duty": duty_prompt,
        "constraint": constraint_prompt,
        "few_shots": few_shots_prompt,
        "tools": {tool.name: tool for tool in tool_list},
        "skills": skills,
        "managed_agents": {agent.name: agent for agent in managed_agents},
        "external_a2a_agents": {agent.agent_id: agent for agent in external_a2a_agents},
        "APP_NAME": app_name,
        "APP_DESCRIPTION": app_description,
        "memory_list": memory_list,
        "knowledge_base_summary": knowledge_base_summary,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "user_id": user_id,
        "agentfs_workspace_id": workspace_id or "",
        "agentfs_workspace_path": agentfs_workspace_path,
        "has_search_tool": has_search_tool,
    }
    system_prompt = Template(prompt_template["system_prompt"], undefined=StrictUndefined).render(render_kwargs)

    if agent_info.get("model_id") is not None:
        model_info = get_model_by_model_id(agent_info.get("model_id"))
        model_name = model_info["display_name"] if model_info is not None else "main_model"
    else:
        model_name = "main_model"
    agent_config = AgentConfig(
        name="undefined" if agent_info["name"] is None else agent_info["name"],
        description="undefined" if agent_info["description"] is None else agent_info["description"],
        prompt_templates=await prepare_prompt_templates(
            is_manager=len(managed_agents) > 0 or len(external_a2a_agents) > 0,
            system_prompt=system_prompt,
            language=language,
            agent_id=agent_id
        ),
        tools=tool_list + _get_skill_script_tools(agent_id, tenant_id, version_no),
        max_steps=agent_info.get("max_steps", 10),
        model_name=model_name,
        provide_run_summary=agent_info.get("provide_run_summary", False),
        managed_agents=managed_agents,
        external_a2a_agents=external_a2a_agents
    )
    return agent_config


async def create_tool_config_list(agent_id, tenant_id, user_id, version_no: int = 0):
    # create tool
    tool_config_list = []
    langchain_tools = await discover_langchain_tools()

    # now only admin can modify the agent, user_id is not used
    tools_list = search_tools_for_sub_agent(agent_id, tenant_id, version_no=version_no)
    for tool in tools_list:
        param_dict = {}
        for param in tool.get("params", []):
            param_dict[param["name"]] = param.get("default")
        tool_config = ToolConfig(
            class_name=tool.get("class_name"),
            name=tool.get("name"),
            description=tool.get("description"),
            inputs=tool.get("inputs"),
            output_type=tool.get("output_type"),
            params=param_dict,
            source=tool.get("source"),
            usage=tool.get("usage")
        )

        if tool.get("source") == "langchain":
            tool_class_name = tool.get("class_name")
            for langchain_tool in langchain_tools:
                if langchain_tool.name == tool_class_name:
                    tool_config.metadata = langchain_tool
                    break

        # special logic for search tools that may use reranking models
        if tool_config.class_name in ["DifySearchTool", "DataMateSearchTool"]:
            rerank = param_dict.get("rerank", False)
            rerank_model_name = param_dict.get("rerank_model_name", "")
            rerank_model = None
            if rerank and rerank_model_name:
                rerank_model = get_rerank_model(
                    tenant_id=tenant_id, model_name=rerank_model_name
                )

            tool_config.metadata = {
                "rerank_model": rerank_model,
            }
        elif tool_config.class_name == "AnalyzeTextFileTool":
            tool_config.metadata = {
                "llm_model": get_llm_model(tenant_id=tenant_id),
                "storage_client": minio_client,
                "data_process_service_url": DATA_PROCESS_SERVICE
            }
        elif tool_config.class_name == "AnalyzeImageTool":
            tool_config.metadata = {
                "vlm_model": get_vlm_model(tenant_id=tenant_id),
                "storage_client": minio_client,
            }

        tool_config_list.append(tool_config)

    return tool_config_list


async def discover_langchain_tools():
    """
    Discover LangChain tools implemented with the `@tool` decorator.

    Returns:
        list: List of discovered LangChain tool instances
    """
    from utils.langchain_utils import discover_langchain_modules

    langchain_tools = []

    # ----------------------------------------------
    # Discover LangChain tools implemented with the
    # `@tool` decorator and convert them to ToolConfig
    # ----------------------------------------------
    try:
        # Use the utility function to discover all BaseTool objects
        discovered_tools = discover_langchain_modules()

        for obj, filename in discovered_tools:
            try:
                # Log successful tool discovery
                logger.info(
                    f"Loaded LangChain tool '{obj.name}' from {filename}")
                langchain_tools.append(obj)
            except Exception as e:
                logger.error(
                    f"Error processing LangChain tool from {filename}: {e}")

    except Exception as e:
        logger.error(
            f"Unexpected error scanning LangChain tools directory: {e}")

    return langchain_tools


async def prepare_prompt_templates(
    is_manager: bool,
    system_prompt: str,
    language: str = 'zh',
    agent_id: int = None,
):
    """
    Prepare prompt templates, support multiple languages

    Args:
        is_manager: Whether it is a manager mode
        system_prompt: System prompt content
        language: Language code ('zh' or 'en')
        agent_id: Agent ID for fetching skill instances

    Returns:
        dict: Prompt template configuration
    """
    prompt_templates = get_agent_prompt_template(is_manager, language)
    prompt_templates["system_prompt"] = system_prompt

    return prompt_templates


async def join_minio_file_description_to_query(minio_files, query):
    final_query = query
    if minio_files and isinstance(minio_files, list):
        file_descriptions = []
        for file in minio_files:
            if isinstance(file, dict) and "url" in file and file["url"] and "name" in file and file["name"]:
                file_descriptions.append(f"File name: {file['name']}, S3 URL: s3:/{file['url']}")
        if file_descriptions:
            final_query = "User uploaded files. The file information is as follows:\n"
            final_query += "\n".join(file_descriptions) + "\n\n"
            final_query += f"User wants to answer questions based on the information in the above files: {query}"
    return final_query


def filter_mcp_servers_and_tools(input_agent_config: AgentConfig, mcp_info_dict) -> list:
    """
    Filter mcp servers and tools, only keep the actual used mcp servers
    Support multi-level agent, recursively check all sub-agent tools
    """
    used_mcp_urls = set()

    # Recursively check all agent tools
    def check_agent_tools(agent_config: AgentConfig):
        # Check current agent tools
        for tool in agent_config.tools:
            if tool.source == "mcp" and tool.usage in mcp_info_dict:
                used_mcp_urls.add(
                    mcp_info_dict[tool.usage]["remote_mcp_server"])

        # Recursively check sub-agents (only internal AgentConfig, not external A2A)
        for sub_agent_config in agent_config.managed_agents:
            check_agent_tools(sub_agent_config)

    # Check all agent tools
    check_agent_tools(input_agent_config)

    return list(used_mcp_urls)


async def create_agent_run_info(
    agent_id,
    minio_files,
    query,
    history,
    tenant_id: str,
    user_id: str,
    language: str = "zh",
    allow_memory_search: bool = True,
    is_debug: bool = False,
    workspace_id: Optional[str] = None,
):
    # Determine which version_no to use based on is_debug flag
    # If is_debug=false, use the current published version (current_version_no)
    # If is_debug=true, use version 0 (draft/editing state)
    if is_debug:
        version_no = 0
    else:
        # Get current published version number
        version_no = query_current_version_no(agent_id=agent_id, tenant_id=tenant_id)
        # Fallback to 0 if no published version exists
        if version_no is None:
            version_no = 0
            logger.info(f"Agent {agent_id} has no published version, using draft version 0")

    final_query = await join_minio_file_description_to_query(minio_files=minio_files, query=query)
    model_list = await create_model_config_list(tenant_id)
    agent_config = await create_agent_config(
        agent_id=agent_id,
        tenant_id=tenant_id,
        user_id=user_id,
        language=language,
        last_user_query=final_query,
        allow_memory_search=allow_memory_search,
        version_no=version_no,
        workspace_id=workspace_id,
    )

    remote_mcp_list = await get_remote_mcp_server_list(tenant_id=tenant_id, is_need_auth=True)
    default_mcp_url = urljoin(LOCAL_MCP_SERVER, "sse")
    remote_mcp_list.append({
        "remote_mcp_server_name": "outer-apis",
        "remote_mcp_server": default_mcp_url,
        "status": True,
        "authorization_token": None
    })
    remote_mcp_dict = {record["remote_mcp_server_name"]: record for record in remote_mcp_list if record["status"]}

    # Filter MCP servers and tools, and build mcp_host with authorization
    used_mcp_urls = filter_mcp_servers_and_tools(agent_config, remote_mcp_dict)

    # Build mcp_host list with authorization tokens
    mcp_host = []
    for url in used_mcp_urls:
        # Find the MCP record for this URL
        mcp_record = None
        for record in remote_mcp_list:
            if record.get("remote_mcp_server") == url and record.get("status"):
                mcp_record = record
                break

        if mcp_record:
            mcp_config = {
                "url": url,
                "transport": "sse" if url.endswith("/sse") else "streamable-http"
            }
            # Add authorization if present
            auth_token = mcp_record.get("authorization_token")
            if auth_token:
                mcp_config["authorization"] = auth_token
            mcp_host.append(mcp_config)
        else:
            # Fallback to string format if record not found
            mcp_host.append(url)

    # Derive AgentFS runtime env. Always populated now: every agent gets at
    # least a baseline (/knowledge:read, /skill:read) token so KB-only agents
    # work without a workspace context. See services.agent_service.
    # _build_agent_env and spec Section 4.3. Imported locally to avoid
    # circular imports at module load.
    from services.agent_service import _build_agent_env
    runtime_env = _build_agent_env(
        user_id=user_id, agent_id=agent_id, workspace_id=workspace_id,
        agent_config=agent_config, tenant=tenant_id,
    )

    agent_run_info = AgentRunInfo(
        query=final_query,
        model_config_list=model_list,
        observer=MessageObserver(lang=language),
        agent_config=agent_config,
        mcp_host=mcp_host,
        history=history,
        stop_event=threading.Event(),
        runtime_env=runtime_env,
    )
    return agent_run_info
