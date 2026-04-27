// Unified encapsulation of knowledge base related API calls

import i18n from "i18next";

import { API_ENDPOINTS, ApiError } from "./api";
import * as agentfsService from "./agentfsService";

import { NAME_CHECK_STATUS } from "@/const/agentConfig";
import { FILE_TYPES, EXTENSION_TO_TYPE_MAP } from "@/const/knowledgeBase";
import {
  Document,
  KnowledgeBase,
  KnowledgeBaseCreateParams,
  KnowledgeBasesWithDataMateStatus,
  DataMateSyncError,
} from "@/types/knowledgeBase";
import { getAuthHeaders, fetchWithAuth } from "@/lib/auth";
import log from "@/lib/logger";

// @ts-ignore
const fetch: typeof fetchWithAuth = fetchWithAuth;

// Knowledge base service class
class KnowledgeBaseService {
  // Check AgentFS connectivity (replaces the old Elasticsearch health check)
  async checkHealth(): Promise<boolean> {
    // AgentFS is the only backend now; use listKbs as a connectivity probe.
    try {
      await agentfsService.listKbs();
      return true;
    } catch (e) {
      log.error("AgentFS connectivity check failed:", e);
      return false;
    }
  }

  // Sync Dify knowledge bases
  async syncDifyKnowledgeBases(
    difyApiBase: string,
    apiKey: string
  ): Promise<{
    indices: string[];
    count: number;
    indices_info: any[];
  }> {
    // Call backend proxy endpoint to avoid CORS issues
    const url = new URL(API_ENDPOINTS.dify.datasets, window.location.origin);
    url.searchParams.set("dify_api_base", difyApiBase);
    url.searchParams.set("api_key", apiKey);

    const response = await fetch(url.toString(), {
      method: "GET",
      headers: getAuthHeaders(),
    });

    const result = await response.json();

    // Check for error response from middleware (has code field)
    if (result.code !== undefined && result.code !== 0) {
      // Use backend error code and message
      const errorCode = result.code || response.status;
      const errorMessage = result.message || "Failed to fetch Dify datasets";
      log.error("Dify API error:", { code: errorCode, message: errorMessage });

      // Use ApiError for proper error handling with i18n support
      throw new ApiError(errorCode, errorMessage);
    }

    // Success: result is directly the data (indices, count, indices_info)
    return {
      indices: result.indices || [],
      count: result.count || 0,
      indices_info: result.indices_info || [],
    };
  }

  // Get Dify knowledge bases as KnowledgeBase array
  async getDifyKnowledgeBases(
    difyApiBase: string,
    apiKey: string
  ): Promise<KnowledgeBase[]> {
    try {
      const syncResult = await this.syncDifyKnowledgeBases(difyApiBase, apiKey);

      if (!syncResult.indices_info || syncResult.indices_info.length === 0) {
        return [];
      }

      // Transform to KnowledgeBase format
      const difyKnowledgeBases: KnowledgeBase[] = syncResult.indices_info.map(
        (indexInfo: any) => {
          const stats = indexInfo.stats?.base_info || {};
          return {
            id: indexInfo.name,
            name: indexInfo.display_name || indexInfo.name,
            display_name: indexInfo.display_name || indexInfo.name,
            description: "Dify knowledge base",
            documentCount: stats.doc_count || 0,
            chunkCount: stats.chunk_count || 0,
            createdAt: stats.creation_date || null,
            updatedAt: stats.update_date || stats.creation_date || null,
            embeddingModel: stats.embedding_model || "unknown",
            knowledge_sources: "dify",
            ingroup_permission: "",
            group_ids: [],
            store_size: stats.store_size || "",
            process_source: stats.process_source || "Dify",
            avatar: "",
            chunkNum: 0,
            language: "",
            nickname: "",
            parserId: "",
            permission: "",
            tokenNum: 0,
            source: "dify",
            tenant_id: "",
          };
        }
      );

      return difyKnowledgeBases;
    } catch (error) {
      log.error("Failed to get Dify knowledge bases:", error);
      throw error;
    }
  }

