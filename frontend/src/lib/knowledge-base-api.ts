/**
 * Knowledge base API client: collections of files, and what sits inside them.
 */

import { ApiError } from "./api-client";

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string | null;
  is_default: boolean;
  file_count: number;
  chunk_count: number;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeBaseFile {
  id: string;
  filename: string;
  mime_type: string;
  size: number;
  chunk_count: number;
  created_at: string | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, { cache: "no-store", ...init });

  if (!response.ok) {
    const error = await response
      .json()
      .catch(() => ({ detail: "Request failed" }));
    throw new ApiError(response.status, error.detail || "Request failed", error);
  }

  return response.json() as Promise<T>;
}

export function listKnowledgeBases(): Promise<KnowledgeBase[]> {
  return request<KnowledgeBase[]>("/knowledge-bases");
}

export function createKnowledgeBase(payload: {
  name: string;
  description?: string | null;
}): Promise<KnowledgeBase> {
  return request<KnowledgeBase>("/knowledge-bases", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function updateKnowledgeBase(
  id: string,
  payload: { name?: string; description?: string | null },
): Promise<KnowledgeBase> {
  return request<KnowledgeBase>(`/knowledge-bases/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function deleteKnowledgeBase(id: string): Promise<void> {
  const response = await fetch(`/api/knowledge-bases/${id}`, {
    method: "DELETE",
  });

  if (!response.ok) {
    const error = await response
      .json()
      .catch(() => ({ detail: "Delete failed" }));
    throw new ApiError(response.status, error.detail || "Delete failed", error);
  }
}

export function listKnowledgeBaseFiles(
  id: string,
): Promise<KnowledgeBaseFile[]> {
  return request<KnowledgeBaseFile[]>(`/knowledge-bases/${id}/files`);
}

export function moveFilesIntoKnowledgeBase(
  id: string,
  fileIds: string[],
): Promise<{ moved: number }> {
  return request<{ moved: number }>(`/knowledge-bases/${id}/files`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_ids: fileIds }),
  });
}
