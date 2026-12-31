/**
 * File API client for chat attachments and the knowledge base page.
 */

import { ApiError } from "./api-client";

export interface FileUploadResponse {
  id: string;
  filename: string;
  mime_type: string;
  size: number;
  file_type: string;
}

export interface FileListItem extends FileUploadResponse {
  created_at: string;
  user_id: string;
  chunk_count: number;
}

export async function uploadFile(
  file: File,
  knowledgeBaseId?: string,
): Promise<FileUploadResponse> {
  const formData = new FormData();
  formData.append("file", file);
  if (knowledgeBaseId) formData.append("knowledge_base_id", knowledgeBaseId);

  const response = await fetch("/api/files/upload", {
    method: "POST",
    body: formData,
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: "Upload failed" }));
    throw new ApiError(response.status, error.detail || "Upload failed", error);
  }

  return response.json();
}

export async function listFiles(): Promise<FileListItem[]> {
  const response = await fetch("/api/files", { cache: "no-store" });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: "Failed to list files" }));
    throw new ApiError(response.status, error.detail || "Failed to list files", error);
  }

  return response.json();
}

export async function deleteFile(fileId: string): Promise<void> {
  const response = await fetch(`/api/files/${fileId}`, { method: "DELETE" });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: "Delete failed" }));
    throw new ApiError(response.status, error.detail || "Delete failed", error);
  }
}

export function getFileUrl(fileId: string): string {
  return `/api/files/${fileId}`;
}