  // Get iData knowledge spaces
  async getIdataKnowledgeSpaces(
    idataApiBase: string,
    apiKey: string,
    userId: string
  ): Promise<Array<{ id: string; name: string }>> {
    try {
      const url = new URL(API_ENDPOINTS.idata.knowledgeSpaces, window.location.origin);
      url.searchParams.set("idata_api_base", idataApiBase);
      url.searchParams.set("api_key", apiKey);
      url.searchParams.set("user_id", userId);

      const response = await fetch(url.toString(), {
        method: "GET",
        headers: getAuthHeaders(),
      });

      const result = await response.json();

      // Check for error response from middleware (has code field)
      if (result.code !== undefined && result.code !== 0) {
        const errorCode = result.code || response.status;
        const errorMessage = result.message || "Failed to fetch iData knowledge spaces";
        log.error("iData API error:", { code: errorCode, message: errorMessage });
        throw new ApiError(errorCode, errorMessage);
      }

      // Success: result is directly the array of knowledge spaces
      return Array.isArray(result) ? result : [];
    } catch (error) {
      log.error("Failed to get iData knowledge spaces:", error);
      throw error;
    }
  }

  // Sync iData knowledge bases (datasets)
  async syncIdataKnowledgeBases(
    idataApiBase: string,
    apiKey: string,
    userId: string,
    knowledgeSpaceId: string
  ): Promise<{
    indices: string[];
    count: number;
    indices_info: any[];
  }> {
    try {
      const url = new URL(API_ENDPOINTS.idata.datasets, window.location.origin);
      url.searchParams.set("idata_api_base", idataApiBase);
      url.searchParams.set("api_key", apiKey);
      url.searchParams.set("user_id", userId);
      url.searchParams.set("knowledge_space_id", knowledgeSpaceId);

      const response = await fetch(url.toString(), {
        method: "GET",
        headers: getAuthHeaders(),
      });

      const result = await response.json();

      // Check for error response from middleware (has code field)
      if (result.code !== undefined && result.code !== 0) {
        const errorCode = result.code || response.status;
        const errorMessage = result.message || "Failed to fetch iData datasets";
        log.error("iData API error:", { code: errorCode, message: errorMessage });
        throw new ApiError(errorCode, errorMessage);
      }

      // Success: result is directly the data (indices, count, indices_info)
      return {
        indices: result.indices || [],
        count: result.count || 0,
        indices_info: result.indices_info || [],
      };
    } catch (error) {
      log.error("Failed to sync iData knowledge bases:", error);
      throw error;
    }
  }

  // Get iData knowledge bases as KnowledgeBase array
  async getIdataKnowledgeBases(
    idataApiBase: string,
    apiKey: string,
    userId: string,
    knowledgeSpaceId: string
  ): Promise<KnowledgeBase[]> {
    try {
      const syncResult = await this.syncIdataKnowledgeBases(
        idataApiBase,
        apiKey,
        userId,
        knowledgeSpaceId
      );

      if (!syncResult.indices_info || syncResult.indices_info.length === 0) {
        return [];
      }

      // Transform to KnowledgeBase format
      const idataKnowledgeBases: KnowledgeBase[] = syncResult.indices_info.map(
        (indexInfo: any) => {
          const stats = indexInfo.stats?.base_info || {};
          return {
            id: indexInfo.name,
            name: indexInfo.display_name || indexInfo.name,
            display_name: indexInfo.display_name || indexInfo.name,
            description: "iData knowledge base",
            documentCount: stats.doc_count || 0,
            chunkCount: stats.chunk_count || 0,
            createdAt: stats.creation_date || null,
            updatedAt: stats.update_date || stats.creation_date || null,
            embeddingModel: stats.embedding_model || "unknown",
            knowledge_sources: "idata",
            ingroup_permission: "",
            group_ids: [],
            store_size: stats.store_size || "",
            process_source: stats.process_source || "iData",
            avatar: "",
            chunkNum: 0,
            language: "",
            nickname: "",
            parserId: "",
            permission: "",
            tokenNum: 0,
            source: "idata",
            tenant_id: "",
          };
        }
      );

      return idataKnowledgeBases;
    } catch (error) {
      log.error("Failed to get iData knowledge bases:", error);
      throw error;
    }
  }

