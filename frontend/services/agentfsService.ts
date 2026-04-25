/**
 * AgentFS API client
 *
 * Covers all 12 /agentfs/* proxy endpoints shipped in T8.
 * Uses the same fetchWithAuth / getAuthHeaders pattern used by every other
 * service in this directory so cookies and auth headers are injected
 * consistently.
 */

import { fetchWithAuth } from "@/lib/auth";
import log from "@/lib/logger";
import { ApiError } from "./api";

// @ts-ignore - fetchWithAuth is a drop-in replacement for fetch
const fetch: typeof fetchWithAuth = fetchWithAuth;

const BASE = "/api/agentfs";

// ─── Domain types ───────────────────────────────────────────────────────────

export interface Workspace {
  user_id: string;
  name: string;
  path: string;
  owner: string;
  created_at: number;
  size_bytes: number;
}

export interface FileEntry {
  name: string;
  path: string;          // virtual path of this entry (e.g. /knowledge/my-kb/doc.pdf)
  is_dir: boolean;
  size: number;
  mtime: number;
  owner_user_id?: string;
  shared_with?: string[];
  last_modifier_user_id?: string | null;
  last_modified_at?: number | null;
}

export interface FileMeta {
  path: string;
  last_modifier_user_id?: string;
  last_modified_at?: number;
  size_bytes?: number;
}

export interface Grant {
  grantee_user_id: string;
  mode: "read" | "write";
  granted_by: string;
  granted_at: number;
  expires_at: number | null;
}

export interface SharedEntry {
  path: string;
  owner_user_id: string;
  mode: "read" | "write";
}

export interface Kb {
  name: string;
  path: string;
  size_bytes: number;
}

export interface SearchResult {
  hits: Array<{
    kb_name: string;
    chunk_id: string;
    score: number;
    text: string;
    metadata: Record<string, unknown>;
  }>;
}

// ─── Helpers ─────────────────────────────────────────────────────────────────

async function getJson<T>(url: string, params?: Record<string, string>): Promise<T> {
  const fullUrl = params
    ? `${url}?${new URLSearchParams(params).toString()}`
    : url;
  const res = await fetch(fullUrl);
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    // Throw ApiError so callers can branch on numeric status (e.g. 404 means
    // "name available" for KB name-check). Generic Error loses the status.
    throw new ApiError(res.status, `AgentFS GET ${fullUrl} → ${res.status}: ${text}`);
  }
  return res.json() as Promise<T>;
}

async function postJson<T>(url: string, body: unknown): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`AgentFS POST ${url} → ${res.status}: ${text}`);
  }
  return res.json() as Promise<T>;
}

async function deleteReq(url: string): Promise<void> {
  const res = await fetch(url, { method: "DELETE" });
  if (!res.ok && res.status !== 204) {
    const text = await res.text().catch(() => "");
    throw new Error(`AgentFS DELETE ${url} → ${res.status}: ${text}`);
  }
}

// ─── Workspace endpoints ─────────────────────────────────────────────────────

/**
 * List all workspaces accessible to the current user.
 */
export async function listWorkspaces(): Promise<Workspace[]> {
  try {
    const data = await getJson<{ workspaces: Workspace[] }>(`${BASE}/workspaces`);
    return data.workspaces ?? [];
  } catch (err) {
    log.error("agentfsService.listWorkspaces failed:", err);
    throw err;
  }
}

/**
 * Create a new workspace.
 */
export async function createWorkspace(name: string): Promise<Workspace> {
  try {
    return await postJson<Workspace>(`${BASE}/workspaces`, { name });
  } catch (err) {
    log.error("agentfsService.createWorkspace failed:", err);
    throw err;
  }
}

/**
 * Delete a workspace.  Only the owner may call this.
 */
export async function deleteWorkspace(
  user_id: string,
  name: string,
): Promise<void> {
  try {
    await fetch(
      `${BASE}/workspaces/${encodeURIComponent(user_id)}/${encodeURIComponent(name)}`,
      { method: "DELETE" },
    );
  } catch (err) {
    log.error("agentfsService.deleteWorkspace failed:", err);
    throw err;
  }
}

// ─── File endpoints ───────────────────────────────────────────────────────────

/**
 * List files/directories at the given path.
 */