  // Sync DataMate knowledge bases and create local records
  async syncDataMateAndCreateRecords(datamateUrl?: string): Promise<{
    indices: string[];
    count: number;
    indices_info: any[];
    created_records: any[];
  }> {
    try {
      const body = datamateUrl
        ? JSON.stringify({ datamate_url: datamateUrl })
        : undefined;

      const response = await fetch(
        API_ENDPOINTS.datamate.syncDatamateKnowledges,
        {
          method: "POST",
          headers: getAuthHeaders(),
          ...(body && { body }),
        }
      );

      const data = await response.json();

      if (!response.ok) {
        throw new Error(
          data.detail ||
            "Failed to sync DataMate knowledge bases and create records"
        );
      }

      return data;
    } catch (error) {
      log.error(
        "Failed to sync DataMate knowledge bases and create records:",
        error
      );
      throw error;
    }
  }

  /**
   * Test connection to DataMate server
   * @param datamateUrl Optional DataMate URL to test (uses configured URL if not provided)
   * @returns Promise<{success: boolean, error?: string}>
   */
  async testDataMateConnection(
    datamateUrl?: string
  ): Promise<{ success: boolean; error?: string }> {
    try {
      const body = datamateUrl
        ? JSON.stringify({ datamate_url: datamateUrl })
        : undefined;

      const response = await fetch(API_ENDPOINTS.datamate.testConnection, {
        method: "POST",
        headers: getAuthHeaders(),
        ...(body && { body }),
      });

      if (response.ok) {
        return { success: true };
      }

      const errorData = await response.json();
      return {
        success: false,
        error: errorData.detail || "Connection failed",
      };
    } catch (error) {
      log.error("Failed to test DataMate connection:", error);
      return {
        success: false,
        error:
          error instanceof Error ? error.message : "Connection test failed",
      };
    }
  }

  // Sync Dify knowledge bases
  async syncDifyDatasets(
    difyApiBase: string,
    apiKey: string
  ): Promise<{
    indices: string[];
    count: number;
    indices_info: any[];
  }> {
    try {
      // Normalize URL by removing trailing slash
      const normalizedApiBase = difyApiBase.replace(/\/+$/, "");
      const url = `${normalizedApiBase}/v1/datasets`;

      const response = await fetch(url, {
        method: "GET",
        headers: {
          Authorization: `Bearer ${apiKey}`,
          "Content-Type": "application/json",
        },
      });

      if (!response.ok) {
        throw new Error(`Dify API error: ${response.status}`);
      }

      const result = await response.json();
      const datasetsData = result.data || [];

      // Transform to internal format
      const indices: string[] = [];
      const indices_info: any[] = [];

      for (const dataset of datasetsData) {
        const datasetId = dataset.id;
        if (!datasetId) continue;

        indices.push(datasetId);

        indices_info.push({
          name: datasetId,
          display_name: dataset.name,
          stats: {
            base_info: {
              doc_count: dataset.document_count || 0,
              chunk_count: 0,
              store_size: "",
              process_source: "Dify",
              embedding_model: dataset.embedding_model || "",
              embedding_dim: 0,
              creation_date: (dataset.created_at || 0) * 1000,
              update_date: (dataset.updated_at || 0) * 1000,
            },
            search_performance: {
              total_search_count: 0,
              hit_count: 0,
            },
          },
        });
      }

      return {
        indices,
        count: indices.length,
        indices_info,
      };
    } catch (error) {
      log.error("Failed to sync Dify datasets:", error);
      throw error;
    }
  }

  // Get knowledge bases with stats from AgentFS (replaces the multi-source Elasticsearch + DataMate variant)
  async getKnowledgeBasesInfo(
    _skipHealthCheck = false,
    _includeDataMateSync = false,
    _tenantId?: string | null,
    _datamateUrl?: string | null
  ): Promise<KnowledgeBasesWithDataMateStatus> {
    try {
      const kbs = await agentfsService.listKbs();
      // Hydrate full info per KB in parallel; silently drop entries that fail.
      const infos = await Promise.all(
        kbs.map((k) => agentfsService.getKbInfo(k.name).catch(() => null))
      );
      const knowledgeBases: KnowledgeBase[] = infos
        .filter((i): i is agentfsService.KbInfo => i !== null)
        .map((i) => ({
          id: i.name,
          name: i.name,
          description: i.description || null,
          source: "nexent",
          embeddingModel: "unknown",
          documentCount: i.file_count,
          chunkCount: i.status?.chunks_total ?? 0,
          totalSize: i.total_size_bytes,
          createdBy: i.created_by,
          updateTime: i.updated_at,
          tags: i.tags,
          // Legacy fields required by the existing KnowledgeBase interface
          createdAt: i.created_at,
          updatedAt: i.updated_at,
          avatar: "",
          chunkNum: i.status?.chunks_total ?? 0,
          language: "",
          nickname: "",
          parserId: "",
          permission: "",
          tokenNum: 0,
          ingroup_permission: "",
          group_ids: [],
          knowledge_sources: "nexent",
        }));
      log.log("AgentFS knowledge bases loaded:", knowledgeBases.length);
      return { knowledgeBases };
    } catch (error) {
      log.error("Failed to get knowledge base list:", error);
      throw error;
    }
  }

  async getKnowledgeBases(_skipHealthCheck = false): Promise<string[]> {
    // Delegated to AgentFS; health check is implicit (listKbs throws on failure).
    try {
      const kbs = await agentfsService.listKbs();
      return kbs.map((k) => k.name);
    } catch (error) {
      log.error("Failed to get knowledge base list:", error);
      throw error;
    }
  }

  // Check whether the knowledge base name already exists in AgentFS
  async checkKnowledgeBaseNameExists(name: string): Promise<boolean> {
    try {
      await agentfsService.getKbInfo(name);
      return true;
    } catch {
      return false;
    }
  }

  // Check knowledge base name (post-N1: backed by AgentFS getKbInfo)
  async checkKnowledgeBaseName(
    name: string
  ): Promise<{ status: string; action?: string }> {
    try {
      await agentfsService.getKbInfo(name);
      return { status: NAME_CHECK_STATUS.EXISTS_IN_TENANT };
    } catch (error: any) {
      // 404 means available; anything else is a real failure.
      // ApiError carries `code` as the HTTP status; older callers may also
      // surface it as `.status`. Match either.
      const code = error?.code ?? error?.status;
      const message = String(error?.message ?? "");
      if (code === 404 || /\b404\b/.test(message) || /not found/i.test(message)) {
        return { status: NAME_CHECK_STATUS.AVAILABLE };
      }
      log.error("Failed to check knowledge base name:", error);
      return { status: NAME_CHECK_STATUS.CHECK_FAILED };
    }
  }

  // Create a new knowledge base via AgentFS
  async createKnowledgeBase(
    params: KnowledgeBaseCreateParams
  ): Promise<KnowledgeBase> {
    try {
      const created = await agentfsService.createKb({
        name: params.name,
        description: params.description ?? "",
        // embeddingModel is decided by AgentFS config — not sent
        tags: [],
      });
      return {
        id: created.name,
        name: created.name,
        description: created.description || null,
        source: "nexent",
        embeddingModel: "unknown",
        documentCount: 0,
        chunkCount: 0,
        createdAt: created.created_at,
        updatedAt: created.updated_at,
        avatar: "",
        chunkNum: 0,
        language: "",
        nickname: "",
        parserId: "",
        permission: "",
        tokenNum: 0,
        ingroup_permission: "",
        group_ids: [],
        knowledge_sources: "nexent",
      };
    } catch (error) {
      log.error("Failed to create knowledge base:", error);
      throw error;
    }
  }

  // Delete a knowledge base via AgentFS
  async deleteKnowledgeBase(id: string): Promise<void> {
    try {
      await agentfsService.deleteKb(id, true);
    } catch (error) {
      log.error("Failed to delete knowledge base:", error);
      throw error;
    }
  }

  // Get all files from a knowledge base via AgentFS
  async getAllFiles(kbId: string, kbSource?: string): Promise<Document[]> {
    // DataMate source is out-of-scope for MVP; fall through to AgentFS.
    try {
      // /list is workspace-only; use the KB-specific endpoint instead.
      const entries = await agentfsService.listKbFiles(kbId);
      return entries
        .filter(
          (e) =>
            !e.is_dir &&
            !e.name.startsWith(".agent_file_meta") &&
            !e.name.startsWith("dir.yml")
        )
        .map((e) => ({
          id: e.path || `/knowledge/${kbId}/${e.name}`,
          kb_id: kbId,
          name: e.name,
          type: this.getFileTypeFromName(e.name),
          size: e.size,
          create_time: new Date(e.mtime * 1000).toISOString(),
          chunk_num: 0,
          token_num: 0,
          status: "done",
          latest_task_id: "",
          error_reason: undefined,
          processed_chunk_num: null,
          total_chunk_num: null,
        }));
    } catch (error) {
      log.error("Failed to get all files:", error);
      throw error;
    }
  }