export async function listFiles(path: string): Promise<FileEntry[]> {
  try {
    const data = await getJson<{ entries: FileEntry[] }>(`${BASE}/files/list`, { path });
    return data.entries ?? [];
  } catch (err) {
    log.error("agentfsService.listFiles failed:", err);
    throw err;
  }
}

/**
 * Fetch metadata for one or more file paths.
 */
export async function getFileMeta(paths: string[]): Promise<FileMeta[]> {
  try {
    const qs = paths.map(p => `path=${encodeURIComponent(p)}`).join("&");
    const data = await getJson<{ meta: FileMeta[] }>(`${BASE}/files/meta?${qs}`);
    return data.meta ?? [];
  } catch (err) {
    log.error("agentfsService.getFileMeta failed:", err);
    throw err;
  }
}

/**
 * Upload a file to the given destination path.
 */
export async function uploadFile(path: string, file: File): Promise<void> {
  try {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch(`${BASE}/files/upload?path=${encodeURIComponent(path)}`, {
      method: "POST",
      body: form,
    });
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`upload → ${res.status}: ${text}`);
    }
  } catch (err) {
    log.error("agentfsService.uploadFile failed:", err);
    throw err;
  }
}

/**
 * Stream the raw bytes of a file for preview.
 * Caller receives the raw Response so it can display text, images, etc.
 */
export async function previewFile(path: string): Promise<Response> {
  const res = await fetch(
    `${BASE}/files/preview?${new URLSearchParams({ path }).toString()}`
  );
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`preview → ${res.status}: ${text}`);
  }
  return res as unknown as Response;
}

/**
 * Build a stable URL for streaming a single KB file. Supports HTTP Range
 * (the nexent proxy buffers the AgentFS body and slices) so the chunked
 * preview reader works without changes.
 *
 * `path` is the file path within the KB (e.g. "smoke-doc.md" or "sub/a.txt").
 */
export function getKbFilePreviewUrl(
  kbName: string,
  path: string,
  opts?: { filename?: string; download?: boolean }
): string {
  const params = new URLSearchParams({ path });
  if (opts?.filename) params.set("filename", opts.filename);
  if (opts?.download) params.set("download", "1");
  return `${BASE}/kb/${encodeURIComponent(kbName)}/file?${params.toString()}`;
}

/**
 * Grant access to a file path for another user.
 */
export async function grantFile(
  path: string,
  grantee_user_id: string,
  mode: "read" | "write",
  expires_in?: number
): Promise<Grant> {
  try {
    return await postJson<Grant>(`${BASE}/files/grant`, {
      path,
      grantee_user_id,
      mode,
      ...(expires_in !== undefined ? { expires_in } : {}),
    });
  } catch (err) {
    log.error("agentfsService.grantFile failed:", err);
    throw err;
  }
}

/**
 * Revoke a previously granted access.
 */
export async function revokeFile(path: string, grantee_user_id: string): Promise<void> {
  try {
    await postJson<unknown>(`${BASE}/files/revoke`, { path, grantee_user_id });
  } catch (err) {
    log.error("agentfsService.revokeFile failed:", err);
    throw err;
  }
}

/**
 * List grants on a specific path (owned by the current user).
 */
export async function shareLs(path: string): Promise<Grant[]> {
  try {
    const data = await getJson<{ grants: Grant[] }>(`${BASE}/files/share_ls`, { path });
    return data.grants ?? [];
  } catch (err) {
    log.error("agentfsService.shareLs failed:", err);
    throw err;
  }
}

/**
 * List files/paths shared with the current user by others.
 */
export async function shareIn(): Promise<SharedEntry[]> {
  try {
    const data = await getJson<{ shared: SharedEntry[] }>(`${BASE}/files/share_in`);
    return data.shared ?? [];
  } catch (err) {
    log.error("agentfsService.shareIn failed:", err);
    throw err;
  }
}

// ─── KB endpoints ─────────────────────────────────────────────────────────────

/**
 * List knowledge bases visible to the current user.
 */
export async function listKbs(): Promise<Kb[]> {
  try {
    const data = await getJson<{ kbs: Kb[] }>(`${BASE}/kb`);
    return data.kbs ?? [];
  } catch (err) {
    log.error("agentfsService.listKbs failed:", err);
    throw err;
  }
}

/**
 * Semantic search across one or more knowledge bases.
 */