  // Get file type from filename
  private getFileTypeFromName(filename: string): string {
    if (!filename) return FILE_TYPES.UNKNOWN;

    const extension = filename.split(".").pop()?.toLowerCase();
    return (
      EXTENSION_TO_TYPE_MAP[extension as keyof typeof EXTENSION_TO_TYPE_MAP] ||
      FILE_TYPES.UNKNOWN
    );
  }

  // Upload documents to a knowledge base via AgentFS
  async uploadDocuments(
    kbId: string,
    files: File[],
    _chunkingStrategy?: string  // ignored — AgentFS decides chunking via config
  ): Promise<void> {
    try {
      let failed = 0;
      await Promise.all(
        files.map(async (f) => {
          try {
            await agentfsService.uploadKbFile(kbId, f);
          } catch (e) {
            log.error("uploadDocuments: file upload failed", f.name, e);
            failed++;
          }
        })
      );
      if (failed > 0 && failed === files.length) {
        throw new Error(`All ${files.length} file(s) failed to upload`);
      }
    } catch (error) {
      log.error("Failed to upload documents:", error);
      throw error;
    }
  }

  // Delete a document from a knowledge base via AgentFS
  async deleteDocument(docId: string, kbId: string): Promise<void> {
    try {
      const url =
        `/api/agentfs/kb/${encodeURIComponent(kbId)}/file` +
        `?path=${encodeURIComponent(docId)}`;
      const response = await fetch(url, {
        method: "DELETE",
        headers: getAuthHeaders(),
      });
      if (!response.ok) {
        const text = await response.text().catch(() => "");
        throw new Error(`Failed to delete document → ${response.status}: ${text}`);
      }
    } catch (error) {
      log.error("Failed to delete document:", error);
      throw error;
    }
  }

  // Summary index content
  async summaryIndex(
    indexName: string,
    batchSize: number = 1000,
    onProgress?: (text: string) => void,
    modelId?: number
  ): Promise<string> {
    try {
      const baseUrl = API_ENDPOINTS.knowledgeBase.summary(indexName);
      const url = new URL(baseUrl, window.location.origin);
      url.searchParams.set("batch_size", batchSize.toString());
      if (modelId) {
        url.searchParams.set("model_id", modelId.toString());
      }

      const response = await fetch(url.toString(), {
        method: "POST",
        headers: getAuthHeaders(),
      });

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      if (!response.body) {
        throw new Error("Response body is null");
      }

      // Handle streaming response
      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let summary = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        // Decode binary data to text
        const chunk = decoder.decode(value, { stream: true });

        // Handle SSE format data
        const lines = chunk.split("\n\n");
        for (const line of lines) {
          if (line.trim().startsWith("data:")) {
            try {
              // Extract JSON data
              const jsonStr = line.substring(line.indexOf("{"));
              const data = JSON.parse(jsonStr);

              if (data.status === "success") {
                // Accumulate message part to summary
                summary += data.message;

                // If progress callback is provided, call it
                if (onProgress) {
                  onProgress(data.message);
                }
              } else if (data.status === "completed") {
                // On completed, check if the accumulated summary is empty
                if (!summary || summary.trim() === "") {
                  // No summary was generated, throw internationalized error
                  const errorMessage = i18n.t(
                    "knowledgeBase.summary.notGenerated"
                  );
                  throw new Error(errorMessage);
                }
                // If there is a final message, append it
                if (data.message && data.message.trim() !== "") {
                  summary += data.message;
                  if (onProgress) {
                    onProgress(data.message);
                  }
                }
              } else if (data.status === "error") {
                throw new Error(data.message);
              }
            } catch (e) {
              log.error("Failed to parse SSE data:", e, line);
            }
          }
        }
      }

      return summary;
    } catch (error) {
      log.error("Error summarizing index:", error);
      throw error;
    }
  }

  // Change knowledge base summary
  async changeSummary(indexName: string, summaryResult: string): Promise<void> {
    try {
      const response = await fetch(
        API_ENDPOINTS.knowledgeBase.changeSummary(indexName),
        {
          method: "POST",
          headers: getAuthHeaders(),
          body: JSON.stringify({
            summary_result: summaryResult,
          }),
        }
      );

      const data = await response.json();

      if (!response.ok) {
        throw new Error(
          data.detail ||
            data.message ||
            `HTTP error! status: ${response.status}`
        );
      }

      if (data.status !== "success") {
        throw new Error(data.message || "Failed to change summary");
      }
    } catch (error) {
      log.error("Error changing summary:", error);
      if (error instanceof Error) {
        throw error;
      }
      throw new Error("Failed to change summary");
    }
  }

  // Get knowledge base summary
  async getSummary(indexName: string): Promise<string> {
    try {
      const response = await fetch(
        API_ENDPOINTS.knowledgeBase.getSummary(indexName),
        {
          method: "GET",
          headers: getAuthHeaders(),
        }
      );

      const data = await response.json();

      if (!response.ok) {
        throw new Error(
          data.detail ||
            data.message ||
            `HTTP error! status: ${response.status}`
        );
      }

      if (data.status !== "success") {
        throw new Error(data.message || "Failed to get summary");
      }
      return data.summary;
    } catch (error) {
      log.error("Error geting summary:", error);
      if (error instanceof Error) {
        throw error;
      }
      throw new Error("Failed to get summary");
    }
  }

  // Preview chunks from a knowledge base via AgentFS chunks.jsonl
  async previewChunks(
    indexName: string,
    _batchSize: number = 1000
  ): Promise<any[]> {
    return [];
  }

  // Preview chunks from a knowledge base with pagination
  async previewChunksPaginated(
    indexName: string,
    page: number = 1,
    pageSize: number = 10,
    pathOrUrl?: string
  ): Promise<{
    chunks: any[];
    total: number;
    page: number;
    pageSize: number;
  }> {
    if (!pathOrUrl) {
      return { chunks: [], total: 0, page, pageSize };
    }
    try {
      const url =
        `/api/agentfs/kb/${encodeURIComponent(indexName)}/chunks` +
        `?path=${encodeURIComponent(pathOrUrl)}`;
      const response = await fetch(url, {
        method: "GET",
        headers: getAuthHeaders(),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      const all = (data.chunks || []) as any[];
      const total = all.length;
      const start = (page - 1) * pageSize;
      const sliced = all.slice(start, start + pageSize).map((c, idx) => ({
        id: c.chunk_id,
        chunk_id: c.chunk_id,
        title: `${c.chunk_id}`,
        content: c.text,
        order: c.order ?? start + idx + 1,
        index: c.order ?? start + idx + 1,
        path_or_url: pathOrUrl,
        metadata: { char_start: c.char_start, char_end: c.char_end },
      }));
      return { chunks: sliced, total, page, pageSize };
    } catch (error) {
      log.error("Error getting chunks with pagination:", error);
      throw error instanceof Error
        ? error
        : new Error("Failed to get chunks");
    }
  }

  async createChunk(
    indexName: string,
    payload: {
      content: string;
      filename?: string;
      path_or_url: string;
      metadata?: Record<string, unknown>;
    }
  ): Promise<{ chunk_id: string }> {
    try {
      const url = `/api/agentfs/kb/${encodeURIComponent(indexName)}/chunks`;
      const response = await fetch(url, {
        method: "POST",
        headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({
          path: payload.path_or_url,
          text: payload.content,
        }),
      });
      if (!response.ok) {
        const text = await response.text().catch(() => "");
        throw new Error(`HTTP ${response.status}: ${text}`);
      }
      const data = await response.json();
      const created = (data.created || {}) as { chunk_id?: string };
      return { chunk_id: created.chunk_id || "" };
    } catch (error) {
      log.error("Error creating chunk:", error);
      throw error instanceof Error
        ? error
        : new Error("Failed to create chunk");
    }
  }

  async updateChunk(
    indexName: string,
    chunkId: string,
    payload: {
      content?: string;
      filename?: string;
      path_or_url?: string;
      metadata?: Record<string, unknown>;
    }
  ): Promise<void> {
    try {
      const path = payload.path_or_url;
      if (!path) {
        throw new Error("path_or_url is required to update a chunk");
      }
      const url =
        `/api/agentfs/kb/${encodeURIComponent(indexName)}/chunks/${encodeURIComponent(chunkId)}` +
        `?path=${encodeURIComponent(path)}`;
      const response = await fetch(url, {
        method: "PUT",
        headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({ text: payload.content || "" }),
      });
      if (!response.ok) {
        const text = await response.text().catch(() => "");
        throw new Error(`HTTP ${response.status}: ${text}`);
      }
    } catch (error) {
      log.error("Error updating chunk:", error);
      throw error instanceof Error
        ? error
        : new Error("Failed to update chunk");
    }
  }

  async deleteChunk(
    indexName: string,
    chunkId: string,
    pathOrUrl?: string
  ): Promise<void> {
    try {
      if (!pathOrUrl) {
        throw new Error("path_or_url is required to delete a chunk");
      }
      const url =
        `/api/agentfs/kb/${encodeURIComponent(indexName)}/chunks/${encodeURIComponent(chunkId)}` +
        `?path=${encodeURIComponent(pathOrUrl)}`;
      const response = await fetch(url, {
        method: "DELETE",
        headers: getAuthHeaders(),
      });
      if (!response.ok) {
        const text = await response.text().catch(() => "");
        throw new Error(`HTTP ${response.status}: ${text}`);
      }
    } catch (error) {
      log.error("Error deleting chunk:", error);
      throw error instanceof Error
        ? error
        : new Error("Failed to delete chunk");
    }
  }

  // BM25 full-text search via AgentFS Milvus Lite (replaces ES hybrid).
  async hybridSearch(
    indexName: string,
    query: string,
    options?: { topK?: number; weightAccurate?: number }
  ): Promise<{
    results: any[];
    total?: number;
    query_time_ms?: number;
  }> {
    try {
      const response = await fetch("/api/agentfs/kb/search", {
        method: "POST",
        headers: {
          ...getAuthHeaders(),
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          query,
          kb_names: [indexName],
          top_k: options?.topK ?? 10,
        }),
      });

      const data = await response.json();

      if (!response.ok) {
        throw new Error(
          data.detail ||
            data.message ||
            `HTTP error! status: ${response.status}`
        );
      }
      const hits = (data.hits || data.results || []) as any[];
      return {
        results: hits.map((h: any) => ({
          chunk_id: h.chunk_id || h.path,
          title: h.path,
          content: h.snippet || h.text || "",
          score: h.score,
          path_or_url: h.path,
          kb_name: h.kb_name,
        })),
        total: hits.length,
      };
    } catch (error) {
      log.error("Error during BM25 search:", error);
      throw error instanceof Error
        ? error
        : new Error("Failed to search");
    }
  }

  // Update knowledge base info
  async updateKnowledgeBase(
    indexName: string,
    data: {
      knowledge_name?: string;
      ingroup_permission?: string;
      group_ids?: number[];
    }
  ): Promise<void> {
    try {
      const response = await fetch(
        API_ENDPOINTS.knowledgeBase.updateIndex(indexName),
        {
          method: "PATCH",
          headers: {
            ...getAuthHeaders(),
            "Content-Type": "application/json",
          },
          body: JSON.stringify(data),
        }
      );

      const result = await response.json();

      if (!response.ok) {
        throw new Error(
          result.detail || result.message || "Failed to update knowledge base"
        );
      }
    } catch (error) {
      log.error("Failed to update knowledge base:", error);
      if (error instanceof Error) {
        throw error;
      }
      throw new Error("Failed to update knowledge base");
    }
  }

  // Get document error information for a document
  async getDocumentErrorInfo(
    kbId: string,
    docId: string
  ): Promise<{
    errorCode: string | null;
  }> {
    try {
      const response = await fetch(
        API_ENDPOINTS.knowledgeBase.getErrorInfo(kbId, docId),
        {
          headers: getAuthHeaders(),
        }
      );

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      const data = await response.json();
      if (data.status !== "success") {
        throw new Error(data.message || "Failed to get error info");
      }

      const errorCode = (data.error_code && String(data.error_code)) || null;

      return {
        errorCode,
      };
    } catch (error) {
      log.error("Failed to get document error info:", error);
      throw error;
    }
  }
}

// Export a singleton instance
const knowledgeBaseService = new KnowledgeBaseService();
export default knowledgeBaseService;