export async function searchKb(
  kb_names: string[],
  query: string,
  top_k: number = 5
): Promise<SearchResult> {
  try {
    return await postJson<SearchResult>(`${BASE}/kb/search`, {
      kb_names,
      query,
      top_k,
    });
  } catch (err) {
    log.error("agentfsService.searchKb failed:", err);
    throw err;
  }
}

// === N1 KB CRUD endpoints (added 2026-04-25) ============================

export interface KbInfo {
  name: string;
  description: string;
  backend: string;
  created_at: number;
  created_by: string;
  updated_at: number;
  file_count: number;
  total_size_bytes: number;
  tags: string[];
  processing?: {
    chunk_size: number;
    chunk_overlap: number;
    enable_summary: boolean;
    enable_outline: boolean;
  };
  status?: {
    status: "pending" | "chunking" | "embedding" | "done" | "error";
    progress: number;
    files_total: number;
    files_done: number;
    chunks_total: number;
    chunks_embedded: number;
    last_updated: number;
    error: string | null;
  };
}

export interface KbStatus {
  status: string;
  progress: number;
  files_total: number;
  files_done: number;
  chunks_total: number;
  chunks_embedded: number;
  last_updated: number;
  error: string | null;
  files: Record<string, {
    status: string;
    chunks: number;
    error: string | null;
    updated_at: number;
  }>;
}

export interface CreateKbRequest {
  name: string;
  description?: string;
  backend?: string;
  processing?: Record<string, unknown>;
  tags?: string[];
}

export async function createKb(req: CreateKbRequest): Promise<KbInfo> {
  try {
    return await postJson<KbInfo>(`${BASE}/kb`, req);
  } catch (err) {
    log.error("agentfsService.createKb failed:", err);
    throw err;
  }
}

export async function getKbInfo(name: string): Promise<KbInfo> {
  try {
    return await getJson<KbInfo>(`${BASE}/kb/${encodeURIComponent(name)}`);
  } catch (err) {
    log.error("agentfsService.getKbInfo failed:", err);
    throw err;
  }
}

export async function deleteKb(name: string, force = true): Promise<void> {
  try {
    const url = `${BASE}/kb/${encodeURIComponent(name)}?force=${force ? "true" : "false"}`;
    const res = await fetch(url, { method: "DELETE" });
    if (res.status !== 204 && !res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`AgentFS DELETE ${url} → ${res.status}: ${text}`);
    }
  } catch (err) {
    log.error("agentfsService.deleteKb failed:", err);
    throw err;
  }
}

export async function syncKb(name: string, force = false): Promise<{
  enqueued: number;
  status_path: string;
}> {
  try {
    return await postJson(`${BASE}/kb/sync`, { name, force });
  } catch (err) {
    log.error("agentfsService.syncKb failed:", err);
    throw err;
  }
}

export async function getKbStatus(name: string): Promise<KbStatus> {
  try {
    return await getJson<KbStatus>(`${BASE}/kb/${encodeURIComponent(name)}/status`);
  } catch (err) {
    log.error("agentfsService.getKbStatus failed:", err);
    throw err;
  }
}

export async function reprocessKb(
  name: string,
  opts: { path?: string; recursive?: boolean }
): Promise<{ enqueued: number; status_path: string }> {
  try {
    return await postJson(`${BASE}/kb/${encodeURIComponent(name)}/reprocess`, opts);
  } catch (err) {
    log.error("agentfsService.reprocessKb failed:", err);
    throw err;
  }
}

export async function listKbFiles(
  name: string,
  path: string = "/",
): Promise<FileEntry[]> {
  try {
    const qs = new URLSearchParams({ path });
    const res = await fetch(
      `${BASE}/kb/${encodeURIComponent(name)}/files?${qs}`,
      { method: "GET" },
    );
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`AgentFS GET kb files → ${res.status}: ${text}`);
    }
    const data = await res.json();
    return (data.entries ?? data.files ?? []) as FileEntry[];
  } catch (err) {
    log.error("agentfsService.listKbFiles failed:", err);
    throw err;
  }
}

export async function uploadKbFile(name: string, file: File): Promise<{
  uploaded: Array<{ path: string; size: number }>;
}> {
  try {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch(
      `${BASE}/kb/${encodeURIComponent(name)}/files/upload`,
      { method: "POST", body: form }
    );
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`AgentFS POST kb upload → ${res.status}: ${text}`);
    }
    return await res.json();
  } catch (err) {
    log.error("agentfsService.uploadKbFile failed:", err);
    throw err;
  }
}
